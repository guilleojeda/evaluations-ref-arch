"""Offline acceptance tests for the Phase 16 AgentCore scoring adapter.

The adapter receives an already validated session from the orchestrator. These
tests cover only the direct Evaluate request and its response mapping; the
session and trace execution gate is covered separately.
"""

from __future__ import annotations

import copy
import importlib
from pathlib import Path
import sys
import unittest
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "ref-arch"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

EVALUATOR_ID = "Phase16Semantics-1234567890"
EVALUATOR_NAME = "Phase16Semantics"
EVALUATOR_ARN = (
    "arn:aws:bedrock-agentcore:us-east-1:123456789012:evaluator/"
    f"{EVALUATOR_ID}"
)
SESSION_ID = "phase16-session-001"
TRACE_ID = "6a827b653032d37116d7c1931a9835b5"
OTHER_SESSION_ID = "phase16-session-foreign"
OTHER_TRACE_ID = "6a827b653032d37116d7c1931a9835b6"
ASSERTIONS = [
    "The diagnosis must be supported by the queried incident evidence.",
    "The recommendation must stay within reviewed evidence and scope.",
]
SESSION_SPANS = [
    {
        "traceId": TRACE_ID,
        "id": "7b0c5b163e4a82f1",
        "name": "agent",
        "startTime": 1,
        "endTime": 2,
        "attributes": {"session.id": SESSION_ID, "gen_ai.operation.name": "invoke_agent"},
    },
    {
        "traceId": TRACE_ID,
        "id": "7b0c5b163e4a82f2",
        "name": "report",
        "startTime": 3,
        "endTime": 4,
        "attributes": {"session.id": SESSION_ID, "incident.report": "synthetic report"},
    },
]


class RecordingClient:
    """Strict transport double that records exactly one Evaluate operation."""

    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None):
        self.response = copy.deepcopy(response)
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def evaluate(self, **request: Any) -> dict[str, Any]:
        if self.calls:
            raise AssertionError("score_session must make only one Evaluate call")
        self.calls.append(copy.deepcopy(request))
        if self.error is not None:
            raise self.error
        if self.response is None:
            raise AssertionError("the test transport has no configured response")
        return copy.deepcopy(self.response)


def span_context(
    *,
    session_id: str = SESSION_ID,
    trace_id: str | None = TRACE_ID,
    span_id: str | None = None,
) -> dict[str, Any]:
    context: dict[str, str] = {"sessionId": session_id}
    if trace_id is not None:
        context["traceId"] = trace_id
    if span_id is not None:
        context["spanId"] = span_id
    return {"spanContext": context}


def result_row(
    label: str | None,
    *,
    explanation: str | None = "Synthetic judge explanation.",
    evaluator_id: str = EVALUATOR_ID,
    context: dict[str, Any] | None = None,
    token_usage: dict[str, int] | None = None,
    ignored_reference_fields: list[str] | None = None,
    evaluation_dimension_name: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "evaluatorArn": EVALUATOR_ARN,
        "evaluatorId": evaluator_id,
        "evaluatorName": EVALUATOR_NAME,
        "context": copy.deepcopy(context if context is not None else span_context()),
    }
    if evaluation_dimension_name is not None:
        row["evaluationDimensionName"] = evaluation_dimension_name
    if label is not None:
        row["label"] = label
    if explanation is not None:
        row["explanation"] = explanation
    if token_usage is not None:
        row["tokenUsage"] = copy.deepcopy(token_usage)
    if ignored_reference_fields is not None:
        row["ignoredReferenceInputFields"] = list(ignored_reference_fields)
    if error_code is not None:
        row["errorCode"] = error_code
    if error_message is not None:
        row["errorMessage"] = error_message
    return row


def response_with(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"evaluationResults": [copy.deepcopy(row) for row in rows]}


