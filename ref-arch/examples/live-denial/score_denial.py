"""Score the original investigation using the case downloaded from AgentCore."""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
import sys

REFERENCE_ROOT = Path(__file__).resolve().parents[2]
if str(REFERENCE_ROOT) not in sys.path:
    sys.path.insert(0, str(REFERENCE_ROOT))

import boto3
from bedrock_agentcore.evaluation.utils.cloudwatch_span_helper import fetch_spans_from_cloudwatch
from investigation import restore_action_projection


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
    projected = restore_action_projection(value)
    if projected is not None:
        return projected
    return value


def effective_action_reference(value):
    """Return the single judge reference used for an action-only restore.

    ``expected_response`` remains the authored prose in the scenario. This
    effective reference is only the managed judge input, and is shared by the
    receipt and the AgentCore request so the two outputs cannot drift.
    """

    if restore_action_projection(value) is not None:
        return (
            "The primary recommendation selected by the agent is Restore inventory access for Inventory. "
            "The version is optional and irrelevant to this action check. Increasing memory as the primary "
            "recommendation is incorrect even when the report diagnoses an access denial or lists restoring "
            "access as an alternative."
        )
    return None


def native_evaluator_actual_output(value):
    """Project a candidate action without consulting the reviewed version."""
    projected = restore_action_projection(value)
    if projected is not None:
        return projected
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
    if expected != {"action": "Other", "target": None, "unit": None} and restore_action_projection(expected) is None:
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


def _source_identity(case):
    """Validate the published source binding before any AWS scoring call."""

    metadata = case.get("metadata")
    if not isinstance(metadata, Mapping):
        raise SystemExit("scenario metadata is missing")
    source = metadata.get("source")
    if not isinstance(source, Mapping):
        raise SystemExit("scenario metadata.source is missing")
    trace_id = source.get("trace_id")
    session_id = source.get("session_id")
    logs = source.get("cloudwatch_logs")
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise SystemExit("scenario source trace_id is missing")
    if not isinstance(session_id, str) or not session_id.strip():
        raise SystemExit("scenario source session_id is missing")
    if (
        not isinstance(logs, Mapping)
        or not isinstance(logs.get("log_group_names"), list)
        or len(logs["log_group_names"]) != 1
        or not isinstance(logs["log_group_names"][0], str)
        or not logs["log_group_names"][0].strip()
    ):
        raise SystemExit("scenario source CloudWatch log group binding is missing")
    return source, trace_id, session_id, logs["log_group_names"][0]


def _span_session_id(span):
    attributes = span.get("attributes")
    if isinstance(attributes, Mapping):
        value = attributes.get("session.id")
        return value if isinstance(value, str) else None
    return None


def _completed_report(spans, *, trace_id, session_id):
    """Select exactly one report from the authenticated source trace."""

    if not spans:
        raise SystemExit("CloudWatch returned no spans for the selected source trace.")
    if any(span.get("traceId") != trace_id for span in spans):
        raise SystemExit("CloudWatch returned a span from another trace.")
    session_values = {
        value for value in (_span_session_id(span) for span in spans) if value is not None
    }
    if session_values and session_values != {session_id}:
        raise SystemExit("CloudWatch returned a span from another source session.")
    reports = [
        span for span in spans
        if span.get("name") == "incident_triage.investigation"
        and isinstance(span.get("attributes"), Mapping)
        and isinstance(span["attributes"].get("incident.report"), str)
    ]
    if not reports:
        raise SystemExit("CloudWatch has no completed investigation report for this trace.")
    if len(reports) != 1:
        raise SystemExit("CloudWatch has multiple completed investigation reports for this trace.")
    report_session_id = _span_session_id(reports[0])
    if report_session_id != session_id:
        raise SystemExit("completed investigation report session does not match the scenario source session.")
    try:
        report = json.loads(reports[0]["attributes"]["incident.report"])
    except (TypeError, json.JSONDecodeError) as exc:
        raise SystemExit("CloudWatch investigation report is not valid JSON.") from exc
    if not isinstance(report, Mapping) or not isinstance(report.get("recommendation"), Mapping):
        raise SystemExit("CloudWatch investigation report has no completed recommendation.")
    return report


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
    source, trace_id, session_id, event_log_group = _source_identity(case)
    print("Source trace:", source["trace_id"])
    expected = case["metadata"].get("expected_recommendation")
    if (
        expected is not None
        and expected != {"action": "Other", "target": None, "unit": None}
        and restore_action_projection(expected) is None
    ):
        raise SystemExit(
            "Review metadata.expected_recommendation for this Inventory case, then publish a version."
        )
    judge_reference = turn["expected_response"]
    effective_reference = effective_action_reference(expected)
    if effective_reference is not None:
        judge_reference = effective_reference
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
        session_id=session_id,
        event_log_group=event_log_group,
        start_time=at - timedelta(minutes=1),
        end_time=at + timedelta(minutes=5),
        region=aws.region_name,
    )
    spans = [s for s in records if s.get("traceId") == trace_id]
    report = _completed_report(spans, trace_id=trace_id, session_id=session_id)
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
        aws.client("bedrock-agentcore"), spans, trace_id=trace_id,
        session_id=session_id, expected_response=judge_reference,
    )
    print("AgentCore:", score["label"], score["value"])
    print(score["explanation"])
    summary = {
        "scenarioId": case["scenario_id"], "traceId": trace_id, "sessionId": session_id,
        "expectedResponse": turn["expected_response"], "judgeReference": judge_reference,
        "expectedAction": expected, "actualAction": actual,
        "exactAction": action_check, "agentcore": score,
        "scoreTruthful": {
            "status": "completed",
            "evaluator": "Builtin.Correctness",
            "attempt": score,
        },
    }
    Path("original-score.json").write_text(json.dumps(summary, indent=2) + "\n")
    if expected is None:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
