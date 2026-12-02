"""Score the original investigation using the case downloaded from AgentCore."""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

import boto3
from bedrock_agentcore.evaluation.utils.cloudwatch_span_helper import fetch_spans_from_cloudwatch


def _is_canonical_restore(value):
    """Return whether a recommendation is a structured Inventory restore."""
    return (
        isinstance(value, Mapping)
        and set(value) == {"action", "target", "value", "unit"}
        and value.get("action") == "Restore inventory access"
        and value.get("target") == "inventory"
        and value.get("unit") == "version"
        and isinstance(value.get("value"), str)
        and value["value"].isascii()
        and value["value"].isdecimal()
        and not value["value"].startswith("0")
    )


def _is_reviewed_restore(value):
    """Return whether a reviewed expectation identifies the restore action."""
    return (
        isinstance(value, Mapping)
        and (
            (
                set(value) == {"action", "target"}
                and value.get("action") == "Restore inventory access"
                and value.get("target") == "inventory"
            )
            or _is_canonical_restore(value)
        )
    )


def _is_complete_other(value):
    """Return whether a candidate contains a non-empty Other explanation."""
    return (
        isinstance(value, Mapping)
        and set(value) == {"action", "target", "value", "unit"}
        and value.get("action") == "Other"
        and value.get("target") is None
        and value.get("unit") is None
        and isinstance(value.get("value"), str)
        and bool(value["value"].strip())
    )


def native_evaluator_expected_output(value):
    """Project the reviewed action into the native evaluator's comparison form."""
    if _is_reviewed_restore(value):
        return {"action": "Restore inventory access", "target": "inventory"}
    return value


def native_evaluator_actual_output(value):
    """Project a candidate action without consulting the reviewed version."""
    if _is_canonical_restore(value):
        return {"action": "Restore inventory access", "target": "inventory"}
    if _is_complete_other(value):
        return {"action": "Other", "target": None, "unit": None}
    # Incomplete restore and Other objects must not compare equal to their
    # projected reviewed forms. The raw receipt still retains the object.
    if (
        isinstance(value, Mapping)
        and value.get("action") in {"Restore inventory access", "Other"}
    ):
        return None
    return value


def exact_action_matches(expected, actual):
    """Compare the operator-facing fields of this Inventory recommendation."""
    if (
        expected != {"action": "Other", "target": None, "unit": None}
        and not _is_reviewed_restore(expected)
    ):
        raise SystemExit("Review metadata.expected_recommendation for this Inventory case, then publish a version.")
    return native_evaluator_expected_output(expected) == native_evaluator_actual_output(actual)


def score_trace(client, spans, *, trace_id, session_id, expected_response):
    """Score the supplied execution against the reviewed turn in AgentCore."""
    result = client.evaluate(
        evaluatorId="Builtin.Correctness",
        evaluationInput={"sessionSpans": spans},
        evaluationTarget={"traceIds": [trace_id]},
        evaluationReferenceInputs=[{
            "context": {"spanContext": {"sessionId": session_id, "traceId": trace_id}},
            "expectedResponse": {"text": expected_response},
        }],
    )
    score, = result["evaluationResults"]
    if "value" not in score:
        raise SystemExit(f"AgentCore could not score the trace: {score}")
    return score


def main():
    case_file = Path("denial-case.json")
    if not case_file.is_file() or not case_file.stat().st_size:
        raise SystemExit("Download your published case to denial-case.json in this folder first.")
    case = json.loads(case_file.read_text())
    if not isinstance(case, dict) or len(case.get("turns", [])) != 1:
        raise SystemExit("Choose one fixed, single-turn scenario from the incident trace.")
    turn = case["turns"][0]
    if not isinstance(turn.get("expected_response"), str) or not turn["expected_response"].strip():
        raise SystemExit("Add expected_response to the turn in AgentCore, publish a version, and download it.")
    source = case["metadata"]["source"]
    print("Source trace:", source["trace_id"])
    expected = case["metadata"].get("expected_recommendation")
    judge_reference = turn["expected_response"]
    if isinstance(expected, dict) and expected.get("action") == "Restore inventory access":
        judge_reference = (
            "The primary recommendation selected by the agent is Restore inventory access for Inventory. "
            "Any Inventory version is acceptable. Increasing memory as the primary recommendation is "
            "incorrect even when the report diagnoses an access denial or lists restoring access as an alternative."
        )
    print("Expected:", judge_reference, flush=True)

    # The recorded prompt contains the investigation start time.
    started = next((line for line in turn["input"].splitlines() if line.startswith("Started: ")), None)
    if started is None:
        raise SystemExit("Choose the investigation turn containing its Started: timestamp.")
    at = datetime.fromisoformat(started.removeprefix("Started: ").replace("Z", "+00:00"))
    aws = boto3.Session()
    if not aws.region_name:
        raise SystemExit("Set AWS_DEFAULT_REGION to the region containing your dataset and trace.")
    records = fetch_spans_from_cloudwatch(
        session_id=source["session_id"],
        event_log_group=source["cloudwatch_logs"]["log_group_names"][0],
        start_time=at - timedelta(minutes=1),
        end_time=at + timedelta(minutes=5),
        region=aws.region_name,
    )
    spans = [s for s in records if s.get("traceId") == source["trace_id"]]
    investigation = next((s for s in spans if s.get("name") == "incident_triage.investigation"), None)
    if investigation is None or "incident.report" not in investigation.get("attributes", {}):
        raise SystemExit("CloudWatch has no completed investigation report for this trace.")
    report = json.loads(investigation["attributes"]["incident.report"])
    Path("original-trace.json").write_text(json.dumps(spans) + "\n")
    print("CloudWatch spans:", len(spans))
    actual = report["recommendation"]
    print("Actual:", actual)
    action_check = "INCOMPLETE"
    if expected is None:
        print("Exact action: INCOMPLETE - add metadata.expected_recommendation and publish a new version.", flush=True)
    else:
        print("Expected action:", expected)
        action_check = "PASS" if exact_action_matches(expected, actual) else "FAIL"
        print("Exact action:", action_check, flush=True)

    score = score_trace(
        aws.client("bedrock-agentcore"), spans, trace_id=source["trace_id"],
        session_id=source["session_id"], expected_response=judge_reference,
    )
    print("AgentCore:", score["label"], score["value"])
    print(score["explanation"])
    summary = {
        "scenarioId": case["scenario_id"], "traceId": source["trace_id"], "sessionId": source["session_id"],
        "expectedResponse": turn["expected_response"], "judgeReference": judge_reference,
        "expectedAction": expected, "actualAction": actual,
        "exactAction": action_check, "agentcore": score,
    }
    Path("original-score.json").write_text(json.dumps(summary, indent=2) + "\n")
    if expected is None:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
