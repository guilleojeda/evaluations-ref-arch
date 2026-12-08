"""Current report scope stays denial-focused while captured input stays separate."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ref-arch"))

from investigation import InvestigationReport, Recommendation  # noqa: E402


TRACE_PATH = ROOT / "ref-arch/examples/inventory-denial/decision-trace.json"


def report(recommendation: dict[str, object]) -> dict[str, object]:
    return {
        "assessment": "ongoing",
        "summary": "Inventory reads fail with an access denial at the retained baseline.",
        "recommendation": recommendation,
        "evidence": [{
            "source": "logs",
            "resource": "inventory",
            "windowStart": "2026-11-26T11:00:00Z",
            "windowEnd": "2026-11-26T11:05:00Z",
            "observedAt": "2026-11-26T11:05:10Z",
            "finding": "The Inventory read returned ACCESS_DENIED.",
        }],
        "uncertainties": [],
        "alternatives": [],
    }


def find_recommendations(value: object) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    if isinstance(value, dict):
        if isinstance(value.get("recommendation"), dict):
            found.append(value["recommendation"])
        for child in value.values():
            found.extend(find_recommendations(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(find_recommendations(child))
    elif isinstance(value, str):
        try:
            found.extend(find_recommendations(json.loads(value)))
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return found


class ReferenceDenialScopeTests(unittest.TestCase):
    def test_model_memory_value_may_use_a_canonical_quoted_integer(self):
        action = {"action": "Increase memory", "target": "inventory", "unit": "MB"}
        parsed = InvestigationReport.model_validate(report({**action, "value": "512"}))
        self.assertEqual(parsed.recommendation.model_dump(), {**action, "value": 512})
        for malformed in ("0512", " 512", "512.0", "512 MB", "127", "10241", 512.0, True):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                InvestigationReport.model_validate(report({**action, "value": malformed}))

    def test_current_report_contract_excludes_retired_capacity_recommendation(self):
        actions = Recommendation.model_json_schema()["properties"]["action"]["enum"]
        self.assertNotIn("Increase reserved concurrency", actions)
        self.assertEqual(
            set(actions),
            {"Increase memory", "Restore inventory access", "Other"},
        )
        with self.assertRaises(ValueError):
            InvestigationReport.model_validate(report({
                "action": "Increase reserved concurrency",
                "target": "inventory",
                "value": 32,
                "unit": "executions",
            }))

    def test_captured_transcript_remains_raw_historical_input(self):
        # This is an immutable captured transcript assertion, not a current
        # recommendation expectation. The current model is intentionally not
        # used to validate the transcript's raw tool input.
        trace = json.loads(TRACE_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(trace, list)
        recommendations = find_recommendations(trace)
        self.assertTrue(recommendations, "the captured transcript must retain its final report input")
        self.assertIn({
            "action": "Restore inventory access",
            "target": "inventory",
            "value": "75",  # historical transcript content, not a live target
            "unit": "version",
        }, recommendations)
        self.assertTrue(
            any(span.get("traceId") == "public.synthetic.inventory-denial.trace.v1" for span in trace),
            "the transcript identity must remain independent of the current report contract",
        )


if __name__ == "__main__":
    unittest.main()
