#!/usr/bin/env python3
"""Small, portable operator boundary for the hosted talk.

The controller owns the state-changing operations.  This module only adds a
durable intent journal, bounded read-only recovery and independent readback.
It deliberately has no editor, Codespaces, stage or deployment dependency.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid


SCHEMA = "phase3-portable-presenter-v1"
STATE_FILE = "preparation.json"
ALARM_RECOVERY_FILE = "alarm-recovery.json"
TERMINAL = {"completed", "failed", "stopped", "incomplete", "discarded"}
ACTIVE = {"queued", "running", "draining"}
SAFE_TERMINAL = {"completed", "failed", "stopped", "discarded"}
MAX_RECOVERY_WINDOW_SECONDS = 5 * 60
DEFAULT_RECOVERY_WINDOW_SECONDS = float(MAX_RECOVERY_WINDOW_SECONDS)
UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", re.I)
SENSITIVE_KEY_RE = re.compile(r"authorization|bearer|credential|password|secret|token|access.?key|private.?key|cookie", re.I)


class PreparationError(RuntimeError):
    """A fail-closed preparation, reconciliation or verification error."""


class Reader(Protocol):
    def get(self, path: str, **kwargs: Any) -> dict[str, Any]: ...


class Transport(Reader, Protocol):
    def put(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]: ...


NativeSnapshot = Mapping[str, Any] | Callable[[], Mapping[str, Any] | None]


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def parse_time(value: Any, label: str) -> dt.datetime:
    if not isinstance(value, str):
        raise PreparationError(f"{label} is missing a timestamp")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise PreparationError(f"{label} is not an ISO timestamp") from error
    if parsed.tzinfo is None:
        raise PreparationError(f"{label} must include a timezone")
    return parsed.astimezone(dt.timezone.utc)


def mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PreparationError(f"{label} is not an object")
    return value


def text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise PreparationError(f"{label} is missing")
    return value


def integer(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PreparationError(f"{label} is not an integer")
    return value


def list_value(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise PreparationError(f"{label} is not a list")
    return value


def scrub(value: Any, depth: int = 0) -> Any:
    """Project response data without ever persisting credentials or raw logs."""
    if depth > 8:
        return "<depth limit>"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if SENSITIVE_KEY_RE.search(name):
                result[name] = "<redacted>"
            else:
                result[name] = scrub(item, depth + 1)
        return result
    if isinstance(value, list):
        return [scrub(item, depth + 1) for item in value[:64]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value if not isinstance(value, str) else value[:4096]
    return str(value)[:4096]


def write_private(path: Path, value: Mapping[str, Any]) -> None:
    """Atomically persist a private receipt before a mutating request."""
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(scrub(value), stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise PreparationError(f"{label} is unreadable") from error
    if not isinstance(value, dict):
        raise PreparationError(f"{label} is not an object")
    return value


def validate_origin(value: str, label: str = "origin") -> str:
    parsed = urlsplit(str(value).rstrip("/"))
    try:
        port = parsed.port
    except ValueError as error:
        raise PreparationError(f"{label} has an invalid port") from error
    if parsed.username or parsed.password or port is not None or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise PreparationError(f"{label} must be an origin without a path or embedded credential")
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise PreparationError(f"{label} must be an HTTP(S) origin")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise PreparationError(f"{label} must use HTTPS outside localhost")
    return f"{parsed.scheme}://{parsed.netloc}"


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request: Request, **kwargs: Any) -> Request:
        raise PreparationError("authenticated request was redirected; refusing credential forwarding")


class HttpTransport:
    """Authenticated JSON transport used by the presenter and test shims."""

    def __init__(self, origin: str, bearer: str, *, timeout: float = 20.0):
        self.origin = validate_origin(origin)
        if not bearer or any(char.isspace() for char in bearer):
            raise PreparationError("operator credential is empty or malformed")
        self._bearer = bearer
        self.timeout = timeout
        self._opener = build_opener(_NoRedirectHandler())

    def get(self, path: str, *, timeout: float | None = None) -> dict[str, Any]:
        return self._request("GET", path, timeout=timeout)

    def put(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._request("PUT", path, body)

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        if not path.startswith("/") or "?" in path or "#" in path:
            raise PreparationError("request path must be an absolute path without a query")
        encoded = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {"Authorization": f"Bearer {self._bearer}", "Accept": "application/json", "Cache-Control": "no-cache"}
        if encoded is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.origin + path, data=encoded, headers=headers, method=method)
        try:
            response = self._opener.open(request, timeout=self.timeout if timeout is None else min(timeout, self.timeout))
        except HTTPError as error:
            response = error
        except (OSError, URLError, TimeoutError) as error:
            raise PreparationError(f"{method} {path} could not complete") from error
        with response:
            raw = response.read(1024 * 1024)
            value_text = raw.decode("utf-8", errors="replace")
            if self._bearer in value_text:
                raise PreparationError("protected response contained credential material")
            try:
                value = json.loads(value_text)
            except json.JSONDecodeError as error:
                raise PreparationError(f"{method} {path} returned non-JSON data") from error
            if not isinstance(value, Mapping):
                raise PreparationError(f"{method} {path} returned a non-object response")
            return {"status": int(response.getcode()), "requestId": response.headers.get("x-request-id") or response.headers.get("x-amzn-requestid"), "body": dict(value)}


def response_status(response: Mapping[str, Any], label: str, *, accepted: set[int] | None = None) -> int:
    status = response.get("status")
    if isinstance(status, bool) or not isinstance(status, int):
        raise PreparationError(f"{label} has no HTTP status")
    allowed = accepted or {200}
    if status not in allowed:
        raise PreparationError(f"{label} returned HTTP {status}")
    return status


def state_from(response: Mapping[str, Any]) -> Mapping[str, Any]:
    body = mapping(response.get("body"), "state response")
    # The current controller GET returns the dashboard state directly; older
    # rehearsal fixtures wrapped it in {state: ...}.  Accept both while
    # retaining a single readback contract for callers.
    value = body.get("state", body)
    return mapping(value, "state")


def alarm_from(response: Mapping[str, Any]) -> Mapping[str, Any]:
    body = mapping(response.get("body"), "alarm response")
    value = body.get("alarm", body)
    return mapping(value, "alarm")


def action_from(response: Mapping[str, Any]) -> Mapping[str, Any]:
    body = mapping(response.get("body"), "action response")
    return body.get("action", body) if isinstance(body.get("action", body), Mapping) else mapping(None, "action")


def action_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not UUID4_RE.fullmatch(value):
        raise PreparationError(f"{label} is not a UUID")
    return value


def safe_action(value: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("id", "kind", "status", "configurationOutcome", "recoveryProgress", "createdAt", "startedAt", "finishedAt", "error", "message")
    result = {key: value[key] for key in keys if key in value}
    for key in ("reset", "baseline", "agentSelection"):
        if isinstance(value.get(key), Mapping):
            result[key] = scrub(value[key])
    requests = value.get("requests")
    if isinstance(requests, list):
        result["requestSummary"] = [{key: item[key] for key in ("id", "kind", "checkoutId", "statusCode", "outcome", "errorCode") if isinstance(item, Mapping) and key in item} for item in requests[:32] if isinstance(item, Mapping)]
    return scrub(result)


def fetch_action(controller: Transport, action_id_value: str, *, timeout_seconds: float, poll_seconds: float) -> Mapping[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        response = controller.get(f"/api/actions/{action_id_value}")
        response_status(response, "controller action readback")
        action = action_from(response)
        if action.get("id") != action_id_value:
            raise PreparationError("controller returned a different action ID")
        status = action.get("status")
        if status in TERMINAL:
            return action
        if status not in ACTIVE:
            raise PreparationError("controller action has an unknown or resumable status")
        if time.monotonic() >= deadline:
            raise PreparationError(f"controller action {action_id_value} did not settle before the read-only timeout")
        time.sleep(max(0.01, poll_seconds))


def run_action(
    controller: Transport,
    record: dict[str, Any],
    name: str,
    body: Mapping[str, Any],
    *,
    timeout_seconds: float,
    poll_seconds: float,
    action_validator: Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]] | None = None,
    state: Mapping[str, Any] | None = None,
    alarm_body: Mapping[str, Any] | None = None,
    persist: Callable[[], None] | None = None,
    before_put: Callable[[], None] | None = None,
) -> Mapping[str, Any]:
    """Submit exactly once, with an exact durable body and ID before PUT."""
    entry = record.get(name)
    if entry is not None:
        saved = mapping(entry, f"saved {name} operation")
        if dict(mapping(saved.get("body"), f"saved {name} command")) != dict(body):
            raise PreparationError(f"saved {name} command differs; refusing to reuse its action ID")
        current_id = action_id(saved.get("actionId"), f"saved {name} actionId")
        if saved.get("putCount") not in {0, 1}:
            raise PreparationError(f"saved {name} submission count is unknown")
        action = fetch_action(controller, current_id, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds)
        saved["putCount"] = 1
        saved["observedAcceptance"] = True
        saved["observedAcceptanceAt"] = utc_now()
        saved["observedActionStatus"] = action.get("status")
    else:
        if before_put is not None:
            before_put()
        current_id = str(uuid.uuid4())
        record[name] = {"actionId": current_id, "body": dict(body), "submittedAt": utc_now(), "putCount": 0}
        if persist is not None:
            persist()
        # There is deliberately no retry around this call.  A timeout after
        # server acceptance is reconciled with GET of current_id on resume.
        response = controller.put(f"/api/actions/{current_id}", body)
        status = response_status(response, f"{name} submission", accepted={200, 202})
        returned = action_from(response)
        if returned.get("id") != current_id:
            raise PreparationError(f"{name} submission returned a different action ID")
        record[name]["putCount"] = 1
        record[name]["acceptedStatus"] = status
        action = fetch_action(controller, current_id, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds)
    if action_validator is not None:
        if state is None or alarm_body is None:
            raise PreparationError(f"{name} validator lacks current readback")
        action_validator(action, state, alarm_body)
    return action


def _validated_recovery_window_seconds(value: Any) -> float:
    if isinstance(value, bool):
        raise PreparationError("recovery window must be a positive number of seconds")
    try:
        seconds = float(value)
    except (TypeError, ValueError) as error:
        raise PreparationError("recovery window must be a positive number of seconds") from error
    if not math.isfinite(seconds) or seconds <= 0 or seconds > MAX_RECOVERY_WINDOW_SECONDS:
        raise PreparationError(f"recovery window must be between 0 and {MAX_RECOVERY_WINDOW_SECONDS:g} seconds")
    return seconds


class CatalogRecoveryCutoff(PreparationError):
    def __init__(self, message: str, summary: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.summary = summary


def healthy_evaluated_bucket(alarm: Mapping[str, Any], failed_at: dt.datetime, now: dt.datetime) -> str | None:
    if alarm.get("StateValue") != "OK":
        return None
    try:
        reason = json.loads(alarm.get("StateReasonData") or "{}")
        transition = parse_time(alarm.get("StateTransitionedTimestamp"), "stage alarm transition")
        if not failed_at < transition <= now or reason.get("period") != 60:
            return None
        for point in reason.get("evaluatedDatapoints", []):
            if not isinstance(point, Mapping) or type(point.get("value")) not in (int, float) or point.get("value") != 0:
                continue
            bucket = parse_time(point.get("timestamp"), "evaluated stage alarm bucket")
            if failed_at < bucket and bucket + dt.timedelta(minutes=1) <= transition:
                return bucket.isoformat()
    except (AttributeError, TypeError, ValueError, PreparationError, json.JSONDecodeError):
        return None
    return None


class CatalogRecovery:
    """Bounded 504 recovery; its first failure and deadline survive restart."""

    def __init__(self, app: Reader, directory: Path, opening_time: dt.datetime | None, read_alarm: Callable[[float], Mapping[str, Any]], *, recovery_window_seconds: float = DEFAULT_RECOVERY_WINDOW_SECONDS, clock: Callable[[], dt.datetime] | None = None, sleep: Callable[[float], None] | None = None):
        self.app = app
        self.path = directory / "catalog-recovery.json"
        self.opening = opening_time
        self.recovery_window = _validated_recovery_window_seconds(recovery_window_seconds)
        self.read_alarm = read_alarm
        self.clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
        self.sleep = sleep or time.sleep
        self.summary: dict[str, Any] | None = None
        self.pending = load_json(self.path, "catalog recovery journal") if self.path.exists() else None
        if self.pending and self.pending.get("status") == "recovered":
            self.pending = None

    def guard_opening(self) -> None:
        if self.opening is not None and self.clock() >= self.opening:
            raise CatalogRecoveryCutoff(
                "The opening is due and the catalog is unverified. Skip the live opening until readiness is confirmed.",
                self.pending,
            )

    def _remaining(self) -> float:
        if self.pending is None:
            raise PreparationError("catalog recovery has no durable window")
        cutoff = parse_time(self.pending["deadlineAt"], "catalog recovery cutoff")
        if self.opening is not None:
            cutoff = min(cutoff, self.opening)
        remaining = (cutoff - self.clock()).total_seconds()
        if remaining <= 0:
            self.pending["status"] = "cutoff"
            write_private(self.path, self.pending)
            raise CatalogRecoveryCutoff("Catalog recovery reached its bounded cutoff. Start a new rehearsal after verifying the catalog.", self.pending)
        return remaining

    def _read(self, seconds: float) -> dict[str, Any]:
        if isinstance(self.app, HttpTransport):
            return self.app.get("/api/products", timeout=seconds)
        return self.app.get("/api/products")

    @staticmethod
    def _deadline_error(response: Mapping[str, Any]) -> bool:
        body = response.get("body")
        return response.get("status") == 504 and isinstance(body, Mapping) and body.get("code") == "INVENTORY_DEADLINE_EXCEEDED"

    def _remember_timeout(self) -> None:
        now = self.clock()
        if self.pending is None:
            deadline = now + dt.timedelta(seconds=self.recovery_window)
            if self.opening is not None:
                deadline = min(deadline, self.opening)
            self.pending = {"firstFailureAt": now.isoformat(), "deadlineAt": deadline.isoformat()}
        self.pending.update(status="waiting", lastFailureAt=now.isoformat(), condition="The catalog has not yet returned a healthy read after the Inventory timeout.")
        write_private(self.path, self.pending)

    def get(self, path: str) -> dict[str, Any]:
        if path != "/api/products":
            return self.app.get(path)
        if self.pending is None:
            self.guard_opening()
            timeout = self.recovery_window if self.opening is None else max(0.001, (self.opening - self.clock()).total_seconds())
            response = self._read(timeout)
            if not self._deadline_error(response):
                self.guard_opening()
                return response
            self._remember_timeout()
        return self._recover()

    def _recover(self) -> dict[str, Any]:
        assert self.pending is not None
        catalog_ready = False
        while True:
            remaining = self._remaining()
            failed_at = parse_time(self.pending["lastFailureAt"], "catalog failure")
            if not catalog_ready:
                read_started = self.clock()
                response = self._read(remaining)
                self._remaining()
                if self._deadline_error(response):
                    self._remember_timeout()
                else:
                    response_status(response, "catalog recovery read", accepted={200})
                    validate_products(mapping(response.get("body"), "catalog recovery body"))
                    next_minute = failed_at.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
                    if read_started < next_minute:
                        self.sleep(min(max(0.0, (next_minute - self.clock()).total_seconds()), self._remaining()))
                        continue
                    catalog_ready = True
                    self.pending["condition"] = "The catalog is healthy; CloudWatch has not confirmed a healthy bucket after the timeout."
                    write_private(self.path, self.pending)
            if catalog_ready:
                alarm = self.read_alarm(self._remaining())
                self._remaining()
                bucket = healthy_evaluated_bucket(alarm, failed_at, self.clock())
                if bucket:
                    response = self._read(self._remaining())
                    self._remaining()
                    if self._deadline_error(response):
                        self._remember_timeout()
                        catalog_ready = False
                    else:
                        response_status(response, "catalog recovery read", accepted={200})
                        validate_products(mapping(response.get("body"), "catalog recovery body"))
                        self.pending.update(status="recovered", recoveredAt=self.clock().isoformat(), evaluatedBucket=bucket)
                        self.pending.pop("condition", None)
                        write_private(self.path, self.pending)
                        self.summary, self.pending = self.pending, None
                        return response
            self.sleep(min(10.0, self._remaining()))


def native_breached_bucket(alarm: Mapping[str, Any]) -> dt.datetime | None:
    if isinstance(alarm.get("alarm"), Mapping):
        return native_breached_bucket(alarm["alarm"])
    if alarm.get("StateValue") != "ALARM":
        return None
    try:
        reason = json.loads(alarm.get("StateReasonData") or "{}")
        points = reason.get("evaluatedDatapoints")
        if reason.get("period") != 60 or not isinstance(points, list):
            return None
        candidates = [parse_time(point.get("timestamp"), "breached stage alarm bucket") for point in points if isinstance(point, Mapping) and type(point.get("value")) in (int, float) and point.get("value") >= 1]
        return max(candidates) if candidates else None
    except (AttributeError, TypeError, ValueError, PreparationError, json.JSONDecodeError):
        return None


def native_healthy_bucket_after(alarm: Mapping[str, Any], boundary: dt.datetime, now: dt.datetime) -> str | None:
    if isinstance(alarm.get("alarm"), Mapping):
        return native_healthy_bucket_after(alarm["alarm"], boundary, now)
    if alarm.get("StateValue") != "OK":
        return None
    try:
        reason = json.loads(alarm.get("StateReasonData") or "{}")
        transition = parse_time(alarm.get("StateTransitionedTimestamp"), "stage alarm transition")
        points = reason.get("evaluatedDatapoints")
        if transition > now or reason.get("period") != 60 or not isinstance(points, list):
            return None
        for point in points:
            if not isinstance(point, Mapping) or point.get("value") != 0:
                continue
            bucket = parse_time(point.get("timestamp"), "evaluated stage alarm bucket")
            if bucket >= boundary and bucket <= transition:
                return bucket.isoformat()
    except (AttributeError, TypeError, ValueError, PreparationError, json.JSONDecodeError):
        return None
    return None


def _native_ok_transition_before(alarm: Mapping[str, Any], boundary: dt.datetime) -> bool:
    """Identify an unchanged OK state without weakening transition checks."""
    if isinstance(alarm.get("alarm"), Mapping):
        return _native_ok_transition_before(alarm["alarm"], boundary)
    if alarm.get("StateValue") != "OK":
        return False
    try:
        transition = parse_time(alarm.get("StateTransitionedTimestamp"), "stage alarm transition")
    except (AttributeError, TypeError, ValueError, PreparationError):
        return False
    return transition < boundary


def metric_healthy_bucket_after(
    metric: Mapping[str, Any], boundary: dt.datetime, now: dt.datetime
) -> str | None:
    """Accept only the latest completed post-boundary metric period.

    CloudWatch can return a zero ``Sum`` without useful traffic.  A positive
    ``SampleCount`` is therefore required, and a newer completed error point
    wins over an older zero point.  This helper never changes an alarm row or
    manufactures ``StateReasonData``.
    """
    if isinstance(metric.get("metric"), Mapping):
        return metric_healthy_bucket_after(metric["metric"], boundary, now)
    if metric.get("Period") != 60:
        return None
    datapoints = metric.get("Datapoints")
    if not isinstance(datapoints, list):
        return None
    completed: list[tuple[dt.datetime, Mapping[str, Any]]] = []
    for point in datapoints:
        if not isinstance(point, Mapping):
            continue
        try:
            bucket = parse_time(point.get("Timestamp"), "native metric bucket")
        except (AttributeError, TypeError, ValueError, PreparationError):
            continue
        if bucket < boundary or bucket + dt.timedelta(seconds=60) > now:
            continue
        completed.append((bucket, point))
    if not completed:
        return None
    latest_bucket = max(bucket for bucket, _point in completed)
    latest = [point for bucket, point in completed if bucket == latest_bucket]
    if len(latest) != 1:
        return None
    sample_count = latest[0].get("SampleCount")
    errors = latest[0].get("Sum")
    if (
        type(sample_count) not in (int, float)
        or not math.isfinite(float(sample_count))
        or sample_count <= 0
        or type(errors) not in (int, float)
        or not math.isfinite(float(errors))
        or errors != 0
    ):
        return None
    return latest_bucket.isoformat()


def _metric_fallback_bucket(
    alarm: Mapping[str, Any],
    boundary: dt.datetime,
    metric_reader: Callable[[Mapping[str, Any], dt.datetime, float], Mapping[str, Any]] | None,
    timeout_seconds: float,
    now: dt.datetime,
) -> str | None:
    if metric_reader is None or not _native_ok_transition_before(alarm, boundary):
        return None
    try:
        metric = metric_reader(alarm, boundary, timeout_seconds)
    except (OSError, TimeoutError) as error:
        raise PreparationError("native stage metric read failed") from error
    return metric_healthy_bucket_after(metric, boundary, now)


def read_with_timeout(reader: Reader, path: str, timeout_seconds: float) -> dict[str, Any]:
    return reader.get(path, timeout=timeout_seconds) if isinstance(reader, HttpTransport) else reader.get(path)


def _alarm_state(value: Mapping[str, Any]) -> str | None:
    if isinstance(value.get("alarm"), Mapping):
        return _alarm_state(value["alarm"])
    state = value.get("StateValue")
    if isinstance(state, str):
        return state
    state = value.get("state")
    return state if isinstance(state, str) else None


def wait_for_native_alarm_ok(
    reader: Callable[[float], Mapping[str, Any]] | Callable[[], Mapping[str, Any]],
    *,
    timeout_seconds: float = 60.0,
    sleep: Callable[[float], None] | None = None,
    eligible_after: dt.datetime | None = None,
    keep_catalog_active: Reader | None = None,
    now: Callable[[], dt.datetime] | None = None,
) -> Mapping[str, Any]:
    return _wait_for_native_alarm_ok_with_bucket(
        reader,
        timeout_seconds=timeout_seconds,
        sleep=sleep,
        eligible_after=eligible_after,
        keep_catalog_active=keep_catalog_active,
        now=now,
    )[0]


def _wait_for_native_alarm_ok_with_bucket(
    reader: Callable[[float], Mapping[str, Any]] | Callable[[], Mapping[str, Any]],
    *,
    timeout_seconds: float = 60.0,
    sleep: Callable[[float], None] | None = None,
    eligible_after: dt.datetime | None = None,
    keep_catalog_active: Reader | None = None,
    now: Callable[[], dt.datetime] | None = None,
    metric_reader: Callable[[Mapping[str, Any], dt.datetime, float], Mapping[str, Any]] | None = None,
) -> tuple[Mapping[str, Any], str | None]:
    """Bounded read-only native alarm wait; never changes hosted state."""
    if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
        raise PreparationError("native alarm timeout must be positive and finite")
    clock = time.monotonic
    pause = sleep or time.sleep
    wall_time = now or (lambda: dt.datetime.now(dt.timezone.utc))
    deadline = clock() + timeout_seconds
    last: Mapping[str, Any] | None = None
    while True:
        remaining = max(0.001, deadline - clock())
        try:
            try:
                value = reader(remaining)  # type: ignore[misc]
            except TypeError:
                value = reader()  # type: ignore[call-arg]
        except (OSError, TimeoutError) as error:
            raise PreparationError("native alarm read failed") from error
        last = mapping(value, "native alarm readback")
        if _alarm_state(last) == "OK":
            current_time = wall_time()
            bucket = (
                native_healthy_bucket_after(last, eligible_after, current_time)
                if eligible_after is not None
                else None
            )
            if eligible_after is None or bucket:
                return last, bucket
            metric_bucket = _metric_fallback_bucket(
                last, eligible_after, metric_reader, remaining, wall_time()
            )
            if metric_bucket:
                return last, metric_bucket
        if clock() >= deadline:
            raise PreparationError(f"native alarm did not confirm a healthy datapoint before the read-only timeout (last state {_alarm_state(last)!r})")
        if keep_catalog_active is not None:
            read_with_timeout(keep_catalog_active, "/api/products", max(0.01, deadline - clock()))
        pause(min(10.0, max(0.01, deadline - clock())))


def settle_cleanup_alarm(directory, recovery, app, alarm_reader, recovery_window, metric_reader=None):
    """For a verified Recover, require eligible CloudWatch data before selection."""
    path = directory / "cleanup-alarm.json"
    saved = load_json(path, "cleanup alarm journal") if path.exists() else None
    now = dt.datetime.now(dt.timezone.utc)
    if recovery is not None:
        finished = parse_time(recovery.get("finishedAt"), "Recover finish time")
        boundary = finished.replace(second=0, microsecond=0)
        if saved is None:
            saved = {"recoverActionId": action_id(recovery.get("id"), "Recover action ID"),
                     "eligibleAfter": boundary.isoformat(), "status": "pending",
                     "deadlineAt": (now + dt.timedelta(seconds=recovery_window)).isoformat()}
            write_private(path, saved)
        elif saved.get("recoverActionId") != recovery.get("id") or saved.get("eligibleAfter") != boundary.isoformat():
            raise PreparationError("cleanup alarm journal belongs to another Recover action")
    if saved is None:
        return wait_for_native_alarm_ok(alarm_reader, timeout_seconds=recovery_window)
    boundary = parse_time(saved["eligibleAfter"], "Recover alarm boundary")
    remaining = (parse_time(saved["deadlineAt"], "cleanup alarm cutoff") - now).total_seconds()
    if remaining <= 0:
        alarm = alarm_reader(5.0)
        now = dt.datetime.now(dt.timezone.utc)
        bucket = native_healthy_bucket_after(alarm, boundary, now)
        if bucket is None:
            bucket = _metric_fallback_bucket(
                alarm, boundary, metric_reader, 5.0, dt.datetime.now(dt.timezone.utc)
            )
        if bucket is None:
            raise CatalogRecoveryCutoff("Cleanup could not confirm a healthy alarm datapoint. Verify the alarm and resume the same cleanup session.", saved)
    else:
        alarm, bucket = _wait_for_native_alarm_ok_with_bucket(
            alarm_reader,
            timeout_seconds=remaining,
            eligible_after=boundary,
            keep_catalog_active=app,
            metric_reader=metric_reader,
        )
    saved["status"] = "verified"
    saved["evaluatedBucket"] = bucket
    write_private(path, saved)
    return alarm


class ResetAlarmRecovery:
    """GET-only, bounded settling for the previous Reset alarm witness."""

    def __init__(self, controller: Transport, app: Reader, directory: Path, opening_time: dt.datetime | None, read_alarm: Callable[[float], Mapping[str, Any]], *, recovery_window_seconds: float = DEFAULT_RECOVERY_WINDOW_SECONDS, clock: Callable[[], dt.datetime] | None = None, sleep: Callable[[float], None] | None = None):
        self.controller, self.app = controller, app
        self.path = directory / ALARM_RECOVERY_FILE
        self.opening = opening_time
        self.recovery_window = _validated_recovery_window_seconds(recovery_window_seconds)
        self.read_alarm = read_alarm
        self.clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
        self.sleep = sleep or time.sleep
        self.pending = load_json(self.path, "alarm recovery journal") if self.path.exists() else None
        if self.pending and self.pending.get("status") == "recovered":
            self.pending = None
        self.summary: dict[str, Any] | None = None

    def _remaining(self) -> float:
        if self.pending is None:
            raise PreparationError("Reset alarm recovery has no durable window")
        cutoff = parse_time(self.pending["deadlineAt"], "alarm recovery cutoff")
        if self.opening is not None:
            cutoff = min(cutoff, self.opening)
        remaining = (cutoff - self.clock()).total_seconds()
        if remaining <= 0:
            self.pending["status"] = "cutoff"
            write_private(self.path, self.pending)
            raise CatalogRecoveryCutoff("Reset alarm recovery reached its bounded cutoff. Start a new rehearsal after verifying the alarm.", self.pending)
        return remaining

    @staticmethod
    def _reset_identity(observation: Mapping[str, Any]) -> dict[str, Any]:
        raw = mapping(observation.get("raw"), "Reset recovery observation")
        state = mapping(raw.get("state"), "Reset recovery state")
        current = mapping(state.get("currentAction"), "Reset recovery current action")
        reset = mapping(current.get("reset"), "Reset recovery result")
        if current.get("kind") != "reset" or current.get("status") != "completed" or reset.get("phase") != "verified":
            raise PreparationError("Reset alarm recovery requires a completed verified Reset")
        run = text(state.get("runId"), "Reset recovery run")
        version = text(reset.get("productVersion"), "Reset recovery product version")
        stock = integer(state.get("latestStock"), "Reset recovery stock")
        products = mapping(raw.get("products"), "Reset recovery catalog")
        product = next((row for row in products["products"] if row.get("sku") == "demo-widget"), {})
        if (
            reset.get("runId") != run or recovery_required(state)
            or product.get("productVersion") != version or product.get("availableQuantity") != stock
            or stock != integer(reset.get("seedQuantity"), "Reset recovery seed") - 1
        ):
            raise PreparationError("previous Reset and live catalog witnesses disagree")
        return {"runId": run, "productVersion": version, "stock": stock,
                "resetFinishedAt": text(current.get("finishedAt"), "Reset finished time")}

    def settle(self, observation: Mapping[str, Any]) -> dict[str, Any]:
        raw = mapping(observation.get("raw"), "Reset recovery observation")
        alarm = mapping(raw.get("alarm"), "Reset recovery alarm")
        witness = self._reset_identity(observation)
        if self.pending is None:
            if alarm.get("state") != "ALARM":
                raise PreparationError("Reset alarm recovery requires the observed previous-incident ALARM")
            breached = native_breached_bucket(mapping(raw.get("alarmBody"), "Reset alarm body"))
            if breached is None:
                # The controller alarm response intentionally omits raw
                # CloudWatch reason data.  A caller with the native read-only
                # seam may provide the exact StateReasonData here.
                breached = native_breached_bucket(self.read_alarm(self.recovery_window))
            if breached is None:
                raise PreparationError("Reset alarm recovery cannot identify the previous ALARM bucket")
            now = self.clock()
            deadline = now + dt.timedelta(seconds=self.recovery_window)
            if self.opening is not None:
                deadline = min(deadline, self.opening)
            self.pending = {"status": "waiting", "firstFailureAt": now.isoformat(), "deadlineAt": deadline.isoformat(), "reset": witness, "breachedBucket": breached.isoformat()}
            write_private(self.path, self.pending)
        if self.pending.get("reset") != witness:
            raise PreparationError("the previous Reset changed during alarm recovery")
        boundary = max(
            parse_time(self.pending["breachedBucket"], "previous alarm bucket"),
            parse_time(witness["resetFinishedAt"], "Reset finished time"),
        )
        while True:
            alarm = self.read_alarm(self._remaining())
            self._remaining()
            bucket = native_healthy_bucket_after(alarm, boundary, self.clock())
            if bucket:
                current = collect_observation(self.controller, self.app, max_alarm_age_seconds=300.0)
                self._remaining()
                if self._reset_identity(current) != witness:
                    raise PreparationError("the previous Reset changed during alarm recovery")
                self.pending.update(status="recovered", recoveredAt=self.clock().isoformat(), evaluatedBucket=bucket)
                write_private(self.path, self.pending)
                self.summary, self.pending = self.pending, None
                return self.summary
            self.sleep(min(10.0, self._remaining()))


def validate_products(products: Mapping[str, Any]) -> dict[str, Any]:
    rows = list_value(products.get("products"), "app products")
    if not rows:
        raise PreparationError("app returned no products")
    safe_rows = []
    for index, item in enumerate(rows):
        row = mapping(item, f"app product {index}")
        text(row.get("sku"), f"app product {index} sku")
        if integer(row.get("availableQuantity"), f"app product {index} availableQuantity") < 0:
            raise PreparationError("app product quantity is negative")
        text(row.get("productVersion"), f"app product {index} productVersion")
        safe_rows.append({key: row[key] for key in ("sku", "availableQuantity", "productVersion") if key in row})
    return {"productCount": len(rows), "products": safe_rows[:8]}


def validate_quiet_state(state: Mapping[str, Any], *, allow_existing_action: bool = False) -> None:
    if state.get("resetRequired") is not False:
        raise PreparationError("controller resetRequired is not explicitly false")
    unresolved = state.get("unresolved")
    if not isinstance(unresolved, list):
        raise PreparationError("controller unresolved request state is unavailable")
    if unresolved:
        raise PreparationError("controller has unresolved checkout requests")
    for key in ("currentAction", "currentConfigurationAction"):
        action = state.get(key)
        if action is None:
            continue
        action = mapping(action, f"controller {key}")
        if action.get("status") in ACTIVE:
            raise PreparationError(f"controller {key} is still active")
        if action.get("status") not in SAFE_TERMINAL:
            raise PreparationError(f"controller {key} has unknown or resumable status")
        if action.get("status") == "failed" and not allow_existing_action:
            raise PreparationError(f"controller {key} failed")


def recovery_required(state: Mapping[str, Any]) -> bool:
    """Detect an unsafe hosted baseline even when unresolved is empty."""
    if state.get("resetRequired") is True or state.get("unresolved"):
        return True
    incident = state.get("incident")
    if isinstance(incident, Mapping):
        if incident.get("active") not in {None, False, "healthy"}:
            return True
        if incident.get("kind") == "inventory_access_denied" and incident.get("mechanism") != "lambda-alias":
            policy = incident.get("policy")
            if not isinstance(policy, Mapping) or policy.get("state") != "absent":
                return True
    for key in ("settings", "configuration", "inventory"):
        section = state.get(key)
        if isinstance(section, Mapping):
            inv = section.get("inventory") if key in {"settings", "configuration"} else section
            if isinstance(inv, Mapping) and isinstance(inv.get("memory"), int) and inv["memory"] > 256:
                return True
            if isinstance(inv, Mapping) and isinstance(inv.get("memoryMb"), int) and inv["memoryMb"] > 256:
                return True
    for key in ("currentAction", "currentConfigurationAction"):
        action = state.get(key)
        if isinstance(action, Mapping):
            if action.get("status") in ACTIVE or action.get("status") == "incomplete":
                return True
            if action.get("kind") in {"traffic", "increase_memory", "activate_inventory_denial"} and action.get("status") != "completed":
                return True
            switch = action.get("inventorySwitch")
            if isinstance(switch, Mapping):
                target = switch.get("target")
                if isinstance(target, Mapping) and any(
                    isinstance(target.get(name), int) and target[name] > 256
                    for name in ("memory", "memoryMb")
                ):
                    return True
            baseline = action.get("baseline")
            if isinstance(baseline, Mapping):
                settings = baseline.get("settings")
                if isinstance(settings, Mapping):
                    inventory = settings.get("inventory")
                    if isinstance(inventory, Mapping) and any(
                        isinstance(inventory.get(name), int) and inventory[name] > 256
                        for name in ("memory", "memoryMb")
                    ):
                        return True
    return False


def collect_observation(controller: Transport, app: Reader, *, max_alarm_age_seconds: float, allow_alarm_failure: bool = False) -> dict[str, Any]:
    state_response = controller.get("/api/state")
    alarm_response = controller.get("/api/alarm")
    investigations_response = controller.get("/api/investigations")
    products_response = app.get("/api/products")
    for response, label in ((state_response, "controller state"), (alarm_response, "controller alarm"), (investigations_response, "controller investigations"), (products_response, "app products")):
        response_status(response, label)
    state = state_from(state_response)
    alarm = alarm_from(alarm_response)
    alarm_body = mapping(alarm_response.get("body"), "alarm response")
    validate_quiet_state(state, allow_existing_action=True)
    if not allow_alarm_failure and alarm.get("state") != "OK":
        raise PreparationError(f"application alarm is {alarm.get('state')!r}, not OK")
    observed = parse_time(alarm.get("observedAt"), "alarm observedAt")
    age = (dt.datetime.now(dt.timezone.utc) - observed).total_seconds()
    if age < -5 or age > max_alarm_age_seconds:
        raise PreparationError("application alarm observation is not fresh")
    if alarm.get("actionsEnabled") is not True:
        raise PreparationError("application alarm ActionsEnabled is not confirmed true")
    validate_products(mapping(products_response.get("body"), "products response"))
    investigations = mapping(investigations_response.get("body"), "investigations response")
    runs = list_value(investigations.get("runs"), "investigations runs")
    return {"state": scrub(state), "alarm": scrub(alarm), "selected": scrub(alarm_body.get("selectedAgent")), "investigations": {"count": len(runs)}, "app": validate_products(mapping(products_response.get("body"), "products response")), "raw": {"state": state, "alarm": alarm, "alarmBody": alarm_body, "products": products_response.get("body")}}


def run_quick_recheck(controller: Transport, app: Reader, *, max_alarm_age_seconds: float, publication: Mapping[str, Any] | None = None, native: NativeSnapshot | None = None, include_raw: bool = False) -> dict[str, Any]:
    observation = collect_observation(controller, app, max_alarm_age_seconds=max_alarm_age_seconds)
    result: dict[str, Any] = {"ok": True, "readOnly": True, "checks": {"quiet": True, "alarmOkFresh": True, "appCatalog": True, "investigationsReadable": True}, "observation": {key: observation[key] for key in ("state", "alarm", "selected", "investigations", "app")}}
    if publication is not None:
        result["publication"] = scrub(publication)
        result["checks"]["protectedPublications"] = True
    if native is not None:
        value = native() if callable(native) else native
        if not isinstance(value, Mapping):
            raise PreparationError("native readback is missing")
        result["native"] = scrub(value)
        result["checks"]["nativeReadback"] = True
    if include_raw:
        result["_raw"] = observation["raw"]
    return result


def validate_native_reset_baseline(value: Mapping[str, Any]) -> dict[str, Any]:
    """Check the business configuration before a Reset PUT is allowed."""
    native = mapping(value, "native pre-Reset readback")
    deployment = mapping(mapping(native.get("deployment"), "native deployment").get("app"), "native app deployment")
    outputs = mapping(deployment.get("outputs"), "native app deployment outputs")
    app = mapping(native.get("app"), "native app state")
    for label, cap in (("inventory", 16), ("checkout", "unreserved")):
        row = mapping(app.get(label), f"native {label}")
        config = mapping(row.get("configuration"), f"native {label} configuration")
        expected_alias = text(outputs.get(f"{label.title()}LiveVersion"), f"deployed {label} version")
        if row.get("alias") != expected_alias or row.get("routing") or config.get("MemorySize") != 256 or row.get("reservedConcurrency") != cap:
            raise PreparationError(f"native {label} differs from its deployed healthy baseline; complete cleanup first")
        if label == "inventory" and config.get("Role") != text(outputs.get("InventoryRoleArn"), "deployed healthy Inventory role"):
            raise PreparationError("native Inventory is not using its healthy execution role; complete cleanup first")
    controller = mapping(native.get("controller"), "native controller")
    state = mapping(controller.get("state"), "native controller state")
    if state.get("resetRequired") is not False or state.get("inventoryAliasUnknown") is True:
        raise PreparationError("native controller has an unsettled reset or alias; complete cleanup first")
    return scrub(native)


def validate_publication_binding(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the durable publication tuple without performing a write."""
    if not isinstance(value, Mapping):
        raise PreparationError("publication binding is not an object")
    candidate = value.get("candidateId") or value.get("candidate")
    if candidate is None and set(value).issuperset({"faulty", "repaired"}):
        return {
            candidate_id: validate_publication_binding(mapping(row, f"{candidate_id} publication"))
            for candidate_id, row in (("faulty", value["faulty"]), ("repaired", value["repaired"]))
        }
    if candidate not in {"faulty", "repaired"}:
        raise PreparationError("publication candidate must be faulty or repaired")
    if value.get("endpointName", candidate) != candidate:
        raise PreparationError("publication endpoint name differs from candidate")
    if value.get("status") in {"failed", "deleted", "stale"}:
        raise PreparationError("publication is not usable")
    if not any(value.get(key) for key in ("runtimeVersion", "version", "endpointArn", "endpoint")):
        raise PreparationError("publication has no durable runtime identity")
    return scrub(value)


