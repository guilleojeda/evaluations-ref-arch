"""Functional checks for the protected private-review handoff executable."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import phase20_qualification_manifest_test as qualification_fixture
import release_gate


ROOT = Path(__file__).resolve().parents[1]


def load_clearance():
    spec = importlib.util.spec_from_file_location("protected_clearance_test_module", ROOT / "ref-arch/protected_clearance.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Body:
    def __init__(self, value: bytes):
        self.value = value

    def read(self) -> bytes:
        return self.value


class S3:
    def __init__(self, objects: dict[tuple[str, str], bytes]):
        self.objects = objects

    def get_object(self, *, Bucket: str, Key: str):
        return {"Body": Body(self.objects[(Bucket, Key)])}


class Session:
    def __init__(self, s3: S3):
        self.s3 = s3

    def client(self, name: str):
        assert name == "s3"
        return self.s3


class ProtectedClearanceTests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = qualification_fixture.QualificationManifestTests("runTest")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        for key, value in fixture.__dict__.items():
            setattr(self, key, value)
        self._build = fixture._build
        self.clearance = load_clearance()
        receipt_path, receipt = self._build()
        self.bucket = "incident-triage-demo-evidence-027224425948-us-east-1"
        self.prefix = (
            f"agent-evaluation/phase20/{self.package_sha}/example/101/1/"
            f"{receipt['reviewManifestSha256']}"
        )
        self.qualification_key = f"{self.prefix}/qualification.json"
        remote_receipt = copy.deepcopy(receipt)
        remote_receipt["privateReview"]["s3"] = {
            "bucket": self.bucket,
            "prefix": self.prefix,
            "qualificationKey": self.qualification_key,
        }
        self.receipt_bytes = json.dumps(remote_receipt, sort_keys=True).encode() + b"\n"
        review = self.root / "qualification" / "review"
        index = json.loads((review / "index.json").read_text(encoding="utf-8"))
        self.objects = {
            (self.bucket, self.qualification_key): self.receipt_bytes,
            (self.bucket, f"{self.prefix}/index.json"): (review / "index.json").read_bytes(),
        }
        for name in index["contentFiles"]:
            self.objects[(self.bucket, f"{self.prefix}/{name}")] = (review / name).read_bytes()
        self.s3 = S3(self.objects)
        self.session = Session(self.s3)
        self.receipt_sha256 = hashlib.sha256(self.receipt_bytes).hexdigest()
        self.common = [
            "--bucket", self.bucket,
            "--qualification-key", self.qualification_key,
            "--qualification-sha256", self.receipt_sha256,
            "--artifact-sha256", self.package_sha,
            "--repository-owner", "example",
            "--repository", "example/demo",
            "--run-id", "101",
            "--run-attempt", "1",
            "--manifest-sha256", receipt["reviewManifestSha256"],
            "--current-head", "a" * 40,
            "--runtime-zip", str(self.runtime_zip),
            "--review-root", str(self.root / "fetched-review"),
            "--qualification-output", str(self.root / "fetched-qualification.json"),
            "--clearance-output", str(self.root / "clearance.json"),
        ]

    def test_cli_fetches_and_clears_the_exact_private_handoff(self):
        output = self.root / "github-output"
        with patch.object(self.clearance.boto3, "Session", return_value=self.session), patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}):
            self.assertEqual(0, self.clearance.main(self.common))
        self.assertEqual("cleared", json.loads((self.root / "clearance.json").read_text())["status"])
        self.assertIn("qualification=", output.read_text())
        self.assertEqual(self.receipt_bytes, (self.root / "fetched-qualification.json").read_bytes())

    def test_cli_rejects_bad_actor_binding_before_reading_s3(self):
        args = list(self.common)
        args[args.index("--repository-owner") + 1] = "attacker"
        with patch.object(self.clearance.boto3, "Session", side_effect=AssertionError("identity must fail before AWS read")):
            with self.assertRaisesRegex(ValueError, "evaluated actor"):
                self.clearance.main(args)

    def test_cli_rejects_altered_receipt_bytes(self):
        self.objects[(self.bucket, self.qualification_key)] = self.receipt_bytes + b"tampered"
        with patch.object(self.clearance.boto3, "Session", return_value=self.session):
            with self.assertRaisesRegex(ValueError, "digest differs"):
                self.clearance.main(self.common)

    def test_cli_rejects_stale_head(self):
        args = list(self.common)
        args[args.index("--current-head") + 1] = "b" * 40
        with patch.object(self.clearance.boto3, "Session", return_value=self.session):
            with self.assertRaisesRegex(ValueError, "superseded demo-deploy head"):
                self.clearance.main(args)

    def test_approval_owner_accepts_the_exact_manifest_and_environment(self):
        approvals = self.root / "approvals.json"
        manifest = self.common[self.common.index("--manifest-sha256") + 1]
        approvals.write_text(json.dumps([{
            "state": "approved",
            "comment": f"approve {manifest}",
            "user": {"id": 18320860, "login": "presenter"},
            "environments": [{"id": 27678290254, "name": "repaired-publication"}],
        }]), encoding="utf-8")
        self.assertEqual(0, release_gate.main([
            "verify-approval", "--approvals", str(approvals), "--run-id", "101",
            "--environment-id", "27678290254", "--reviewer-id", "18320860",
            "--manifest-sha256", manifest,
        ]))

    def test_approval_owner_rejects_a_different_manifest(self):
        approvals = self.root / "approvals.json"
        manifest = self.common[self.common.index("--manifest-sha256") + 1]
        approvals.write_text(json.dumps([{
            "state": "approved",
            "comment": f"approve {'f' * 64}",
            "user": {"id": 18320860},
            "environments": [{"id": 27678290254, "name": "repaired-publication"}],
        }]), encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "no matching protected review approval"):
            release_gate.main([
                "verify-approval", "--approvals", str(approvals), "--run-id", "101",
                "--environment-id", "27678290254", "--reviewer-id", "18320860",
                "--manifest-sha256", manifest,
            ])


if __name__ == "__main__":
    unittest.main()
