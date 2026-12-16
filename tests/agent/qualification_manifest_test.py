"""Offline tamper checks for the private qualification bundle."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import types
import unittest
import zipfile
from unittest.mock import patch

from botocore.exceptions import ClientError


ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
AGENT = ROOT / "ref-arch"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

from agent.reviewed_cases_test import make_case, write_bundle  # noqa: E402
from reviewed_cases import freeze_case  # noqa: E402


class QualificationStagingTest(unittest.TestCase):
    def test_root_checksum_index_is_metadata_and_other_root_entries_are_rejected(self):
        from talk.scripts.prepare_qualification import _extract_review_inputs

        for name, kind, accepted in (
            ("SHA256SUMS", tarfile.REGTYPE, True),
            ("unreviewed.json", tarfile.REGTYPE, False),
            ("SHA256SUMS", tarfile.SYMTYPE, False),
        ):
            with self.subTest(name=name, kind=kind), tempfile.TemporaryDirectory() as temp:
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                    for filename in ("staging/suite.json", "staging/evaluator.json", name):
                        member = tarfile.TarInfo(filename)
                        if filename == name:
                            member.type = kind
                        body = b"{}" if member.isfile() else b""
                        member.size = len(body)
                        archive.addfile(member, io.BytesIO(body))
                root = Path(temp)
                if accepted:
                    _extract_review_inputs(raw.getvalue(), root)
                    self.assertEqual({p.name for p in root.iterdir()}, {"staging"})
                    self.assertEqual((root / "staging/suite.json").read_bytes(), b"{}")
                else:
                    with self.assertRaisesRegex(ValueError, "unexpected path"):
                        _extract_review_inputs(raw.getvalue(), root)


def load_qualifier():
    spec = importlib.util.spec_from_file_location("qualify_manifest", ROOT / "ref-arch/qualify-repaired.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class QualificationManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        # The synthetic ZIP and simulated workflow run are created together.
        # A surrounding PR check has a different real GitHub head.
        self.enterContext(patch.dict(os.environ, {
            "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "101", "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_REPOSITORY_OWNER": "example", "GITHUB_REPOSITORY": "example/demo",
        }))
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.qualify = load_qualifier()
        bundle = self.root / "capture.json"
        origin = write_bundle(bundle)
        case = make_case(bundle, origin["runId"])
        case["caseId"] = "qualification.synthetic.case"
        draft = self.root / "case.json"
        draft.write_text(json.dumps(case), encoding="utf-8")
        frozen = self.root / "case.frozen.json"
        freeze_case(draft, bundle, frozen)
        self.suite = self.root / "suite.json"
        self.suite.write_text(json.dumps({"schemaVersion": 1, "cases": [{"case": frozen.name, "bundle": bundle.name}]}), encoding="utf-8")
        self.evaluator = self.root / "evaluator.json"
        self.evaluator.write_text(json.dumps({
            "evaluatorId": "synthetic-evaluator",
            "evaluatorArn": "arn:aws:bedrock-agentcore:us-east-1:1:evaluator/synthetic",
            "judgeModelId": "us.anthropic.claude-sonnet-4-6",
            "evaluatorMode": "single",
            "configSha256": "a" * 64,
        }), encoding="utf-8")
        self.runtime_zip = self.root / "runtime.zip"
        self.prompt_bytes = b"SYSTEM_PROMPT = 'synthetic effective prompt'\n"
        self.prompt_file_sha = hashlib.sha256(self.prompt_bytes).hexdigest()
        self.effective_prompt_sha = "b" * 64
        with zipfile.ZipFile(self.runtime_zip, "w") as archive:
            archive.writestr("agent-manifest.json", json.dumps({
                "schemaVersion": 2,
                "sourceRevision": "a" * 40,
                "promptSha256": self.effective_prompt_sha,
                "runtimeSourceFiles": {"prompt.py": self.prompt_file_sha},
            }))
            archive.writestr("prompt.py", self.prompt_bytes)
        roster, _descriptor, _suite_sha = self.qualify._load_roster(self.suite)
        self.row = {
            "caseId": roster[0][0],
            "caseSha256": roster[0][1],
            "bundleSha256": roster[0][2],
            "executionId": "execution-1",
            "sessionId": "session-1",
            "traceId": "trace-1",
            "promptSha256": self.effective_prompt_sha,
            "status": "complete",
            "scoringAttemptId": "score-1",
            "report": {"assessment": "ongoing", "evidence": [{"resource": "inventory", "observedAt": "2026-11-13T10:02:30Z"}]},
            "deterministic": {"findings": {
                name: {"status": "complete", "verdict": "pass", "reason": "synthetic pass"}
                for name in self.qualify.FINDINGS
            }},
            "score": {
                "status": "complete",
                "executionId": "execution-1",
                "scoringAttemptId": "score-1",
                "semantic": {"findings": {"semantic_quality": {
                    "status": "complete", "verdict": "pass", "explanation": "synthetic advisory reason"
                }}},
            },
        }
        self.package_sha = hashlib.sha256(self.runtime_zip.read_bytes()).hexdigest()
        snapshot = {
            "sourceSha256": "1" * 64,
            "dependencySha256": "2" * 64,
            "toolingSha256": "3" * 64,
            "toolingDependencySha256": "4" * 64,
            "sourceFiles": {}, "dependencyFiles": {}, "toolingFiles": {},
        }
        self.record = {
            "schemaVersion": 1,
            "experimentId": "synthetic-experiment",
            "status": "complete",
            "candidateId": "repaired",
            "modelId": "us.anthropic.claude-opus-5-5",
            "sourceOrigin": {"kind": "runtime_zip", "zipSha256": self.package_sha},
            "runtimeOrigin": {
                "kind": "runtime_zip", "zipSha256": self.package_sha,
                "manifestSha256": "5" * 64, "runtimeSourceSha256": "6" * 64,
                "dependencySha256": "2" * 64, "driver": {"toolingSha256": "3" * 64},
            },
            "runtime": {"sourceSha256": "1" * 64, "dependencySha256": "2" * 64},
            "tooling": {"sourceSha256": "3" * 64, "dependencySha256": "4" * 64},
            "snapshot": snapshot,
            "cases": [copy.deepcopy(self.row)],
        }
        self.shown = {**copy.deepcopy(self.record), "cases": [copy.deepcopy(self.row)], "decision": {"verdict": "review_required"}}
        self.configuration = {
            "agentRuntimeArtifact": {"codeConfiguration": {"runtime": "PYTHON_3_13", "entryPoint": ["opentelemetry-instrument", "main.py"], "code": {"s3": {"bucket": "b", "prefix": "k", "versionId": "v"}}}},
            "environmentVariables": {
                "AGENT_CANDIDATE_ID": "repaired", "AGENT_ENDPOINT_NAME": "repaired",
                "AGENT_SOURCE_REVISION": "a" * 40, "AGENT_MODEL_ID": "us.anthropic.claude-opus-5-5",
                "AGENT_ALARM_ARN": "arn:alarm", "AGENT_ARTIFACT_SHA256": self.package_sha,
            },
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _build(self, *, rejected: bool = False, shown_override: dict[str, object] | None = None):
        record = copy.deepcopy(self.record)
        shown = copy.deepcopy(shown_override if shown_override is not None else self.shown)
        if rejected:
            record["cases"][0]["deterministic"]["findings"]["action"]["verdict"] = "fail"
            shown["cases"][0]["deterministic"]["findings"]["action"]["verdict"] = "fail"
            shown["decision"] = {"verdict": "reject", "reason": "deterministic check failed: action"}

        def run_package_experiment(**kwargs):
            directory = Path(kwargs["output_root"]) / "synthetic-experiment"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "experiment.json").write_text(json.dumps(record), encoding="utf-8")
            return directory

        def show_experiment(_directory):
            return shown

        development = types.SimpleNamespace(run_package_experiment=run_package_experiment, show_experiment=show_experiment)
        with patch.dict(sys.modules, {"development_experiment": development}):
            return self.qualify.build_qualification(
                runtime_zip=self.runtime_zip,
                suite_path=self.suite,
                evaluator_path=self.evaluator,
                output_root=self.root / "qualification",
                runtime_configuration=self.configuration,
                alarm_arn="arn:alarm",
            )

    def test_complete_manifest_rejects_each_changed_persisted_input(self):
        receipt_path, receipt = self._build()
        review = self.root / "qualification" / "review"
        self.assertEqual("review_required", receipt["status"])
        self.assertEqual(self.prompt_file_sha, receipt["source"]["sha256"])
        self.assertEqual(self.effective_prompt_sha, receipt["promptSha256"])
        self.assertNotEqual(receipt["source"]["sha256"], receipt["promptSha256"])
        self.assertEqual(self.prompt_file_sha, json.loads((review / "index.json").read_text())["promptFileSha256"])
        self.assertEqual(receipt["reviewManifestSha256"], self.qualify.verify_private_review(review)["manifestSha256"])
        candidates = [
            review / "cases" / "qualification.synthetic.case" / "index.json",
            review / "native" / "show-experiment.json",
            review / "native" / "attestation.json",
            review / "native" / "policy.json",
            review / "inputs" / "runtime-configuration.json",
            review / "inputs" / "evaluator.json",
            review / "inputs" / "suite.json",
            review / "inputs" / "bundles" / f"{self.row['bundleSha256']}.json",
            review / "experiment" / "experiment.json",
            review / "inputs" / "runtime.zip",
        ]
        for path in candidates:
            with self.subTest(path=path.relative_to(review)):
                original = path.read_bytes()
                path.write_bytes(original + b"tampered")
                with self.assertRaises(ValueError):
                    self.qualify.verify_private_review(review, manifest_sha256=receipt["reviewManifestSha256"])
                path.write_bytes(original)

    def test_known_reject_keeps_native_record_and_private_evidence(self):
        receipt_path, receipt = self._build(rejected=True)
        self.assertEqual("rejected", receipt["status"])
        self.assertEqual("reject", receipt["verdict"])
        review = self.root / "qualification" / "review"
        self.assertTrue((review / "native" / "show-experiment.json").is_file())
        self.qualify.verify_private_review(review, manifest_sha256=receipt["reviewManifestSha256"])

    def test_runtime_failure_score_downgrade_keeps_bound_incomplete_diagnostic(self):
        shown = copy.deepcopy(self.shown)
        shown["status"] = "incomplete"
        shown["readErrors"] = ["case qualification.synthetic.case score is unavailable: ValueError"]
        shown["decision"] = {"verdict": "incomplete", "reason": "authenticated experiment evidence is incomplete"}
        shown["cases"][0]["status"] = "incomplete"
        shown["cases"][0]["score"] = None

        receipt_path, receipt = self._build(shown_override=shown)

        self.assertEqual("incomplete", receipt["status"])
        self.assertEqual("incomplete", receipt["verdict"])
        self.assertEqual(self.package_sha, receipt["artifact"]["sha256"])
        self.assertEqual(self.effective_prompt_sha, receipt["promptSha256"])
        self.assertEqual(
            {
                "kind": "authenticated-native-read",
                "status": "incomplete",
                "errors": shown["readErrors"],
            },
            receipt["diagnostic"],
        )
        review = self.root / "qualification" / "review"
        rendered = json.loads((review / "native" / "show-experiment.json").read_text())
        self.assertEqual(shown["readErrors"], rendered["readErrors"])
        self.assertIsNone(rendered["cases"][0]["score"])
        self.assertEqual(receipt["reviewManifestSha256"], self.qualify.verify_private_review(review)["manifestSha256"])

    def test_pre_execution_case_without_identity_keeps_private_incomplete_diagnostic(self):
        """A native no-ID case is retained as incomplete, never admitted as a run."""

        for record_row in (self.record["cases"][0],):
            record_row["executionId"] = None
            record_row["sessionId"] = None
            record_row["traceId"] = None
            record_row.pop("promptSha256", None)
            record_row["status"] = "incomplete"
            record_row["score"] = {
                "status": "incomplete",
                "reason": "captured execution is incomplete; semantic scoring was not started",
            }
            record_row["error"] = "_DeadlockError: deadlock detected by module lock"
        self.record["status"] = "incomplete"

        shown = copy.deepcopy(self.shown)
        shown["status"] = "incomplete"
        shown["readErrors"] = ["native report execution identity is missing"]
        shown["decision"] = {
            "verdict": "incomplete",
            "reason": "authenticated experiment evidence is incomplete",
        }
        shown_row = shown["cases"][0]
        shown_row["executionId"] = None
        shown_row["sessionId"] = None
        shown_row["traceId"] = None
        shown_row.pop("promptSha256", None)
        shown_row["status"] = "incomplete"
        shown_row["score"] = None
        shown_row["error"] = self.record["cases"][0]["error"]

        _receipt_path, receipt = self._build(shown_override=shown)

        self.assertEqual(receipt["status"], "incomplete")
        self.assertEqual(receipt["verdict"], "incomplete")
        self.assertEqual(
            receipt["diagnostic"],
            {
                "kind": "authenticated-native-read",
                "status": "incomplete",
                "errors": ["native report execution identity is missing"],
            },
        )
        review = self.root / "qualification" / "review"
        self.qualify.verify_private_review(review, manifest_sha256=receipt["reviewManifestSha256"])
        rendered = json.loads((review / "cases" / "qualification.synthetic.case" / "index.json").read_text())
        self.assertNotIn("executionId", rendered["identity"])

    def test_complete_case_still_requires_authenticated_prompt_identity(self):
        shown = copy.deepcopy(self.shown)
        shown["cases"][0]["promptSha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "prompt identity"):
            self._build(shown_override=shown)

    def test_missing_score_without_authenticated_read_error_is_rejected(self):
        shown = copy.deepcopy(self.shown)
        shown["cases"][0]["score"] = None
        shown["cases"][0]["status"] = "incomplete"
        with self.assertRaises(ValueError):
            self._build(shown_override=shown)

    def test_typed_runtime_scoring_failure_keeps_negative_receipt_without_score(self):
        self.record["cases"][0]["score"] = {
            "status": "error",
            "reason": "captured execution is incomplete; semantic scoring was not started",
        }
        self.record["cases"][0]["status"] = "incomplete"
        shown = copy.deepcopy(self.shown)
        shown["status"] = "incomplete"
        shown["decision"] = {"verdict": "incomplete", "reason": "required execution or scoring result is incomplete"}
        shown["cases"][0]["status"] = "incomplete"
        shown["cases"][0]["score"] = None

        _receipt_path, receipt = self._build(shown_override=shown)

        self.assertEqual("incomplete", receipt["status"])
        self.assertEqual("incomplete", receipt["verdict"])
        self.assertIsNone(receipt["diagnostic"])

    def test_ownerless_pending_score_is_authenticated_as_interrupted(self):
        pending = {
            "status": "pending",
            "phase": "scoring",
            "executionId": "execution-1",
            "scoringAttemptId": "score-1",
            "evaluator": {"evaluatorId": "synthetic-evaluator"},
        }
        self.record["cases"][0]["score"] = pending
        self.record["cases"][0]["status"] = "running"
        shown = copy.deepcopy(self.shown)
        shown["status"] = "incomplete"
        shown["decision"] = {"verdict": "incomplete", "reason": "required execution or scoring result is incomplete"}
        shown["cases"][0]["status"] = "incomplete"
        shown["cases"][0]["score"] = {
            **pending,
            "status": "interrupted",
            "reason": "scoring process is no longer running",
        }

        tampered = copy.deepcopy(shown)
        tampered["cases"][0]["score"]["tampered"] = True
        with self.assertRaises(ValueError):
            self._build(shown_override=tampered)

        _receipt_path, receipt = self._build(shown_override=shown)

        self.assertEqual("incomplete", receipt["status"])
        self.assertEqual("incomplete", receipt["verdict"])

    def test_incomplete_read_cannot_replace_missing_score_with_unverified_value(self):
        shown = copy.deepcopy(self.shown)
        shown["status"] = "incomplete"
        shown["readErrors"] = ["case qualification.synthetic.case score is unavailable: ValueError"]
        shown["decision"] = {"verdict": "incomplete", "reason": "authenticated experiment evidence is incomplete"}
        shown["cases"][0]["status"] = "incomplete"
        shown["cases"][0]["score"] = {"status": "complete", "verdict": "pass", "tampered": True}
        with self.assertRaises(ValueError):
            self._build(shown_override=shown)

    def test_show_output_and_workspace_only_source_cannot_bypass_package_attestation(self):
        original_show = copy.deepcopy(self.shown)
        self.shown["cases"][0]["traceId"] = "foreign-trace"
        with self.assertRaises(ValueError):
            self._build()
        self.shown = original_show
        self.record["sourceOrigin"] = {"kind": "workspace", "directory": "/checkout/agent"}
        with self.assertRaises(ValueError):
            self._build()

    def test_read_only_clearance_is_private_and_safe(self):
        receipt_path, receipt = self._build()
        clearance_path = self.root / "clearance.json"
        clearance = self.qualify.verify_private_clearance(
            review_root=self.root / "qualification" / "review",
            qualification_path=receipt_path,
            current_head="a" * 40,
            clearance_output=clearance_path,
        )
        self.assertEqual("cleared", clearance["status"])
        self.assertEqual(receipt["reviewManifestSha256"], clearance["manifestSha256"])
        self.assertEqual(0o600, clearance_path.stat().st_mode & 0o777)

    def test_clearance_rejects_effective_prompt_digest_as_source_file_digest(self):
        receipt_path, receipt = self._build()
        receipt["source"]["sha256"] = receipt["promptSha256"]
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.qualify.verify_private_clearance(
                review_root=self.root / "qualification" / "review",
                qualification_path=receipt_path,
                current_head="a" * 40,
                clearance_output=self.root / "clearance-bad.json",
            )

    def test_final_browser_index_uses_final_manifest_and_case_links(self):
        receipt_path, receipt = self._build()
        html = (self.root / "qualification" / "review" / "index.html").read_text()
        self.assertIn(receipt["reviewManifestSha256"], html)
        self.assertIn("cases/qualification.synthetic.case/index.json", html)

        index = json.loads((self.root / "qualification" / "review" / "index.json").read_text())
        self.qualify._render_browser_index(
            self.root / "qualification" / "review",
            index,
            bucket="private-evidence",
            prefix="agent-evaluation/phase20/acme/42/3/" + receipt["reviewManifestSha256"],
            region="us-east-1",
        )
        absolute_html = (self.root / "qualification" / "review" / "index.html").read_text()
        self.assertIn("https://s3.console.aws.amazon.com/s3/object/private-evidence", absolute_html)
        self.assertNotIn('href="cases/', absolute_html)

    def test_retry_prefix_is_scoped_to_owner_run_attempt_and_manifest(self):
        prefix = self.qualify._review_s3_prefix(
            "agent-evaluation/phase20",
            manifest_sha256="c" * 64,
            github={"repositoryOwner": "acme", "runId": "42", "runAttempt": "3"},
        )
        self.assertEqual("agent-evaluation/phase20/acme/42/3/" + "c" * 64, prefix)

    def test_safe_handoff_renders_qualification_summary_without_private_reason(self):
        receipt_path, receipt = self._build(rejected=True)
        bucket = "private-evidence"
        prefix = f"agent-evaluation/phase20/{receipt['artifact']['sha256']}/acme/42/1/{receipt['reviewManifestSha256']}"
        receipt["privateReview"]["s3"] = {
            "bucket": bucket,
            "prefix": prefix,
            "qualificationKey": f"{prefix}/qualification.json",
            "consoleUrl": self.qualify._console_url(bucket, prefix, "us-east-1"),
        }
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        summary = self.root / "summary.md"
        output = self.root / "github-output"
        result = self.qualify._qualification_handoff(
            receipt_path,
            artifact_sha256=receipt["artifact"]["sha256"],
            expected_bucket=bucket,
            summary_output=summary,
            github_output=output,
        )
        rendered = summary.read_text(encoding="utf-8")
        self.assertIn("### Repaired agent qualification summary", rendered)
        self.assertIn("Required deterministic criterion failed: action", rendered)
        self.assertNotIn("qualification.synthetic.case", rendered)
        self.assertNotIn("deterministic check failed", rendered)
        self.assertEqual(receipt["reviewManifestSha256"], result["reviewManifestSha256"])
        self.assertIn(f"qualification_sha256={self.qualify.sha256_bytes(receipt_path.read_bytes())}", output.read_text())

    def test_safe_handoff_rejects_untrusted_private_prefix(self):
        receipt_path, receipt = self._build()
        receipt["privateReview"]["s3"] = {"bucket": "private-evidence", "prefix": "outside", "qualificationKey": "outside/qualification.json", "consoleUrl": "https://example.invalid"}
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.qualify._qualification_handoff(
                receipt_path,
                artifact_sha256=receipt["artifact"]["sha256"],
                expected_bucket="private-evidence",
                summary_output=self.root / "summary.md",
            )

    def _clear_private_fixture(self):
        receipt_path, receipt = self._build()
        bucket = "private-evidence"
        prefix = f"agent-evaluation/phase20/{receipt['artifact']['sha256']}/example/101/1/{receipt['reviewManifestSha256']}"
        qualification_key = f"{prefix}/qualification.json"
        remote = copy.deepcopy(receipt)
        remote["privateReview"]["s3"] = {
            "bucket": bucket, "prefix": prefix, "qualificationKey": qualification_key,
        }
        receipt_bytes = json.dumps(remote, sort_keys=True).encode() + b"\n"
        review = self.root / "qualification" / "review"
        index = json.loads((review / "index.json").read_text(encoding="utf-8"))
        objects = {
            (bucket, qualification_key): receipt_bytes,
            (bucket, f"{prefix}/index.json"): (review / "index.json").read_bytes(),
        }
        for name in index["contentFiles"]:
            objects[(bucket, f"{prefix}/{name}")] = (review / name).read_bytes()

        class Body:
            def __init__(self, value):
                self.value = value

            def read(self):
                return self.value

        class S3:
            def get_object(self, **request):
                return {"Body": Body(objects[(request["Bucket"], request["Key"])])}

        fake_boto3 = types.SimpleNamespace(Session=lambda **_kwargs: types.SimpleNamespace(client=lambda _name: S3()))
        args = [
            "clear-private", "--bucket", bucket, "--qualification-key", qualification_key,
            "--qualification-sha256", hashlib.sha256(receipt_bytes).hexdigest(),
            "--artifact-sha256", receipt["artifact"]["sha256"], "--repository-owner", "example",
            "--repository", "example/demo", "--run-id", "101", "--run-attempt", "1",
            "--expected-manifest", receipt["reviewManifestSha256"], "--current-head", "a" * 40,
            "--runtime-zip", str(self.runtime_zip), "--review-root", str(self.root / "fetched-review"),
            "--qualification-output", str(self.root / "fetched-qualification.json"),
            "--clearance-output", str(self.root / "clearance.json"),
        ]
        return args, objects, fake_boto3, receipt_bytes

    def test_clear_private_cli_fetches_exact_receipt_and_review(self):
        args, _objects, fake_boto3, receipt_bytes = self._clear_private_fixture()
        with patch.dict(sys.modules, {"boto3": fake_boto3}), patch.dict(os.environ, {"GITHUB_OUTPUT": str(self.root / "output")}):
            self.assertEqual(0, self.qualify.main(args))
        self.assertEqual(receipt_bytes, (self.root / "fetched-qualification.json").read_bytes())
        self.assertEqual("cleared", json.loads((self.root / "clearance.json").read_text())["status"])

    def test_clear_private_cli_rejects_altered_receipt_and_stale_head(self):
        args, objects, fake_boto3, _receipt_bytes = self._clear_private_fixture()
        key = next(key for key in objects if key[1].endswith("/qualification.json"))
        objects[key] += b"tampered"
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            self.assertEqual(2, self.qualify.main(args))
        args, _objects, fake_boto3, _receipt_bytes = self._clear_private_fixture()
        args[args.index("--repository-owner") + 1] = "attacker"
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            self.assertEqual(2, self.qualify.main(args))
        args, _objects, fake_boto3, _receipt_bytes = self._clear_private_fixture()
        args[args.index("--current-head") + 1] = "b" * 40
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            self.assertEqual(2, self.qualify.main(args))

    def test_full_qualification_and_protected_verify_cli(self):
        config_path = self.root / "runtime-config.json"
        config_path.write_text(json.dumps(self.configuration), encoding="utf-8")
        artifact_spec_path = self.root / "artifact-spec.json"
        artifact_spec_path.write_text(json.dumps({
            "bucket": "private-evidence", "key": "agent-evaluation/phase20/runtime.zip",
            "sha256": self.package_sha,
        }), encoding="utf-8")
        source_spec_path = self.root / "source-spec.json"
        source_spec_path.write_text(json.dumps({
            "bucket": "private-evidence", "key": "agent-evaluation/phase20/prompt.py",
            "sha256": self.prompt_file_sha,
            "effectivePromptSha256": self.effective_prompt_sha,
        }), encoding="utf-8")
        configuration_spec_path = self.root / "configuration-spec.json"
        configuration_spec_path.write_text(json.dumps({
            "bucket": "private-evidence", "key": "agent-evaluation/phase20/runtime-configuration.json",
            "sha256": self.qualify.sha256_json(self.configuration),
        }), encoding="utf-8")
        development = types.SimpleNamespace()
        record = copy.deepcopy(self.record)
        shown = copy.deepcopy(self.shown)

        def run_package_experiment(**kwargs):
            directory = Path(kwargs["output_root"]) / "synthetic-experiment"
            directory.mkdir(parents=True)
            (directory / "experiment.json").write_text(json.dumps(record), encoding="utf-8")
            return directory

        development.run_package_experiment = run_package_experiment
        development.show_experiment = lambda _directory: shown
        with patch.dict(sys.modules, {"development_experiment": development}):
            self.assertEqual(0, self.qualify.main([
                "--runtime-zip", str(self.runtime_zip), "--suite", str(self.suite),
                "--evaluator", str(self.evaluator), "--output-root", str(self.root / "cli"),
                "--runtime-configuration", str(config_path), "--alarm-arn", "arn:alarm",
                "--artifact-spec", str(artifact_spec_path), "--source-spec", str(source_spec_path),
                "--configuration-spec", str(configuration_spec_path),
            ]))
        receipt_path = self.root / "cli" / "repaired-qualification.json"
        receipt = json.loads(receipt_path.read_text())
        summary = json.loads((self.root / "cli" / "qualification-summary.json").read_text())
        self.assertNotIn("runtimeConfiguration", summary)
        self.assertNotIn("cases", summary)
        self.assertEqual("private-evidence", receipt["artifact"]["bucket"])
        self.assertEqual("agent-evaluation/phase20/runtime.zip", receipt["artifact"]["key"])
        self.assertEqual("private-evidence", receipt["source"]["bucket"])
        self.assertEqual("private-evidence", receipt["configuration"]["bucket"])
        self.assertEqual(receipt["reviewManifestSha256"], summary["reviewManifestSha256"])
        clearance_path = self.root / "cli-clearance.json"
        self.assertEqual(0, self.qualify.main([
            "verify-private", "--review-root", str(self.root / "cli" / "review"),
            "--qualification", str(receipt_path), "--current-head", "a" * 40,
            "--expected-manifest", receipt["reviewManifestSha256"],
            "--clearance-output", str(clearance_path),
        ]))
        self.assertEqual("cleared", json.loads(clearance_path.read_text())["status"])

    def test_private_upload_is_unversioned_conditional_and_rehashes_existing_bytes(self):
        review = self.root / "upload"
        review.mkdir()
        (review / "index.html").write_text("review", encoding="utf-8")

        class Body:
            def __init__(self, value):
                self.value = value

            def read(self):
                return self.value

        class S3:
            def __init__(self):
                self.objects = {}
                self.puts = []

            def get_object(self, **request):
                return {"Body": Body(self.objects[(request["Bucket"], request["Key"])])}

            def put_object(self, **request):
                key = (request["Bucket"], request["Key"])
                if request.get("IfNoneMatch") == "*" and key in self.objects:
                    raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
                self.puts.append(request)
                self.objects[key] = request["Body"]
                return {}

        fake_s3 = S3()
        fake_boto3 = types.SimpleNamespace(Session=lambda **_kwargs: types.SimpleNamespace(client=lambda _name: fake_s3))
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            self.qualify._upload_private_bundle(review, bucket="bucket", prefix="agent-evaluation/phase20/x", region="us-east-1")
            self.qualify._upload_private_bundle(review, bucket="bucket", prefix="agent-evaluation/phase20/x", region="us-east-1")
        self.assertEqual(1, len(fake_s3.puts))
        self.assertEqual("*", fake_s3.puts[0]["IfNoneMatch"])
        self.assertNotIn("VersionId", fake_s3.puts[0])
        fake_s3.objects[("bucket", "agent-evaluation/phase20/x/index.html")] = b"tampered"
        with patch.dict(sys.modules, {"boto3": fake_boto3}):
            with self.assertRaises(RuntimeError):
                self.qualify._upload_private_bundle(review, bucket="bucket", prefix="agent-evaluation/phase20/x", region="us-east-1")


if __name__ == "__main__":
    unittest.main()
