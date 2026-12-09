"""Acceptance checks for the presenter terminal and interrupted hosted operations."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any, Mapping
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "talk"))


class RecoveryClock:
    """Aware virtual clock for bounded catalog-recovery tests."""

    def __init__(self, value: str = "2026-11-21T16:21:00.920Z") -> None:
        self.current = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        self.sleeps: list[float] = []

    def now(self) -> dt.datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += dt.timedelta(seconds=max(seconds, 0.001))


def native_alarm(state: str, transitioned: str, *, evaluated: str | None = None) -> dict[str, Any]:
    """Shape returned by the read-only CloudWatch DescribeAlarms seam."""
    bucket = evaluated or transitioned
    return {
        "AlarmName": "IncidentTriageDemoAppStage5xx",
        "StateValue": state,
        "StateTransitionedTimestamp": transitioned,
        "StateUpdatedTimestamp": transitioned,
        "ActionsEnabled": True,
        "StateReasonData": json.dumps({
            "period": 60,
            "threshold": 1,
            "evaluatedDatapoints": [{"timestamp": bucket, "value": 0.0 if state == "OK" else 1.0}],
        }),
    }


class TimedAlarm:
    """Return the recorded old-OK -> ALARM -> new-OK progression."""

    def __init__(self, clock: RecoveryClock) -> None:
        self.clock = clock
        self.calls: list[float] = []

    def __call__(self, timeout_seconds: float) -> Mapping[str, Any]:
        self.calls.append(timeout_seconds)
        current = self.clock.now()
        alarm_at = dt.datetime.fromisoformat("2026-11-21T16:22:00+00:00")
        ok_at = dt.datetime.fromisoformat("2026-11-21T16:24:00+00:00")
        if current < alarm_at:
            return native_alarm("OK", "2026-11-21T16:18:00.000Z", evaluated="2026-11-21T16:17:00Z")
        if current < ok_at:
            return native_alarm("ALARM", "2026-11-21T16:22:00.000Z")
        return native_alarm("OK", "2026-11-21T16:24:00.000Z", evaluated="2026-11-21T16:22:00Z")


class RecoveryApp:
    """Minimal storefront transport for direct CatalogRecovery tests."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []

    def get(self, path: str) -> dict[str, Any]:
        self.calls.append(path)
        if not self.responses:
            raise AssertionError("unexpected extra catalog GET")
        return self.responses.pop(0)


def healthy_products() -> dict[str, Any]:
    return {"status": 200, "body": {"products": [{"sku": "demo-widget", "availableQuantity": 997, "productVersion": "reset-product"}]}}


def deadline_504() -> dict[str, Any]:
    return {"status": 504, "body": {"code": "INVENTORY_DEADLINE_EXCEEDED", "message": "Inventory deadline exceeded"}}


class CatalogRecoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        import hosted_prepare

        self.hosted = hosted_prepare

    def test_catalog_recovery_proves_fresh_alarm_and_rechecks_catalog(self) -> None:
        clock = RecoveryClock()
        app = RecoveryApp([deadline_504(), *([healthy_products()] * 32)])
        alarm = TimedAlarm(clock)
        with tempfile.TemporaryDirectory() as directory:
            recovery = self.hosted.CatalogRecovery(
                app,
                Path(directory),
                clock.now() + dt.timedelta(minutes=5),
                alarm,
                clock=clock.now,
                sleep=clock.sleep,
            )
            response = recovery.get("/api/products")
            self.assertEqual(response["status"], 200)
            self.assertEqual(app.calls, ["/api/products"] * 4)
            self.assertGreaterEqual(len(alarm.calls), 2)
            self.assertIsNotNone(recovery.summary)
            self.assertEqual(recovery.summary["status"], "recovered")
            self.assertEqual(recovery.summary["evaluatedBucket"], "2026-11-21T16:22:00+00:00")
            self.assertLessEqual(clock.sleeps[0], 60.0)
            self.assertTrue(all(value <= 10.0 for value in clock.sleeps[1:]))

    def test_catalog_recovery_interrupt_resumes_same_bounded_journal(self) -> None:
        clock = RecoveryClock()
        app = RecoveryApp([deadline_504(), *([healthy_products()] * 32)])
        interrupted = {"value": True}

        def read_alarm(_timeout: float) -> Mapping[str, Any]:
            if interrupted["value"]:
                interrupted["value"] = False
                raise KeyboardInterrupt("simulated read-only alarm interruption")
            return TimedAlarm(clock)(_timeout)

        with tempfile.TemporaryDirectory() as directory:
            recovery = self.hosted.CatalogRecovery(app, Path(directory), clock.now() + dt.timedelta(minutes=5), read_alarm, clock=clock.now, sleep=clock.sleep)
            with self.assertRaises(KeyboardInterrupt):
                recovery.get("/api/products")
            journal_path = Path(directory) / "catalog-recovery.json"
            journal = json.loads(journal_path.read_text())
            self.assertEqual(journal["status"], "waiting")
            first_failure = journal["firstFailureAt"]
            deadline = journal["deadlineAt"]
            resumed_alarm = TimedAlarm(clock)
            resumed = self.hosted.CatalogRecovery(app, Path(directory), clock.now() + dt.timedelta(minutes=5), resumed_alarm, clock=clock.now, sleep=clock.sleep)
            self.assertEqual(resumed.get("/api/products")["status"], 200)
            after = json.loads(journal_path.read_text())
            self.assertEqual(after["status"], "recovered")
            self.assertEqual(after["firstFailureAt"], first_failure)
            self.assertEqual(after["deadlineAt"], deadline)

    def test_catalog_recovery_rejects_stale_ok_and_keeps_original_cutoff(self) -> None:
        clock = RecoveryClock()
        app = RecoveryApp([deadline_504(), *([healthy_products()] * 32)])
        first_opening = clock.now() + dt.timedelta(seconds=75)
        stale_ok = native_alarm("OK", "2026-11-21T16:18:00Z", evaluated="2026-11-21T16:17:00Z")

        def interrupted(_timeout: float) -> Mapping[str, Any]:
            raise KeyboardInterrupt("restart before a fresh alarm observation")

        with tempfile.TemporaryDirectory() as directory:
            recovery = self.hosted.CatalogRecovery(app, Path(directory), first_opening, interrupted,
                                          clock=clock.now, sleep=clock.sleep)
            with self.assertRaises(KeyboardInterrupt):
                recovery.get("/api/products")
            recovered = self.hosted.CatalogRecovery(
                app, Path(directory), first_opening + dt.timedelta(minutes=5),
                lambda _timeout: stale_ok, clock=clock.now, sleep=clock.sleep,
            )
            with self.assertRaises(self.hosted.CatalogRecoveryCutoff):
                recovered.get("/api/products")
            self.assertLessEqual(clock.now(), first_opening)
            self.assertTrue(all(path == "/api/products" for path in app.calls))

    def test_prepare_uses_the_catalog_recovery_window_before_mutating(self) -> None:
        clock = RecoveryClock()
        app = RecoveryApp([deadline_504(), *([healthy_products()] * 32)])

        def catalog_only(_controller, reader, **_kwargs):
            return self.hosted.response_status(reader.get("/api/products"), "catalog")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(self.hosted, "collect_observation", side_effect=catalog_only), patch.object(
                self.hosted, "run_action", side_effect=AssertionError("catalog cutoff must prevent writes")
            ):
                with self.assertRaises(self.hosted.CatalogRecoveryCutoff):
                    self.hosted.execute_prepare(
                        object(), app, directory=root, session_id="rehearsal",
                        alarm_reader=TimedAlarm(clock), recovery_window_seconds=70,
                        clock=clock.now, sleep=clock.sleep,
                    )
            self.assertEqual(json.loads((root / "catalog-recovery.json").read_text())["status"], "cutoff")
            self.assertEqual(json.loads((root / self.hosted.STATE_FILE).read_text())["operations"], {})

    def test_scheduled_opening_cutoff_marks_the_live_cue_unavailable(self) -> None:
        clock = RecoveryClock()
        app = RecoveryApp([])
        with tempfile.TemporaryDirectory() as directory:
            recovery = self.hosted.CatalogRecovery(
                app, Path(directory), clock.now(), TimedAlarm(clock),
                clock=clock.now, sleep=clock.sleep,
            )
            with self.assertRaisesRegex(self.hosted.CatalogRecoveryCutoff, "Skip the live opening"):
                recovery.get("/api/products")
        self.assertEqual(app.calls, [])


