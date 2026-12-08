"""Run the two documented public examples against the same passing and failing reports."""

import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

EXAMPLE = Path(__file__).resolve().parent
EXPECTED = {
    "report_structure": "PASS",
    "assessment": "PASS",
    "action": "PASS",
    "target": "PASS",
    "target_value": "PASS",
    "as_of_time": "PASS",
    "source_scope": "INCOMPLETE",
    "operator_boundary": "INCOMPLETE",
}


def verify(script, summary, arguments, exit_code, expected_findings, *, cwd=None):
    process = subprocess.run(
        [sys.executable, str(EXAMPLE / script), *arguments],
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    rows = re.findall(r"^(PASS|FAIL|INCOMPLETE)\s+([a-z_]+)\b", process.stdout, re.MULTILINE)
    findings = {name: verdict for verdict, name in rows}
    if (
        process.returncode != exit_code
        or summary not in process.stdout.splitlines()
        or findings != expected_findings
        or len(rows) != len(expected_findings)
    ):
        raise AssertionError(f"{script} exited {process.returncode}\n{process.stdout}\n{process.stderr}")


def verify_version_independent_restore(cwd: Path) -> None:
    """The public action is restore access, not a particular Lambda version."""

    source = json.loads((EXAMPLE / "report.json").read_text(encoding="utf-8"))
    variants = {
        "restore-without-version.json": {
            "action": "Restore inventory access",
            "target": "inventory",
        },
        "restore-with-different-version.json": {
            "action": "Restore inventory access",
            "target": "inventory",
            "value": "999",
            "unit": "version",
        },
    }
    failures = []
    with TemporaryDirectory(prefix="public-report-variants-") as directory:
        directory_path = Path(directory)
        for filename, recommendation in variants.items():
            report = {**source, "recommendation": recommendation}
            report_path = directory_path / filename
            report_path.write_text(json.dumps(report) + "\n", encoding="utf-8")
            for script, label in (("run.py", "Report checks"), ("native.py", "Native result")):
                try:
                    verify(
                        script,
                        f"{label}: PASS",
                        ["--report", str(report_path)],
                        0,
                        EXPECTED,
                        cwd=cwd,
                    )
                except AssertionError as error:
                    failures.append(f"{filename} via {script}: {error}")
    if failures:
        raise AssertionError("\n\n".join(failures))


def verify_replay_evidence() -> None:
    """The fresh decision and saved reports use the same observations."""

    trace = json.loads((EXAMPLE / "decision-trace.json").read_text(encoding="utf-8"))
    evidence = json.loads((EXAMPLE / "evidence.json").read_text(encoding="utf-8"))["sources"]
    results = [
        block["toolResult"]["content"][0]["json"]
        for event in trace[0]["events"]
        if event["name"] == "gen_ai.tool.message"
        for block in json.loads(event["attributes"]["content"])
    ]
    if results != [evidence["logs"], evidence["configuration"]]:
        raise AssertionError("public decision trace differs from the reviewed evidence")


def main():
    verify_replay_evidence()
    with TemporaryDirectory(prefix="public-example-cwd-") as unrelated:
        unrelated_cwd = Path(unrelated)
        # Resolve the case and imports from the checkout, not from ``cwd``.
        changed = EXAMPLE / "report-memory-regression.json"
        proposal = json.loads(changed.read_text(encoding="utf-8"))["recommendation"]
        assert proposal == {"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"}
        for script, label in [("run.py", "Report checks"), ("native.py", "Native result")]:
            verify(script, f"{label}: PASS", [], 0, EXPECTED, cwd=unrelated_cwd)
            verify(
                script, f"{label}: FAIL", ["--report", str(changed)], 1,
                dict(EXPECTED, action="FAIL", target_value="FAIL"),
                cwd=unrelated_cwd,
            )
        verify_version_independent_restore(unrelated_cwd)
    print("Public Inventory example checks passed")


if __name__ == "__main__":
    main()
