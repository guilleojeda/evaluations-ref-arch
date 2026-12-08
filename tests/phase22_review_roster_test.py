"""Check the workflow's private-manifest readback against the selected roster."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReviewRosterTest(unittest.TestCase):
    def verify(self, expected, cases, reports, manifest="approved-digest"):
        with tempfile.TemporaryDirectory() as directory:
            pointer = Path(directory) / "pointer.json"
            pointer.write_text(json.dumps({"caseIds": expected}), encoding="utf-8")
            observed = {
                "manifestSha256": manifest,
                "caseIdentities": [{"caseId": case_id} for case_id in cases],
                "reportIdentities": [{"caseId": case_id} for case_id in reports],
            }
            return subprocess.run(
                ["jq", "-e", "--arg", "digest", "approved-digest", "--slurpfile",
                 "pointer", str(pointer), "-f", str(ROOT / "talk/scripts/verify-review-roster.jq")],
                input=json.dumps(observed), text=True, capture_output=True, check=False,
            ).returncode

    def test_review_requires_the_exact_denial_and_recovery_roster(self):
        roster = ["inventory-denial", "reviewed-live-denial", "inventory-denial-recovered"]
        historical = ["inventory-denial", "reviewed-live-denial", "inventory-overload", "recovered-after-surge"]
        self.assertEqual(self.verify(roster, roster, list(reversed(roster))), 0)
        self.assertEqual(self.verify(roster, roster[:2], roster[:2]), 1)
        self.assertEqual(self.verify(roster, historical, historical), 1)
        self.assertEqual(self.verify(roster, roster, roster[:2] + [roster[0]]), 1)
        self.assertEqual(self.verify(roster, roster[:2] + ["unrelated-recovery"], roster), 1)
        self.assertEqual(self.verify(roster, roster, roster, manifest="other-digest"), 1)
