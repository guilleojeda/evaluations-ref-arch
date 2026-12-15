#!/usr/bin/env python3
"""Run the opening denial decision through the application's native Strands agent.

The case supplies the task and reviewed expectation. The exact original trace
supplies the conversation through the last evidence read. Signed reasoning,
drafts and formatting turns stay out of replay. At this fixed decision there are no
new reads, so the application constructor receives a provider whose ``tools``
method returns an empty list.

Exit status: 0 exact-action pass, 1 completed wrong action, 2 incomplete.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from threading import Event
from time import monotonic
from typing import Any, Mapping
from uuid import uuid4

REFERENCE_ROOT = Path(__file__).resolve().parents[2]
if str(REFERENCE_ROOT) not in sys.path:
    sys.path.insert(0, str(REFERENCE_ROOT))

from strands.tools.structured_output import DEFAULT_STRUCTURED_OUTPUT_PROMPT
from strands_evals import Case, Experiment
from strands_evals.evaluators.deterministic import Equals

from evaluation_telemetry import TelemetryIncomplete, parse_assistant_report
from investigation import MODEL_ID, RUN_SECONDS, create_agent
from reviewed_cases import TOOLS
from score_denial import (
    exact_action_matches,
    native_evaluator_actual_output,
    native_evaluator_expected_output,
)
import investigation
import prompt
import strands_denial_io
from strands_denial_io import InputMismatch, load_inputs, run_cli


class NoNewReads:
    """Provider used after the recorded read phase; it exposes no tools."""

    def tools(self) -> list[Any]:
        return []


def native_evaluator_output(actual: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Canonicalize the structured action before native ``Equals``."""

    return native_evaluator_actual_output(actual)