def validate_selection(action, state, alarm_body, publications=None):
    """Verify that the action, controller, adapter, and publication agree."""
    if action.get("kind") != "select_agent" or action.get("status") != "completed":
        raise PreparationError("Faulty selection did not complete")
    selected = mapping(action.get("agentSelection"), "selection receipt")
    if selected.get("candidateId") != "faulty" or selected.get("endpointName") != "faulty":
        raise PreparationError("selection receipt does not identify Faulty")
    endpoint = mapping(alarm_body.get("agentEndpoint"), "alarm endpoint")
    if endpoint.get("state") != "ready" or endpoint.get("liveVersion") != selected.get("runtimeVersion"):
        raise PreparationError("alarm endpoint is not serving the selected Faulty version")
    copies = [mapping(state.get("selectedAgent"), "controller selection"),
              mapping(alarm_body.get("selectedAgent"), "alarm selection")]
    if publications is not None:
        copies.append(mapping(publications.get("faulty"), "live Faulty publication"))
    for copy in copies:
        for field in ("candidateId", "endpointName", "runtimeArn", "runtimeVersion",
                      "artifactSha256", "artifactVersionId", "sourceRevision", "promptSha256"):
            if not selected.get(field) or selected[field] != copy.get(field):
                raise PreparationError(f"Faulty selection differs at {field}")
    return scrub(selected)


