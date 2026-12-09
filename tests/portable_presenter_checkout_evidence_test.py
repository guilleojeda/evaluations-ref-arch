"""Offline deadline checks for the one post-512 MB checkout evidence probe."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import redirect_stderr
import importlib.util
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "talk" / "scripts" / "checkout-evidence.py"


DRIVER = textwrap.dedent(
    """
    import importlib.util
    import sys
    import time
    from datetime import datetime, timezone

    source = sys.argv[1]
    mode = sys.argv[2]
    spec = importlib.util.spec_from_file_location("offline_checkout_evidence", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.CHECKOUT_PROBE_SECONDS = 0.2

    if mode == "boundary":
        def stalled_boundary():
            time.sleep(15)
        module.build_boundary = stalled_boundary
    else:
        class Controller:
            def get(self, path):
                now = datetime.now(timezone.utc).isoformat()
                return {"status": 200, "body": {"runId": "run-1", "resetRequired": False,
                    "currentConfigurationAction": {
                        "id": "memory-action-1", "kind": "increase_memory", "status": "completed",
                        "configurationOutcome": "applied", "inventorySwitch": {
                            "target": {"version": "512-denied", "memoryMb": 512, "access": "denied"},
                            "after": {"functionVersion": "512-denied", "observedAt": now},
                        },
                    }}}

        class Logs:
            def filter_log_events(self, **kwargs):
                time.sleep(15)
                return {"events": []}

        class Boundary:
            def transports(self, timeout=5):
                return Controller(), None
            def client(self, service):
                return Logs()

        module.build_boundary = lambda: Boundary()

    sys.argv = [source, "--request-id", "checkout-request-1", "--memory-action", "memory-action-1"]
    raise SystemExit(module.main())
    """
)


class CheckoutEvidenceDeadlineTest(unittest.TestCase):
    def run_stalled_probe(self, mode: str) -> subprocess.CompletedProcess[str]:
        environment = {
            **os.environ,
            "AWS_EC2_METADATA_DISABLED": "true",
            "PYTHONPATH": str(ROOT / "talk"),
        }
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-c", DRIVER, str(SCRIPT), mode],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        self.assertLess(time.monotonic() - started, 2.5)
        return result

    def test_deadline_covers_boundary_preflight_stall(self) -> None:
        result = self.run_stalled_probe("boundary")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Request evidence is incomplete", result.stderr)
        self.assertIn("Mark the cue PENDING", result.stderr)
        self.assertIn("No recording is available", result.stderr)

    def test_deadline_covers_cloudwatch_worker_stall(self) -> None:
        result = self.run_stalled_probe("logs")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Request evidence is incomplete", result.stderr)
        self.assertIn("Mark the cue PENDING", result.stderr)
        self.assertIn("No recording is available", result.stderr)

    def test_expired_deadline_after_worker_results_skips_final_configuration_read(self) -> None:
        spec = importlib.util.spec_from_file_location("offline_checkout_evidence_probe", SCRIPT)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        class Controller:
            def __init__(self) -> None:
                self.reads = 0

            def get(self, _path: str) -> dict[str, object]:
                self.reads += 1
                now = datetime.now(timezone.utc).isoformat()
                return {"status": 200, "body": {"runId": "run-1", "resetRequired": False,
                    "currentConfigurationAction": {
                        "id": "memory-action-1", "kind": "increase_memory", "status": "completed",
                        "configurationOutcome": "applied", "inventorySwitch": {
                            "target": {"version": "512-denied", "memoryMb": 512, "access": "denied"},
                            "after": {"functionVersion": "512-denied", "observedAt": now},
                        },
                    }}}

        class Boundary:
            def __init__(self, controller: Controller) -> None:
                self.controller = controller

            def transports(self, timeout=5):
                return self.controller, None

            def client(self, _service: str):
                return object()

        controller = Controller()
        module.build_boundary = lambda: Boundary(controller)
        module.matching_log = lambda *_args, **_kwargs: 123

        class Clock:
            def __init__(self) -> None:
                self.values = iter((0.0, 2.0))

            def monotonic(self) -> float:
                return next(self.values)

        module.time = Clock()
        stderr = StringIO()
        with redirect_stderr(stderr):
            result = module.probe("checkout-request-1", "memory-action-1", deadline=1.0)
        self.assertEqual(result, 2)
        self.assertIn("Mark the cue PENDING", stderr.getvalue())
        self.assertIn("No recording is available", stderr.getvalue())
        self.assertEqual(controller.reads, 1)


if __name__ == "__main__":
    unittest.main()
