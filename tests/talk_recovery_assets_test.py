"""Offline checks for the tracked presenter recovery exhibit."""

from __future__ import annotations

from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "talk" / "recovery"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from talk.recovery.verify_assets import AssetError, verify_assets  # noqa: E402


class TalkRecoveryAssetsTest(unittest.TestCase):
    def test_reviewed_exhibit_is_local_and_self_contained(self) -> None:
        result = verify_assets(ASSETS)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["sourceReadback"])
        self.assertEqual(len(result["members"]), 1)

    def test_tampered_capture_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory) / "recovery"
            shutil.copytree(ASSETS, copy)
            capture = copy / "github-actions-run-384.jpg"
            capture.write_bytes(capture.read_bytes() + b"tampered")
            with self.assertRaises(AssetError):
                verify_assets(copy)


if __name__ == "__main__":
    unittest.main()