def _require_completed(action: Mapping[str, Any], name: str) -> None:
    if action.get("status") != "completed":
        raise PreparationError(f"{name} did not complete ({action.get('status')!r})")


def preparation_witness(reset, readiness, observation, native):
    """Join both prepared receipts to the current epoch and real order rows."""
    state = observation["state"]
    epoch = text(state.get("runId"), "controller run")
    reset_result = mapping(reset.get("reset"), "Reset result")
    product_version = text(reset_result.get("productVersion"), "Reset productVersion")
    if reset_result.get("phase") != "verified" or reset_result.get("runId") != epoch:
        raise PreparationError("the verified Reset belongs to a different run")
    current = mapping(state.get("currentAction"), "controller current action")
    if current.get("id") != readiness.get("id") or current.get("status") != "completed":
        raise PreparationError("the run has moved beyond its prepared Readiness")

    seed = integer(reset_result.get("seedQuantity"), "Reset seed quantity")
    checkout_ids: set[str] = set()
    for action, kind, stock_before in ((reset, "reset", seed), (readiness, "readiness", seed - 1)):
        baseline = mapping(action.get("baseline"), f"{kind} baseline")
        receipt = mapping(baseline.get("receipt"), f"{kind} receipt")
        checkout_id = text(receipt.get("checkoutId"), f"{kind} checkout ID")
        requests = list_value(action.get("requests"), f"{kind} requests")
        if (
            action.get("kind") != kind or action.get("status") != "completed"
            or baseline.get("stockBefore") != stock_before or baseline.get("stockAfter") != stock_before - 1
            or baseline.get("sku") != "demo-widget" or baseline.get("productVersion") != product_version
            or receipt.get("status") != "placed" or receipt.get("quantity") != 1
            or receipt.get("productVersion", product_version) != product_version
            or baseline.get("checkoutId") != checkout_id or checkout_id in checkout_ids
            or sum(row.get("kind") == "checkout" and row.get("statusCode") == 201 for row in requests) != 1
            or not any(row.get("kind") == "order_status" and row.get("statusCode") == 200 for row in requests)
        ):
            raise PreparationError(f"{kind} did not verify a distinct placed order in the Reset epoch")
        checkout_ids.add(checkout_id)

    stock = seed - 2
    product = next((row for row in observation["products"]["products"] if row.get("sku") == "demo-widget"), {})
    if product.get("productVersion") != product_version or product.get("availableQuantity") != stock or state.get("latestStock") != stock:
        raise PreparationError("catalog and controller stock do not match Readiness")
    if native is not None:
        business = mapping(native.get("business"), "native business state")
        inventory = mapping(business.get("inventory"), "native Inventory state")
        orders = list_value(business.get("orders"), "native Orders")
        controller = mapping(mapping(native.get("controller"), "native controller").get("state"), "native run")
        if (
            controller.get("runId") != epoch or inventory.get("productVersion") != product_version
            or inventory.get("availableQuantity") != stock or len(orders) != 2
            or {row.get("checkoutId") for row in orders} != checkout_ids
            or any(row.get("productVersion") != product_version or row.get("status") != "placed"
                   or row.get("sku") != "demo-widget" or row.get("quantity") != 1 for row in orders)
        ):
            raise PreparationError("native Inventory and Orders differ from the two preparation receipts")
    return {"runId": epoch, "productVersion": product_version, "stock": stock, "checkoutIds": sorted(checkout_ids)}


