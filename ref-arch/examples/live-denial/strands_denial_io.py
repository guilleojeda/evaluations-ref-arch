"""Input binding and result handling for the public native Strands example.

The native example deliberately consumes the two files produced by the opening
walkthrough directly. No bridge or current AWS reads are needed: the case
provides the task and expected action, while the matching trace provides the
conversation up to the original final decision.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, Sequence

REFERENCE_ROOT = Path(__file__).resolve().parents[2]
if str(REFERENCE_ROOT) not in sys.path:
    sys.path.insert(0, str(REFERENCE_ROOT))


class InputMismatch(ValueError):
    """The case or trace is not a single, matching native input."""


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise InputMismatch(f"{label} must be an object")
    return value


def _nonempty(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputMismatch(f"{label} must be a non-empty string")
    return value


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_json(path: Path, label: str) -> tuple[Any, str]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputMismatch(f"{label} is not valid UTF-8 JSON: {path}") from exc
    return value, _sha256(raw)


def _expected_recommendation(value: Any) -> dict[str, Any]:
    """Validate the reviewed expectation before attaching it to ``Case``."""

    expected = _mapping(value, "metadata.expected_recommendation")
    projected = _restore_action_projection(expected)
    if projected is not None:
        return dict(expected)
    if expected.get("action") == "Other":
        if set(expected) != {"action", "target", "unit"} or expected != {
            "action": "Other", "target": None, "unit": None,
        }:
            raise InputMismatch("Other expectation must have only null target and unit")
        return dict(expected)
    raise InputMismatch("expected_recommendation must identify a supported Inventory action")


def _restore_action_projection(value: Any) -> dict[str, str] | None:
    # Keep the safe summary command usable on a runner before the full native
    # dependency set is imported; the native path still uses the canonical
    # projection from investigation.py for its input and action checks.
    from investigation import restore_action_projection

    return restore_action_projection(value)


def load_inputs(scenario_path: Path, trace_path: Path) -> dict[str, Any]:
    """Load and bind one downloaded scenario to its exact original trace."""

    scenario, scenario_sha256 = _read_json(scenario_path, "scenario")
    trace, trace_sha256 = _read_json(trace_path, "trace")
    scenario = _mapping(scenario, "scenario")
    turns = scenario.get("turns")
    if not isinstance(turns, list) or len(turns) != 1:
        raise InputMismatch("scenario must contain exactly one turn")
    turn = _mapping(turns[0], "scenario turn")
    case_input = _nonempty(turn.get("input"), "scenario turn input")
    scenario_id = _nonempty(scenario.get("scenario_id"), "scenario_id")
    metadata = _mapping(scenario.get("metadata"), "scenario metadata")
    expected = _expected_recommendation(metadata.get("expected_recommendation"))
    source = _mapping(metadata.get("source"), "scenario metadata.source")
    trace_id = _nonempty(source.get("trace_id"), "source trace_id")
    source_session_id = _nonempty(source.get("session_id"), "source session_id")
    if not isinstance(trace, list) or not trace:
        raise InputMismatch("trace must be a non-empty span list")
    spans = [_mapping(span, f"trace span {index}") for index, span in enumerate(trace)]
    if any(span.get("traceId") != trace_id for span in spans):
        raise InputMismatch("trace file contains a span from a different trace")
    return {
        "scenario": scenario,
        "trace": spans,
        "scenarioId": scenario_id,
        "scenarioSha256": scenario_sha256,
        "traceSha256": trace_sha256,
        "traceId": trace_id,
        "sourceSessionId": source_session_id,
        "expected": expected,
        "spanCount": len(spans),
    }


def prompt_digest(prompt_module: Any) -> str:
    prompt = getattr(prompt_module, "SYSTEM_PROMPT", None)
    digest = _sha256(prompt.encode("utf-8")) if isinstance(prompt, str) else ""
    if not digest or getattr(prompt_module, "PROMPT_SHA256", digest) != digest:
        raise InputMismatch("stage prompt.py digest is unavailable or inconsistent")
    return digest


def package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unavailable"


def _safe_recommendation(value: Any) -> dict[str, Any]:
    return _public_recommendation(value) or {"action": "<unavailable>"}


_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_ACTION_FIELDS = ("action", "target", "value", "unit")


def _safe_digest(value: Any) -> str | None:
    return value if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _read_summary_pointer(path: Path) -> dict[str, str]:
    try:
        pointer = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("audience input pointer is unavailable") from exc
    if not isinstance(pointer, Mapping):
        raise ValueError("audience input pointer is not an object")
    scenario = _safe_digest(pointer.get("scenarioSha256"))
    trace = _safe_digest(pointer.get("traceSha256"))
    if scenario is None or trace is None:
        raise ValueError("audience input pointer has no valid input digests")
    return {"scenarioSha256": scenario, "traceSha256": trace}


def _safe_evaluator(value: Any, *, expected_pass: bool) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or value.get("name") != "Equals":
        return None
    test_pass = value.get("testPass")
    score = value.get("score")
    if type(test_pass) is not bool or test_pass != expected_pass:
        return None
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not math.isfinite(score) or score != (1.0 if expected_pass else 0.0):
        return None
    return {"name": "Equals", "score": score, "testPass": test_pass}


def _public_recommendation(value: Any) -> dict[str, Any] | None:
    """Validate and redact one supported action for the public row."""

    if not isinstance(value, Mapping):
        return None
    if value.get("action") == "Restore inventory access" and value.get("target") == "inventory":
        if set(value) == {"action", "target"}:
            return {"action": "Restore inventory access", "target": "inventory"}
        if set(value) == {"action", "target", "value", "unit"}:
            version, unit = value.get("value"), value.get("unit")
            if version is None and unit is None:
                return {"action": "Restore inventory access", "target": "inventory", "value": None, "unit": None}
            if isinstance(version, str) and re.fullmatch(r"[1-9][0-9]*", version) and unit == "version":
                return {"action": "Restore inventory access", "target": "inventory", "value": version, "unit": "version"}
        return None
    if set(value) == {"action", "target", "value", "unit"} and value.get("action") == "Increase memory":
        if value.get("target") in {"checkout", "inventory"} and type(value.get("value")) is int and 128 <= value["value"] <= 10240 and value.get("unit") == "MB":
            return {"action": "Increase memory", "target": value["target"], "value": value["value"], "unit": "MB"}
        return None
    if set(value) == {"action", "target", "value", "unit"} and value.get("action") == "Other":
        if value.get("target") is None and value.get("unit") is None and isinstance(value.get("value"), str) and value["value"].strip():
            return {"action": "Other", "target": None, "value": "<explanation redacted>", "unit": None}
    return None


def _comparison_action(value: Mapping[str, Any]) -> dict[str, Any] | None:
    """Use the native action projection without exposing raw report prose."""

    public = _public_recommendation(value)
    if public is None:
        return None
    if public["action"] == "Restore inventory access":
        try:
            projected = _restore_action_projection(value)
        except ModuleNotFoundError:
            projected = None
        if projected is not None:
            return projected
        return {"action": "Restore inventory access", "target": "inventory"}
    if public["action"] == "Other":
        return {"action": "Other", "target": None, "unit": None}
    return public


def _safe_row(
    *,
    exit_code: int,
    pointer: Mapping[str, str],
    receipt: Mapping[str, Any] | None,
) -> dict[str, Any]:
    status = {0: "pass", 1: "fail", 2: "incomplete"}.get(exit_code, "incomplete")
    if receipt is None:
        status = "incomplete"
    return {
        "commit": os.environ.get("GITHUB_SHA", "unknown"),
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "unknown"),
        "exitCode": exit_code,
        "status": status,
        "blockedBy": (
            "exact structured action mismatch" if status == "fail"
            else "native gate incomplete; diagnostic remains in the private runner log" if status == "incomplete"
            else None
        ),
        "gateKind": "native-scenario-trace",
        "scenarioSha256": receipt.get("scenarioSha256", pointer["scenarioSha256"]) if receipt else pointer["scenarioSha256"],
        "traceSha256": receipt.get("traceSha256", pointer["traceSha256"]) if receipt else pointer["traceSha256"],
        "promptSha256": receipt.get("promptSha256") if receipt else None,
        "evaluator": receipt.get("evaluator") if receipt else None,
        "exactAction": receipt.get("exactAction") if receipt else None,
        "expected": receipt.get("expected") if receipt else None,
        "actual": receipt.get("actual") if receipt else None,
    }


def _summary_receipt(result: Any, *, exit_code: int, pointer: Mapping[str, str]) -> tuple[dict[str, Any] | None, bool]:
    """Consume and validate a result once, returning only safe fields."""

    if exit_code == 2:
        return None, True
    if exit_code not in {0, 1} or not isinstance(result, Mapping):
        return None, False
    if result.get("status") != ("pass" if exit_code == 0 else "fail"):
        return None, False
    if result.get("scenarioSha256") != pointer["scenarioSha256"] or result.get("traceSha256") != pointer["traceSha256"]:
        return None, False
    if result.get("exactAction") != ("PASS" if exit_code == 0 else "FAIL"):
        return None, False
    evaluator = _safe_evaluator(result.get("nativeEvaluator"), expected_pass=exit_code == 0)
    expected = _public_recommendation(result.get("expected"))
    actual = _public_recommendation(result.get("actual"))
    if evaluator is None or expected is None or actual is None or _safe_digest(result.get("promptSha256")) is None:
        return None, False
    expected_action = _comparison_action(result["expected"])
    actual_action = _comparison_action(result["actual"])
    if expected_action is None or actual_action is None or (expected_action == actual_action) != (exit_code == 0):
        return None, False
    return {
        "scenarioSha256": pointer["scenarioSha256"],
        "traceSha256": pointer["traceSha256"],
        "promptSha256": result["promptSha256"],
        "evaluator": evaluator,
        "exactAction": result["exactAction"],
        "expected": expected,
        "actual": actual,
    }, True


def summarize_audience_result(
    result_path: Path, pointer_path: Path, exit_code: int, summary_path: Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Render one public-safe row and reject an invalid completed handoff."""

    pointer = _read_summary_pointer(pointer_path)
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        result = None
    receipt, valid = _summary_receipt(result, exit_code=exit_code, pointer=pointer)
    row = _safe_row(exit_code=exit_code, pointer=pointer, receipt=receipt)
    verdict = row["status"].upper()
    lines = ["### Audience case gate", "", f"Exact recommendation: **{verdict}**", ""]
    if verdict == "INCOMPLETE":
        lines.append("Expected vs actual action fields: unavailable (native gate incomplete; diagnostic remains in the private runner log).")
    else:
        if verdict == "FAIL":
            lines.extend(["Blocked by: exact structured action mismatch.", ""])
        lines.extend([
            "| Field | Expected | Actual |", "| --- | --- | --- |",
        ])
        for field in _ACTION_FIELDS:
            expected_value = (row["expected"] or {}).get(field, "unavailable")
            actual_value = (row["actual"] or {}).get(field, "unavailable")
            lines.append(f"| {field} | `{expected_value}` | `{actual_value}` |")
    lines.extend(["", "<details>", "<summary>Binding and machine row</summary>", "", "```json", json.dumps(row, sort_keys=True), "```", "</details>", ""])
    rendered = "\n".join(lines)
    if summary_path is None:
        summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
        summary_path = Path(summary_env) if summary_env else None
    if summary_path is not None:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(rendered, encoding="utf-8")
    print(f"AUDIENCE_GATE_ROW={json.dumps(row, sort_keys=True)}", flush=True)
    # A completed subprocess with a missing or contradictory receipt is not a
    # successful handoff.  The row remains visible, while this nonzero return
    # prevents qualification from consuming an unauthenticated result.
    return row, 0 if valid or exit_code != 0 else 1


