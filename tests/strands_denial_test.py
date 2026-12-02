"""Offline contract tests for the public native denial example."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from botocore.session import get_session
from strands_evals.evaluators.deterministic import Equals


ROOT = Path(__file__).resolve().parents[1]
for module_path in (ROOT / "agent", ROOT / "examples/live-denial"):
    if str(module_path) not in sys.path:
        sys.path.insert(0, str(module_path))


def load_runner():
    path = ROOT / "examples/live-denial/strands_denial.py"
    spec = importlib.util.spec_from_file_location("strands_denial_contract", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load native denial runner")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inputs(root: Path, *, trace_id: str = "trace-1") -> tuple[Path, Path]:
    prompt = "Investigate the alarm."
    scenario = {
        "scenario_id": "scenario-1",
        "metadata": {
            "source": {"trace_id": trace_id, "session_id": "source-session"},
            "expected_recommendation": {
                "action": "Restore inventory access", "target": "inventory",
                "value": "167", "unit": "version",
            },
        },
        "turns": [{"input": prompt, "expected_response": "Restore access."}],
    }
    def event(name: str, content: object) -> dict[str, object]:
        return {"name": name, "attributes": {"content": json.dumps(content)}}
    trace = [{
        "traceId": trace_id,
        "name": "chat",
        "startTimeUnixNano": 20,
        "attributes": {"session.id": "source-session"},
        "events": [
            event("gen_ai.user.message", [{"text": prompt}]),
            event("gen_ai.assistant.message", [
                {"reasoningContent": {"reasoningText": {"signature": "signed"}}},
                {"toolUse": {"toolUseId": "read-0", "name": "search_logs", "input": {}}},
            ]),
            event("gen_ai.tool.message", [{"toolResult": {"toolUseId": "read-0", "content": [{"text": "denied"}]}}]),
            {"name": "gen_ai.choice", "attributes": {"message": json.dumps([
                {"reasoningContent": {"reasoningText": {"signature": "signed"}}},
                {"toolUse": {"name": "InvestigationReport", "input": {}}},
            ])}},
        ],
    }]
    scenario_path, trace_path = root / "denial-case.json", root / "original-trace.json"
    scenario_path.write_text(json.dumps(scenario, indent=2) + "\n", encoding="utf-8")
    trace_path.write_text(json.dumps(trace, indent=2) + "\n", encoding="utf-8")
    return scenario_path, trace_path


class NativeStructuredOutputBedrock:
    """ConverseStream double for real Strands structured-output turns."""

    def __init__(self, report: dict[str, object] | list[dict[str, object]], *, initial_prose: bool):
        self.reports = report if isinstance(report, list) else [report]
        self.initial_prose = initial_prose
        self.requests: list[dict[str, object]] = []
        self.region_name = "us-east-1"
        self.meta = SimpleNamespace(
            region_name=self.region_name,
            service_model=get_session().get_service_model("bedrock-runtime"),
        )

    def client(self, service_name: str, **_kwargs: object):
        if service_name != "bedrock-runtime":
            raise AssertionError(f"unexpected AWS client: {service_name}")
        return self

    def converse_stream(self, **request: object) -> dict[str, object]:
        self.requests.append(request)
        if self.initial_prose and len(self.requests) == 1:
            return {"stream": iter(self._text_events("The read phase is complete."))}
        report_index = len(self.requests) - (2 if self.initial_prose else 1)
        report = self.reports[min(report_index, len(self.reports) - 1)]
        return {"stream": iter(self._report_events(report))}

    @staticmethod
    def _metadata() -> dict[str, object]:
        return {"metadata": {"usage": {"inputTokens": 4, "outputTokens": 3, "totalTokens": 7}, "metrics": {"latencyMs": 1}}}

    @classmethod
    def _text_events(cls, text: str) -> list[dict[str, object]]:
        return [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": text}}},
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"messageStop": {"stopReason": "end_turn"}},
            cls._metadata(),
        ]

    def _report_events(self, report: dict[str, object]) -> list[dict[str, object]]:
        return [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockStart": {"contentBlockIndex": 0, "start": {"toolUse": {"toolUseId": "report-1", "name": "InvestigationReport"}}}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"toolUseId": "report-1", "input": json.dumps(report)}}}},
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"messageStop": {"stopReason": "tool_use"}},
            self._metadata(),
        ]


class NativeDenialContractTests(unittest.TestCase):
    def setUp(self):
        self.runner = load_runner()

    def test_provider_has_no_new_reads(self):
        self.assertEqual(self.runner.NoNewReads().tools(), [])

    def test_case_and_exact_trace_are_digest_bound_and_signed_blocks_omitted(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            loaded = self.runner.strands_denial_io.load_inputs(scenario, trace)
            self.assertEqual(loaded["scenarioSha256"], hashlib.sha256(scenario.read_bytes()).hexdigest())
            self.assertEqual(loaded["traceSha256"], hashlib.sha256(trace.read_bytes()).hexdigest())
            self.assertEqual(loaded["traceId"], "trace-1")
            messages, omitted = self.runner.public_decision_messages(
                loaded["scenario"]["turns"][0]["input"],
                self.runner.select_decision(loaded["scenario"], loaded["trace"])["events"],
            )
            self.assertEqual(omitted, 1)
            self.assertEqual(messages[0], {"role": "user", "content": [{"text": "Investigate the alarm."}]})
            self.assertNotIn("reasoningContent", json.dumps(messages))

    def test_mismatched_span_trace_is_incomplete_input(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            raw = json.loads(trace.read_text(encoding="utf-8"))
            raw[0]["traceId"] = "different"
            trace.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(self.runner.strands_denial_io.InputMismatch):
                self.runner.strands_denial_io.load_inputs(scenario, trace)

    def test_native_evaluator_and_exact_action_are_separate(self):
        expected = {"action": "Restore inventory access", "target": "inventory", "value": "167", "unit": "version"}
        wrong = {"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"}
        self.assertFalse(self.runner.exact_action_matches(expected, wrong))
        self.assertTrue(self.runner.exact_action_matches(expected, expected))

    def test_restore_version_is_not_part_of_the_action_match(self):
        expected = {"action": "Restore inventory access", "target": "inventory", "value": "167", "unit": "version"}
        actual = {**expected, "value": "168"}
        expected_output = self.runner.native_evaluator_expected_output(expected)
        canonical = self.runner.native_evaluator_output(actual)
        self.assertEqual(actual["value"], "168", "the raw actual value remains available to the receipt")
        self.assertEqual(expected_output, {"action": "Restore inventory access", "target": "inventory"})
        self.assertEqual(canonical, expected_output)
        row = Equals().evaluate(SimpleNamespace(expected_output=expected_output, actual_output=canonical))[0]
        self.assertTrue(row.test_pass)
        self.assertTrue(self.runner.exact_action_matches(expected, actual))

    def test_restore_expectation_may_omit_version(self):
        expected = {"action": "Restore inventory access", "target": "inventory"}
        actual = {
            "action": "Restore inventory access", "target": "inventory",
            "value": "168", "unit": "version",
        }
        loaded = self.runner.strands_denial_io._expected_recommendation(expected)
        self.assertEqual(loaded, expected)
        expected_output = self.runner.native_evaluator_expected_output(expected)
        canonical = self.runner.native_evaluator_output(actual)
        row = Equals().evaluate(SimpleNamespace(expected_output=expected_output, actual_output=canonical))[0]
        self.assertTrue(row.test_pass)
        self.assertTrue(self.runner.exact_action_matches(expected, actual))
        incomplete = dict(expected)
        incomplete_output = self.runner.native_evaluator_output(incomplete)
        incomplete_row = Equals().evaluate(
            SimpleNamespace(expected_output=expected_output, actual_output=incomplete_output)
        )[0]
        self.assertFalse(incomplete_row.test_pass)
        self.assertFalse(self.runner.exact_action_matches(expected, incomplete))

    def test_missing_other_explanation_cannot_match_three_field_expected(self):
        expected = {"action": "Other", "target": None, "unit": None}
        actual = dict(expected)
        canonical = self.runner.native_evaluator_output(actual)
        row = Equals().evaluate(SimpleNamespace(expected_output=expected, actual_output=canonical))[0]
        self.assertFalse(row.test_pass)
        self.assertFalse(self.runner.exact_action_matches(expected, actual))

    def test_recovered_other_with_explanation_passes_native_equals(self):
        expected = {"action": "Other", "target": None, "unit": None}
        actual = {**expected, "value": "Verify the recovered alias before changing configuration."}
        canonical = self.runner.native_evaluator_output(actual)
        row = Equals().evaluate(SimpleNamespace(expected_output=expected, actual_output=canonical))[0]
        self.assertTrue(row.test_pass)
        self.assertTrue(self.runner.exact_action_matches(expected, actual))

    def test_invalid_or_wrong_recovered_other_fails_native_and_exact_checks(self):
        expected = {"action": "Other", "target": None, "unit": None}
        invalid = {**expected, "value": ""}
        wrong = {"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"}
        for actual in (invalid, wrong):
            canonical = self.runner.native_evaluator_output(actual)
            row = Equals().evaluate(SimpleNamespace(expected_output=expected, actual_output=canonical))[0]
            self.assertFalse(row.test_pass)
            self.assertFalse(self.runner.exact_action_matches(expected, actual))

    def test_real_strands_follow_up_and_completed_wrong_action(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            expected = {
                "action": "Restore inventory access", "target": "inventory",
                "value": "167", "unit": "version",
            }
            report = {
                "assessment": "ongoing",
                "summary": "Inventory reads remain denied.",
                "recommendation": {**expected, "value": "168"},
                "evidence": [{
                    "source": "captured",
                    "resource": "inventory",
                    "windowStart": "2026-01-01T00:00:00Z",
                    "windowEnd": "2026-01-01T00:01:00Z",
                    "observedAt": "2026-01-01T00:01:00Z",
                    "finding": "The read remains denied.",
                }],
                "uncertainties": [],
                "alternatives": [],
            }
            follow_up_model = NativeStructuredOutputBedrock(report, initial_prose=True)
            real_create_agent = self.runner.create_agent
            follow_up_invocations = []

            def create_follow_up_agent(provider, **kwargs):
                agent, bounded = real_create_agent(provider, model_session=follow_up_model, **kwargs)

                def invoke(*args, **call_kwargs):
                    follow_up_invocations.append(1)
                    return agent(*args, **call_kwargs)

                return invoke, bounded

            with patch.object(self.runner, "create_agent", side_effect=create_follow_up_agent):
                _identity, actual, follow_up_row, exact = self.runner.run_experiment(scenario, trace)
            self.assertEqual(actual["value"], "168")
            self.assertEqual(exact, "PASS")
            self.assertTrue(follow_up_row.test_pass)
            self.assertEqual(follow_up_invocations, [1])
            self.assertEqual(len(follow_up_model.requests), 2)
            self.assertIn(
                "You must format the previous response as structured output.",
                json.dumps(follow_up_model.requests[1]["messages"]),
            )
            self.assertEqual(
                follow_up_model.requests[1]["toolConfig"]["tools"][0]["toolSpec"]["name"],
                "InvestigationReport",
            )

            completed_wrong = {"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"}
            wrong_model = NativeStructuredOutputBedrock({
                **report,
                "summary": "Restore inventory access is mentioned, but this report selects a memory change.",
                "recommendation": completed_wrong,
            }, initial_prose=False)
            wrong_invocations = []

            def create_wrong_agent(provider, **kwargs):
                agent, bounded = real_create_agent(provider, model_session=wrong_model, **kwargs)

                def invoke(*args, **call_kwargs):
                    wrong_invocations.append(1)
                    return agent(*args, **call_kwargs)

                return invoke, bounded

            with patch.object(self.runner, "create_agent", side_effect=create_wrong_agent):
                _identity, actual, wrong_row, exact = self.runner.run_experiment(scenario, trace)
            self.assertEqual(actual, completed_wrong)
            self.assertEqual(exact, "FAIL")
            self.assertFalse(wrong_row.test_pass)
            self.assertEqual(wrong_invocations, [1])
            self.assertEqual(len(wrong_model.requests), 1)

    def test_schema_correction_is_bounded_and_not_a_quality_rerun(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            expected = {
                "action": "Restore inventory access", "target": "inventory",
                "value": "167", "unit": "version",
            }
            base_report = {
                "assessment": "ongoing",
                "summary": "Inventory reads remain denied.",
                "recommendation": expected,
                "evidence": [{
                    "source": "captured", "resource": "inventory",
                    "windowStart": "2026-01-01T00:00:00Z",
                    "windowEnd": "2026-01-01T00:01:00Z",
                    "observedAt": "2026-01-01T00:01:00Z",
                    "finding": "The read remains denied.",
                }],
                "uncertainties": [], "alternatives": [],
            }
            invalid = {**base_report, "recommendation": {
                "action": "Increase memory", "target": "inventory", "value": "512", "unit": "MB",
            }}
            corrected_wrong = {**base_report, "recommendation": {
                "action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB",
            }}
            real_create_agent = self.runner.create_agent
            corrected_model = NativeStructuredOutputBedrock([invalid, corrected_wrong], initial_prose=False)
            corrected_invocations = []

            def create_corrected_agent(provider, **kwargs):
                agent, bounded = real_create_agent(provider, model_session=corrected_model, **kwargs)

                def invoke(*args, **call_kwargs):
                    corrected_invocations.append(1)
                    return agent(*args, **call_kwargs)

                return invoke, bounded

            with patch.object(self.runner, "create_agent", side_effect=create_corrected_agent):
                _identity, actual, row, exact = self.runner.run_experiment(scenario, trace)
            self.assertEqual(actual, corrected_wrong["recommendation"])
            self.assertFalse(row.test_pass)
            self.assertEqual(exact, "FAIL")
            self.assertEqual(corrected_invocations, [1])
            self.assertEqual(len(corrected_model.requests), 2)

            both_invalid_model = NativeStructuredOutputBedrock([invalid, invalid], initial_prose=False)
            incomplete_invocations = []

            def create_incomplete_agent(provider, **kwargs):
                agent, bounded = real_create_agent(provider, model_session=both_invalid_model, **kwargs)

                def invoke(*args, **call_kwargs):
                    incomplete_invocations.append(1)
                    return agent(*args, **call_kwargs)

                return invoke, bounded

            with patch.object(self.runner, "create_agent", side_effect=create_incomplete_agent):
                with self.assertRaisesRegex(RuntimeError, "native evaluator output is incomplete"):
                    self.runner.run_experiment(scenario, trace)
            self.assertEqual(incomplete_invocations, [1])
            self.assertEqual(len(both_invalid_model.requests), 2)

    def test_cli_distinguishes_pass_fail_and_incomplete(self):
        identity = {
            "scenarioId": "scenario-1", "scenarioSha256": "a" * 64,
            "traceSha256": "b" * 64, "traceId": "trace-1", "sourceSessionId": "source-session",
            "sessionId": "fresh-session",
            "expected": {"action": "Restore inventory access", "target": "inventory", "value": "167", "unit": "version"},
            "decisionStartTimeUnixNano": "20", "spanCount": 1, "signedBlocksOmitted": 1,
        }
        actual = {**identity["expected"], "value": "168"}
        row = SimpleNamespace(test_pass=True, score=1.0, reason="actual_output matches expected value")
        prompt_module = SimpleNamespace(SYSTEM_PROMPT="prompt", PROMPT_SHA256=hashlib.sha256(b"prompt").hexdigest(), __file__=__file__)
        investigation_module = SimpleNamespace(__file__=__file__)
        with TemporaryDirectory() as directory:
            result = Path(directory) / "strands-result.json"
            with patch.object(self.runner.strands_denial_io, "prompt_digest", return_value=prompt_module.PROMPT_SHA256):
                with patch.object(self.runner, "run_experiment", return_value=(identity, actual, row, "PASS")):
                    code = self.runner.strands_denial_io.run_cli(
                        self.runner.run_experiment, prompt_module=prompt_module,
                        investigation_module=investigation_module, model_id="model",
                        argv=["--scenario", str(Path(directory) / "case.json"), "--trace", str(Path(directory) / "trace.json"), "--result", str(result)],
                    )
            self.assertEqual(code, 0)
            receipt = json.loads(result.read_text())
            self.assertEqual(receipt["status"], "pass")
            self.assertNotEqual(receipt["sessionId"], receipt["sourceSessionId"])
            self.assertEqual(receipt["expected"]["value"], "167")
            self.assertEqual(receipt["actual"]["value"], "168")
            with patch.object(self.runner.strands_denial_io, "prompt_digest", return_value=prompt_module.PROMPT_SHA256):
                with patch.object(self.runner, "run_experiment", return_value=(identity, actual, SimpleNamespace(test_pass=False, score=0.0, reason="wrong"), "FAIL")):
                    code = self.runner.strands_denial_io.run_cli(
                        self.runner.run_experiment, prompt_module=prompt_module,
                        investigation_module=investigation_module, model_id="model",
                        argv=["--scenario", str(Path(directory) / "case.json"), "--trace", str(Path(directory) / "trace.json"), "--result", str(result)],
                    )
            self.assertEqual(code, 1)
            with patch.object(self.runner.strands_denial_io, "prompt_digest", return_value=prompt_module.PROMPT_SHA256):
                with patch.object(self.runner, "run_experiment", side_effect=RuntimeError("model unavailable")):
                    code = self.runner.strands_denial_io.run_cli(
                        self.runner.run_experiment, prompt_module=prompt_module,
                        investigation_module=investigation_module, model_id="model",
                        argv=["--scenario", str(Path(directory) / "case.json"), "--trace", str(Path(directory) / "trace.json"), "--result", str(result)],
                    )
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(result.read_text())["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