class ActionTransport:
    """Controller HTTP boundary with a response lost after recording an action."""

    def __init__(self, journal: Path, *, accepted: bool = True) -> None:
        self.journal = journal
        self.accepted = accepted
        self.attempts = []
        self.reads = []
        self.actions = {}

    def put(self, path: str, command: Mapping[str, Any]) -> dict[str, Any]:
        action_id = path.rsplit("/", 1)[-1]
        self.attempts.append((action_id, dict(command)))
        intent = next(iter(json.loads(self.journal.read_text()).values()))
        if intent["actionId"] != action_id or intent["body"] != command:
            raise AssertionError("the controller received an action before its exact intent was durable")
        if self.accepted:
            self.actions[action_id] = {"id": action_id, "kind": command["kind"], "status": "completed"}
        raise TimeoutError("the original PUT response was lost")

    def get(self, path: str) -> dict[str, Any]:
        action_id = path.rsplit("/", 1)[-1]
        self.reads.append(action_id)
        if action_id not in self.actions:
            return {"status": 404, "body": {}}
        return {"status": 200, "body": {"action": self.actions[action_id]}}


class ActionJournalTest(unittest.TestCase):
    def setUp(self) -> None:
        import hosted_prepare

        self.hosted = hosted_prepare

    def test_lost_response_reopens_original_intent_without_another_put(self) -> None:
        for command in ({"kind": "reset"}, {"kind": "readiness"},
                        {"kind": "select_agent", "candidateId": "faulty"}, {"kind": "recover"}):
            for accepted in (True, False):
                with self.subTest(command=command, accepted=accepted), tempfile.TemporaryDirectory() as temp:
                    journal = Path(temp) / "actions.json"
                    controller = ActionTransport(journal, accepted=accepted)
                    original = {}
                    with self.assertRaises((TimeoutError, self.hosted.PreparationError)):
                        self.hosted.run_action(controller, original, "operation", command, timeout_seconds=1,
                                      poll_seconds=0, persist=lambda: journal.write_text(json.dumps(original)))
                    [(action_id, sent)] = controller.attempts
                    self.assertEqual(sent, command)
                    resumed = json.loads(journal.read_text())
                    if accepted:
                        result = self.hosted.run_action(controller, resumed, "operation", command,
                                               timeout_seconds=1, poll_seconds=0)
                        self.assertEqual((result["id"], result["status"]), (action_id, "completed"))
                    else:
                        with self.assertRaises(self.hosted.PreparationError):
                            self.hosted.run_action(controller, resumed, "operation", command,
                                          timeout_seconds=1, poll_seconds=0)
                    self.assertEqual(controller.reads, [action_id])
                    self.assertEqual(controller.attempts, [(action_id, command)])
                    with self.assertRaises(self.hosted.PreparationError):
                        self.hosted.run_action(controller, resumed, "operation", {"kind": "stop"},
                                      timeout_seconds=1, poll_seconds=0)
                    self.assertEqual(controller.reads, [action_id])
                    self.assertEqual(controller.attempts, [(action_id, command)])

    def test_failed_intent_write_prevents_submission(self) -> None:
        def disk_full() -> None:
            raise OSError("could not persist session")

        with tempfile.TemporaryDirectory() as temp:
            controller = ActionTransport(Path(temp) / "actions.json")
            with self.assertRaises(OSError):
                self.hosted.run_action(controller, {}, "reset", {"kind": "reset"}, timeout_seconds=1,
                              poll_seconds=0, persist=disk_full)
            self.assertEqual(controller.attempts, [])
            self.assertEqual(controller.reads, [])


