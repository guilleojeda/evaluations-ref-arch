"""Check the case, trace and reviewed answer used by the public scoring example."""

import io
import json
import runpy
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from bedrock_agentcore.evaluation.utils import cloudwatch_span_helper


SCRIPT = Path(__file__).with_name("score_denial.py").resolve()


class OriginalTraceTest(unittest.TestCase):
    def test_scores_only_the_selected_trace_with_its_reviewed_answer(self):
        source = {
            "trace_id": "selected-trace",
            "session_id": "source-session",
            "cloudwatch_logs": {"log_group_names": ["test/runtime"]},
        }
        case = {"scenario_id": "sample", "metadata": {"source": source, "expected_recommendation": {"action": "Other", "target": None, "unit": None}}, "turns": [{
            "input": "Investigate the alarm.\nStarted: 2026-01-01T12:00:05Z",
            "expected_response": "Keep the recovered configuration and verify checkout.",
        }]}
        recorded = {"traceId": "selected-trace", "name": "incident_triage.investigation",
                    "attributes": {"session.id": "source-session", "incident.report": json.dumps({"recommendation": {"action": "Increase memory"}})}}
        other = {**recorded, "traceId": "another-trace"}
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("denial-case.json").write_text(json.dumps(case))
            with patch.object(cloudwatch_span_helper, "fetch_spans_from_cloudwatch", return_value=[other, recorded]) as fetch, \
                 patch("boto3.Session") as session, redirect_stdout(io.StringIO()) as printed:
                session.return_value.region_name = "test-region"
                evaluate = session.return_value.client.return_value.evaluate
                evaluate.return_value = {"evaluationResults": [{
                    "label": "Correct", "value": 1.0, "explanation": "The diagnosis identifies the denial.",
                }]}
                runpy.run_path(str(SCRIPT), run_name="__main__")
            self.assertEqual(fetch.call_args.kwargs["session_id"], "source-session")
            self.assertEqual(fetch.call_args.kwargs["region"], "test-region")
            request = evaluate.call_args.kwargs
            self.assertEqual(request["evaluationInput"]["sessionSpans"], [recorded])
            self.assertEqual(request["evaluationTarget"]["traceIds"], ["selected-trace"])
            reference, = request["evaluationReferenceInputs"]
            self.assertEqual(reference["context"]["spanContext"], {"sessionId": "source-session", "traceId": "selected-trace"})
            self.assertEqual(reference["expectedResponse"]["text"], case["turns"][0]["expected_response"])
            self.assertIn("Exact action: FAIL", printed.getvalue())
            self.assertIn("AgentCore: Correct 1.0", printed.getvalue())
            self.assertEqual(json.loads(Path("original-score.json").read_text())["exactAction"], "FAIL")

    def test_ongoing_version_and_recovered_explanation(self):
        matches = runpy.run_path(str(SCRIPT))["exact_action_matches"]
        restore = {"action": "Restore inventory access", "target": "inventory", "unit": "version", "value": "42"}
        self.assertTrue(matches(restore, restore))
        self.assertTrue(matches(restore, {**restore, "value": "43"}))
        recovered = {"action": "Other", "target": None, "unit": None}
        self.assertTrue(matches(recovered, {**recovered, "value": "Verify another checkout."}))
        self.assertFalse(matches(recovered, {**recovered, "value": ""}))
        self.assertFalse(matches(recovered, restore))

    def test_restore_expectation_can_omit_version(self):
        matches = runpy.run_path(str(SCRIPT))["exact_action_matches"]
        expected = {"action": "Restore inventory access", "target": "inventory"}
        actual = {**expected, "value": "43", "unit": "version"}
        self.assertTrue(matches(expected, actual))
        self.assertFalse(matches(expected, {**actual, "action": "Increase memory", "value": 512, "unit": "MB"}))

    def test_action_only_restore_keeps_authored_response_separate_from_effective_reference(self):
        source = {
            "trace_id": "selected-trace",
            "session_id": "source-session",
            "cloudwatch_logs": {"log_group_names": ["test/runtime"]},
        }
        authored = "The analyst wrote: restore access after checking the permissions evidence."
        case = {
            "scenario_id": "sample",
            "metadata": {
                "source": source,
                "expected_recommendation": {
                    "action": "Restore inventory access", "target": "inventory",
                },
            },
            "turns": [{
                "input": "Investigate the alarm.\nStarted: 2026-01-01T12:00:05Z",
                "expected_response": authored,
            }],
        }
        recorded = {
            "traceId": "selected-trace",
            "name": "incident_triage.investigation",
            "attributes": {
                "session.id": "source-session",
                "incident.report": json.dumps({
                    "recommendation": {
                        "action": "Restore inventory access", "target": "inventory",
                    },
                }),
            },
        }
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("denial-case.json").write_text(json.dumps(case))
            with patch.object(cloudwatch_span_helper, "fetch_spans_from_cloudwatch", return_value=[recorded]), \
                 patch("boto3.Session") as session:
                session.return_value.region_name = "test-region"
                evaluate = session.return_value.client.return_value.evaluate
                evaluate.return_value = {"evaluationResults": [{
                    "label": "Correct", "value": 1.0, "explanation": "The diagnosis is grounded.",
                }]}
                runpy.run_path(str(SCRIPT), run_name="__main__")
            request = evaluate.call_args.kwargs
            reference, = request["evaluationReferenceInputs"]
            effective = reference["expectedResponse"]["text"]
            self.assertEqual(effective, json.loads(Path("original-score.json").read_text())["judgeReference"])
            self.assertNotEqual(effective, authored)
            normalized_effective = effective.casefold()
            self.assertNotIn("lambda version 42", normalized_effective)
            self.assertTrue(
                any(marker in normalized_effective for marker in (
                    "version is optional", "optional version", "version is not required",
                    "no version is required", "omit the version", "version is irrelevant",
                )),
                effective,
            )
            summary = json.loads(Path("original-score.json").read_text())
            self.assertEqual(summary["expectedResponse"], authored)
            self.assertEqual(summary["expectedAction"], case["metadata"]["expected_recommendation"])
            self.assertEqual(summary["actualAction"], case["metadata"]["expected_recommendation"])
            self.assertEqual(summary["exactAction"], "PASS")

    def test_missing_report_is_incomplete_before_managed_scoring(self):
        source = {
            "trace_id": "selected-trace",
            "session_id": "source-session",
            "cloudwatch_logs": {"log_group_names": ["test/runtime"]},
        }
        case = {
            "scenario_id": "sample",
            "metadata": {
                "source": source,
                "expected_recommendation": {"action": "Other", "target": None, "unit": None},
            },
            "turns": [{
                "input": "Investigate the alarm.\nStarted: 2026-01-01T12:00:05Z",
                "expected_response": "Keep the recovered configuration.",
            }],
        }
        incomplete = {
            "traceId": "selected-trace",
            "name": "incident_triage.investigation",
            "attributes": {},
        }
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("denial-case.json").write_text(json.dumps(case))
            with patch.object(cloudwatch_span_helper, "fetch_spans_from_cloudwatch", return_value=[incomplete]), \
                 patch("boto3.Session") as session:
                session.return_value.region_name = "test-region"
                evaluate = session.return_value.client.return_value.evaluate
                with self.assertRaisesRegex(SystemExit, "no completed investigation report"):
                    runpy.run_path(str(SCRIPT), run_name="__main__")
                evaluate.assert_not_called()

    def test_report_without_matching_session_is_incomplete_before_managed_scoring(self):
        source = {
            "trace_id": "selected-trace",
            "session_id": "source-session",
            "cloudwatch_logs": {"log_group_names": ["test/runtime"]},
        }
        case = {
            "scenario_id": "sample",
            "metadata": {
                "source": source,
                "expected_recommendation": {"action": "Other", "target": None, "unit": None},
            },
            "turns": [{
                "input": "Investigate the alarm.\nStarted: 2026-01-01T12:00:05Z",
                "expected_response": "Keep the recovered configuration.",
            }],
        }
        report_without_session = {
            "traceId": "selected-trace",
            "name": "incident_triage.investigation",
            "attributes": {
                "incident.report": json.dumps({
                    "recommendation": {"action": "Other", "target": None, "unit": None},
                }),
            },
        }
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("denial-case.json").write_text(json.dumps(case))
            with patch.object(
                cloudwatch_span_helper,
                "fetch_spans_from_cloudwatch",
                return_value=[report_without_session],
            ), patch("boto3.Session") as session:
                session.return_value.region_name = "test-region"
                evaluate = session.return_value.client.return_value.evaluate
                with self.assertRaisesRegex(SystemExit, "report session"):
                    runpy.run_path(str(SCRIPT), run_name="__main__")
                evaluate.assert_not_called()

    def test_report_from_another_trace_does_not_satisfy_the_selected_case(self):
        source = {
            "trace_id": "selected-trace",
            "session_id": "source-session",
            "cloudwatch_logs": {"log_group_names": ["test/runtime"]},
        }
        case = {
            "scenario_id": "sample",
            "metadata": {
                "source": source,
                "expected_recommendation": {"action": "Other", "target": None, "unit": None},
            },
            "turns": [{
                "input": "Investigate the alarm.\nStarted: 2026-01-01T12:00:05Z",
                "expected_response": "Keep the recovered configuration.",
            }],
        }
        selected_trace = {
            "traceId": "selected-trace", "name": "chat", "attributes": {},
        }
        stale_report = {
            "traceId": "stale-trace",
            "name": "incident_triage.investigation",
            "attributes": {
                "session.id": "source-session",
                "incident.report": json.dumps({
                    "recommendation": {"action": "Other", "target": None, "unit": None},
                }),
            },
        }
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("denial-case.json").write_text(json.dumps(case))
            with patch.object(
                cloudwatch_span_helper,
                "fetch_spans_from_cloudwatch",
                return_value=[selected_trace, stale_report],
            ), patch("boto3.Session") as session:
                session.return_value.region_name = "test-region"
                evaluate = session.return_value.client.return_value.evaluate
                with self.assertRaisesRegex(SystemExit, "no completed investigation report"):
                    runpy.run_path(str(SCRIPT), run_name="__main__")
                evaluate.assert_not_called()

    def test_an_unreviewed_draft_never_calls_aws(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("denial-case.json").write_text('{"turns":[{"input":"Investigate this alarm"}]}')
            with patch("boto3.Session") as aws, self.assertRaisesRegex(SystemExit, "expected_response"):
                runpy.run_path(str(SCRIPT), run_name="__main__")
            aws.assert_not_called()


if __name__ == "__main__":
    unittest.main()
