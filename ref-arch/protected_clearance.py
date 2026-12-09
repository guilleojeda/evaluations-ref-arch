"""Fetch and clear one protected repaired-agent qualification handoff.

This is the read-only boundary between the evaluation role and the protected
publisher.  It binds the qualification receipt to its immutable private review,
the checked ZIP, the evaluated GitHub run, and the candidate head.  It does not
assume a publishing role or perform any serving write.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import boto3


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
RUN_RE = re.compile(r"^[1-9][0-9]*$")
OWNER_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
DEFAULT_REGION = "us-east-1"


def _qualifier():
    path = Path(__file__).with_name("qualify-repaired.py")
    spec = importlib.util.spec_from_file_location("protected_qualification_owner", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("qualification owner is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_body(response: Mapping[str, Any], label: str) -> bytes:
    body = response.get("Body")
    if body is None or not hasattr(body, "read"):
        raise ValueError(f"{label} has no readable body")
    value = body.read()
    if not isinstance(value, bytes):
        raise ValueError(f"{label} returned a non-byte body")
    return value


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} is unreadable") from error
    if not isinstance(value, dict):
        raise ValueError(f"{label} is not an object")
    return value


def _sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        raise ValueError(f"checked Runtime ZIP is unavailable: {path}") from error


def _validate_key(
    key: str,
    *,
    artifact_sha256: str,
    repository_owner: str,
    run_id: str,
    run_attempt: str,
    manifest_sha256: str,
) -> str:
    prefix = "agent-evaluation/phase20/"
    expected = f"{prefix}{artifact_sha256}/{repository_owner}/{run_id}/{run_attempt}/{manifest_sha256}/qualification.json"
    if key != expected:
        raise ValueError("qualification key is not bound to this artifact, actor, run, attempt, and manifest")
    return key[: -len("/qualification.json")]


def _validate_receipt(
    receipt: Mapping[str, Any],
    *,
    bucket: str,
    qualification_key: str,
    artifact_sha256: str,
    repository_owner: str,
    repository: str,
    run_id: str,
    run_attempt: str,
    manifest_sha256: str,
    current_head: str,
) -> None:
    if receipt.get("status") != "review_required":
        raise ValueError("qualification is not an eligible machine review")
    if receipt.get("reviewManifestSha256") != manifest_sha256:
        raise ValueError("qualification manifest differs from the evaluated handoff")
    artifact = receipt.get("artifact")
    if not isinstance(artifact, Mapping) or artifact.get("sha256") != artifact_sha256:
        raise ValueError("qualification artifact differs from the checked ZIP")
    if receipt.get("sourceRevision") != current_head:
        raise ValueError("qualification is for a superseded demo-deploy head")
    github = receipt.get("github")
    if not isinstance(github, Mapping):
        raise ValueError("qualification GitHub identity is missing")
    expected = {
        "repositoryOwner": repository_owner,
        "repository": repository,
        "runId": run_id,
        "runAttempt": run_attempt,
        "headSha": current_head,
    }
    for key, value in expected.items():
        if github.get(key) != value:
            raise ValueError(f"qualification GitHub {key} differs from the evaluated handoff")
    private = receipt.get("privateReview")
    remote = private.get("s3") if isinstance(private, Mapping) else None
    if not isinstance(remote, Mapping):
        raise ValueError("qualification private review binding is missing")
    if remote.get("bucket") != bucket or remote.get("qualificationKey") != qualification_key:
        raise ValueError("qualification private review binding differs from the fetched object")


def clear_private_handoff(
    *,
    bucket: str,
    qualification_key: str,
    qualification_sha256: str,
    artifact_sha256: str,
    repository_owner: str,
    repository: str,
    run_id: str,
    run_attempt: str,
    manifest_sha256: str,
    current_head: str,
    runtime_zip: Path,
    review_root: Path,
    qualification_output: Path,
    clearance_output: Path,
    region: str = DEFAULT_REGION,
) -> dict[str, Any]:
    for name, value, pattern in (
        ("qualification digest", qualification_sha256, SHA256_RE),
        ("artifact digest", artifact_sha256, SHA256_RE),
        ("manifest digest", manifest_sha256, SHA256_RE),
        ("current head", current_head, REVISION_RE),
        ("repository owner", repository_owner, OWNER_RE),
        ("run ID", run_id, RUN_RE),
        ("run attempt", run_attempt, RUN_RE),
    ):
        if not pattern.fullmatch(value):
            raise ValueError(f"{name} is malformed")
    if not repository or "/" not in repository or repository.split("/", 1)[0] != repository_owner:
        raise ValueError("repository is outside the evaluated actor")

    prefix = _validate_key(
        qualification_key,
        artifact_sha256=artifact_sha256,
        repository_owner=repository_owner,
        run_id=run_id,
        run_attempt=run_attempt,
        manifest_sha256=manifest_sha256,
    )
    session = boto3.Session(region_name=region)
    s3 = session.client("s3")
    raw_receipt = _read_body(
        s3.get_object(Bucket=bucket, Key=qualification_key),
        "private qualification receipt",
    )
    if hashlib.sha256(raw_receipt).hexdigest() != qualification_sha256:
        raise ValueError("private qualification digest differs from the evaluated receipt")
    try:
        receipt_value = json.loads(raw_receipt)
    except json.JSONDecodeError as error:
        raise ValueError("private qualification receipt is malformed") from error
    if not isinstance(receipt_value, Mapping):
        raise ValueError("private qualification receipt is malformed")
    _validate_receipt(
        receipt_value,
        bucket=bucket,
        qualification_key=qualification_key,
        artifact_sha256=artifact_sha256,
        repository_owner=repository_owner,
        repository=repository,
        run_id=run_id,
        run_attempt=run_attempt,
        manifest_sha256=manifest_sha256,
        current_head=current_head,
    )

    qualification_output = qualification_output.resolve()
    review_root = review_root.resolve()
    clearance_output = clearance_output.resolve()
    qualification_output.parent.mkdir(parents=True, exist_ok=True)
    qualification_output.write_bytes(raw_receipt)
    qualification_output.chmod(0o600)
    qualifier = _qualifier()
    qualifier.fetch_private_review(s3, bucket, prefix, review_root, manifest_sha256)
    qualifier.verify_private_clearance(
        review_root=review_root,
        qualification_path=qualification_output,
        expected_manifest=manifest_sha256,
        current_head=current_head,
        clearance_output=clearance_output,
    )
    if _sha256(runtime_zip) != artifact_sha256:
        raise ValueError("checked Runtime ZIP differs from the evaluated artifact")
    result = {
        "status": "cleared",
        "qualification": str(qualification_output),
        "reviewRoot": str(review_root),
        "clearance": str(clearance_output),
        "qualificationSha256": qualification_sha256,
        "artifactSha256": artifact_sha256,
        "reviewManifestSha256": manifest_sha256,
        "verifiedHead": current_head,
    }
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as output:
            for key, value in (
                ("qualification", result["qualification"]),
                ("review_root", result["reviewRoot"]),
                ("clearance", result["clearance"]),
                ("qualification_sha256", result["qualificationSha256"]),
                ("artifact_sha256", result["artifactSha256"]),
                ("review_manifest_sha256", result["reviewManifestSha256"]),
                ("verified_head", result["verifiedHead"]),
            ):
                output.write(f"{key}={value}\n")
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--qualification-key", required=True)
    parser.add_argument("--qualification-sha256", required=True)
    parser.add_argument("--artifact-sha256", required=True)
    parser.add_argument("--repository-owner", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--current-head", required=True)
    parser.add_argument("--runtime-zip", type=Path, required=True)
    parser.add_argument("--review-root", type=Path, required=True)
    parser.add_argument("--qualification-output", type=Path, required=True)
    parser.add_argument("--clearance-output", type=Path, required=True)
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", DEFAULT_REGION))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    result = clear_private_handoff(
        bucket=args.bucket,
        qualification_key=args.qualification_key,
        qualification_sha256=args.qualification_sha256,
        artifact_sha256=args.artifact_sha256,
        repository_owner=args.repository_owner,
        repository=args.repository,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        manifest_sha256=args.manifest_sha256,
        current_head=args.current_head,
        runtime_zip=args.runtime_zip,
        review_root=args.review_root,
        qualification_output=args.qualification_output,
        clearance_output=args.clearance_output,
        region=args.region,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