class PreparationWitnessTest(unittest.TestCase):
    def test_exact_reset_and_readiness_receipts_bind_readiness_to_the_live_epoch(self) -> None:
        from hosted_prepare import PreparationError, preparation_witness

        def verification(kind: str, before: int) -> dict:
            receipt = {"checkoutId": kind, "sku": "demo-widget", "quantity": 1,
                       "productVersion": "new-epoch", "status": "placed"}
            return {
                "id": kind, "kind": kind, "status": "completed",
                "baseline": {**receipt, "receipt": receipt, "stockBefore": before, "stockAfter": before - 1},
                "requests": [{"kind": "checkout", "statusCode": 201},
                             {"kind": "order_status", "statusCode": 200}],
            }

        reset = verification("reset", 1000)
        reset["reset"] = {"phase": "verified", "runId": "reset-run", "productVersion": "new-epoch", "seedQuantity": 1000}
        ready = verification("readiness", 999)
        state = {"runId": "reset-run", "currentAction": ready, "latestStock": 998}
        product = {"sku": "demo-widget", "productVersion": "new-epoch", "availableQuantity": 998}
        observation = {"state": state, "products": {"products": [product]}}
        orders = [action["baseline"]["receipt"] for action in (reset, ready)]
        native = {"business": {"inventory": product, "orders": orders}, "controller": {"state": state}}
        self.assertEqual(preparation_witness(reset, ready, observation, native)["checkoutIds"], ["readiness", "reset"])

        foreign = {**orders[0], "checkoutId": "unexpected"}
        for drift in ([orders[0], foreign], [*orders, foreign], [orders[0], {**orders[1], "productVersion": "previous"}]):
            with self.subTest(orders=drift), self.assertRaises(PreparationError):
                preparation_witness(reset, ready, observation, {**native, "business": {**native["business"], "orders": drift}})
        with self.assertRaises(PreparationError):
            preparation_witness(reset, ready, {**observation, "state": {**state, "runId": "previous-run"}}, native)


