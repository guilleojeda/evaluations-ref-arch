"""Exercise only the public reference from an unrelated working directory."""

from __future__ import annotations

import os
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PublicReferenceCleanCopyTest(unittest.TestCase):
    def test_quickstart_names_the_required_uv_version_before_installation(self):
        project = tomllib.loads((ROOT / "ref-arch/pyproject.toml").read_text())
        version = project["tool"]["uv"]["required-version"].removeprefix("==")
        introduction, command, _ = (ROOT / "README.md").read_text().partition("uv sync")
        self.assertTrue(command)
        self.assertIn(version, introduction)

    def test_real_case_files_are_ignored_when_running_from_the_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copy(ROOT / ".gitignore", root)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            for name in ("denial-case.json", "original-trace.json", "original-score.json",
                         "my-scenario.json", "my-decision-trace.json", "strands-result.json",
                         ".work/run/evaluator.json"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")
            (root / "other.json").write_text("{}")
            visible = subprocess.check_output(
                ["git", "-c", "core.excludesFile=/dev/null", "ls-files", "--others", "--exclude-standard"],
                cwd=root, text=True,
            )
            self.assertEqual(set(visible.splitlines()), {".gitignore", "other.json"})

    def test_saved_reports_run_from_a_clean_reference_copy(self):
        reference = ROOT / "ref-arch"
        self.assertTrue(
            reference.is_dir(),
            "Phase 2 reference must be self-contained under ref-arch",
        )

        with tempfile.TemporaryDirectory(prefix="public-reference-copy-") as directory:
            temporary = Path(directory)
            checkout = temporary / "checkout"
            unrelated_cwd = temporary / "unrelated"
            unrelated_cwd.mkdir()
            copied_reference = checkout / "ref-arch"
            shutil.copytree(
                reference,
                copied_reference,
                ignore=shutil.ignore_patterns(".venv", "__pycache__", ".pytest_cache"),
            )

            project = copied_reference
            self.assertTrue(
                (project / "pyproject.toml").is_file(),
                "the public reference project must be rooted at ref-arch/pyproject.toml",
            )
            example = copied_reference / "examples" / "inventory-denial"
            scenario = example / "scenario.json"
            decision_trace = example / "decision-trace.json"
            self.assertTrue(scenario.is_file(), "the public synthetic scenario must be committed")
            self.assertTrue(decision_trace.is_file(), "the public synthetic decision trace must be committed")
            io_spec = importlib.util.spec_from_file_location(
                "public_reference_strands_denial_io",
                copied_reference / "examples" / "live-denial" / "strands_denial_io.py",
            )
            self.assertIsNotNone(io_spec)
            self.assertIsNotNone(io_spec.loader)
            input_reader = importlib.util.module_from_spec(io_spec)
            sys.modules[io_spec.name] = input_reader
            io_spec.loader.exec_module(input_reader)
            identity = input_reader.load_inputs(scenario, decision_trace)
            self.assertEqual(identity["scenarioId"], "public.synthetic.inventory-denial.v1")
            self.assertEqual(identity["traceId"], identity["scenario"]["metadata"]["source"]["trace_id"])
            command = [
                "uv",
                "run",
                "--offline",
                "--project",
                str(project),
                "--locked",
                "python",
            ]
            blocked_environment = {
                "PYTHONPATH",
                "PYTHONHOME",
                "PYTHONNOUSERSITE",
                "VIRTUAL_ENV",
            }
            environment = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith("AWS_")
                # GitHub Actions warms a job-scoped wheel cache during uv sync.
                # The copied project still installs into its own environment offline.
                and (not key.startswith("UV_") or key == "UV_CACHE_DIR")
                and key not in blocked_environment
            }
            environment.update({
                # Make any accidental AWS credential/config lookup fail closed.
                "AWS_CONFIG_FILE": "/dev/null",
                "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
                "AWS_EC2_METADATA_DISABLED": "true",
            })

            def run(script: str, *arguments: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [*command, str(example / script), *arguments],
                    cwd=unrelated_cwd,
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=False,
                )

            result = run("test_public_example.py")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Public Inventory example checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
