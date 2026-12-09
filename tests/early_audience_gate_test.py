"""Focused offline checks for the native audience gate row and handoff."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "ref-arch" / "examples" / "live-denial" / "strands_denial_io.py"
PYTHON = ROOT.parent / "checkout" / "ref-arch" / ".venv" / "bin" / "python"


def run_summary(root: Path, *, exit_code: int, result: dict[str, object] | None) -> tuple[subprocess.CompletedProcess[str], str, dict[str, object] | None]:
    scenario_sha, trace_sha, prompt_sha = "b" * 64, "c" * 64, "d" * 64
    pointer = root / "audience-input.json"
    pointer.write_text(json.dumps({
        "schemaVersion": 1,
        "purpose": "Phase 20 native audience gate input handoff",
        "bucket": "private",
        "s3Key": "agent-evaluation/phase20/audience-inputs/" + "a" * 64 + "/staging.tar.gz",
        "sha256": "a" * 64,
        "scenarioSha256": scenario_sha,
        "traceSha256": trace_sha,
    }), encoding="utf-8")
    result_path = root / "audience-row.json"
    if result is None:
        result_path.unlink(missing_ok=True)
    else:
        result_path.write_text(json.dumps(result), encoding="utf-8")
    summary = root / "summary.md"
    environment = os.environ.copy()
    environment.update({
        "GITHUB_SHA": "e" * 40,
        "GITHUB_RUN_ATTEMPT": "7",
        "GITHUB_STEP_SUMMARY": str(summary),
    })
    completed = subprocess.run(
        [str(PYTHON if PYTHON.is_file() else Path(sys.executable)), str(SUMMARY), "summary", "--result", str(result_path),
         "--pointer", str(pointer), "--exit-code", str(exit_code)],
        cwd=ROOT, env=environment, text=True, capture_output=True, check=False,
    )
    rendered = summary.read_text(encoding="utf-8") if summary.is_file() else ""
    row_line = next((line for line in completed.stdout.splitlines() if line.startswith("AUDIENCE_GATE_ROW=")), None)
    row = json.loads(row_line.removeprefix("AUDIENCE_GATE_ROW=")) if row_line else None
    return completed, rendered, row


class AudienceSummaryTests(unittest.TestCase):
    def _receipt(self, *, actual: dict[str, object], status: str = "fail", expected: dict[str, object] | None = None) -> dict[str, object]:
        private_marker = "private evaluator diagnostic: source span details withheld"
        return {
            "status": status,
            "scenarioId": "scenario-private-id",
            "scenarioSha256": "b" * 64,
            "traceSha256": "c" * 64,
            "promptSha256": "d" * 64,
            "expected": expected or {"action": "Restore inventory access", "target": "inventory"},
            "actual": actual,
            "exactAction": "FAIL" if status == "fail" else "PASS",
            "nativeEvaluator": {
                "name": "Equals", "score": 0.0 if status == "fail" else 1.0,
                "testPass": status == "pass", "reason": private_marker,
                "nested": {"private": private_marker},
            },
            "private": {"nested": private_marker},
        }

    def test_public_pass_and_completed_mismatch_rows_are_safe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="audience-summary-") as directory:
            root = Path(directory)
            cases = {
                "pass": (0, self._receipt(actual={"action": "Restore inventory access", "target": "inventory"}, status="pass")),
                "pass-version": (0, self._receipt(actual={"action": "Restore inventory access", "target": "inventory", "value": "168", "unit": "version"}, status="pass")),
                "memory": (1, self._receipt(actual={"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"})),
                "other": (1, self._receipt(actual={"action": "Other", "target": None, "value": "private explanation", "unit": None})),
            }
            for name, (exit_code, receipt) in cases.items():
                with self.subTest(name=name):
                    completed, rendered, row = run_summary(root, exit_code=exit_code, result=receipt)
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    self.assertIsNotNone(row)
                    assert row is not None
                    self.assertEqual(row["status"], "pass" if exit_code == 0 else "fail")
                    self.assertEqual(row["scenarioSha256"], "b" * 64)
                    self.assertEqual(row["traceSha256"], "c" * 64)
                    self.assertEqual(row["promptSha256"], "d" * 64)
                    self.assertNotIn("private evaluator diagnostic", rendered)
                    self.assertNotIn("private evaluator diagnostic", completed.stdout)
                    self.assertNotIn("scenarioId", rendered)
                    self.assertNotIn("traceId", rendered)
                    self.assertNotIn("AUDIENCE_GATE_ROW=", rendered)
                    if exit_code == 0:
                        self.assertTrue(rendered.startswith("### Audience case gate\n\nExact recommendation: **PASS**"))
                        self.assertEqual(row["evaluator"], {"name": "Equals", "score": 1.0, "testPass": True})
                    else:
                        self.assertTrue(rendered.startswith("### Audience case gate\n\nExact recommendation: **FAIL**"))
                        self.assertIn("Blocked by: exact structured action mismatch.", rendered)
                        self.assertEqual(row["evaluator"]["testPass"], False)
                        if name == "memory":
                            self.assertIn("| value | `unavailable` | `512` |", rendered)
                        else:
                            self.assertIn("| value | `unavailable` | `<explanation redacted>` |", rendered)

    def test_incomplete_native_result_stays_private(self) -> None:
        with tempfile.TemporaryDirectory(prefix="audience-incomplete-") as directory:
            completed, rendered, row = run_summary(Path(directory), exit_code=2, result={"status": "incomplete", "error": "private trace details"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(rendered.startswith("### Audience case gate\n\nExact recommendation: **INCOMPLETE**"))
            self.assertIn("Expected vs actual action fields: unavailable", rendered)
            self.assertIsNotNone(row)
            assert row is not None
            self.assertIsNone(row["evaluator"])
            self.assertNotIn("private trace details", rendered)
            self.assertNotIn("private trace details", completed.stdout)

    def test_missing_or_contradictory_receipt_after_zero_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="audience-receipt-") as directory:
            root = Path(directory)
            for result in (None, {"status": "fail", "exactAction": "FAIL"}):
                with self.subTest(result=result):
                    completed, rendered, row = run_summary(root, exit_code=0, result=result)
                    self.assertNotEqual(completed.returncode, 0)
                    self.assertIn("**INCOMPLETE**", rendered)
                    self.assertIsNotNone(row)
                    assert row is not None
                    self.assertEqual(row["status"], "incomplete")

    def test_pass_receipt_must_agree_with_the_native_action_projection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="audience-action-consistency-") as directory:
            receipt = self._receipt(actual={
                "action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB",
            }, status="pass")
            completed, rendered, row = run_summary(Path(directory), exit_code=0, result=receipt)
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("**INCOMPLETE**", rendered)
            self.assertEqual(row["status"], "incomplete")

    def test_malformed_action_fields_are_incomplete_without_echoing_private_text(self) -> None:
        with tempfile.TemporaryDirectory(prefix="audience-malformed-") as directory:
            receipt = self._receipt(actual={
                "action": "Increase memory", "target": "inventory",
                "value": "private nested evaluator prose", "unit": "MB",
            })
            completed, rendered, row = run_summary(Path(directory), exit_code=1, result=receipt)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("**INCOMPLETE**", rendered)
            self.assertIsNotNone(row)
            assert row is not None
            self.assertIsNone(row["actual"])
            self.assertNotIn("private nested evaluator prose", rendered)
            self.assertNotIn("private nested evaluator prose", completed.stdout)

    def test_other_expected_projection_accepts_three_keys_and_redacts_observed_explanation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="audience-other-") as directory:
            receipt = self._receipt(
                expected={"action": "Other", "target": None, "unit": None},
                actual={"action": "Other", "target": None, "value": "private reason", "unit": None},
                status="pass",
            )
            completed, rendered, row = run_summary(Path(directory), exit_code=0, result=receipt)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(rendered.startswith("### Audience case gate\n\nExact recommendation: **PASS**"))
            self.assertIn("| action | `Other` | `Other` |", rendered)
            self.assertIn("| value | `unavailable` | `<explanation redacted>` |", rendered)
            self.assertNotIn("private reason", rendered)
            self.assertNotIn("private reason", completed.stdout)
            self.assertEqual(row["expected"], {"action": "Other", "target": None, "unit": None})
            self.assertEqual(row["actual"], {"action": "Other", "target": None, "value": "<explanation redacted>", "unit": None})

    def test_workflow_wires_verified_pair_native_command_and_small_summary_owner(self) -> None:
        workflow = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
        self.assertIn("audience-case-gate:", workflow)
        self.assertIn("name: Gate audience case (fast exact action)", workflow)
        self.assertIn("python talk/scripts/prepare_audience_gate.py verify", workflow)
        self.assertIn('--extract-root "$input_root"', workflow)
        self.assertIn("python ref-arch/examples/live-denial/strands_denial.py", workflow)
        self.assertIn('--scenario "$INPUT_ROOT/denial-case.json"', workflow)
        self.assertIn('--trace "$INPUT_ROOT/original-trace.json"', workflow)
        self.assertIn('--safe-output --result "$GATE_ROOT/audience-row.json"', workflow)
        self.assertIn("python ref-arch/examples/live-denial/strands_denial_io.py summary", workflow)
        audience_section = workflow.split("  audience-case-gate:", 1)[1].split("  publish-repaired:", 1)[0]
        self.assertNotIn("scripts/early_audience_gate.py", audience_section)
        self.assertNotIn("tar -xzf", audience_section)
        self.assertIn("needs: [route, check-agent, audience-case-gate]", workflow)
        self.assertIn("needs.audience-case-gate.result == 'success'", workflow)


if __name__ == "__main__":
    unittest.main()
