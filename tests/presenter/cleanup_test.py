"""Focused cleanup contracts for the portable presenter."""
from __future__ import annotations

from copy import deepcopy
import datetime as dt
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import sys
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "talk"))

from talk import presenter  # noqa: E402
import hosted_aws  # noqa: E402


ACCOUNT = presenter.EXPECTED_ACCOUNT
REGION = presenter.EXPECTED_REGION
INVENTORY_ROLE = f"arn:aws:iam::{ACCOUNT}:role/IncidentTriageDemoAppInventoryRole"
CHECKOUT_ROLE = f"arn:aws:iam::{ACCOUNT}:role/IncidentTriageDemoAppCheckoutRole"
SELECTION_ID = "00000000-0000-4000-8000-000000000001"
TRAFFIC_ID = "00000000-0000-4000-8000-000000000002"


def healthy_native(*, inventory_role: str = INVENTORY_ROLE, inventory_memory: int = 256,
                   inventory_cap: int = 16, checkout_cap: str = "unreserved",
                   selection: str = "faulty") -> dict[str, Any]:
    return {
        "account": ACCOUNT,
        "region": REGION,
        "app": {
            "inventory": {
                "alias": "42",
                "routing": {},
                "configuration": {"Role": inventory_role, "MemorySize": inventory_memory},
                "reservedConcurrency": inventory_cap,
            },
            "checkout": {
                "alias": "11",
                "routing": {},
                "configuration": {"Role": CHECKOUT_ROLE, "MemorySize": 256},
                "reservedConcurrency": checkout_cap,
            },
        },
        "alarm": {"StateValue": "OK"},
        "controller": {
            "state": {"runId": "run-1", "resetRequired": False, "unresolved": []},
            "selection": {"candidateId": selection, "endpointName": selection},
        },
    }


class NativeHealthyValidationTest(unittest.TestCase):
    def test_requires_the_complete_healthy_native_tuple(self) -> None:
        valid = presenter.validate_native_healthy(healthy_native())
        self.assertEqual(valid["controller"]["selection"]["candidateId"], "faulty")

        mutations = (
            ("inventory_role", lambda value: value["app"]["inventory"]["configuration"].update({"Role": "wrong"})),
            ("inventory_memory", lambda value: value["app"]["inventory"]["configuration"].update({"MemorySize": 512})),
            ("inventory_cap", lambda value: value["app"]["inventory"].update({"reservedConcurrency": 32})),
            ("checkout_cap", lambda value: value["app"]["checkout"].update({"reservedConcurrency": 16})),
            ("alarm", lambda value: value["alarm"].update({"StateValue": "ALARM"})),
            ("run", lambda value: value["controller"]["state"].pop("runId")),
            ("selection", lambda value: value["controller"]["selection"].update({"endpointName": "repaired"})),
        )
        for name, mutate in mutations:
            with self.subTest(name=name):
                candidate = deepcopy(healthy_native())
                mutate(candidate)
                with self.assertRaises(presenter.PresenterError):
                    presenter.validate_native_healthy(candidate)


