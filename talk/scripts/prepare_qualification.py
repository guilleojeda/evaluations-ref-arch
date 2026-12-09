#!/usr/bin/env python3
"""Prepare the talk-specific inputs for the reference qualification command.

This is the only talk-side qualification preparation command.  It retrieves
the reviewed suite pointer, verifies the evaluator, and stages the checked
Runtime ZIP, packaged prompt, and intended Runtime configuration under the
evaluation role's fixed private prefix.  It does not run an evaluation or
write a serving asset.
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import os
import importlib.util
from pathlib import Path
import re
import sys
import tarfile
from typing import Any, Mapping
import zipfile

import boto3
from botocore.exceptions import ClientError


ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "ref-arch"
if str(REFERENCE) not in sys.path:
    sys.path.insert(0, str(REFERENCE))

from evidence import normalize_resource_scope  # noqa: E402

_qualification_spec = importlib.util.spec_from_file_location(
    "qualification_command", REFERENCE / "qualify-repaired.py"
)
if _qualification_spec is None or _qualification_spec.loader is None:
    raise RuntimeError("qualification command is unavailable")
_qualification = importlib.util.module_from_spec(_qualification_spec)
_qualification_spec.loader.exec_module(_qualification)
_read = _qualification._read_file
_json = _qualification._read_json
_write_private = _qualification._write_private
_sha256 = _qualification.sha256_bytes
_load_manifest_from_zip = _qualification._load_manifest_from_zip


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
POINTER_KEY_RE = re.compile(r"^agent-evaluation/phase[0-9]+/inputs/[0-9a-f]{64}/staging\.tar\.gz$")
STAGING_PREFIX = "agent-evaluation/phase20"


def _safe_member(name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"staging archive contains an unsafe member: {name}")
    return path


def _extract_review_inputs(archive_bytes: bytes, destination: Path) -> None:
    """Extract only regular files below ``staging/`` from the reviewed tar."""

    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            relative = _safe_member(member.name)
            if relative.parts[0] != "staging":
                raise ValueError("qualification input archive contains an unexpected path")
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError("qualification input archive contains a non-regular file")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            source = archive.extractfile(member)
            if source is None:
                raise ValueError(f"qualification input archive member is unreadable: {member.name}")
            _write_private(target, source.read())
    for required in (destination / "staging" / "suite.json", destination / "staging" / "evaluator.json"):
        if not required.is_file() or required.is_symlink():
            raise ValueError(f"qualification input archive is missing {required.name}")


def _download_review_inputs(
    client: Any,
    pointer_path: Path,
    destination: Path,
    expected_bucket: str,
) -> tuple[Path, Path, str]:
    pointer = _json(pointer_path, "qualification input pointer")
    if not isinstance(pointer, Mapping):
        raise ValueError("qualification input pointer must be an object")
    if pointer.get("schemaVersion") != 1 or pointer.get("bucket") != expected_bucket:
        raise ValueError("qualification input pointer is outside the reviewed evidence bucket")
    key = pointer.get("s3Key")
    archive_sha = pointer.get("sha256")
    suite_sha = pointer.get("suiteSha256")
    evaluator_sha = pointer.get("evaluatorSha256")
    if not isinstance(key, str) or not POINTER_KEY_RE.fullmatch(key):
        raise ValueError("qualification input pointer key is outside the fixed staging prefix")
    if not all(isinstance(value, str) and SHA256_RE.fullmatch(value) for value in (archive_sha, suite_sha, evaluator_sha)):
        raise ValueError("qualification input pointer contains an invalid digest")
    response = client.get_object(Bucket=expected_bucket, Key=key)
    body = response.get("Body")
    if body is None or not hasattr(body, "read"):
        raise ValueError("qualification input archive has no readable body")
    archive_bytes = body.read()
    if not isinstance(archive_bytes, bytes) or _sha256(archive_bytes) != archive_sha:
        raise ValueError("qualification input archive digest differs from its pointer")
    staging = destination / "staging"
    _extract_review_inputs(archive_bytes, destination)
    suite_path = staging / "suite.json"
    evaluator_path = staging / "evaluator.json"
    if _sha256(_read(suite_path, "reviewed suite")) != suite_sha:
        raise ValueError("reviewed suite digest differs from its pointer")
    if _sha256(_read(evaluator_path, "evaluator descriptor")) != evaluator_sha:
        raise ValueError("evaluator descriptor digest differs from its pointer")
    return suite_path, evaluator_path, str(archive_sha)


def _runtime_resource(template: Mapping[str, Any]) -> Mapping[str, Any]:
    resources = template.get("Resources")
    if not isinstance(resources, Mapping):
        raise ValueError("checked CDK template has no Resources object")
    candidates = [item for item in resources.values() if isinstance(item, Mapping) and item.get("Type") == "AWS::BedrockAgentCore::Runtime"]
    if len(candidates) != 1:
        raise ValueError("checked assembly must contain exactly one AgentCore Runtime")
    return candidates[0]


def _build_runtime_configuration(
    *,
    reference: Mapping[str, Any],
    template: Mapping[str, Any],
    bucket: str,
    artifact_key: str,
    artifact_version: str,
    source_revision: str,
    artifact_sha: str,
    alarm_arn: str,
) -> dict[str, Any]:
    if not REVISION_RE.fullmatch(source_revision):
        raise ValueError("source revision must be a Git commit identity")
    runtime_resource = _runtime_resource(template)
    properties = runtime_resource.get("Properties")
    if not isinstance(properties, Mapping):
        raise ValueError("checked Runtime resource has no Properties object")
    runtime_name = properties.get("AgentRuntimeName")
    environment = properties.get("EnvironmentVariables")
    if not isinstance(runtime_name, str) or not runtime_name.strip() or not isinstance(environment, Mapping):
        raise ValueError("checked Runtime name or environment is missing")
    scope_json = environment.get("AGENT_RESOURCE_SCOPE_JSON")
    if not isinstance(scope_json, str) or not scope_json:
        raise ValueError("checked Runtime resource scope is missing")
    try:
        scope = json.loads(scope_json)
    except json.JSONDecodeError as exc:
        raise ValueError("checked Runtime resource scope is not JSON") from exc
    normalize_resource_scope(scope)
    configured_name = environment.get("AGENT_RUNTIME_NAME")
    if configured_name != runtime_name:
        raise ValueError("checked Runtime name differs from its host environment setting")
    runtime = reference.get("runtimeConfiguration")
    if not isinstance(runtime, Mapping):
        raise ValueError("faulty reference has no runtimeConfiguration")
    result = copy.deepcopy(dict(runtime))
    artifact = result.get("agentRuntimeArtifact")
    if not isinstance(artifact, Mapping):
        raise ValueError("reference Runtime artifact is missing")
    code = artifact.get("codeConfiguration")
    if not isinstance(code, Mapping) or not isinstance(code.get("code"), Mapping):
        raise ValueError("reference Runtime code configuration is missing")
    code = copy.deepcopy(dict(code))
    code["code"] = {"s3": {"bucket": bucket, "prefix": artifact_key, **({"versionId": artifact_version} if artifact_version else {})}}
    result["agentRuntimeArtifact"] = {**dict(artifact), "codeConfiguration": code}
    result_environment = result.get("environmentVariables")
    if not isinstance(result_environment, Mapping):
        raise ValueError("reference Runtime environment is missing")
    result_environment = dict(result_environment)
    result_environment.update({
        "AGENT_RUNTIME_NAME": runtime_name,
        "AGENT_RESOURCE_SCOPE_JSON": scope_json,
        "AGENT_CANDIDATE_ID": "repaired",
        "AGENT_ENDPOINT_NAME": "repaired",
        "AGENT_SOURCE_REVISION": source_revision,
        "AGENT_ARTIFACT_SHA256": artifact_sha,
        "AGENT_ALARM_ARN": alarm_arn,
    })
    result["environmentVariables"] = result_environment
    return result


def prepare(
    *,
    artifact_path: Path,
    pointer_path: Path,
    output_root: Path,
    reference_path: Path,
    runtime_template_path: Path,
    bucket: str,
    source_revision: str,
    alarm_arn: str,
    region: str,
) -> dict[str, Any]:
    if not bucket or not isinstance(alarm_arn, str) or not alarm_arn.strip():
        raise ValueError("evidence bucket and alarm ARN are required")
    artifact = _read(artifact_path, "checked Runtime ZIP")
    try:
        manifest, artifact_sha, prompt_sha = _load_manifest_from_zip(artifact_path)
        with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
            prompt = archive.read("prompt.py")
    except (ValueError, zipfile.BadZipFile, KeyError) as exc:
        raise ValueError("checked Runtime ZIP is not a valid package") from exc
    if manifest.get("sourceRevision") != source_revision:
        raise ValueError("checked Runtime ZIP source revision differs from the GitHub source")

    output_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    output_root.chmod(0o700)
    session = boto3.Session(region_name=region)
    s3 = session.client("s3")
    suite_path, evaluator_path, input_sha = _download_review_inputs(s3, pointer_path, output_root / "inputs", bucket)
    evaluator = _json(evaluator_path, "evaluator descriptor")
    if not isinstance(evaluator, Mapping) or not isinstance(evaluator.get("evaluatorId"), str):
        raise ValueError("evaluator descriptor is missing evaluatorId")
    evaluator_readback = session.client("bedrock-agentcore-control").get_evaluator(
        evaluatorId=evaluator["evaluatorId"], includedData="ALL_DATA"
    )
    remote = evaluator_readback.get("evaluator", evaluator_readback)
    if not isinstance(remote, Mapping) or remote.get("evaluatorId") != evaluator.get("evaluatorId") or remote.get("status") != "ACTIVE":
        raise ValueError("remote evaluator authorization/readback is not the reviewed active evaluator")

    prefix = f"{STAGING_PREFIX}/{artifact_sha}"
    artifact_key = f"{prefix}/runtime.zip"
    artifact_version = _qualification._put_verified_object(s3, bucket, artifact_key, artifact, "application/zip")
    source_key = f"{prefix}/prompt.py"
    source_version = _qualification._put_verified_object(s3, bucket, source_key, prompt, "text/x-python")
    reference = _json(reference_path, "faulty reference")
    template = _json(runtime_template_path, "checked Runtime template")
    if not isinstance(reference, Mapping) or not isinstance(template, Mapping):
        raise ValueError("talk qualification descriptors must be JSON objects")
    configuration = _build_runtime_configuration(
        reference=reference,
        template=template,
        bucket=bucket,
        artifact_key=artifact_key,
        artifact_version=artifact_version,
        source_revision=source_revision,
        artifact_sha=artifact_sha,
        alarm_arn=alarm_arn,
    )
    configuration_body = json.dumps(configuration, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    configuration_key = f"{prefix}/runtime-configuration.json"
    configuration_version = _qualification._put_verified_object(s3, bucket, configuration_key, configuration_body, "application/json")
    adapter = reference.get("adapter")
    controller = reference.get("controller")
    if not isinstance(adapter, Mapping) or not isinstance(controller, Mapping):
        raise ValueError("faulty reference adapter/controller descriptors are missing")
    controller = {**dict(controller), "pk": "AGENT_PUBLICATION#repaired"}
    paths = {
        "suite": suite_path,
        "evaluator": evaluator_path,
        "runtime_configuration": output_root / "runtime-configuration.json",
        "adapter": output_root / "adapter.json",
        "controller": output_root / "controller.json",
        "artifact_spec": output_root / "artifact-spec.json",
        "source_spec": output_root / "source-spec.json",
        "configuration_spec": output_root / "configuration-spec.json",
    }
    _write_private(paths["runtime_configuration"], configuration_body)
    _write_private(paths["adapter"], json.dumps({key: adapter[key] for key in ("functionArn", "codeSha256", "tracingMode") if key in adapter}, sort_keys=True).encode() + b"\n")
    _write_private(paths["controller"], json.dumps(controller, sort_keys=True).encode() + b"\n")

    def spec(key: str, digest: str, version: str) -> dict[str, str]:
        value = {"bucket": bucket, "key": key, "sha256": digest}
        if version:
            value["versionId"] = version
        return value

    artifact_spec = spec(artifact_key, artifact_sha, artifact_version)
    source_spec = spec(source_key, prompt_sha, source_version)
    configuration_spec = spec(configuration_key, _sha256(configuration_body), configuration_version)
    for name, value in (("artifact_spec", artifact_spec), ("source_spec", source_spec), ("configuration_spec", configuration_spec)):
        _write_private(paths[name], json.dumps(value, sort_keys=True).encode() + b"\n")
    return {
        "input_sha256": input_sha,
        "artifact_sha256": artifact_sha,
        "artifact_key": artifact_key,
        "artifact_version": artifact_version,
        "suite": str(suite_path),
        "evaluator": str(evaluator_path),
        **{name: str(path) for name, path in paths.items() if name not in {"suite", "evaluator"}},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--pointer", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--runtime-template", type=Path, required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--alarm-arn", required=True)
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    args = parser.parse_args(argv)
    try:
        result = prepare(
            artifact_path=args.artifact,
            pointer_path=args.pointer,
            output_root=args.output_root,
            reference_path=args.reference,
            runtime_template_path=args.runtime_template,
            bucket=args.bucket,
            source_revision=args.source_revision,
            alarm_arn=args.alarm_arn,
            region=args.region,
        )
    except (OSError, ValueError, RuntimeError, ClientError) as exc:
        print(json.dumps({"status": "error", "reason": f"{type(exc).__name__}: {exc}"}, sort_keys=True))
        return 2
    print(json.dumps({"status": "prepared", **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