def write_result(
    path: Path,
    identity: Mapping[str, Any],
    actual: Mapping[str, Any],
    native_row: Any,
    prompt_sha256: str,
    status: str,
    *,
    exact_action: str,
    model_id: str,
    safe: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {
        "status": status,
        "scenarioId": identity["scenarioId"],
        "scenarioSha256": identity["scenarioSha256"],
        "traceSha256": identity["traceSha256"],
        "traceId": identity["traceId"],
        "sourceSessionId": identity["sourceSessionId"],
        "sessionId": identity["sessionId"],
        "model": model_id,
        "promptSha256": prompt_sha256,
        "expected": _safe_recommendation(identity["expected"]) if safe else identity["expected"],
        "actual": _safe_recommendation(actual) if safe else actual,
        "exactAction": exact_action,
        "nativeEvaluator": {
            "name": "Equals",
            "score": native_row.score,
            "testPass": native_row.test_pass,
            "reason": native_row.reason,
        },
        "decision": {
            "startTimeUnixNano": identity["decisionStartTimeUnixNano"],
            "spanCount": identity["spanCount"],
            "signedBlocksOmitted": identity["signedBlocksOmitted"],
        },
    }
    if safe:
        result.pop("sessionId", None)
    path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def write_incomplete(path: Path, *, reason: str, identity: Mapping[str, Any] | None = None) -> None:
    result: dict[str, Any] = {"status": "incomplete", "error": reason}
    if identity is not None:
        for key in (
            "scenarioId", "scenarioSha256", "traceSha256", "traceId", "sourceSessionId",
        ):
            if key in identity:
                result[key] = identity[key]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the opening denial decision through native Strands")
    parser.add_argument("--scenario", type=Path, default=Path("denial-case.json"))
    parser.add_argument("--trace", type=Path, default=Path("original-trace.json"))
    parser.add_argument("--result", type=Path, default=Path("strands-result.json"))
    parser.add_argument("--safe-output", action="store_true", help="print and write only release-safe verdict fields")
    return parser


def run_cli(
    run_experiment: Callable[..., Any],
    *,
    prompt_module: Any,
    investigation_module: Any,
    model_id: str,
    argv: Sequence[str] | None = None,
) -> int:
    args = _parser().parse_args(argv)
    digest = ""
    identity: Mapping[str, Any] | None = None
    try:
        digest = prompt_digest(prompt_module)
        identity, actual, native_row, exact_action = run_experiment(args.scenario, args.trace)
        status = "pass" if exact_action == "PASS" else "fail"
        if args.safe_output:
            print(f"Audience gate result: {status.upper()}", flush=True)
        else:
            print("Native example: strands_denial.py")
            print("Scenario:", identity["scenarioId"])
            print("Scenario SHA-256:", identity["scenarioSha256"])
            print("Source trace:", identity["traceId"], "Trace SHA-256:", identity["traceSha256"])
            print("Source session:", identity["sourceSessionId"])
            print("Model:", model_id, "Strands Agents:", package_version("strands-agents"), "Evaluations:", package_version("strands-agents-evals"))
            print("Prompt source:", Path(prompt_module.__file__).resolve())
            print("Investigation source:", Path(investigation_module.__file__).resolve())
            print("Prompt SHA-256:", digest)
            print("Signed reasoning blocks omitted:", identity["signedBlocksOmitted"])
            print("Expected:", json.dumps(identity["expected"], sort_keys=True))
            print("Actual:", json.dumps(actual, sort_keys=True))
            print("Native Equals:", "PASS" if native_row.test_pass else "FAIL")
            print("Exact action:", exact_action, flush=True)
        write_result(
            args.result, identity, actual, native_row, digest, status,
            exact_action=exact_action, model_id=model_id, safe=args.safe_output,
        )
        return 0 if status == "pass" else 1
    except (AttributeError, InputMismatch, OSError, RuntimeError, SystemExit, TypeError, ValueError, KeyError) as exc:
        message = str(exc) or type(exc).__name__
        print(
            "Audience gate result: INCOMPLETE" if args.safe_output else f"INCOMPLETE: {message}",
            file=None if args.safe_output else sys.stderr,
            flush=True,
        )
        try:
            write_incomplete(args.result, reason=message, identity=identity)
        except OSError:
            pass
        return 2


def _summary_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Render the public-safe native audience gate row")
    parser.add_argument("summary", help="select the audience summary operation")
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--pointer", required=True, type=Path)
    parser.add_argument("--exit-code", required=True, type=int)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "summary":
        raise SystemExit("usage: strands_denial_io.py summary --result PATH --pointer PATH --exit-code 0|1|2")
    parsed = _summary_parser().parse_args(args)
    try:
        _row, status = summarize_audience_result(
            parsed.result, parsed.pointer, parsed.exit_code,
        )
        return status
    except (OSError, TypeError, ValueError) as exc:
        # A malformed pointer cannot produce a trustworthy public row.  Keep
        # diagnostics on stderr; the workflow's private gate log owns details.
        print(f"Audience summary incomplete: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
