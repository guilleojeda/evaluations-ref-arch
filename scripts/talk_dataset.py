#!/usr/bin/env python3
"""Safely finish one reviewed AgentCore Fixed dataset case.

The Observability console creates a trace-backed dataset draft, but the
editable scenario and its numbered version are separate operations.  This
helper owns only those two operations.  It verifies the draft's source trace
before every write, changes only ``expected_response`` and
``metadata.expected_recommendation``, and records an idempotency token before
submitting a request so a lost response can be followed up safely.
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sys
import time
from typing import Any, Mapping

import boto3


REGION = "us-east-1"
SCHEMA_VERSION = 1
ALLOWED_EDIT_PATHS = {
    "metadata.expected_recommendation",
    "turns[0].expected_response",
}
SUPPORTED_ACTIONS = {
    "Increase memory",
    "Restore inventory access",
    "Other",
}


class DatasetError(RuntimeError):
    """The selected draft is unavailable or cannot be safely completed."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, label: str) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise DatasetError(f"{label} is unavailable: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DatasetError(f"{label} is not valid JSON: {path}") from exc
    if not isinstance(value, dict):
        raise DatasetError(f"{label} must be a JSON object: {path}")
    return value


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        temporary.unlink(missing_ok=True)


def _dataset_id(value: str) -> str:
    if not value or value.startswith("-") or any(ch.isspace() for ch in value):
        raise DatasetError("dataset ID must be a non-empty token")
    return value


def _trace_id(value: str) -> str:
    if not value or value.startswith("-") or any(ch.isspace() for ch in value):
        raise DatasetError("trace ID must be a non-empty token")
    return value


def _nonempty(value: str, label: str) -> str:
    if not value.strip():
        raise DatasetError(f"{label} must not be empty")
    return value


def _expected_recommendation(args: argparse.Namespace) -> dict[str, Any]:
    action = args.action
    if action not in SUPPORTED_ACTIONS:
        raise DatasetError(f"unsupported action: {action}")
    target = args.target
    value = args.value
    unit = args.unit
    if action == "Restore inventory access":
        if target != "inventory":
            raise DatasetError("Restore inventory access must target inventory")
        if (value is None) != (unit is None):
            raise DatasetError("restore version and unit must be supplied together")
        if value is not None and (not value.isdecimal() or value == "0" or value.startswith("0")):
            raise DatasetError("restore version must be a positive decimal without leading zeroes")
        if value is not None and unit != "version":
            raise DatasetError("restore version unit must be version")
        result: dict[str, Any] = {"action": action, "target": target}
        if value is not None:
            result.update(value=value, unit=unit)
        return result
    if action == "Increase memory":
        if target not in {"checkout", "inventory"}:
            raise DatasetError("Increase memory must target checkout or inventory")
        if value is None or not value.isdecimal() or not 128 <= int(value) <= 10240:
            raise DatasetError("memory value must be a supported integer allocation")
        if unit != "MB":
            raise DatasetError("memory unit must be MB")
        return {"action": action, "target": target, "value": int(value), "unit": unit}
    if target is not None or value is not None or unit is not None:
        raise DatasetError("Other must use null target, value, and unit")
    return {"action": action, "target": None, "unit": None}


def _source_trace(example: Mapping[str, Any]) -> tuple[str, str | None]:
    metadata = example.get("metadata")
    if not isinstance(metadata, Mapping):
        raise DatasetError("draft example metadata is missing")
    source = metadata.get("source")
    if not isinstance(source, Mapping):
        raise DatasetError("draft example metadata.source is missing")
    trace = source.get("trace_id")
    session = source.get("session_id")
    if not isinstance(trace, str) or not trace:
        raise DatasetError("draft example source.trace_id is missing")
    if session is not None and not isinstance(session, str):
        raise DatasetError("draft example source.session_id must be a string")
    return trace, session