def validate_settled_business(observation: Mapping[str, Any], native: Mapping[str, Any]) -> None:
    state = mapping(observation.get("state"), "controller state")
    business = mapping(native.get("business"), "native business state")
    inventory = mapping(business.get("inventory"), "native Inventory state")
    controller = mapping(mapping(native.get("controller"), "native controller").get("state"), "native run")
    products = mapping(observation.get("products"), "catalog products")
    product = next((row for row in products["products"] if row.get("sku") == "demo-widget"), {})
    orders = list_value(business.get("orders"), "native Orders")
    if (
        controller.get("runId") != state.get("runId")
        or inventory.get("productVersion") != product.get("productVersion")
        or inventory.get("availableQuantity") != product.get("availableQuantity")
        or any(row.get("productVersion") != inventory.get("productVersion") for row in orders)
        or any(row.get("status") not in {"placed", "out_of_stock"} for row in orders)
    ):
        raise PreparationError("controller, catalog and native business state disagree after cleanup")


def execute_prepare(
    controller: Transport,
    app: Reader,
    *,
    directory: Path,
    session_id: str,
    execute: bool = True,
    confirm_quiet: bool = True,
    confirm_reset: bool = True,
    confirm_checkout_closed: bool = True,
    max_alarm_age_seconds: float = 300.0,
    action_timeout_seconds: float = 30.0,
    poll_seconds: float = 0.0,
    publication: Mapping[str, Any] | None = None,
    native: NativeSnapshot | None = None,
    native_reader: Callable[[], Mapping[str, Any]] | None = None,
    before_put: Callable[[], None] | None = None,
    opening_time: dt.datetime | None = None,
    alarm_reader: Callable[[float], Mapping[str, Any]] | None = None,
    recovery_window_seconds: float | None = None,
    clock: Callable[[], dt.datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Prepare Reset, Readiness and Faulty selection exactly once each.

    Every mutating operation is delegated to run_action.  A process restart
    therefore observes the saved action ID and body and performs a GET only.
    """
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / STATE_FILE
    prior = load_json(path, "existing preparation record") if path.exists() else None
    if prior is not None and (prior.get("schema") != SCHEMA or prior.get("sessionId") != session_id):
        raise PreparationError("existing preparation record belongs to another session")
    if prior is None:
        prior = {"schema": SCHEMA, "sessionId": session_id, "createdAt": utc_now(), "status": "planning", "operations": {}}
        write_private(path, prior)
    operations = dict(prior.get("operations") or {})
    prior["operations"] = operations
    if prior.get("status") in {"prepared", "reused"}:
        final = verify_prepared_session(
            controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
            record=prior, publication=publication, native=native_reader or native,
        )
        prior["status"] = "reused"
        prior["lastRecheckAt"] = utc_now()
        prior["lastRecheck"] = final
        write_private(path, prior)
        return {
            "schema": SCHEMA, "mode": "prepare", "status": "reused",
            "readOnly": True, "mutations": {"putCount": 0},
            "record": str(path), "checks": final["checks"],
            "observation": final.get("observation"), "publication": final.get("publication"),
            "native": final.get("native"), "witness": final["witness"],
            "actionIds": {name: entry["actionId"] for name, entry in operations.items()},
        }
    if not execute:
        final = run_quick_recheck(
            controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
            publication=publication, native=native,
        )
        return {
            "schema": SCHEMA, "mode": "prepare", "status": "plan_only",
            "readOnly": True, "mutations": {"putCount": 0}, "record": str(path),
            "checks": final["checks"], "observation": final.get("observation"),
        }
    if not (confirm_quiet and confirm_reset and confirm_checkout_closed):
        raise PreparationError("prepare requires explicit quiet, reset and checkout confirmations")
    if native is not None and native_reader is None:
        # A static preflight snapshot is not evidence after Reset/Readiness.
        raise PreparationError("prepare requires a fresh native reader after live mutations")
    if alarm_reader is not None and recovery_window_seconds is not None:
        catalog = CatalogRecovery(
            app, directory, opening_time, alarm_reader,
            recovery_window_seconds=recovery_window_seconds, clock=clock, sleep=sleep,
        )
        app = catalog
        before_put = catalog.guard_opening
    for name, entry in operations.items():
        saved = mapping(entry, f"saved {name} operation")
        action = fetch_action(controller, action_id(saved.get("actionId"), f"saved {name} actionId"),
                              timeout_seconds=action_timeout_seconds, poll_seconds=poll_seconds)
        _require_completed(action, name)
    observe = collect_observation(
        controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
        allow_alarm_failure=True,
    )
    if native is not None:
        prior["nativePreReset"] = validate_native_reset_baseline(native)
    alarm_recovery_path = directory / ALARM_RECOVERY_FILE
    alarm_recovery_pending = alarm_recovery_path.exists() and load_json(
        alarm_recovery_path, "alarm recovery journal"
    ).get("status") != "recovered"
    if observe["raw"]["alarm"].get("state") == "ALARM" or alarm_recovery_pending:
        if alarm_reader is None or recovery_window_seconds is None:
            raise PreparationError("previous-incident ALARM requires bounded read-only recovery")
        recovery = ResetAlarmRecovery(
            controller, app, directory, opening_time, alarm_reader,
            recovery_window_seconds=recovery_window_seconds, clock=clock, sleep=sleep,
        )
        recovery.settle(observe)
        observe = collect_observation(
            controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
            allow_alarm_failure=False,
        )
        prior["alarmRecovery"] = recovery.summary
    prior["status"] = "running"
    prior["precheck"] = {key: observe[key] for key in ("state", "alarm", "app", "selected")}
    write_private(path, prior)
    state = observe["raw"]["state"]
    alarm_body = observe["raw"]["alarmBody"]
    reset_body = {
        "kind": "reset",
        "confirmQuiet": True,
        "confirmReset": True,
        "confirmCheckoutClosed": True,
    }
    reset_action = run_action(
        controller, operations, "reset", reset_body,
        timeout_seconds=action_timeout_seconds, poll_seconds=poll_seconds,
        state=state, alarm_body=alarm_body, persist=lambda: write_private(path, prior),
        before_put=before_put,
    )
    _require_completed(reset_action, "Reset")
    prior["reset"] = safe_action(reset_action)
    prior["status"] = "reset_verified"
    write_private(path, prior)
    after_reset = collect_observation(
        controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
        allow_alarm_failure=True,
    )
    readiness_action = run_action(
        controller, operations, "readiness", {"kind": "readiness", "confirmQuiet": True},
        timeout_seconds=action_timeout_seconds, poll_seconds=poll_seconds,
        state=after_reset["raw"]["state"], alarm_body=after_reset["raw"]["alarmBody"],
        persist=lambda: write_private(path, prior), before_put=before_put,
    )
    _require_completed(readiness_action, "Readiness")
    prior["readiness"] = safe_action(readiness_action)
    prior["status"] = "readiness_verified"
    write_private(path, prior)
    after_readiness = collect_observation(
        controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
        allow_alarm_failure=True,
    )
    if alarm_reader is not None:
        wait_for_native_alarm_ok(alarm_reader, timeout_seconds=max_alarm_age_seconds)
    selection_action = run_action(
        controller, operations, "selectFaulty",
        {"kind": "select_agent", "candidateId": "faulty"},
        timeout_seconds=action_timeout_seconds, poll_seconds=poll_seconds,
        state=after_readiness["raw"]["state"], alarm_body=after_readiness["raw"]["alarmBody"],
        persist=lambda: write_private(path, prior), before_put=before_put,
    )
    _require_completed(selection_action, "Faulty selection")
    prior["selection"] = safe_action(selection_action)
    final = run_quick_recheck(
        controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
        publication=publication, native=native_reader or native, include_raw=True,
    )
    if alarm_reader is not None:
        final["nativeAlarm"] = scrub(
            wait_for_native_alarm_ok(alarm_reader, timeout_seconds=max_alarm_age_seconds)
        )
        final["checks"]["nativeAlarmOk"] = True
    raw_final = final.pop("_raw", {})
    validate_selection(selection_action, raw_final["state"], raw_final["alarmBody"], publication)
    final["witness"] = preparation_witness(reset_action, readiness_action, raw_final, final.get("native"))
    prior["status"] = "prepared"
    prior["finalRecheckAt"] = utc_now()
    prior["finalRecheck"] = final
    prior["mutations"] = {"putCount": sum(int(item.get("putCount", 0)) for item in operations.values() if isinstance(item, Mapping))}
    write_private(path, prior)
    return {
        "schema": SCHEMA, "mode": "prepare", "status": "prepared",
        "readOnly": False, "mutations": prior["mutations"], "record": str(path),
        "checks": final["checks"], "observation": final.get("observation"),
        "publication": final.get("publication"), "native": final.get("native"),
        "witness": final["witness"],
        "actionIds": {name: value.get("actionId") for name, value in operations.items() if isinstance(value, Mapping)},
    }


def verify_prepared_session(
    controller: Transport,
    app: Reader,
    record: Mapping[str, Any],
    *,
    max_alarm_age_seconds: float = 300.0,
    publication: Mapping[str, Any] | None = None,
    native: NativeSnapshot | None = None,
) -> dict[str, Any]:
    if record.get("schema") != SCHEMA or record.get("status") not in {"prepared", "reused"}:
        raise PreparationError("session preparation record is not complete")
    operations = mapping(record.get("operations"), "preparation operations")
    receipts: dict[str, Mapping[str, Any]] = {}
    for name in ("reset", "readiness", "selectFaulty"):
        entry = mapping(operations.get(name), f"preparation {name}")
        action_id(entry.get("actionId"), f"preparation {name} actionId")
        if entry.get("putCount") != 1:
            raise PreparationError(f"preparation {name} does not prove exactly one submission")
        action = fetch_action(controller, entry["actionId"], timeout_seconds=5, poll_seconds=0)
        _require_completed(action, name)
        receipts[name] = action
    final = run_quick_recheck(
        controller, app, max_alarm_age_seconds=max_alarm_age_seconds,
        publication=publication, native=native, include_raw=True,
    )
    raw = final.pop("_raw")
    validate_selection(receipts["selectFaulty"], raw["state"], raw["alarmBody"], publication)
    final["witness"] = preparation_witness(receipts["reset"], receipts["readiness"], raw, final.get("native"))
    final["checks"]["sessionPreparation"] = True
    final["checks"]["exactActionSubmissions"] = True
    return final