class CleanupController:
    def __init__(self, *, traffic_id: str | None = None, unhealthy_native: bool = False) -> None:
        self.traffic_id = traffic_id
        self.unhealthy_native = unhealthy_native
        self.puts: list[tuple[str, Mapping[str, Any]]] = []
        self.actions: dict[str, dict[str, Any]] = {
            SELECTION_ID: {
                "id": SELECTION_ID, "kind": "select_agent", "status": "completed",
                "agentSelection": {"candidateId": "faulty", "endpointName": "faulty"},
            },
        }
        if traffic_id:
            self.actions[traffic_id] = {
                "id": traffic_id, "kind": "traffic", "status": "running",
            }

    def get(self, path: str, **_: Any) -> dict[str, Any]:
        if path == "/api/state":
            traffic = None
            if self.traffic_id:
                traffic = {
                    "id": self.traffic_id,
                    "kind": "traffic",
                    "status": "running" if not self.puts else "stopped",
                    "stopRequested": bool(self.puts),
                }
            state = {
                "runId": "run-1", "resetRequired": False, "unresolved": [],
                "currentAction": traffic,
                "currentConfigurationAction": {
                    "id": SELECTION_ID, "kind": "select_agent", "status": "completed",
                },
            }
            return {"status": 200, "body": state}
        if path == "/api/alarm":
            return {"status": 200, "body": {"selectedAgent": {"candidateId": "faulty"}}}
        action_id = path.rsplit("/", 1)[-1]
        action = dict(self.actions[action_id])
        if action_id == self.traffic_id and self.puts:
            action["status"] = "stopped"
        return {"status": 200, "body": {"action": action}}

    def put(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        action_id = path.rsplit("/", 1)[-1]
        self.puts.append((action_id, dict(body)))
        action = {"id": action_id, "kind": body["kind"], "status": "completed"}
        if body["kind"] == "recover":
            action["finishedAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
        if body["kind"] == "select_agent":
            action["agentSelection"] = {"candidateId": "faulty", "endpointName": "faulty"}
        self.actions[action_id] = action
        return {"status": 202, "body": {"action": action}}


class CleanupFlowTest(unittest.TestCase):
    def _run_cleanup(self, controller: CleanupController, native_values: list[dict[str, Any]]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="presenter-cleanup ") as directory:
            session = Path(directory) / "session"
            args = presenter.parser().parse_args(["cleanup", "--session", str(session)])
            app = object()
            state = {
                "schema": presenter.SESSION_SCHEMA,
                "sessionPath": str(session.resolve()),
                "checkoutPath": str(ROOT),
                "checkoutRevision": presenter.checkout_revision(ROOT),
                "operations": {"selectFaulty": {"actionId": SELECTION_ID, "body": {"kind": "select_agent", "candidateId": "faulty"}, "putCount": 1}},
            }
            native_iter = iter(native_values)

            def reader(**_: Any) -> Mapping[str, Any]:
                return next(native_iter)

            def alarm_reader(*_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
                now = dt.datetime.now(dt.timezone.utc)
                bucket = now.replace(second=0, microsecond=0)
                return {
                    "StateValue": "OK",
                    "StateTransitionedTimestamp": now.isoformat(),
                    "StateReasonData": json.dumps({
                        "period": 60,
                        "evaluatedDatapoints": [{"timestamp": bucket.isoformat(), "value": 0}],
                    }),
                }

            inputs = {
                "account": ACCOUNT, "region": REGION,
                "publications": {
                    "faulty": {"candidateId": "faulty", "endpointName": "faulty", "status": "reference", "runtimeVersion": "42"},
                    "repaired": {"candidateId": "repaired", "endpointName": "repaired", "status": "published", "runtimeVersion": "51"},
                },
                "controllerTransport": controller, "appTransport": app,
                "native": native_values[0], "nativeReader": reader,
                "alarmReader": alarm_reader,
            }
            state["publications"] = inputs["publications"]
            observation = {
                "raw": {
                    "state": {"runId": "run-1", "resetRequired": False, "unresolved": []},
                    "alarmBody": {"selectedAgent": {"candidateId": "faulty"}},
                    "products": {"products": [{"sku": "demo-widget", "availableQuantity": 998, "productVersion": "p"}]},
                },
                "state": {"runId": "run-1", "resetRequired": False, "unresolved": []},
                "products": {"products": [{"sku": "demo-widget", "availableQuantity": 998, "productVersion": "p"}]},
            }
            with patch.object(presenter, "_load_session", return_value=state), \
                 patch.object(presenter, "resolve_hosted_inputs", return_value=inputs), \
                 patch.object(presenter, "build_transports", return_value=(controller, app)), \
                 patch.object(presenter.hosted, "collect_observation", return_value=observation), \
                 patch.object(presenter.hosted, "validate_settled_business"), \
                 patch.object(presenter.hosted, "validate_selection"), \
                 patch.object(presenter, "_restore_session_prompt", return_value={"status": "preserved"}):
                return presenter._cleanup(args, ROOT, session)

    def test_cleanup_stops_exact_active_traffic_without_reset_or_checkout(self) -> None:
        controller = CleanupController(traffic_id=TRAFFIC_ID)
        result = self._run_cleanup(controller, [healthy_native(), healthy_native()])
        self.assertEqual(result["status"], "cleaned")
        self.assertEqual(
            [body for _, body in controller.puts],
            [{"kind": "stop", "targetActionId": TRAFFIC_ID}],
        )

    def test_cleanup_recovers_from_fresh_native_role_drift(self) -> None:
        controller = CleanupController()
        result = self._run_cleanup(
            controller,
            [healthy_native(inventory_role="arn:aws:iam::027224425948:role/IncidentTriageDemoAppInventoryDeniedRole"), healthy_native()],
        )
        self.assertEqual(result["status"], "cleaned")
        self.assertEqual([body["kind"] for _, body in controller.puts], ["recover"])


class CleanupAlarmSettlementTest(unittest.TestCase):
    @staticmethod
    def _alarm(*, transition: dt.datetime, bucket: dt.datetime) -> dict[str, Any]:
        return {
            "StateValue": "OK",
            "StateTransitionedTimestamp": transition.isoformat(),
            "StateReasonData": json.dumps({
                "period": 60,
                "evaluatedDatapoints": [{"timestamp": bucket.isoformat(), "value": 0}],
            }),
        }

    @staticmethod
    def _metric(*points: tuple[dt.datetime, int, float]) -> dict[str, Any]:
        return {
            "Period": 60,
            "Datapoints": [
                {"Timestamp": timestamp.isoformat(), "SampleCount": samples, "Sum": errors}
                for timestamp, samples, errors in points
            ],
        }

    def test_stale_old_ok_cannot_pass_and_cutoff_survives_restart(self) -> None:
        hosted = presenter.hosted
        now = dt.datetime.now(dt.timezone.utc)
        boundary = (now - dt.timedelta(minutes=3)).replace(second=0, microsecond=0)
        journal = {
            "recoverActionId": SELECTION_ID,
            "eligibleAfter": boundary.isoformat(),
            "status": "pending",
            "deadlineAt": (now - dt.timedelta(seconds=1)).isoformat(),
        }
        stale = self._alarm(
            transition=boundary - dt.timedelta(minutes=1),
            bucket=boundary - dt.timedelta(minutes=1),
        )
        with tempfile.TemporaryDirectory(prefix="cleanup alarm ") as directory:
            path = Path(directory) / "cleanup-alarm.json"
            hosted.write_private(path, journal)
            with self.assertRaises(hosted.CatalogRecoveryCutoff):
                hosted.settle_cleanup_alarm(Path(directory), None, object(), lambda _timeout: stale, 30)
            first = hosted.load_json(path, "cleanup alarm journal")
            with self.assertRaises(hosted.CatalogRecoveryCutoff):
                hosted.settle_cleanup_alarm(Path(directory), None, object(), lambda _timeout: stale, 30)
            second = hosted.load_json(path, "cleanup alarm journal")
            self.assertEqual(first["eligibleAfter"], journal["eligibleAfter"])
            self.assertEqual(first["deadlineAt"], journal["deadlineAt"])
            self.assertEqual(second["eligibleAfter"], first["eligibleAfter"])
            self.assertEqual(second["deadlineAt"], first["deadlineAt"])

    def test_future_healthy_point_after_recover_boundary_passes(self) -> None:
        hosted = presenter.hosted
        now = dt.datetime.now(dt.timezone.utc)
        boundary = (now - dt.timedelta(minutes=2)).replace(second=0, microsecond=0)
        bucket = now.replace(second=0, microsecond=0)
        alarm = self._alarm(transition=now, bucket=bucket)
        journal = {
            "recoverActionId": SELECTION_ID,
            "eligibleAfter": boundary.isoformat(),
            "status": "pending",
            "deadlineAt": (now + dt.timedelta(seconds=30)).isoformat(),
        }
        with tempfile.TemporaryDirectory(prefix="cleanup alarm ") as directory:
            path = Path(directory) / "cleanup-alarm.json"
            hosted.write_private(path, journal)
            result = hosted.settle_cleanup_alarm(
                Path(directory), None, object(), lambda _timeout: alarm, 30
            )
            self.assertEqual(result["StateValue"], "OK")
            saved = hosted.load_json(path, "cleanup alarm journal")
            self.assertEqual(saved["status"], "verified")
            self.assertEqual(saved["evaluatedBucket"], bucket.isoformat())

    def test_stale_ok_transition_uses_latest_completed_metric_bucket(self) -> None:
        hosted = presenter.hosted
        now = dt.datetime.now(dt.timezone.utc)
        boundary = (now - dt.timedelta(minutes=3)).replace(second=0, microsecond=0)
        bucket = (now - dt.timedelta(minutes=1)).replace(second=0, microsecond=0)
        alarm = self._alarm(
            transition=boundary - dt.timedelta(minutes=1),
            bucket=boundary - dt.timedelta(minutes=1),
        )
        metric = self._metric((bucket, 2, 0.0))
        journal = {
            "recoverActionId": SELECTION_ID,
            "eligibleAfter": boundary.isoformat(),
            "status": "pending",
            "deadlineAt": (now + dt.timedelta(seconds=30)).isoformat(),
        }
        calls: list[tuple[Mapping[str, Any], dt.datetime, float]] = []
        with tempfile.TemporaryDirectory(prefix="cleanup alarm ") as directory:
            path = Path(directory) / "cleanup-alarm.json"
            hosted.write_private(path, journal)
            result = hosted.settle_cleanup_alarm(
                Path(directory), None, object(), lambda _timeout: alarm, 30,
                lambda observed, start, timeout: calls.append((observed, start, timeout)) or metric,
            )
            self.assertEqual(result["StateReasonData"], alarm["StateReasonData"])
            self.assertEqual(len(calls), 1)
            self.assertIs(calls[0][0], alarm)
            self.assertEqual(calls[0][1], boundary)
            self.assertLessEqual(calls[0][2], 30)
            saved = hosted.load_json(path, "cleanup alarm journal")
            self.assertEqual(saved["status"], "verified")
            self.assertEqual(saved["evaluatedBucket"], bucket.isoformat())

    def test_metric_fallback_after_cutoff_rejects_newer_errors(self) -> None:
        hosted = presenter.hosted
        now = dt.datetime.now(dt.timezone.utc)
        boundary = (now - dt.timedelta(minutes=3)).replace(second=0, microsecond=0)
        zero_bucket = (now - dt.timedelta(minutes=2)).replace(second=0, microsecond=0)
        error_bucket = (now - dt.timedelta(minutes=1)).replace(second=0, microsecond=0)
        alarm = self._alarm(
            transition=boundary - dt.timedelta(minutes=1),
            bucket=boundary - dt.timedelta(minutes=1),
        )
        metric = self._metric((zero_bucket, 2, 0.0), (error_bucket, 1, 1.0))
        journal = {
            "recoverActionId": SELECTION_ID,
            "eligibleAfter": boundary.isoformat(),
            "status": "pending",
            "deadlineAt": (now - dt.timedelta(seconds=1)).isoformat(),
        }
        calls: list[float] = []
        with tempfile.TemporaryDirectory(prefix="cleanup alarm ") as directory:
            path = Path(directory) / "cleanup-alarm.json"
            hosted.write_private(path, journal)
            with self.assertRaises(hosted.CatalogRecoveryCutoff):
                hosted.settle_cleanup_alarm(
                    Path(directory), None, object(), lambda _timeout: alarm, 30,
                    lambda _observed, _start, timeout: calls.append(timeout) or metric,
                )
            self.assertEqual(calls, [5.0])
            saved = hosted.load_json(path, "cleanup alarm journal")
            self.assertEqual(saved["deadlineAt"], journal["deadlineAt"])
            self.assertEqual(saved["status"], "pending")


class HostedAwsMetricReadTest(unittest.TestCase):
    class _CloudWatch:
        def __init__(self) -> None:
            self.request: dict[str, Any] | None = None

        def get_metric_statistics(self, **kwargs: Any) -> dict[str, Any]:
            self.request = kwargs
            return {"Datapoints": []}

    class _Session:
        def __init__(self, cloudwatch: "HostedAwsMetricReadTest._CloudWatch") -> None:
            self.cloudwatch = cloudwatch
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def client(self, service: str, **kwargs: Any) -> "HostedAwsMetricReadTest._CloudWatch":
            self.calls.append((service, kwargs))
            return self.cloudwatch

    def test_metric_statistics_uses_alarm_metric_and_bounded_client(self) -> None:
        cloudwatch = self._CloudWatch()
        session = self._Session(cloudwatch)
        boundary = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=2)
        alarm = {
            "Namespace": "AWS/ApiGateway",
            "MetricName": "5xx",
            "Dimensions": [
                {"Name": "ApiId", "Value": "api-123"},
                {"Name": "Stage", "Value": "$default"},
            ],
            "Period": 60,
        }
        result = hosted_aws.AwsReadOnlyBoundary(session=session).metric_statistics(
            alarm, boundary, timeout_seconds=2
        )
        self.assertEqual(result["Namespace"], alarm["Namespace"])
        self.assertEqual(result["MetricName"], alarm["MetricName"])
        self.assertEqual(result["Dimensions"], alarm["Dimensions"])
        self.assertEqual(result["Period"], 60)
        self.assertIsNotNone(cloudwatch.request)
        assert cloudwatch.request is not None
        self.assertEqual(cloudwatch.request["Namespace"], alarm["Namespace"])
        self.assertEqual(cloudwatch.request["MetricName"], alarm["MetricName"])
        self.assertEqual(cloudwatch.request["Dimensions"], alarm["Dimensions"])
        self.assertEqual(cloudwatch.request["Period"], 60)
        self.assertEqual(cloudwatch.request["Statistics"], ["Sum", "SampleCount"])
        self.assertEqual(session.calls[-1][0], "cloudwatch")
        self.assertIsNotNone(session.calls[-1][1].get("config"))


if __name__ == "__main__":
    unittest.main()