def _dataset_meta(client: Any, dataset_id: str, *, version: str | None = None) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"datasetId": dataset_id}
    if version is not None:
        kwargs["datasetVersion"] = version
    try:
        value = client.get_dataset(**kwargs)
    except Exception as exc:
        raise DatasetError(f"could not read dataset metadata: {type(exc).__name__}") from exc
    if not isinstance(value, Mapping):
        raise DatasetError("dataset metadata response is not an object")
    status = value.get("status")
    if status in {"CREATE_FAILED", "UPDATE_FAILED", "DELETE_FAILED"}:
        raise DatasetError(f"dataset is in terminal failure state: {status}")
    return dict(value)


def _draft(client: Any, dataset_id: str, trace_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    metadata = _dataset_meta(client, dataset_id)
    if metadata.get("datasetVersion") != "DRAFT":
        raise DatasetError("dataset metadata did not resolve to DRAFT")
    if metadata.get("status") not in {"ACTIVE", "UPDATING"}:
        raise DatasetError(f"dataset draft is not ready: {metadata.get('status')}")
    try:
        response = client.list_dataset_examples(datasetId=dataset_id)
    except Exception as exc:
        raise DatasetError(f"could not read draft examples: {type(exc).__name__}") from exc
    if response.get("datasetVersion") != "DRAFT":
        raise DatasetError("draft examples response is not bound to DRAFT")
    examples = response.get("examples")
    if not isinstance(examples, list) or len(examples) != 1 or not isinstance(examples[0], dict):
        raise DatasetError("the selected draft must contain exactly one example")
    example = examples[0]
    observed_trace, _ = _source_trace(example)
    if observed_trace != trace_id:
        raise DatasetError(f"draft source trace {observed_trace} differs from requested trace {trace_id}")
    return metadata, copy.deepcopy(example)


def _assert_only_review_edits(before: Any, after: Any, path: str = "") -> None:
    if any(path == allowed or path.startswith(f"{allowed}.") or path.startswith(f"{allowed}[") for allowed in ALLOWED_EDIT_PATHS):
        return
    if type(before) is not type(after):
        raise DatasetError(f"unexpected draft edit at {path or '<root>'}")
    if isinstance(before, Mapping):
        for key in set(before) | set(after):
            child = f"{path}.{key}" if path else str(key)
            if key not in before or key not in after:
                if child not in ALLOWED_EDIT_PATHS:
                    raise DatasetError(f"non-review draft field set changed at {child}")
                continue
            _assert_only_review_edits(before[key], after[key], child)
        return
    if isinstance(before, list):
        if len(before) != len(after):
            raise DatasetError(f"non-review draft list changed at {path}")
        for index, (old, new) in enumerate(zip(before, after)):
            child = f"{path}[{index}]"
            _assert_only_review_edits(old, new, child)
        return
    if before != after and path not in ALLOWED_EDIT_PATHS:
        raise DatasetError(f"non-review draft field changed at {path}")


def _reviewed_example(example: Mapping[str, Any], expected_response: str, expected: Mapping[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(dict(example))
    metadata = updated.get("metadata")
    turns = updated.get("turns")
    if not isinstance(metadata, dict) or not isinstance(turns, list) or not turns or not isinstance(turns[0], dict):
        raise DatasetError("draft example must contain metadata and one turn")
    metadata["expected_recommendation"] = copy.deepcopy(dict(expected))
    turns[0]["expected_response"] = expected_response
    _assert_only_review_edits(example, updated)
    return updated


def _request_id(response: Any) -> str | None:
    if not isinstance(response, Mapping):
        return None
    metadata = response.get("ResponseMetadata")
    return metadata.get("RequestId") if isinstance(metadata, Mapping) and isinstance(metadata.get("RequestId"), str) else None


def _state_path(receipt: Path) -> Path:
    return receipt.with_suffix(receipt.suffix + ".state.json")


def _load_state(path: Path, dataset_id: str, trace_id: str) -> dict[str, Any]:
    if not path.exists():
        return {"schemaVersion": SCHEMA_VERSION, "datasetId": dataset_id, "traceId": trace_id}
    state = _read_json(path, "dataset operation state")
    if state.get("schemaVersion") != SCHEMA_VERSION or state.get("datasetId") != dataset_id or state.get("traceId") != trace_id:
        raise DatasetError("saved operation state belongs to another dataset or source trace")
    return state


def _wait_active(client: Any, dataset_id: str, *, timeout: float = 120.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        metadata = _dataset_meta(client, dataset_id)
        if metadata.get("status") == "ACTIVE":
            return metadata
        if time.monotonic() >= deadline:
            raise DatasetError(f"dataset did not return to ACTIVE: {metadata.get('status')}")
        time.sleep(2)


def update_draft(client: Any, args: argparse.Namespace) -> dict[str, Any]:
    dataset_id = _dataset_id(args.dataset_id)
    trace_id = _trace_id(args.trace_id)
    expected_response = _nonempty(args.expected_response, "expected response")
    expected = _expected_recommendation(args)
    receipt_path = args.receipt.expanduser().resolve()
    state_path = args.state.expanduser().resolve() if args.state else _state_path(receipt_path)
    state = _load_state(state_path, dataset_id, trace_id)
    _metadata, before = _draft(client, dataset_id, trace_id)
    after = _reviewed_example(before, expected_response, expected)
    unchanged = before == after
    request_id = None
    if not unchanged:
        state.setdefault("updateClientToken", secrets.token_urlsafe(24))
        _write_json(state_path, state)
        try:
            response = client.update_dataset_examples(
                datasetId=dataset_id,
                clientToken=state["updateClientToken"],
                examples=[after],
            )
            request_id = _request_id(response)
        except Exception as exc:
            state["updateStatus"] = "submitted-unknown"
            _write_json(state_path, state)
            raise DatasetError(
                "draft update response was lost; rerun the same command to reconcile the saved token"
            ) from exc
        _wait_active(client, dataset_id)
        _, verified = _draft(client, dataset_id, trace_id)
        if verified != after:
            raise DatasetError("draft update completed without the requested reviewed fields")
        state["updateStatus"] = "completed"
    else:
        state["updateStatus"] = "already-current"
    state["updatedAt"] = _now()
    _write_json(state_path, state)
    result = {
        "status": "completed",
        "operation": "update-draft",
        "write": "none" if unchanged else "updated",
        "datasetId": dataset_id,
        "traceId": trace_id,
        "scenarioType": "Fixed",
        "expectedResponse": expected_response,
        "expectedRecommendation": expected,
        "sourceSessionId": _source_trace(before)[1],
        "requestId": request_id,
        "state": str(state_path),
        "observedAt": _now(),
    }
    _write_json(receipt_path, result)
    return result


def _matching_published_version(client: Any, dataset_id: str, trace_id: str, expected_response: str, expected: Mapping[str, Any]) -> str | None:
    try:
        response = client.list_dataset_versions(datasetId=dataset_id)
    except Exception as exc:
        raise DatasetError(f"could not read dataset versions: {type(exc).__name__}") from exc
    versions = response.get("versions")
    if not isinstance(versions, list):
        raise DatasetError("dataset versions response is missing versions")
    matches: list[str] = []
    for row in versions:
        if not isinstance(row, Mapping) or not isinstance(row.get("datasetVersion"), str):
            continue
        version = row["datasetVersion"]
        try:
            examples = client.list_dataset_examples(datasetId=dataset_id, datasetVersion=version).get("examples")
        except Exception as exc:
            raise DatasetError(f"could not read published version {version}: {type(exc).__name__}") from exc
        if not isinstance(examples, list) or len(examples) != 1 or not isinstance(examples[0], dict):
            continue
        example = examples[0]
        source, _ = _source_trace(example)
        turns = example.get("turns")
        actual_response = turns[0].get("expected_response") if isinstance(turns, list) and turns and isinstance(turns[0], Mapping) else None
        actual_expected = example.get("metadata", {}).get("expected_recommendation") if isinstance(example.get("metadata"), Mapping) else None
        if source == trace_id and actual_response == expected_response and actual_expected == expected:
            matches.append(version)
    if len(matches) > 1:
        raise DatasetError("more than one published version matches this reviewed case")
    return matches[0] if matches else None


def publish(client: Any, args: argparse.Namespace) -> dict[str, Any]:
    update_receipt = _read_json(args.update_receipt.expanduser().resolve(), "draft update receipt")
    if update_receipt.get("operation") != "update-draft" or update_receipt.get("status") != "completed":
        raise DatasetError("draft update receipt is incomplete")
    dataset_id = _dataset_id(update_receipt.get("datasetId", ""))
    trace_id = _trace_id(update_receipt.get("traceId", ""))
    expected_response = _nonempty(update_receipt.get("expectedResponse", ""), "expected response")
    expected = update_receipt.get("expectedRecommendation")
    if not isinstance(expected, dict):
        raise DatasetError("draft update receipt has no expected recommendation")
    state_path = Path(update_receipt["state"]).expanduser().resolve()
    state = _load_state(state_path, dataset_id, trace_id)
    _draft_metadata, draft = _draft(client, dataset_id, trace_id)
    turns = draft.get("turns")
    actual_response = turns[0].get("expected_response") if isinstance(turns, list) and turns and isinstance(turns[0], Mapping) else None
    actual_expected = draft.get("metadata", {}).get("expected_recommendation") if isinstance(draft.get("metadata"), Mapping) else None
    if actual_response != expected_response or actual_expected != expected:
        raise DatasetError("draft no longer contains the reviewed fields from the update receipt")

    version = _matching_published_version(client, dataset_id, trace_id, expected_response, expected)
    request_id = None
    write = "none"
    if version is None:
        state.setdefault("publishClientToken", secrets.token_urlsafe(24))
        _write_json(state_path, state)
        try:
            response = client.create_dataset_version(datasetId=dataset_id, clientToken=state["publishClientToken"])
            request_id = _request_id(response)
            write = "published"
        except Exception as exc:
            state["publishStatus"] = "submitted-unknown"
            _write_json(state_path, state)
            raise DatasetError(
                "publish response was lost; rerun the same command to reconcile the saved token"
            ) from exc
        deadline = time.monotonic() + 120.0
        while version is None:
            version = _matching_published_version(client, dataset_id, trace_id, expected_response, expected)
            if version is not None:
                break
            if time.monotonic() >= deadline:
                raise DatasetError("published version is not readable yet; preserve the receipt and rerun the same command")
            time.sleep(2)
    state.update({"publishStatus": "completed", "publishedVersion": version, "publishedAt": _now()})
    _write_json(state_path, state)
    result = {
        "status": "completed",
        "operation": "publish",
        "write": write,
        "datasetId": dataset_id,
        "datasetVersion": version,
        "traceId": trace_id,
        "scenarioType": "Fixed",
        "expectedResponse": expected_response,
        "expectedRecommendation": expected,
        "requestId": request_id,
        "state": str(state_path),
        "observedAt": _now(),
    }
    _write_json(args.receipt.expanduser().resolve(), result)
    return result


def _client(profile: str | None, region: str) -> Any:
    if region != REGION:
        raise DatasetError(f"this talk helper is pinned to {REGION}")
    try:
        return boto3.Session(profile_name=profile or None, region_name=region).client("bedrock-agentcore-control")
    except Exception as exc:
        raise DatasetError(f"could not create AgentCore control client: {type(exc).__name__}") from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE"))
    parser.add_argument("--region", default=os.environ.get("AWS_DEFAULT_REGION", REGION))
    sub = parser.add_subparsers(dest="command", required=True)
    update = sub.add_parser("update-draft", help="verify and update one trace-backed draft")
    update.add_argument("--dataset-id", required=True)
    update.add_argument("--trace-id", required=True)
    update.add_argument("--expected-response", required=True)
    update.add_argument("--action", required=True, choices=sorted(SUPPORTED_ACTIONS))
    update.add_argument("--target")
    update.add_argument("--value")
    update.add_argument("--unit")
    update.add_argument("--receipt", type=Path, required=True)
    update.add_argument("--state", type=Path)
    publish_parser = sub.add_parser("publish", help="verify and publish the reviewed draft")
    publish_parser.add_argument("--update-receipt", type=Path, required=True)
    publish_parser.add_argument("--receipt", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        client = _client(args.profile, args.region)
        result = update_draft(client, args) if args.command == "update-draft" else publish(client, args)
    except DatasetError as exc:
        print(f"talk-dataset: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