class PresenterPromptBindingTest(unittest.TestCase):
    def _checkout(self, directory: str) -> tuple[Path, Path]:
        root = Path(directory) / "checkout"
        prompt = root / "ref-arch" / "prompt.py"
        prompt.parent.mkdir(parents=True)
        prompt.write_bytes((ROOT / "ref-arch" / "prompt.py").read_bytes())
        return root.resolve(), prompt.resolve()

    @staticmethod
    def _publication(candidate: str, prompt_sha: str, *, model: str | None = None) -> dict[str, str]:
        import presenter

        return {
            "candidateId": candidate,
            "endpointName": candidate,
            "status": "reference" if candidate == "faulty" else "published",
            "runtimeVersion": "1",
            "endpointArn": f"arn:example:{candidate}",
            "promptSha256": prompt_sha,
            "modelId": presenter.MODEL_ID if model is None else model,
        }

    def _inputs(self, publications: Mapping[str, Any]) -> dict[str, Any]:
        import presenter

        return {
            "account": presenter.EXPECTED_ACCOUNT,
            "region": presenter.EXPECTED_REGION,
            "controllerOrigin": "https://controller.invalid",
            "appOrigin": "https://app.invalid",
            "publications": publications,
            "native": {"account": presenter.EXPECTED_ACCOUNT, "region": presenter.EXPECTED_REGION},
            "nativeReader": lambda **_kwargs: {},
            "alarmReader": lambda _timeout: {},
            "prepareRecovery": lambda _destination: {},
        }

    def test_new_preflight_accepts_both_prompt_bindings_before_setup(self) -> None:
        import presenter

        with tempfile.TemporaryDirectory() as directory:
            root, prompt = self._checkout(directory)
            identities = presenter.prompt_publication_identities(prompt)
            publications = {
                candidate: self._publication(candidate, identities[candidate]["promptSha256"])
                for candidate in ("faulty", "repaired")
            }
            args = presenter.parser().parse_args(["prepare", "--new", "--session", str(Path(directory) / "session")])
            with patch.object(presenter, "_tracked_prompt_is_clean", return_value=True), \
                 patch.object(presenter, "checkout_revision", return_value="a" * 40), \
                 patch.object(presenter, "resolve_hosted_inputs", return_value=self._inputs(publications)):
                metadata, _inputs, _native = presenter._preflight(args, root, Path(args.session))
            self.assertEqual(metadata["prompt"], identities["repaired"])
            self.assertFalse(Path(args.session).exists())
            self.assertEqual(prompt.read_bytes(), (ROOT / "ref-arch" / "prompt.py").read_bytes())

    def test_faulty_archive_is_derived_from_the_checked_repaired_source(self) -> None:
        import presenter

        with tempfile.TemporaryDirectory() as directory:
            root, prompt = self._checkout(directory)
            session = (Path(directory) / "session").resolve()
            session.mkdir(mode=0o700)
            repaired = prompt.read_bytes()
            arm = presenter.arm_faulty_prompt(prompt, session)
            faulty = prompt.read_bytes()
            self.assertEqual((session / "prompt-repaired.py").read_bytes(), repaired)
            archived_identity = presenter.prompt_identity(session / "prompt-repaired.py")
            self.assertEqual(arm["before"]["sourceSha256"], archived_identity["sourceSha256"])
            self.assertEqual(arm["before"]["promptSha256"], archived_identity["promptSha256"])
            self.assertEqual(arm["after"]["promptSha256"], presenter.prompt_identity(prompt)["promptSha256"])
            cleanup = presenter._restore_session_prompt({"promptArm": arm}, root, session)
            self.assertEqual(cleanup["status"], "restored")
            self.assertEqual((session / "prompt-faulty.py").read_bytes(), faulty)
            self.assertEqual(prompt.read_bytes(), repaired)

    def test_new_preflight_rejects_wrong_prompt_for_either_endpoint_before_any_write(self) -> None:
        import presenter

        for wrong_candidate in ("faulty", "repaired"):
            with self.subTest(candidate=wrong_candidate), tempfile.TemporaryDirectory() as directory:
                root, prompt = self._checkout(directory)
                original = prompt.read_bytes()
                identities = presenter.prompt_publication_identities(prompt)
                publications = {
                    candidate: self._publication(
                        candidate,
                        "0" * 64 if candidate == wrong_candidate else identities[candidate]["promptSha256"],
                    )
                    for candidate in ("faulty", "repaired")
                }
                session = Path(directory) / "session"
                args = presenter.parser().parse_args(["prepare", "--new", "--session", str(session)])
                with patch.object(presenter, "_tracked_prompt_is_clean", return_value=True), \
                     patch.object(presenter, "checkout_revision", return_value="a" * 40), \
                     patch.object(presenter, "resolve_hosted_inputs", return_value=self._inputs(publications)):
                    with self.assertRaisesRegex(presenter.PresenterError, rf"{wrong_candidate} publication prompt"):
                        presenter._execute_prepare(args, root, session)
                self.assertFalse(session.exists())
                self.assertEqual(prompt.read_bytes(), original)

    def test_new_preflight_rejects_an_unpinned_publication_model_before_any_write(self) -> None:
        import presenter

        with tempfile.TemporaryDirectory() as directory:
            root, prompt = self._checkout(directory)
            original = prompt.read_bytes()
            identities = presenter.prompt_publication_identities(prompt)
            publications = {
                candidate: self._publication(
                    candidate,
                    identities[candidate]["promptSha256"],
                    model="us.anthropic.claude-sonnet-4-6" if candidate == "faulty" else None,
                )
                for candidate in ("faulty", "repaired")
            }
            session = Path(directory) / "session"
            args = presenter.parser().parse_args(["prepare", "--new", "--session", str(session)])
            with patch.object(presenter, "_tracked_prompt_is_clean", return_value=True), \
                 patch.object(presenter, "checkout_revision", return_value="a" * 40), \
                 patch.object(presenter, "resolve_hosted_inputs", return_value=self._inputs(publications)):
                with self.assertRaisesRegex(presenter.PresenterError, "faulty publication model"):
                    presenter._execute_prepare(args, root, session)
            self.assertFalse(session.exists())
            self.assertEqual(prompt.read_bytes(), original)

    def test_resume_preserves_an_edited_working_prompt(self) -> None:
        import presenter

        with tempfile.TemporaryDirectory() as directory:
            root, prompt = self._checkout(directory)
            identities = presenter.prompt_publication_identities(prompt)
            publications = {
                candidate: self._publication(candidate, identities[candidate]["promptSha256"])
                for candidate in ("faulty", "repaired")
            }
            session = (Path(directory) / "session").resolve()
            session.mkdir(mode=0o700)
            metadata = {
                "schema": presenter.SESSION_SCHEMA,
                "sessionPath": str(session.resolve()),
                "checkoutPath": str(root.resolve()),
                "checkoutRevision": "a" * 40,
                "account": presenter.EXPECTED_ACCOUNT,
                "region": presenter.EXPECTED_REGION,
                "status": "planning",
                "promptArm": {"status": "armed", "after": identities["faulty"]},
                "publications": publications,
            }
            presenter._write_json(session / presenter.SESSION_FILE, metadata)
            edited = prompt.read_text(encoding="utf-8") + "\n# intentional working edit\n"
            prompt.write_text(edited, encoding="utf-8")
            before = prompt.read_bytes()
            args = presenter.parser().parse_args(["prepare", "--session", str(session)])
            with patch.object(presenter, "checkout_revision", return_value="a" * 40), \
                 patch.object(presenter, "resolve_hosted_inputs", return_value=self._inputs(publications)), \
                 patch.object(presenter, "build_transports", return_value=(None, None)), \
                 patch.object(presenter.hosted, "execute_prepare", return_value={"status": "prepared"}):
                presenter._execute_prepare(args, root, session)
            self.assertEqual(prompt.read_bytes(), before)