def _tool_calls(blocks: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    calls = [block["toolUse"] for block in blocks if "toolUse" in block]
    if any(not isinstance(call, Mapping) for call in calls):
        raise InputMismatch("invalid decision tool call")
    return calls


def select_decision(scenario: Mapping[str, Any], spans: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Select and authenticate the final model decision from the exact trace."""

    trace_id = scenario["metadata"]["source"]["trace_id"]
    source_session_id = scenario["metadata"]["source"]["session_id"]
    chats = [span for span in spans if span["traceId"] == trace_id and span["name"] == "chat"]
    if not chats:
        raise InputMismatch("trace has no chat decision spans")
    latest = max(int(span["startTimeUnixNano"]) for span in chats)
    decisions = [span for span in chats if int(span["startTimeUnixNano"]) == latest]
    if len(decisions) != 1:
        raise InputMismatch("final chat decision is ambiguous")
    decision = decisions[0]
    if decision["attributes"].get("session.id") != source_session_id:
        raise InputMismatch("selected decision chat session does not match the scenario source session")
    choice_events = [event for event in decision["events"] if event["name"] == "gen_ai.choice"]
    if len(choice_events) != 1 or not isinstance(choice_events[0]["attributes"].get("message"), str):
        raise InputMismatch("selected decision span must contain one gen_ai.choice event")
    response = json.loads(choice_events[0]["attributes"]["message"])
    if isinstance(response, list) and not all(isinstance(block, Mapping) for block in response):
        raise InputMismatch("malformed decision response")
    calls = _tool_calls(response) if isinstance(response, list) else []
    if calls:
        if len(calls) != 1 or calls[0].get("name") != "InvestigationReport":
            raise InputMismatch("selected decision did not produce the original InvestigationReport")
    else:
        try:
            parse_assistant_report(response)
        except TelemetryIncomplete as exc:
            raise InputMismatch("selected decision did not produce the original InvestigationReport") from exc
    return decision


def public_decision_messages(case_input: str, events: list[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Replay only the alarm and matched evidence reads before report generation."""

    alarm = [{"text": case_input}]
    history: list[dict[str, Any]] = []
    signed_blocks_omitted = 0
    pending: set[str] = set()
    seen: set[str] = set()
    formatting = False
    for event in events:
        name = event["name"]
        if name not in {"gen_ai.user.message", "gen_ai.assistant.message", "gen_ai.tool.message"}:
            continue
        blocks = json.loads(event["attributes"]["content"])
        if not isinstance(blocks, list) or not all(isinstance(block, Mapping) for block in blocks):
            raise InputMismatch("decision message content must be a list of objects")
        if not history:
            if name != "gen_ai.user.message" or blocks != alarm:
                raise InputMismatch("selected decision trace does not start with the case's alarm")
            history.append({"role": "user", "content": alarm})
            continue

        # A prose draft can trigger another Strands turn to format or correct
        # the report. Neither the draft nor that exchange is evidence.
        if name == "gen_ai.user.message":
            if not formatting or blocks != [{"text": DEFAULT_STRUCTURED_OUTPUT_PROMPT}]:
                raise InputMismatch("unexpected user message in the decision trace")
            continue
        content = [block for block in blocks if "reasoningContent" not in block]
        signed_blocks_omitted += len(blocks) - len(content)
        if not content:
            continue
        if name == "gen_ai.assistant.message":
            if pending:
                raise InputMismatch("decision trace is missing tool results")
            calls = _tool_calls(content)
            if not calls or (len(calls) == 1 and calls[0].get("name") == "InvestigationReport"):
                formatting = True
            elif formatting or any(call.get("name") not in TOOLS for call in calls):
                raise InputMismatch("unexpected tool call in the evidence history")
            for call in calls:
                tool_id = call.get("toolUseId")
                if not isinstance(tool_id, str) or not tool_id.strip() or tool_id in seen:
                    raise InputMismatch("missing or duplicate decision tool ID")
                seen.add(tool_id)
                pending.add(tool_id)
            role = "assistant"
        else:
            for block in content:
                result = block.get("toolResult")
                if set(block) != {"toolResult"} or not isinstance(result, Mapping) or result.get("toolUseId") not in pending:
                    raise InputMismatch("unmatched decision tool result")
                pending.remove(result["toolUseId"])
            role = "user"
        if not formatting:
            history.append({"role": role, "content": content})
    if pending or len(history) <= 1:
        raise InputMismatch("decision trace has no complete evidence boundary")
    return history, signed_blocks_omitted


def run_experiment(scenario_path: Path, trace_path: Path):
    """Run one report generation and return its native and exact findings."""

    identity = load_inputs(scenario_path, trace_path)
    session_id = str(uuid4())
    scenario = identity["scenario"]
    decision = select_decision(scenario, identity["trace"])
    # Keep the direct AgentCore-to-Strands mapping visible in this example.
    case = Case(
        name=scenario["scenario_id"],
        input=scenario["turns"][0]["input"],
        expected_output=native_evaluator_expected_output(scenario["metadata"]["expected_recommendation"]),
        metadata={
            "scenarioSha256": identity["scenarioSha256"],
            "traceSha256": identity["traceSha256"],
            "traceId": identity["traceId"],
            "sourceSessionId": identity["sourceSessionId"],
        },
    )
    messages, signed_blocks_omitted = public_decision_messages(case.input, decision["events"])
    identity = {
        **identity,
        "sessionId": session_id,
        "signedBlocksOmitted": signed_blocks_omitted,
        "decisionStartTimeUnixNano": str(decision["startTimeUnixNano"]),
    }
    actual: Mapping[str, Any] | None = None

    def generate_recommendation(test_case: Any) -> dict[str, Any]:
        nonlocal actual
        deadline = monotonic() + RUN_SECONDS
        cancelled = Event()
        agent, _bounded_model = create_agent(
            NoNewReads(),
            region_name=os.environ.get("AWS_DEFAULT_REGION") or os.environ.get("AWS_REGION") or "us-east-1",
            deadline_monotonic=deadline,
            cancel_signal=cancelled,
            trace_attributes={"session.id": session_id},
        )
        # Keep the case's first user message authoritative while replaying only
        # the public assistant/tool history from the exact source decision.
        replay_messages = [
            {"role": "user", "content": [{"text": test_case.input}]},
            *messages[1:],
        ]
        result = agent(
            replay_messages,
            # Strands may need one prose-format follow-up and one correction
            # after schema validation. These remain inside this invocation;
            # there are still no operational read tools and no outer rerun.
            limits={"turns": 3, "structured_output_attempts": 2},
            cancel_signal=cancelled,
        )
        if cancelled.is_set() or monotonic() >= deadline:
            raise TimeoutError("replay cancelled or deadline reached before the report arrived")
        if result.structured_output is None:
            raise RuntimeError("agent did not return a structured report")
        # Preserve the model's wire shape: omitted optional restore fields stay
        # omitted, while an explicit null pair remains visible in the receipt.
        actual = result.structured_output.recommendation.model_dump(exclude_unset=True)
        return {"output": native_evaluator_output(actual)}

    report = Experiment(cases=[case], evaluators=[Equals()]).run_evaluations(generate_recommendation)
    rows = getattr(report, "detailed_results", [])
    if actual is None or len(rows) != 1 or len(rows[0]) != 1:
        raise RuntimeError(f"native evaluator output is incomplete: {getattr(report, 'reasons', [])}")
    row = rows[0][0]
    if type(row.test_pass) is not bool or not isinstance(row.reason, str) or not row.reason:
        raise RuntimeError("native evaluator row is incomplete")
    try:
        exact_action = "PASS" if exact_action_matches(identity["expected"], actual) else "FAIL"
    except SystemExit as exc:
        raise InputMismatch(str(exc)) from exc
    return identity, actual, row, exact_action


def main(argv: list[str] | None = None) -> int:
    return run_cli(
        run_experiment,
        prompt_module=prompt,
        investigation_module=investigation,
        model_id=MODEL_ID,
        argv=argv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
