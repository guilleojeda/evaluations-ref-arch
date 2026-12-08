"""Offline checks for the tracked presenter recovery exhibit."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "talk" / "recovery"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from talk.recovery.verify_assets import AssetError, prepare_assets, verify_assets  # noqa: E402


class FakeObjectClient:
    def __init__(self, archive: bytes, version: str, *, returned_version: str | None = None) -> None:
        self.archive = archive
        self.version = version
        self.returned_version = returned_version or version
        self.calls: list[dict[str, str]] = []

    def get_object(self, **kwargs: str) -> dict[str, object]:
        self.calls.append(kwargs)
        return {"VersionId": self.returned_version, "Body": io.BytesIO(self.archive)}


def fixture(parent: Path) -> tuple[Path, Path, dict]:
    assets = parent / "source"
    shutil.copytree(ASSETS, assets)
    manifest = json.loads((assets / "manifest.json").read_text())
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg==")
    html = (f'<img alt="{manifest["openingCapture"]["selectorAlt"]}" '
            f'src="data:image/png;base64,{base64.b64encode(png).decode()}">').encode()
    archive_path = parent / "reviewed.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("docs/talk-recovery/index.html", html)
        archive.write(assets / "github-actions-run-384.jpg", "docs/talk-recovery/github-actions-run-384.jpg")
    for name, data in (("source", archive_path.read_bytes()), ("sourceIndex", html), ("openingCapture", png)):
        manifest[name].update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    manifest["source"]["versionId"] = "reviewed-fixture-version"
    (assets / "manifest.json").write_text(json.dumps(manifest))
    return assets, archive_path, manifest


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

    def test_exact_private_source_readback_checks_index_and_opening_png(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            assets, source_archive, _ = fixture(Path(directory))
            self.assertTrue(verify_assets(assets, source_archive)["sourceReadback"])

    def test_prepare_assets_reads_exact_version_and_installs_only_selected_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assets, archive, manifest = fixture(root)
            client = FakeObjectClient(archive.read_bytes(), manifest["source"]["versionId"])
            destination = root / "recovery"
            result = prepare_assets(assets, destination, client)
            self.assertEqual(result["status"], "installed")
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(client.calls[0]["VersionId"], manifest["source"]["versionId"])
            self.assertEqual(
                sorted(path.name for path in destination.iterdir()),
                ["github-actions-run-384.jpg", "index.html", "opening-report.png"],
            )
            private_index = (destination / "index.html").read_text(encoding="utf-8")
            self.assertIn("private-recorded-opening", private_index)
            self.assertIn("Recorded", private_index)
            self.assertNotIn("data:", private_index)
            self.assertEqual(
                _sha256(destination / "opening-report.png"),
                manifest["openingCapture"]["sha256"],
            )
            cached_client = FakeObjectClient(b"unused", "wrong")
            cached = prepare_assets(assets, destination, cached_client)
            self.assertEqual(cached["status"], "cached")
            self.assertEqual(cached_client.calls, [])
            (destination / "index.html").write_text(private_index.replace("Private recorded opening", "Current opening"))
            with self.assertRaises(AssetError):
                prepare_assets(assets, destination, cached_client)

    def test_prepare_assets_rejects_wrong_version_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            assets, archive, manifest = fixture(root)
            client = FakeObjectClient(archive.read_bytes(), manifest["source"]["versionId"], returned_version="wrong")
            destination = root / "recovery"
            with self.assertRaises(AssetError):
                prepare_assets(assets, destination, client)
            self.assertFalse(destination.exists())


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    unittest.main()
