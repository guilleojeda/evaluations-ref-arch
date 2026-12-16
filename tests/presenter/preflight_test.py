"""Reject a resumed performance whose checkout or hosted witness has changed."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
from typing import Any, Mapping
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "talk"))

from talk import presenter  # noqa: E402


REVISION = "a" * 40
RESET_ID = "00000000-0000-4000-8000-000000000001"
READINESS_ID = "00000000-0000-4000-8000-000000000002"
SELECTION_ID = "00000000-0000-4000-8000-000000000003"


class ReadOnlyTransport(presenter.hosted.HttpTransport):
    """Serve HTTP-shaped fixtures and fail immediately on any attempted write."""

    def __init__(self) -> None:
        self.responses: dict[str, dict[str, Any]] = {}
        self.reads: list[str] = []
        self.puts: list[tuple[str, dict[str, Any]]] = []

    def get(self, path: str, **_kwargs: Any) -> dict[str, Any]:
        self.reads.append(path)
        if path not in self.responses:
            raise AssertionError(f"unexpected HTTP read: {path}")
        return {"status": 200, "body": deepcopy(self.responses[path])}

    def put(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        self.puts.append((path, dict(body)))
        raise AssertionError(f"rejected/resumed preparation must not PUT {body['kind']}")


class PreparedPerformance:
    """One completed Reset and Readiness, including independent native reads."""

    def __init__(self, session: Path) -> None:
        session = session.resolve()
        self.session = session
        self.controller = ReadOnlyTransport()
        self.app = ReadOnlyTransport()
        self.publications = {
            candidate: {
                "candidateId": candidate,
                "endpointName": candidate,
                "status": "reference" if candidate == "faulty" else "published",
                "endpointArn": f"arn:aws:bedrock-agentcore:us-east-1:027224425948:runtime/example/runtime-endpoint/{candidate}",
                "runtimeArn": "arn:aws:bedrock-agentcore:us-east-1:027224425948:runtime/example",
                "runtimeVersion": version,
                "artifactSha256": "b" * 64,
                "artifactVersionId": f"{candidate}-object-version",
                "sourceRevision": REVISION,
                "promptSha256": "c" * 64,
                "modelId": presenter.MODEL_ID,
            }
            for candidate, version in (("faulty", "37"), ("repaired", "51"))
        }
        selected = deepcopy(self.publications["faulty"])
        reset = self._verification("reset", RESET_ID, 1000)
        reset["reset"] = {
            "phase": "verified", "runId": "prepared-run",
            "productVersion": "prepared-product", "seedQuantity": 1000,
        }
        readiness = self._verification("readiness", READINESS_ID, 999)
        selection = {
            "id": SELECTION_ID, "kind": "select_agent", "status": "completed",
            "agentSelection": selected,
        }
        for action in (reset, readiness, selection):
            self.controller.responses[f"/api/actions/{action['id']}"] = {"action": action}
        self.state = {
            "runId": "prepared-run", "resetRequired": False, "unresolved": [],
            "currentAction": readiness, "currentConfigurationAction": selection,
            "selectedAgent": selected, "latestStock": 998,
        }
        self.product = {
            "sku": "demo-widget", "productVersion": "prepared-product",
            "availableQuantity": 998,
        }
        self.alarm = {
            "state": "OK", "actionsEnabled": True,
            "observedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        self.controller.responses.update({
            "/api/state": self.state,
            "/api/alarm": {
                "alarm": self.alarm, "selectedAgent": selected,
                "agentEndpoint": {"state": "ready", "liveVersion": "37"},
            },
            "/api/investigations": {"runs": []},
        })
        self.app.responses["/api/products"] = {"products": [self.product]}
        self.native = {
            "account": presenter.EXPECTED_ACCOUNT,
            "region": presenter.EXPECTED_REGION,
            "controller": {"state": {"runId": "prepared-run"}},
            "business": {
                "inventory": deepcopy(self.product),
                "orders": [deepcopy(action["baseline"]["receipt"]) for action in (reset, readiness)],
            },
        }
        operations = {
            "reset": {
                "actionId": RESET_ID, "putCount": 1,
                "body": {"kind": "reset", "confirmQuiet": True, "confirmReset": True, "confirmCheckoutClosed": True},
            },
            "readiness": {"actionId": READINESS_ID, "putCount": 1, "body": {"kind": "readiness", "confirmQuiet": True}},
            "selectFaulty": {"actionId": SELECTION_ID, "putCount": 1, "body": {"kind": "select_agent", "candidateId": "faulty"}},
        }
        self.record = {
            "schema": presenter.hosted.SCHEMA, "sessionId": session.name,
            "status": "prepared", "operations": operations,
        }
        self.metadata = {
            "schema": presenter.SESSION_SCHEMA, "sessionPath": str(session),
            "checkoutPath": str(ROOT), "checkoutRevision": REVISION,
            "account": presenter.EXPECTED_ACCOUNT, "region": presenter.EXPECTED_REGION,
            "status": "prepared", "publications": deepcopy(self.publications),
            "promptArm": {"status": "armed"}, "operations": operations,
        }
        self.save()

    @staticmethod
    def _verification(kind: str, action_id: str, before: int) -> dict[str, Any]:
        receipt = {
            "checkoutId": f"{kind}-checkout", "sku": "demo-widget", "quantity": 1,
            "productVersion": "prepared-product", "status": "placed",
        }
        return {
            "id": action_id, "kind": kind, "status": "completed",
            "baseline": {**receipt, "receipt": receipt, "stockBefore": before, "stockAfter": before - 1},
            "requests": [{"kind": "checkout", "statusCode": 201}, {"kind": "order_status", "statusCode": 200}],
        }

    def save(self) -> None:
        self.session.mkdir()
        presenter.hosted.write_private(self.session / presenter.SESSION_FILE, self.metadata)
        presenter.hosted.write_private(self.session / presenter.hosted.STATE_FILE, self.record)

    def inputs(self) -> dict[str, Any]:
        return {
            "account": presenter.EXPECTED_ACCOUNT, "region": presenter.EXPECTED_REGION,
            "controllerOrigin": "https://controller.invalid", "appOrigin": "https://app.invalid",
            "controllerTransport": self.controller, "appTransport": self.app,
            "publications": self.publications, "native": self.native,
            "nativeReader": lambda: deepcopy(self.native),
            "alarmReader": lambda *_args: {"StateValue": "OK"},
            "prepareRecovery": lambda _destination: {},
        }


class PresenterPreflightTest(unittest.TestCase):
    def invoke(self, performance: PreparedPerformance, verb: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(presenter, "checkout_revision", return_value=REVISION), \
             patch.object(presenter, "resolve_hosted_inputs", return_value=performance.inputs()), \
             redirect_stdout(output), redirect_stderr(errors):
            status = presenter.main([verb, "--session", str(performance.session)])
        self.assertEqual(performance.controller.puts, [])
        self.assertEqual(performance.app.puts, [])
        return status, output.getvalue(), errors.getvalue()

    def test_matching_prepared_witness_is_reused_without_any_put(self) -> None:
        for verb in ("prepare", "status"):
            with self.subTest(verb=verb), tempfile.TemporaryDirectory() as temporary:
                performance = PreparedPerformance(Path(temporary) / "session")
                status, output, errors = self.invoke(performance, verb)
                self.assertEqual(status, 0, errors)
                self.assertEqual(json.loads(output)["status"], "reused" if verb == "prepare" else "prepared")
                self.assertIn(f"/api/actions/{RESET_ID}", performance.controller.reads)
                self.assertIn("/api/products", performance.app.reads)

    def test_wrong_checkout_revision_rejects_before_hosted_access(self) -> None:
        for verb in ("prepare", "status", "cleanup"):
            with self.subTest(verb=verb), tempfile.TemporaryDirectory() as temporary:
                performance = PreparedPerformance(Path(temporary) / "session")
                metadata = performance.session / presenter.SESSION_FILE
                saved = {**performance.metadata, "checkoutRevision": "d" * 40}
                presenter.hosted.write_private(metadata, saved)
                before = metadata.read_bytes()
                with patch.object(presenter, "resolve_hosted_inputs", side_effect=AssertionError("revision rejection must precede AWS")):
                    errors = io.StringIO()
                    with patch.object(presenter, "checkout_revision", return_value=REVISION), redirect_stderr(errors):
                        status = presenter.main([verb, "--session", str(performance.session)])
                self.assertEqual(status, 2)
                self.assertIn("checkout revision differs", errors.getvalue())
                self.assertEqual(metadata.read_bytes(), before)
                self.assertEqual(performance.controller.reads, [])
                self.assertEqual(performance.controller.puts, [])
                self.assertEqual(performance.app.puts, [])

    def test_changed_serving_publication_rejects_without_any_put(self) -> None:
        for verb in ("prepare", "status", "cleanup"):
            for candidate in ("faulty", "repaired"):
                for field, value in (("runtimeVersion", "99"), ("artifactSha256", "e" * 64), ("promptSha256", "f" * 64)):
                    with self.subTest(verb=verb, candidate=candidate, field=field), tempfile.TemporaryDirectory() as temporary:
                        performance = PreparedPerformance(Path(temporary) / "session")
                        performance.publications[candidate][field] = value
                        status, _output, errors = self.invoke(performance, verb)
                        self.assertEqual(status, 2)
                        self.assertIn(f"saved {candidate} publication differs", errors)
                        self.assertEqual(performance.controller.reads, [])

    def test_stale_or_superseded_preparation_rejects_without_any_put(self) -> None:
        mutations = {
            "new_epoch": lambda p: p.state.update(runId="another-run"),
            "superseded_readiness": lambda p: p.state.update(currentAction={"id": "later-readiness", "kind": "readiness", "status": "completed"}),
            "changed_product": lambda p: p.product.update(productVersion="another-product"),
            "changed_stock": lambda p: p.product.update(availableQuantity=997),
            "stale_native_epoch": lambda p: p.native["controller"]["state"].update(runId="previous-run"),
            "stale_native_order": lambda p: p.native["business"]["orders"][0].update(productVersion="previous-product"),
            "stale_alarm": lambda p: p.alarm.update(observedAt=(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat()),
        }
        for verb in ("prepare", "status"):
            for name, mutate in mutations.items():
                with self.subTest(verb=verb, drift=name), tempfile.TemporaryDirectory() as temporary:
                    performance = PreparedPerformance(Path(temporary) / "session")
                    record = performance.session / presenter.hosted.STATE_FILE
                    before = record.read_bytes()
                    mutate(performance)
                    status, _output, errors = self.invoke(performance, verb)
                    self.assertEqual(status, 2)
                    self.assertRegex(errors, r"different run|moved beyond|do not match Readiness|differ from the two preparation receipts|not fresh")
                    self.assertEqual(record.read_bytes(), before)
                    self.assertIn(f"/api/actions/{RESET_ID}", performance.controller.reads)


if __name__ == "__main__":
    unittest.main()