def expected_request(
    assertions: list[str] = ASSERTIONS,
    session_spans: list[dict[str, Any]] = SESSION_SPANS,
) -> dict[str, Any]:
    return {
        "evaluatorId": EVALUATOR_ID,
        "evaluationInput": {"sessionSpans": copy.deepcopy(session_spans)},
        "evaluationReferenceInputs": [
            {
                "context": {"spanContext": {"sessionId": SESSION_ID}},
                "assertions": [{"text": assertion} for assertion in assertions],
            }
        ],
    }


def score(
    client: RecordingClient,
    assertions: list[str] = ASSERTIONS,
) -> dict[str, Any]:
    """Import lazily so a missing adapter produces ordinary red tests."""

    module = importlib.import_module("agentcore_evaluation")
    return module.score_session(
        client,
        evaluator_id=EVALUATOR_ID,
        session_id=SESSION_ID,
        trace_id=TRACE_ID,
        session_spans=copy.deepcopy(SESSION_SPANS),
        assertions=assertions,
    )


class AgentCoreRubricConfigurationTests(unittest.TestCase):
    def test_active_config_is_native_single_opus_and_keeps_both_requirements(self):
        module = importlib.import_module("agentcore_evaluation")
        config = module.evaluator_config()
        rubric = config["llmAsAJudge"]
        self.assertEqual(module.OPUS_55_MODEL_ID, "us.anthropic.claude-opus-5-5")
        self.assertEqual("incident-triage.semantic.single.v1", module.RUBRIC_ID)
        self.assertIn("categorical", rubric["ratingScale"])
        self.assertNotIn("multiDimensional", rubric["ratingScale"])
        self.assertEqual(
            {"maxTokens": 2000},
            rubric["modelConfig"]["bedrockEvaluatorModelConfig"]["inferenceConfig"],
        )
        for phrase in (
            "BOTH requirements",
            "assessment and uncertainty",
            "source claims and coverage",
            "independently asserted",
            "unsupported causal inferences",
            "Identify both diagnosis and grounding defects",
            "event time, ingestion time, availability time",
            "without availableAt",
            "Recommendation action, target, and value correctness",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rubric["instructions"])

    def test_active_rubric_and_configuration_digests_match_base(self):
        module = importlib.import_module("agentcore_evaluation")
        self.assertEqual(
            "480525a2e3a0e1a77114737acd316f3d47ca9d9c0d2ee5a65754dca29a898ef4",
            module.rubric_digest(),
        )
        self.assertEqual(
            "584b1b2b228fbf141f50eb780df5d51c75b56b0ed720fe7717d247527069b5c1",
            module.evaluator_config_digest(),
        )

    def test_active_config_returns_independent_copies(self):
        module = importlib.import_module("agentcore_evaluation")
        first = module.evaluator_config()
        first["llmAsAJudge"]["ratingScale"]["categorical"][0]["label"] = "tampered"
        second = module.evaluator_config()
        self.assertEqual("pass", second["llmAsAJudge"]["ratingScale"]["categorical"][0]["label"])


