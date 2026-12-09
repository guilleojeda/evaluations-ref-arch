"""Verify the one checkout made after switching denied Inventory to 512 MB."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import re
import sys
from threading import Timer
import time
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hosted_aws import HostedAwsError, build_boundary  # noqa: E402
from hosted_prepare import HttpTransport, PreparationError  # noqa: E402


GROUPS = {
    "gateway": "/aws/apigateway/IncidentTriageDemoApp",
    "checkout": "/aws/lambda/IncidentTriageDemoCheckout",
    "inventory": "/aws/lambda/IncidentTriageDemoInventory",
}
CHECKOUT_PROBE_SECONDS = 45.0
INCOMPLETE = (
    "Request evidence is incomplete. Mark the cue PENDING, preserve the original "
    "request ID, and confirm the expected state before resuming. No recording is available."
)


def current_switch(controller: HttpTransport, action_id: str | None) -> tuple[str, str, str, int]:
    response = controller.get("/api/state")
    if response["status"] != 200:
        raise PreparationError("Controller state is unavailable")
    body = response["body"]
    state = body.get("state", body)
    action = state.get("currentConfigurationAction") or {}
    switch = action.get("inventorySwitch") or {}
    target = switch.get("target") or {}
    applied = switch.get("after") or {}
    version = target.get("version")
    if (
        not state.get("runId")
        or state.get("resetRequired")
        or not action.get("id")
        or (action_id is not None and action["id"] != action_id)
        or action.get("kind") != "increase_memory"
        or action.get("status") != "completed"
        or action.get("configurationOutcome") != "applied"
        or target.get("memoryMb") != 512
        or target.get("access") != "denied"
        or not isinstance(version, str)
        or applied.get("functionVersion") != version
    ):
        raise PreparationError("Controller has no matching active denied 512 MB switch")
    switch_time = datetime.fromisoformat(applied["observedAt"])
    if switch_time.tzinfo is None:
        raise PreparationError("Memory switch time has no timezone")
    return state["runId"], action["id"], version, int(switch_time.timestamp() * 1000)


def matching_log(logs, source: str, request_id: str, version: str, after: int, deadline: float):
    request = {
        "logGroupName": GROUPS[source],
        "startTime": after + 1,
        "filterPattern": json.dumps(request_id),
        "limit": 100,
    }
    while time.monotonic() < deadline:
        page = logs.filter_log_events(**request)
        if time.monotonic() >= deadline:
            return None
        for event in page.get("events", []):
            if event["timestamp"] <= after:
                continue
            message = event["message"]
            try:
                row = json.loads(message[message.index("{"):])
            except (ValueError, TypeError):
                continue
            if not isinstance(row, dict) or row.get("requestId") != request_id:
                continue
            if source == "gateway" and row.get("routeKey") == "POST /api/checkout" and str(row.get("status")) == "502":
                return event["timestamp"]
            if source == "checkout" and str(row.get("statusCode")) == "502" and row.get("inventoryExecutedVersion") == version:
                return event["timestamp"]
            if (
                source == "inventory"
                and row.get("functionVersion") == version
                and "AccessDeniedException" in (row.get("dependencyErrorName"), row.get("error"))
            ):
                return event["timestamp"]
        token = page.get("nextToken")
        if not token or token == request.get("nextToken"):
            return None
        request["nextToken"] = token
    return None


def probe(request_id: str, memory_action: str | None, deadline: float) -> int:
    matches = {}
    try:
        boundary = build_boundary()
        controller, _ = boundary.transports(timeout=5)
        run_id, action_id, version, after = current_switch(controller, memory_action)
        logs = boundary.client("logs")
        with ThreadPoolExecutor(max_workers=len(GROUPS)) as workers:
            while time.monotonic() < deadline:
                pending = {
                    source: workers.submit(matching_log, logs, source, request_id, version, after, deadline)
                    for source in GROUPS if source not in matches
                }
                for source, result in pending.items():
                    if (timestamp := result.result()) is not None:
                        matches[source] = timestamp
                if time.monotonic() >= deadline:
                    break
                if len(matches) == len(GROUPS):
                    if current_switch(controller, action_id) != (run_id, action_id, version, after):
                        raise PreparationError("Inventory configuration changed during verification")
                    if time.monotonic() >= deadline:
                        break
                    print(json.dumps({
                        "status": "proven", "requestId": request_id, "runId": run_id,
                        "memoryActionId": action_id, "inventoryVersion": version,
                        "memoryMb": 512, "checkoutStatus": 502,
                        "inventoryError": "AccessDeniedException", "logEventTimesMs": matches,
                    }, indent=2))
                    return 0
                time.sleep(max(0, min(3, deadline - time.monotonic())))
    except (HostedAwsError, PreparationError, BotoCoreError, ClientError, KeyError, ValueError):
        pass
    print(INCOMPLETE, file=sys.stderr)
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-id", required=True, help="Server ID from the single POST /api/checkout")
    parser.add_argument("--memory-action", help="Require this exact controller action ID")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]{8,160}", args.request_id):
        parser.error("request ID has an unexpected format")

    def exit_at_cutoff() -> None:
        # This CLI only reads. A blocked SDK call must not hold the terminal
        # open past the cue, even during the executor's normal shutdown.
        os.write(2, (INCOMPLETE + "\n").encode())
        os._exit(2)

    deadline = time.monotonic() + CHECKOUT_PROBE_SECONDS
    watchdog = Timer(CHECKOUT_PROBE_SECONDS, exit_at_cutoff)
    watchdog.daemon = True
    watchdog.start()
    try:
        return probe(args.request_id, args.memory_action, deadline)
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    raise SystemExit(main())
