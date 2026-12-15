"""Offline contract tests for the public native denial example."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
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
for module_path in (ROOT / "ref-arch", ROOT / "ref-arch/examples/live-denial"):
    if str(module_path) not in sys.path:
        sys.path.insert(0, str(module_path))


def load_runner():
    path = ROOT / "ref-arch/examples/live-denial/strands_denial.py"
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
                {"toolUse": {
                    "name": "InvestigationReport",
                    "input": {"summary": "OLD ANSWER FROM THE RECORDED TRACE"},
                }},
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

    def first_model_messages(self, scenario, trace):
        report = json.loads((ROOT / "ref-arch/examples/inventory-denial/report.json").read_bytes())
        model = NativeStructuredOutputBedrock(report, initial_prose=False)
        factory = self.runner.create_agent

        def create(provider, **kwargs):
            return factory(provider, model_session=model, **kwargs)

        with patch.object(self.runner, "create_agent", side_effect=create):
            identity, _, row, exact = self.runner.run_experiment(scenario, trace)
        self.assertTrue(row.test_pass)
        self.assertEqual(exact, "PASS")
        self.assertEqual(identity["traceSha256"], hashlib.sha256(trace.read_bytes()).hexdigest())
        return model.requests[0]["messages"]

    def test_replay_stops_at_the_last_read_even_with_a_draft_and_report_correction(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            spans = json.loads(trace.read_bytes())
            events = spans[0]["events"]
            draft = {"text": "Previously recommended increasing Inventory memory to 512 MB."}
            correction = {"toolUse": {"toolUseId": "format", "name": "InvestigationReport", "input": {}}}
            feedback = {"toolResult": {"toolUseId": "format", "content": [{"text": "Invalid report."}]}}
            events.insert(-1, {"name": "gen_ai.assistant.message", "attributes": {"content": json.dumps([draft])}})
            for corrected in (False, True):
                if corrected:
                    events.insert(-1, {"name": "gen_ai.assistant.message", "attributes": {"content": json.dumps([correction])}})
                    events.insert(-1, {"name": "gen_ai.tool.message", "attributes": {"content": json.dumps([feedback])}})
                trace.write_text(json.dumps(spans))
                with self.subTest(corrected=corrected):
                    self.assertEqual(self.first_model_messages(scenario, trace), [
                        {"role": "user", "content": [{"text": "Investigate the alarm."}]},
                        {"role": "assistant", "content": [
                            {"toolUse": {"toolUseId": "read-0", "name": "search_logs", "input": {}}},
                        ]},
                        {"role": "user", "content": [
                            {"toolResult": {"toolUseId": "read-0", "content": [{"text": "denied"}]}},
                        ]},
                    ])

    def test_replay_native_json_uses_the_same_history_as_the_original_decision(self):
        from opentelemetry import trace as telemetry
        from opentelemetry.sdk.trace import TracerProvider
        from captured_execution import load_execution, run_captured_case
        from phase14_reviewed_cases_test import make_case, write_bundle
        from phase15_deterministic_checks_test import recommendation, report_for
        from phase16_structured_output_fallback_test import StructuredOutputFallbackBedrock
        from reviewed_cases import freeze_case

        if not isinstance(telemetry.get_tracer_provider(), TracerProvider):
            telemetry.set_tracer_provider(TracerProvider())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bundle, case, frozen = root / "bundle.json", root / "case.json", root / "frozen.json"
            source = write_bundle(bundle)
            case.write_text(json.dumps(make_case(bundle, source["runId"])))
            freeze_case(case, bundle, frozen)
            model = StructuredOutputFallbackBedrock(report_for(recommendation("Increase memory", "inventory", 512, "MB")))
            run = run_captured_case(frozen, bundle, root / "runs", model_session=model, candidate_id="repaired")
            record, _, spans = load_execution(run)
            self.assertEqual(record["status"], "complete")
            self.assertEqual(record["reportSource"], "assistant_chat")
            # The original model first had the evidence, then a prose answer
            # and an SDK instruction to format it as a native JSON report.
            decision = model.requests[1]["messages"]
            self.assertIn("toolResult", decision[-1]["content"][0])
            self.assertGreater(len(model.requests[-1]["messages"]), len(decision))
            scenario, trace = root / "scenario.json", root / "trace.json"
            scenario.write_text(json.dumps({
                "scenario_id": "captured-denial",
                "metadata": {
                    "source": {"trace_id": record["identity"]["traceId"], "session_id": record["identity"]["sessionId"]},
                    "expected_recommendation": {"action": "Restore inventory access", "target": "inventory"},
                },
                "turns": [{"input": decision[0]["content"][0]["text"]}],
            }))
            trace.write_text(json.dumps(spans))
            self.assertEqual(self.first_model_messages(scenario, trace), decision)

    def test_replay_rejects_ambiguous_history_or_invalid_native_report_before_inference(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            chat = json.loads(trace.read_bytes())[0]
            user, read, result, choice = chat["events"]
            other = {"name": "gen_ai.user.message", "attributes": {"content": json.dumps([{"text": "New task"}])}}
            malformed = {"name": "gen_ai.choice", "attributes": {"message": json.dumps([{"text": '{"summary":"draft"}'}])}}
            for label, events in (
                ("unmatched result", [user, result, choice]),
                ("unanswered read", [user, read, choice]),
                ("duplicate read", [user, read, result, read, result, choice]),
                ("second task", [user, read, result, other, choice]),
                ("invalid report", [user, read, result, malformed]),
                ("multiple choices", [user, read, result, choice, choice]),
                ("tied decisions", chat["events"]),
            ):
                spans = [{**chat, "events": events}]
                if label == "tied decisions":
                    spans.append(chat)
                trace.write_text(json.dumps(spans))
                with self.subTest(label=label), patch.object(self.runner, "create_agent") as create:
                    with self.assertRaises(self.runner.InputMismatch):
                        self.runner.run_experiment(scenario, trace)
                    create.assert_not_called()

    def test_mismatched_span_trace_is_incomplete_input(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            raw = json.loads(trace.read_text(encoding="utf-8"))
            raw[0]["traceId"] = "different"
            trace.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(self.runner.strands_denial_io.InputMismatch):
                self.runner.strands_denial_io.load_inputs(scenario, trace)

    def test_earlier_span_may_omit_session_but_must_not_conflict(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            spans = json.loads(trace.read_text())
            earlier = {"name": "tool", "traceId": "trace-1", "attributes": {}}
            spans.insert(0, earlier)
            trace.write_text(json.dumps(spans))
            self.assertEqual(self.runner.strands_denial_io.load_inputs(scenario, trace)["spanCount"], 2)
            earlier["attributes"]["session.id"] = "another-session"
            trace.write_text(json.dumps(spans))
            with patch.object(self.runner, "create_agent") as create:
                with self.assertRaisesRegex(self.runner.strands_denial_io.InputMismatch, "session"):
                    self.runner.run_experiment(scenario, trace)
                create.assert_not_called()

    def test_completed_reply_must_arrive_before_deadline_without_cancellation(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            expected = json.loads(scenario.read_text())["metadata"]["expected_recommendation"]
            recommendation = SimpleNamespace(model_dump=lambda **kwargs: expected)

            def reply(*args, cancel_signal, **kwargs):
                if cancelled:
                    cancel_signal.set()
                return SimpleNamespace(structured_output=SimpleNamespace(recommendation=recommendation))

            for elapsed, cancelled, code in [(239, False, 0), (240, False, 2), (241, False, 2), (1, True, 2)]:
                result = Path(directory) / f"receipt-{elapsed}.json"
                with self.subTest(elapsed=elapsed), patch.object(self.runner, "monotonic", side_effect=[0, elapsed]), \
                     patch.object(self.runner, "create_agent", return_value=(reply, None)):
                    status = self.runner.main(["--scenario", str(scenario), "--trace", str(trace),
                                               "--result", str(result), "--safe-output"])
                    self.assertEqual(status, code)
                    self.assertEqual(json.loads(result.read_text())["status"], "pass" if code == 0 else "incomplete")

    def test_mismatched_source_session_is_incomplete_input(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            raw = json.loads(trace.read_text(encoding="utf-8"))
            raw[0]["attributes"]["session.id"] = "different-session"
            trace.write_text(json.dumps(raw), encoding="utf-8")
            with patch.object(self.runner, "create_agent") as create_agent:
                with self.assertRaisesRegex(
                    self.runner.strands_denial_io.InputMismatch,
                    "session does not match",
                ):
                    self.runner.run_experiment(scenario, trace)
                create_agent.assert_not_called()

    def test_trace_without_original_report_marker_is_incomplete_input(self):
        with TemporaryDirectory() as directory:
            scenario, trace = write_inputs(Path(directory))
            raw = json.loads(trace.read_text(encoding="utf-8"))
            choice = raw[0]["events"][-1]
            message = json.loads(choice["attributes"]["message"])
            message[1]["toolUse"]["name"] = "OtherOutput"
            choice["attributes"]["message"] = json.dumps(message)
            trace.write_text(json.dumps(raw), encoding="utf-8")
            loaded = self.runner.strands_denial_io.load_inputs(scenario, trace)
            with self.assertRaisesRegex(
                self.runner.strands_denial_io.InputMismatch,
                "did not produce the original InvestigationReport",
            ):
                self.runner.select_decision(loaded["scenario"], loaded["trace"])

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
        versioned_actual = {
            "action": "Restore inventory access", "target": "inventory",
            "value": "168", "unit": "version",
        }
        loaded = self.runner.strands_denial_io._expected_recommendation(expected)
        self.assertEqual(loaded, expected)
        expected_output = self.runner.native_evaluator_expected_output(expected)
        versioned_output = self.runner.native_evaluator_output(versioned_actual)
        versioned_row = Equals().evaluate(
            SimpleNamespace(expected_output=expected_output, actual_output=versioned_output)
        )[0]
        self.assertTrue(versioned_row.test_pass)
        self.assertTrue(self.runner.exact_action_matches(expected, versioned_actual))
        omitted_actual = dict(expected)
        omitted_output = self.runner.native_evaluator_output(omitted_actual)
        omitted_row = Equals().evaluate(
            SimpleNamespace(expected_output=expected_output, actual_output=omitted_output)
        )[0]
        self.assertTrue(omitted_row.test_pass)
        self.assertTrue(self.runner.exact_action_matches(expected, omitted_actual))

    def test_malformed_restore_or_wrong_target_does_not_match(self):
        expected = {"action": "Restore inventory access", "target": "inventory"}
        expected_output = self.runner.native_evaluator_expected_output(expected)
        for actual in (
            {**expected, "value": "", "unit": "version"},
            {**expected, "target": "checkout", "value": "168", "unit": "version"},
        ):
            with self.subTest(actual=actual):
                actual_output = self.runner.native_evaluator_output(actual)
                row = Equals().evaluate(
                    SimpleNamespace(expected_output=expected_output, actual_output=actual_output)
                )[0]
                self.assertFalse(row.test_pass)
                self.assertFalse(self.runner.exact_action_matches(expected, actual))

    def test_real_strands_passes_restore_for_both_expected_shapes(self):
        restore = {"action": "Restore inventory access", "target": "inventory"}
        expected_shapes = (restore, {**restore, "value": "167", "unit": "version"})
        reported_shapes = (
            restore,
            {**restore, "value": None, "unit": None},
            {**restore, "value": "168", "unit": "version"},
        )
        for expected in expected_shapes:
            for reported in reported_shapes:
                with self.subTest(expected=expected, reported=reported), TemporaryDirectory() as directory:
                    scenario, trace = write_inputs(Path(directory))
                    scenario_json = json.loads(scenario.read_text(encoding="utf-8"))
                    scenario_json["metadata"]["expected_recommendation"] = expected
                    scenario.write_text(json.dumps(scenario_json), encoding="utf-8")
                    report = {
                        "assessment": "ongoing",
                        "summary": "Inventory reads remain denied.",
                        "recommendation": reported,
                        "evidence": [{
                            "source": "captured", "resource": "inventory",
                            "windowStart": "2026-01-01T00:00:00Z",
                            "windowEnd": "2026-01-01T00:01:00Z",
                            "observedAt": "2026-01-01T00:01:00Z",
                            "finding": "The read remains denied.",
                        }],
                        "uncertainties": [], "alternatives": [],
                    }
                    model = NativeStructuredOutputBedrock(report, initial_prose=False)
                    real_create_agent = self.runner.create_agent

                    def create_agent(provider, **kwargs):
                        return real_create_agent(provider, model_session=model, **kwargs)

                    with patch.object(self.runner, "create_agent", side_effect=create_agent):
                        _identity, actual, row, exact = self.runner.run_experiment(scenario, trace)
                    self.assertEqual(actual["action"], restore["action"])
                    self.assertEqual(actual["target"], restore["target"])
                    self.assertEqual(actual.get("value"), reported.get("value"))
                    self.assertEqual(actual.get("unit"), reported.get("unit"))
                    self.assertEqual("value" in actual, "value" in reported)
                    self.assertEqual("unit" in actual, "unit" in reported)
                    self.assertTrue(row.test_pass)
                    self.assertEqual(exact, "PASS")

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
            first_messages = json.dumps(follow_up_model.requests[0]["messages"])
            self.assertNotIn("reasoningContent", first_messages)
            self.assertNotIn("OLD ANSWER FROM THE RECORDED TRACE", first_messages)
            self.assertNotIn("InvestigationReport", first_messages)
            self.assertNotIn("Restore access.", first_messages)
            scenario_value = json.loads(scenario.read_text())
            decision = self.runner.select_decision(scenario_value, json.loads(trace.read_text()))
            recorded_messages, _ = self.runner.public_decision_messages(scenario_value["turns"][0]["input"], decision["events"])
            self.assertEqual(
                follow_up_model.requests[0]["messages"],
                recorded_messages,
            )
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
                "summary": (
                    "The permissions query shows an Inventory access denial. Restore inventory access "
                    "is mentioned, but this report selects a memory change."
                ),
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
                "action": "Increase memory", "target": "inventory", "value": "512 MB", "unit": "MB",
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

    def test_safe_receipts_and_public_summary_exclude_diagnostics(self):
        identity = {
            "scenarioId": "private-case", "traceId": "private-trace",
            "sourceSessionId": "private-source", "sessionId": "private-session",
            "expected": {"action": "Restore inventory access", "target": "inventory"},
            "scenarioSha256": "a" * 64, "traceSha256": "b" * 64,
            "decisionStartTimeUnixNano": "20", "spanCount": 1, "signedBlocksOmitted": 1,
        }
        other = {"action": "Other", "target": None, "unit": None, "value": "private-reason"}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            pointer = root / "pointer.json"
            pointer.write_text(json.dumps({k: identity[k] for k in ("scenarioSha256", "traceSha256")}))
            for code, action in enumerate([identity["expected"], other, None]):
                with self.subTest(code=code):
                    result = root / f"result-{code}.json"
                    row = SimpleNamespace(test_pass=code == 0, score=float(code == 0), reason="private-evaluator")
                    expected_status = ("pass", "fail", "incomplete")[code]
                    def run(*_args):
                        print("private-model-stream")
                        if action is None:
                            raise RuntimeError("private-error")
                        return identity, action, row, expected_status.upper()

                    output, diagnostics = io.StringIO(), io.StringIO()
                    with patch.object(self.runner, "run_experiment", run), redirect_stdout(output), redirect_stderr(diagnostics):
                        self.assertEqual(self.runner.main(["--safe-output", "--result", str(result)]), code)
                        public, status = self.runner.strands_denial_io.summarize_audience_result(
                            result, pointer, code, root / "summary.md")
                    self.assertEqual(status, 0)
                    self.assertIn("private-model-stream", diagnostics.getvalue())
                    self.assertEqual(public["status"], expected_status)
                    self.assertEqual(json.loads(result.read_text())["status"], expected_status)
                    for text in (output.getvalue(), result.read_text(), (root / "summary.md").read_text()):
                        self.assertNotIn("private-", text)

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