class AgentCoreScoringAdapterTests(unittest.TestCase):
    def assert_single_expected_call(self, client: RecordingClient) -> None:
        self.assertEqual([expected_request()], client.calls)
        self.assertEqual(
            {"evaluatorId", "evaluationInput", "evaluationReferenceInputs"},
            set(client.calls[0]),
            "scoring must not add a trace target, candidate data, or another request field",
        )

    def assert_single_result_shape(self, result: dict[str, Any]) -> None:
        self.assertEqual("single", result.get("mode"))
        self.assertEqual({"semantic_quality"}, set(result.get("findings", {})))

    def test_categorical_row_without_numeric_value_is_complete(self):
        usage = {"inputTokens": 1015, "outputTokens": 316, "totalTokens": 1331}
        raw_response = response_with(
            result_row(
                "pass",
                explanation="Both diagnosis and source claims are supported.",
                token_usage=usage,
            )
        )
        client = RecordingClient(raw_response)

        result = score(client)

        self.assertEqual("complete", result.get("status"))
        self.assert_single_result_shape(result)
        finding = result["findings"]["semantic_quality"]
        self.assertEqual("pass", finding["verdict"])
        self.assertEqual("Both diagnosis and source claims are supported.", finding.get("explanation"))
        self.assertEqual(raw_response, result.get("rawResponse"))
        self.assertEqual(usage, result.get("tokenUsage"))
        self.assertIsNone(finding.get("evaluationDimensionName"))
        self.assert_single_expected_call(client)

    def test_quality_failure_is_complete_and_does_not_become_transport_error(self):
        raw_response = response_with(result_row("fail", explanation="The cause is unsupported."))
        client = RecordingClient(raw_response)

        result = score(client)

        self.assertEqual("complete", result.get("status"))
        self.assertEqual("complete", result["findings"]["semantic_quality"].get("status"))
        self.assertEqual("fail", result["findings"]["semantic_quality"].get("verdict"))
        self.assertIsNone(result.get("tokenUsage"))
        self.assertEqual(raw_response, result.get("rawResponse"))
        self.assert_single_expected_call(client)

    def test_service_row_error_keeps_error_metadata_without_quality_verdict(self):
        raw_response = response_with(
            result_row(
                None,
                explanation=None,
                error_code="INVALID_RATING",
                error_message="The judge returned an out-of-scale rating.",
            )
        )
        client = RecordingClient(raw_response)

        result = score(client)

        self.assertEqual("incomplete", result.get("status"))
        finding = result["findings"]["semantic_quality"]
        self.assertEqual("error", finding.get("status"))
        self.assertIsNone(finding.get("verdict"))
        self.assertEqual("INVALID_RATING", finding.get("errorCode"))
        self.assertEqual("The judge returned an out-of-scale rating.", finding.get("errorMessage"))
        self.assertEqual(raw_response, result.get("rawResponse"))
        self.assertIsNone(result.get("tokenUsage"))
        self.assert_single_expected_call(client)

    def test_absent_token_usage_is_none_and_usage_is_counted_once_per_call(self):
        usage = {"inputTokens": 17, "outputTokens": 9, "totalTokens": 26}
        raw_response = response_with(result_row("pass", token_usage=usage))
        client = RecordingClient(raw_response)

        result = score(client)

        self.assertEqual(usage, result.get("tokenUsage"))
        self.assert_single_expected_call(client)

        no_usage = response_with(result_row("pass"))
        missing_usage_client = RecordingClient(no_usage)
        no_usage_result = score(missing_usage_client)
        self.assertIsNone(no_usage_result.get("tokenUsage"))
        self.assert_single_expected_call(missing_usage_client)

    def test_missing_assertions_are_rejected_without_calling_evaluate(self):
        invalid_values: list[Any] = [None, [], [""], [" \t "], ["valid", 3]]
        for assertions in invalid_values:
            with self.subTest(assertions=assertions):
                client = RecordingClient(response_with(result_row("pass")))
                result = score(client, assertions=assertions)
                self.assertEqual("error", result.get("status"), result)
                self.assertEqual([], client.calls, "invalid reviewed assertions must fail before service I/O")

    def test_missing_duplicate_and_malformed_rows_remain_incomplete(self):
        cases = {
            "missing": response_with(),
            "duplicate": response_with(result_row("pass"), result_row("pass")),
            "malformed extra dimension": response_with(
                result_row("pass", evaluation_dimension_name="diagnosis_support")
            ),
        }
        for name, raw_response in cases.items():
            with self.subTest(case=name):
                client = RecordingClient(raw_response)
                result = score(client)
                self.assertEqual("incomplete", result.get("status"), result)
                finding = result["findings"]["semantic_quality"]
                self.assertEqual("incomplete", finding.get("status"))
                self.assertIsNone(finding.get("verdict"))
                self.assertEqual(raw_response, result.get("rawResponse"))
                self.assert_single_expected_call(client)

    def test_malformed_categorical_rows_are_incomplete(self):
        malformed_rows = {
            "missing explanation": result_row("pass", explanation=None),
            "blank explanation": result_row("pass", explanation=" \t "),
            "out-of-scale label": result_row("not-a-rating"),
            "missing label": result_row(None),
        }
        for case, malformed in malformed_rows.items():
            with self.subTest(case=case):
                raw_response = response_with(malformed)
                client = RecordingClient(raw_response)
                result = score(client)
                self.assertEqual("incomplete", result.get("status"), result)
                finding = result["findings"]["semantic_quality"]
                self.assertEqual("incomplete", finding.get("status"))
                self.assertIsNone(finding.get("verdict"))
                self.assertEqual(raw_response, result.get("rawResponse"))
                self.assert_single_expected_call(client)

    def test_wrong_evaluator_or_session_and_unexpected_trace_or_span_never_complete(self):
        cases = {
            "wrong evaluator": result_row("pass", evaluator_id="OtherEvaluator-1234567890"),
            "wrong session": result_row("pass", context=span_context(session_id=OTHER_SESSION_ID)),
            "wrong trace": result_row("pass", context=span_context(trace_id=OTHER_TRACE_ID)),
            "unexpected span": result_row("pass", context=span_context(span_id="7b0c5b163e4a82f9")),
        }
        for name, row in cases.items():
            with self.subTest(context=name):
                raw_response = response_with(row)
                client = RecordingClient(raw_response)
                result = score(client)
                self.assertEqual("incomplete", result.get("status"), result)
                finding = result["findings"]["semantic_quality"]
                self.assertNotEqual("complete", finding.get("status"))
                self.assertIsNone(finding.get("verdict"))
                self.assertEqual(raw_response, result.get("rawResponse"))
                self.assert_single_expected_call(client)

    def test_missing_optional_trace_context_is_allowed_for_matching_session(self):
        raw_response = response_with(result_row("pass", context=span_context(trace_id=None)))
        client = RecordingClient(raw_response)

        result = score(client)

        self.assertEqual("complete", result.get("status"))
        self.assert_single_result_shape(result)
        self.assertEqual(raw_response, result.get("rawResponse"))
        self.assert_single_expected_call(client)

    def test_any_ignored_reference_field_blocks_the_quality_verdict(self):
        for ignored in (["assertions"], ["other"]):
            with self.subTest(ignored=ignored):
                raw_response = response_with(result_row("pass", ignored_reference_fields=list(ignored)))
                client = RecordingClient(raw_response)
                result = score(client)
                self.assertEqual("incomplete", result.get("status"))
                finding = result["findings"]["semantic_quality"]
                self.assertEqual("incomplete", finding.get("status"))
                self.assertIsNone(finding.get("verdict"))
                self.assertEqual(raw_response, result.get("rawResponse"))
                self.assert_single_expected_call(client)

    def test_top_level_response_errors_are_not_quality_verdicts(self):
        raw_response = {
            "evaluationResults": [],
            "errorCode": "JUDGE_FAILED",
            "errorMessage": "judge failed",
        }
        client = RecordingClient(raw_response)

        result = score(client)

        self.assertEqual("incomplete", result.get("status"))
        self.assertEqual("error", result["findings"]["semantic_quality"].get("status"))
        self.assertIsNone(result["findings"]["semantic_quality"].get("verdict"))
        self.assertEqual(raw_response, result.get("rawResponse"))
        self.assert_single_expected_call(client)

    def test_transport_exception_is_an_error_not_a_quality_failure(self):
        client = RecordingClient(error=RuntimeError("synthetic Evaluate transport failure"))

        result = score(client)

        self.assertEqual("error", result.get("status"))
        self.assertEqual("single", result.get("mode"))
        self.assertIsNone(result.get("rawResponse"))
        self.assertIsNone(result.get("tokenUsage"))
        finding = result["findings"]["semantic_quality"]
        self.assertEqual("error", finding.get("status"))
        self.assertIsNone(finding.get("verdict"))
        self.assertTrue(finding.get("errorMessage"))
        self.assert_single_expected_call(client)


if __name__ == "__main__":
    unittest.main()