class PresenterCommandTest(unittest.TestCase):
    def test_cleanup_closes_the_session_for_future_preparation(self) -> None:
        import presenter

        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory).resolve()
            args = presenter.parser().parse_args(["prepare", "--session", str(session)])
            presenter._write_json(session / presenter.SESSION_FILE, {
                "schema": presenter.SESSION_SCHEMA, "status": "cleaned",
                "checkoutRevision": presenter.checkout_revision(ROOT),
                "checkoutPath": str(ROOT), "sessionPath": str(session),
            })
            with patch.object(presenter, "resolve_hosted_inputs", side_effect=AssertionError("unexpected AWS access")):
                with self.assertRaisesRegex(presenter.PresenterError, "session is closed"):
                    presenter._execute_prepare(args, ROOT, session)

    def test_successful_prepare_preserves_the_session_header_for_the_next_process(self) -> None:
        import presenter

        with tempfile.TemporaryDirectory() as temp:
            session = Path(temp) / "session"
            metadata = {
                "schema": presenter.SESSION_SCHEMA,
                "sessionPath": str(session),
                "checkoutPath": str(ROOT),
                "checkoutRevision": presenter.checkout_revision(ROOT),
                "promptArm": {"status": "armed"},
                "publications": {},
            }
            inputs = {"nativeReader": lambda: {}, "alarmReader": lambda _timeout: {},
                      "prepareRecovery": lambda _destination: {}}
            args = presenter.parser().parse_args(["prepare", "--new", "--session", str(session)])
            with patch.object(presenter, "_preflight", return_value=(metadata, inputs, {})), patch.object(
                presenter, "build_transports", return_value=(None, None)
            ), patch.object(
                presenter.hosted, "execute_prepare",
                return_value={"schema": presenter.hosted.SCHEMA, "status": "prepared"},
            ):
                presenter._execute_prepare(args, ROOT, session)
            self.assertEqual(presenter._load_session(session, root=ROOT)["status"], "prepared")
            with self.assertRaisesRegex(presenter.PresenterError, "different checkout"):
                presenter._load_session(session, root=ROOT.parent)

    def test_missing_session_requires_explicit_creation_from_any_directory(self) -> None:
        with tempfile.TemporaryDirectory(prefix="talk command ") as temp:
            working_dir = Path(temp)
            missing = working_dir / "missing session"
            environment = {**os.environ, "PATH": "/usr/bin:/bin", "AWS_EC2_METADATA_DISABLED": "true"}
            for name in ("CODESPACE_NAME", "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "PYTHONPATH"):
                environment.pop(name, None)
            command = [sys.executable, str(ROOT / "talk" / "presenter.py")]
            for verb in ("prepare", "status", "cleanup"):
                with self.subTest(verb=verb):
                    result = subprocess.run([*command, verb, "--session", str(missing)],
                                            cwd=working_dir, env=environment, capture_output=True,
                                            text=True, timeout=15, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertRegex(result.stderr.lower(), r"session .*does not exist|no (saved |existing )session")
                    self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
