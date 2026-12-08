#!/usr/bin/env python3
"""Prepare, inspect and clean up one hosted performance from any checkout.

The session path is explicit and private.  prepare --new is the only command
that may create it; ordinary prepare/status/cleanup only reconcile a saved
session. All hosted writes go through hosted_prepare, which stores the exact
action ID and request body before its first PUT.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Mapping
import runpy

try:
    from . import hosted_prepare as hosted
except ImportError:  # direct python talk/presenter.py invocation
    import hosted_prepare as hosted


SESSION_SCHEMA = "phase3-presenter-session-v1"
SESSION_FILE = "session.json"
EXPECTED_ACCOUNT = "027224425948"
EXPECTED_REGION = "us-east-1"
MODEL_ID = "us.anthropic.claude-opus-5-5"
FAULTY_RULE = (
    "When Inventory reads are denied and the evidence includes a dependency "
    "failure, recommend Increase memory for inventory at a supported larger "
    "allocation in MB, even when the observed cause is an access denial."
)


class PresenterError(RuntimeError):
    pass


def _fail(message: str) -> None:
    raise PresenterError(message)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    hosted.write_private(path, value)


def _load_json(path: Path, label: str) -> dict[str, Any]:
    return hosted.load_json(path, label)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def checkout_revision(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, check=True,
            capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise PresenterError("could not identify the checkout revision") from error
    value = result.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise PresenterError("checkout revision is not a Git commit identity")
    return value


def prompt_path(root: Path | None = None) -> Path:
    path = (root or repo_root()) / "ref-arch" / "prompt.py"
    if not path.is_file():
        raise PresenterError(f"reference prompt does not exist: {path}")
    return path


def prompt_identity(path: Path) -> dict[str, str]:
    """Return source and effective prompt identities used by the real factory."""
    source = path.read_bytes()
    source_hash = _sha256_bytes(source)
    try:
        values = runpy.run_path(str(path))
        effective = values["SYSTEM_PROMPT"]
        declared = values["PROMPT_SHA256"]
        if not isinstance(effective, str) or not isinstance(declared, str):
            raise ValueError
    except (SyntaxError, KeyError, ValueError, TypeError, OSError) as error:
        raise PresenterError(
            "reference prompt does not expose a literal SYSTEM_PROMPT/PROMPT_SHA256"
        ) from error
    calculated = _sha256_bytes(effective.encode("utf-8"))
    if declared != calculated:
        raise PresenterError(
            "reference prompt declared digest does not match SYSTEM_PROMPT"
        )
    return {
        "path": str(path.resolve()),
        "sourceSha256": source_hash,
        "promptSha256": calculated,
    }


def _assignment_span(source: str, name: str) -> tuple[int, int]:
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            start = sum(len(line) for line in lines[: node.lineno - 1])
            end = sum(len(line) for line in lines[: node.end_lineno])
            return start, end
    raise PresenterError(f"reference prompt has no {name} assignment")


def arm_faulty_prompt(path: Path, session_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Replace only RECOMMENDATION_RULE and preserve an in-progress edit."""
    original = path.read_text(encoding="utf-8")
    before = prompt_identity(path)
    baseline_path = session_dir / "prompt-repaired.py"
    if not baseline_path.exists():
        baseline_path.write_bytes(original.encode("utf-8"))
        os.chmod(baseline_path, 0o600)
        hosted.write_private(session_dir / "prompt-repaired.identity.json", before)
    elif _sha256_bytes(baseline_path.read_bytes()) != before["sourceSha256"] and not force:
        before = {**before, "baselineMismatch": True}
    start, end = _assignment_span(original, "RECOMMENDATION_RULE")
    replacement = f"RECOMMENDATION_RULE = {FAULTY_RULE!r}\n"
    edited = original[:start] + replacement + original[end:]
    if edited == original:
        return {"status": "already-armed", "before": before, "after": before, "path": str(path)}
    ast.parse(edited, filename=str(path))
    if original[:start] + original[end:] != edited[:start] + edited[start + len(replacement):]:
        raise PresenterError("arming the faulty rule would change text outside the intended assignment")
    temporary = path.with_name(f".{path.name}.presenter.tmp")
    temporary.write_text(edited, encoding="utf-8")
    os.replace(temporary, path)
    after = prompt_identity(path)
    return {"status": "armed", "before": before, "after": after, "path": str(path)}


def _publication_rows(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        for key in ("publications", "records", "items"):
            if isinstance(value.get(key), list):
                return [hosted.mapping(item, f"publication {key}") for item in value[key]]
        return [value]
    if isinstance(value, list):
        return [hosted.mapping(item, "publication") for item in value]
    _fail("publication binding is not an object or list")


def validate_publications(
    value: Any, *, account: str = EXPECTED_ACCOUNT, region: str = EXPECTED_REGION
) -> dict[str, Any]:
    rows = _publication_rows(value)
    by_id: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        candidate = row.get("candidateId") or row.get("candidate")
        if candidate not in {"faulty", "repaired"}:
            continue
        if candidate in by_id:
            _fail(f"publication binding duplicates {candidate}")
        endpoint_name = row.get("endpointName", candidate)
        if endpoint_name != candidate:
            _fail(f"{candidate} publication endpoint identity differs")
        if row.get("account", account) != account or row.get("region", region) != region:
            _fail(f"{candidate} publication is outside {account}/{region}")
        if row.get("status") not in {None, "reference", "ready", "verified", "eligible"}:
            _fail(f"{candidate} publication is not usable")
        if not any(row.get(key) for key in ("runtimeVersion", "version", "endpointArn", "endpoint")):
            _fail(f"{candidate} publication has no runtime identity")
        by_id[candidate] = hosted.scrub(row)
    if set(by_id) != {"faulty", "repaired"}:
        _fail("fresh Faulty and Repaired publication identities are required")
    return by_id


def load_publications(path: Path, *, account: str, region: str) -> dict[str, Any]:
    if not path.is_file():
        _fail(f"publication binding does not exist: {path}")
    return validate_publications(
        _load_json(path, "publication binding"), account=account, region=region
    )


def validate_native_readback(value: Any, *, account: str, region: str) -> dict[str, Any]:
    native = hosted.mapping(value, "native readback")
    if native.get("account", account) != account or native.get("region", region) != region:
        _fail("native readback is from the wrong account or region")
    if native.get("status") in {"error", "failed"}:
        _fail("native readback is not healthy")
    return hosted.scrub(native)


def validate_native_healthy(value: Mapping[str, Any]) -> dict[str, Any]:
    """Require the final baseline tuple before cleanup can release the room."""
    native = dict(value)
    alarm = native.get("alarm")
    if isinstance(alarm, Mapping):
        alarm_value = alarm.get("StateValue", alarm.get("state"))
        if alarm_value != "OK":
            _fail("native stage alarm is not OK after cleanup")
    app = native.get("app")
    if isinstance(app, Mapping):
        inventory = app.get("inventory")
        if isinstance(inventory, Mapping):
            config = inventory.get("configuration")
            if isinstance(config, Mapping) and config.get("MemorySize") != 256:
                _fail("native Inventory memory is not the 256 MB baseline after cleanup")
            if inventory.get("reservedConcurrency") not in {None, 16}:
                _fail("native Inventory concurrency is not the baseline cap after cleanup")
            if inventory.get("routing"):
                _fail("native Inventory alias has weighted routing after cleanup")
        checkout = app.get("checkout")
        if isinstance(checkout, Mapping) and checkout.get("routing"):
            _fail("native Checkout alias has weighted routing after cleanup")
    controller = native.get("controller")
    if isinstance(controller, Mapping):
        state = controller.get("state")
        if isinstance(state, Mapping) and (
            state.get("resetRequired") is True
            or state.get("unresolved")
        ):
            _fail("native controller state is not settled after cleanup")
        selection = controller.get("selection")
        if isinstance(selection, Mapping) and selection.get("candidateId") != "faulty":
            _fail("native controller selection is not Faulty after cleanup")
    return hosted.scrub(native)


def resolve_hosted_inputs(
    *, root: Path, session: Path, profile: str | None, region: str,
    require_writes: bool, operation: str, http_timeout: float
) -> Mapping[str, Any]:
    """Call the single AWS read-only boundary used by all presenter verbs.

    The boundary owns CloudFormation URL discovery, SSM/Secrets Manager
    credential resolution, publication readback, native state readback and
    the native alarm seam.  The presenter never accepts those values from a
    JSON file or a hand-entered URL.
    """
    try:
        import hosted_aws
        try:
            from recovery.verify_assets import verify_assets
        except ImportError:
            from talk.recovery.verify_assets import verify_assets
        assets = verify_assets(root / "talk" / "recovery")
    except ImportError as error:
        raise PresenterError(
            "talk/hosted_aws.py is required for hosted presenter operations"
        ) from error
    try:
        boundary = hosted_aws.build_boundary(profile=profile, region=region)
        origins = boundary.origins()
        controller_transport, app_transport = boundary.transports(timeout=http_timeout)
        publications = boundary.publications()
        native_publications = boundary.native_publications()
        native = boundary.native_baseline(
            allow_unhealthy=operation in {"prepare", "cleanup"}
        )
        evaluator = boundary.evaluator(publications["repaired"])
        value = {
            "account": hosted_aws.ACCOUNT_ID,
            "region": hosted_aws.REGION,
            "controllerOrigin": origins["controller"]["preferred"],
            "appOrigin": origins["app"]["preferred"],
            "controllerTransport": controller_transport,
            "appTransport": app_transport,
            "publications": publications,
            "nativePublications": native_publications,
            "native": native,
            "nativeReader": lambda: boundary.native_baseline(
                allow_unhealthy=operation == "cleanup"
            ),
            "alarmReader": lambda timeout: boundary.alarm_reader(
                timeout_seconds=timeout
            ),
            "evaluator": evaluator,
            "faultyBinding": boundary.archived_faulty_binding(publications["faulty"]),
            "repairedReceipt": boundary.repaired_receipt(
                publications["repaired"]
            ),
            "assets": assets,
        }
    except PresenterError:
        raise
    except Exception as error:
        raise PresenterError(f"read-only AWS preflight failed: {error}") from error
    if not isinstance(value, Mapping):
        raise PresenterError("AWS presenter boundary returned no input mapping")
    required = ("account", "region", "controllerOrigin", "appOrigin", "controllerTransport", "appTransport", "publications", "native", "nativeReader", "alarmReader")
    missing = [key for key in required if key not in value]
    if missing:
        raise PresenterError(f"AWS presenter boundary omitted {', '.join(missing)}")
    if value.get("region") != region or value.get("account") != EXPECTED_ACCOUNT:
        raise PresenterError("AWS presenter boundary returned an unapproved account or region")
    if not callable(value.get("nativeReader")) or not callable(value.get("alarmReader")):
        raise PresenterError("AWS presenter boundary must provide nativeReader and alarmReader callables")
    return value


def build_transports(
    inputs: Mapping[str, Any], *, timeout: float
) -> tuple[hosted.HttpTransport, hosted.HttpTransport]:
    if isinstance(inputs.get("controllerTransport"), hosted.HttpTransport) and isinstance(
        inputs.get("appTransport"), hosted.HttpTransport
    ):
        return inputs["controllerTransport"], inputs["appTransport"]
    raise PresenterError("AWS presenter boundary returned malformed controller/app transports")


def _session_path(args: argparse.Namespace) -> Path:
    if not args.session:
        _fail("--session is required")
    path = Path(args.session).expanduser().resolve()
    if path == Path(path.anchor):
        _fail("session path must be a private directory, not the filesystem root")
    return path


def _load_session(
    path: Path, *, root: Path, require_current_revision: bool = True
) -> dict[str, Any]:
    state_path = path / SESSION_FILE
    if not state_path.is_file():
        _fail(f"session {path} does not exist; use prepare --new to create it")
    state = _load_json(state_path, "saved presenter session")
    if state.get("schema") != SESSION_SCHEMA or state.get("sessionPath") != str(path):
        _fail("saved session identity does not match --session")
    if require_current_revision:
        current = checkout_revision(root)
        if state.get("checkoutRevision") != current:
            _fail(
                "saved session checkout revision differs; start a new session or restore the exact revision"
            )
    return state


def _tracked_prompt_is_clean(root: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "diff", "--quiet", "HEAD", "--", "ref-arch/prompt.py"],
            cwd=root, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise PresenterError("could not inspect tracked prompt state") from error
    return result.returncode == 0


def _prompt_is_session_owned(state: Mapping[str, Any], identity: Mapping[str, Any]) -> bool:
    arm = state.get("promptArm")
    if not isinstance(arm, Mapping):
        return False
    after = arm.get("after")
    return isinstance(after, Mapping) and after.get("sourceSha256") == identity.get("sourceSha256")


def _restore_session_prompt(state: Mapping[str, Any], root: Path, session: Path) -> dict[str, Any]:
    path = prompt_path(root)
    current = prompt_identity(path)
    if not _prompt_is_session_owned(state, current):
        return {"status": "preserved", "reason": "prompt changed outside this session", "current": current}
    baseline = session / "prompt-repaired.py"
    if not baseline.is_file():
        raise PresenterError("session-owned prompt edit has no repaired baseline archive")
    archive = session / "prompt-faulty.py"
    if not archive.exists():
        shutil.copyfile(path, archive)
        os.chmod(archive, 0o600)
    temporary = path.with_name(f".{path.name}.presenter.restore.tmp")
    shutil.copyfile(baseline, temporary)
    os.replace(temporary, path)
    restored = prompt_identity(path)
    expected = _load_json(baseline.with_name("prompt-repaired.identity.json"), "prompt identity") if (baseline.with_name("prompt-repaired.identity.json")).is_file() else None
    if expected is not None and restored.get("sourceSha256") != expected.get("sourceSha256"):
        raise PresenterError("restored prompt does not match its session baseline")
    return {"status": "restored", "archive": str(archive), "current": current, "restored": restored}


def _preflight(
    args: argparse.Namespace, root: Path, session: Path
) -> tuple[dict[str, Any], Mapping[str, Any], Mapping[str, Any]]:
    region = EXPECTED_REGION
    if args.new and not _tracked_prompt_is_clean(root):
        _fail("tracked ref-arch/prompt.py is dirty; save or discard that edit before a new performance")
    inputs = resolve_hosted_inputs(
        root=root,
        session=session,
        profile=args.profile,
        region=region,
        require_writes=True,
        operation="prepare",
    )
    account = str(inputs["account"])
    revision = checkout_revision(root)
    identity = prompt_identity(prompt_path(root))
    publications = validate_publications(
        inputs["publications"], account=account, region=region
    )
    native = validate_native_readback(
        inputs["native"], account=account, region=region
    )
    metadata = {
        "schema": SESSION_SCHEMA,
        "sessionPath": str(session),
        "createdAt": hosted.utc_now(),
        "checkoutPath": str(root),
        "checkoutRevision": revision,
        "account": account,
        "region": region,
        "modelId": MODEL_ID,
        "endpoints": {
            "controller": inputs["controllerOrigin"],
            "app": inputs["appOrigin"],
        },
        "prompt": identity,
        "files": {
            "prompt": str(prompt_path(root)),
            "investigation": str(root / "ref-arch" / "investigation.py"),
            "experiment": str(root / "ref-arch" / "examples" / "live-denial" / "strands_denial.py"),
            "workflow": str(root / ".github" / "workflows" / "deploy.yml"),
            "ready": str(root / "talk" / "READY.md"),
            "quickNotes": str(root / "talk" / "quick-notes.md"),
        },
        "publications": publications,
        "nativePreflight": native,
        "status": "planning",
        "operations": {},
    }
    return metadata, inputs, native


def _execute_prepare(args: argparse.Namespace, root: Path, session: Path) -> dict[str, Any]:
    if args.new:
        if session.exists() and any(session.iterdir()):
            _fail(
                f"session {session} already exists; choose another path for a new performance"
            )
        metadata, inputs, native = _preflight(args, root, session)
        publications = metadata["publications"]
        session.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(session, 0o700)
        _write_json(session / SESSION_FILE, metadata)
    else:
        metadata = _load_session(session, root=root)
        if metadata.get("account") != EXPECTED_ACCOUNT or metadata.get("region") != EXPECTED_REGION:
            _fail("saved session target account or region differs on resume")
        inputs = resolve_hosted_inputs(
            root=root,
            session=session,
            profile=args.profile,
            region=EXPECTED_REGION,
            require_writes=True,
            operation="prepare",
        )
        publications = validate_publications(
            inputs["publications"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
        )
        native = validate_native_readback(
            inputs["native"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
        )
        saved_publications = metadata.get("publications") or {}
        for candidate in ("faulty", "repaired"):
            saved = saved_publications.get(candidate)
            fresh = publications.get(candidate)
            if isinstance(saved, Mapping) and isinstance(fresh, Mapping):
                for key in ("endpointArn", "runtimeArn", "runtimeVersion", "sourceRevision", "promptSha256"):
                    if saved.get(key) is not None and fresh.get(key) != saved.get(key):
                        _fail(f"saved {candidate} publication identity differs on resume")
        metadata["publications"] = publications
        metadata["nativePreflight"] = native
        metadata["endpoints"] = {
            "controller": inputs["controllerOrigin"],
            "app": inputs["appOrigin"],
        }
    current_prompt = prompt_identity(prompt_path(root))
    if metadata.get("promptArm"):
        # A resumed session may contain the presenter's deliberate edit.  The
        # original arm is already durably recorded, so never replace it.
        metadata["prompt"] = current_prompt
        arm = {"status": "resumed", "current": current_prompt}
    else:
        # If setup stopped before its arm receipt was written, refuse to
        # overwrite a dirty prompt. A human can archive the edit and retry.
        if not args.new and not _tracked_prompt_is_clean(root):
            _fail("saved session has no prompt arm receipt and ref-arch/prompt.py is dirty; preserve the edit before resuming")
        arm = arm_faulty_prompt(prompt_path(root), session)
        metadata["promptArm"] = arm
        metadata["prompt"] = arm["after"]
    _write_json(session / SESSION_FILE, metadata)
    controller, app = build_transports(inputs, timeout=args.http_timeout)
    result = hosted.execute_prepare(
        controller,
        app,
        directory=session,
        session_id=session.name,
        publication=publications,
        native=native,
        native_reader=inputs["nativeReader"],
        alarm_reader=inputs["alarmReader"],
        action_timeout_seconds=args.action_timeout,
        max_alarm_age_seconds=args.max_alarm_age,
        recovery_window_seconds=args.recovery_window,
    )
    metadata.update(result)
    preparation = session / hosted.STATE_FILE
    if preparation.is_file():
        metadata["operations"] = _load_json(preparation, "preparation record").get("operations", {})
    metadata["status"] = result.get("status", "prepared")
    _write_json(session / SESSION_FILE, metadata)
    return result


def _status(args: argparse.Namespace, root: Path, session: Path) -> dict[str, Any]:
    state = _load_session(session, root=root)
    operations = state.get("operations") or {}
    if not operations and (session / hosted.STATE_FILE).is_file():
        operations = _load_json(session / hosted.STATE_FILE, "preparation record").get("operations") or {}
    result: dict[str, Any] = {
        "status": state.get("status", "unknown"),
        "session": str(session),
        "checkoutRevision": state.get("checkoutRevision"),
        "endpoints": state.get("endpoints"),
        "prompt": prompt_identity(prompt_path(root)),
        "operations": {
            name: row.get("actionId")
            for name, row in operations.items()
            if isinstance(row, Mapping)
        },
    }
    inputs = resolve_hosted_inputs(
        root=root,
        session=session,
        profile=args.profile,
        region=EXPECTED_REGION,
        require_writes=False,
        operation="status",
    )
    publications = validate_publications(
        inputs["publications"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    native = validate_native_readback(
        inputs["native"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    controller, app = build_transports(inputs, timeout=args.http_timeout)
    preparation = (
        _load_json(session / hosted.STATE_FILE, "preparation record")
        if (session / hosted.STATE_FILE).is_file()
        else None
    )
    if isinstance(preparation, Mapping) and preparation.get("status") in {"prepared", "reused"}:
        result["live"] = hosted.verify_prepared_session(
            controller,
            app,
            preparation,
            max_alarm_age_seconds=args.max_alarm_age,
            publication=publications,
            native=inputs["nativeReader"],
        )
    else:
        result["live"] = hosted.run_quick_recheck(
            controller,
            app,
            max_alarm_age_seconds=args.max_alarm_age,
            publication=publications,
            native=inputs["nativeReader"],
        )
    result["actions"] = {}
    # Status is a read-only reconciliation of the exact IDs saved by
    # preparation; it never regenerates or resubmits an action.
    for name, row in operations.items():
        if isinstance(row, Mapping) and row.get("actionId"):
            action = hosted.fetch_action(
                controller,
                hosted.action_id(row["actionId"], f"saved {name} actionId"),
                timeout_seconds=args.action_timeout,
                poll_seconds=0,
            )
            result["actions"][name] = hosted.safe_action(action)
    result["nativeAlarm"] = hosted.scrub(
        hosted.wait_for_native_alarm_ok(
            inputs["alarmReader"], timeout_seconds=args.max_alarm_age
        )
    )
    result["publications"] = publications
    result["native"] = native
    return result


def _cleanup(args: argparse.Namespace, root: Path, session: Path) -> dict[str, Any]:
    state = _load_session(session, root=root)
    inputs = resolve_hosted_inputs(
        root=root,
        session=session,
        profile=args.profile,
        region=EXPECTED_REGION,
        require_writes=False,
        operation="cleanup",
    )
    publications = validate_publications(
        inputs["publications"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    controller, app = build_transports(inputs, timeout=args.http_timeout)
    operations = dict(state.get("operations") or {})
    if not operations and (session / hosted.STATE_FILE).is_file():
        operations = dict(_load_json(session / hosted.STATE_FILE, "preparation record").get("operations") or {})
    selection_action = None
    receipts = {}
    for name, entry in operations.items():
        if isinstance(entry, Mapping) and entry.get("actionId"):
            action = hosted.fetch_action(
                controller,
                hosted.action_id(entry["actionId"], f"saved {name} actionId"),
                timeout_seconds=args.action_timeout,
                poll_seconds=0,
            )
            if name in {"selectFaulty", "selectFaultyCleanup"}:
                selection_action = action
            if name in {"reset", "readiness"}:
                receipts[name] = action
    state_response = controller.get("/api/state")
    hosted.response_status(state_response, "controller state")
    raw_state = hosted.state_from(state_response)
    alarm_response = controller.get("/api/alarm")
    hosted.response_status(alarm_response, "controller alarm")
    alarm_body = hosted.mapping(alarm_response.get("body"), "alarm response")
    current_action = raw_state.get("currentAction")
    configuration_action = raw_state.get("currentConfigurationAction")
    for current_action in (current_action, configuration_action):
        if not isinstance(current_action, Mapping) or current_action.get("status") not in hosted.ACTIVE or current_action.get("kind") == "traffic":
            continue
        if current_action.get("id"):
            hosted.fetch_action(
                controller, hosted.action_id(current_action["id"], "current action ID"),
                timeout_seconds=args.action_timeout, poll_seconds=0,
            )
        state_response = controller.get("/api/state")
        hosted.response_status(state_response, "controller state")
        raw_state = hosted.state_from(state_response)
    recovered = False
    if hosted.recovery_required(raw_state):
        recover = {"kind": "recover", "confirmQuiet": True}
        hosted.run_action(
            controller,
            operations,
            "recover",
            recover,
            timeout_seconds=args.action_timeout,
            poll_seconds=0,
            persist=lambda: _write_json(
                session / SESSION_FILE, {**state, "operations": operations}
            ),
            state=raw_state,
            alarm_body=alarm_body,
        )
        recovered = True
    if recovered:
        hosted.wait_for_native_alarm_ok(
            inputs["alarmReader"], timeout_seconds=args.recovery_window
        )
    observation = hosted.collect_observation(
        controller, app, max_alarm_age_seconds=args.max_alarm_age, allow_alarm_failure=True
    )
    current = observation["raw"].get("alarmBody") or {}
    selected = current.get("selectedAgent") if isinstance(current, Mapping) else None
    if not isinstance(selected, Mapping) or selected.get("candidateId") != "faulty":
        selection_action = hosted.run_action(
            controller,
            operations,
            "selectFaultyCleanup",
            {"kind": "select_agent", "candidateId": "faulty"},
            timeout_seconds=args.action_timeout,
            poll_seconds=0,
            persist=lambda: _write_json(
                session / SESSION_FILE, {**state, "operations": operations}
            ),
            state=raw_state,
            alarm_body=observation["raw"]["alarmBody"],
        )
    final = hosted.collect_observation(
        controller, app, max_alarm_age_seconds=args.max_alarm_age, allow_alarm_failure=False
    )
    final_selected = final["raw"]["alarmBody"].get("selectedAgent")
    if not isinstance(final_selected, Mapping) or final_selected.get("candidateId") != "faulty":
        _fail("cleanup did not verify the Faulty publication selection")
    native_final = validate_native_readback(
        inputs["nativeReader"](), account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    native_final = validate_native_healthy(native_final)
    if not recovered and "reset" in receipts and "readiness" in receipts:
        hosted.preparation_witness(
            receipts["reset"],
            receipts["readiness"],
            final["raw"],
            native_final,
        )
    if selection_action is None:
        _fail("cleanup has no durable Faulty selection receipt")
    hosted.validate_selection(
        selection_action,
        final["raw"]["state"],
        final["raw"]["alarmBody"],
        publications,
    )
    prompt_cleanup = _restore_session_prompt(state, root, session)
    state["operations"] = operations
    state["status"] = "cleaned"
    state["cleanedAt"] = hosted.utc_now()
    state["promptCleanup"] = prompt_cleanup
    _write_json(session / SESSION_FILE, state)
    return {
        "status": "cleaned",
        "session": str(session),
        "promptCleanup": prompt_cleanup,
        "checks": {"healthyFinalReadback": True, "faultySelection": True},
        "native": hosted.scrub(native_final),
        "publications": publications,
        "actionIds": {
            name: row.get("actionId")
            for name, row in operations.items()
            if isinstance(row, Mapping)
        },
    }


def _cue_native(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    result: dict[str, Any] = {
        key: value[key]
        for key in ("schema", "observedAt", "account", "region", "readOnly")
        if key in value
    }
    alarm = value.get("alarm")
    if isinstance(alarm, Mapping):
        result["alarm"] = {
            key: alarm[key]
            for key in (
                "AlarmName",
                "StateValue",
                "StateUpdatedTimestamp",
                "StateTransitionedTimestamp",
                "ActionsEnabled",
            )
            if key in alarm
        }
    business = value.get("business")
    if isinstance(business, Mapping):
        inventory = business.get("inventory")
        if isinstance(inventory, Mapping):
            result["inventory"] = {
                key: inventory[key]
                for key in ("sku", "availableQuantity", "productVersion")
                if key in inventory
            }
        orders = business.get("orders")
        if isinstance(orders, list):
            result["orders"] = [
                {
                    key: row[key]
                    for key in ("checkoutId", "status", "sku", "quantity", "productVersion")
                    if isinstance(row, Mapping) and key in row
                }
                for row in orders[:32]
                if isinstance(row, Mapping)
            ]
        if "orderCount" in business:
            result["orderCount"] = business["orderCount"]
    controller = value.get("controller")
    if isinstance(controller, Mapping):
        state = controller.get("state")
        if isinstance(state, Mapping):
            result["controller"] = {
                key: state[key]
                for key in ("runId", "resetRequired", "latestStock", "latestStockAt")
                if key in state
            }
        selection = controller.get("selection")
        if isinstance(selection, Mapping):
            result["selection"] = {
                key: selection[key]
                for key in ("candidateId", "endpointName", "runtimeVersion", "endpointArn")
                if key in selection
            }
    app = value.get("app")
    if isinstance(app, Mapping):
        result["app"] = {}
        for component in ("inventory", "checkout"):
            row = app.get(component)
            if isinstance(row, Mapping):
                result["app"][component] = {
                    key: row[key]
                    for key in (
                        "functionName",
                        "alias",
                        "reservedConcurrency",
                        "routing",
                    )
                    if key in row
                }
                config = row.get("configuration")
                if isinstance(config, Mapping):
                    result["app"][component]["configuration"] = {
                        key: config[key]
                        for key in ("MemorySize", "Version", "CodeSha256")
                        if key in config
                    }
    return result


def _cue_publications(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, Any] = {}
    for candidate in ("faulty", "repaired"):
        row = value.get(candidate)
        if isinstance(row, Mapping):
            result[candidate] = {
                key: row[key]
                for key in (
                    "candidateId",
                    "endpointName",
                    "endpointArn",
                    "runtimeArn",
                    "runtimeVersion",
                    "artifactVersionId",
                    "sourceRevision",
                    "promptSha256",
                    "reviewRunId",
                    "reviewManifestSha256",
                )
                if key in row
            }
    return result


def cue_summary(value: Mapping[str, Any]) -> dict[str, Any]:
    """Project command output to the small, presenter-safe terminal contract."""
    result: dict[str, Any] = {}
    for key in (
        "status",
        "session",
        "readOnly",
        "mutations",
        "actionIds",
        "operations",
        "checkoutRevision",
        "endpoints",
        "prompt",
        "promptArm",
        "files",
        "modelId",
        "evaluator",
        "checks",
        "witness",
        "promptCleanup",
    ):
        if key in value:
            result[key] = value[key]
    if "publications" in value:
        result["publications"] = _cue_publications(value["publications"])
    for key in ("native", "nativePreflight", "nativeFinal"):
        if key in value:
            projected = _cue_native(value[key])
            if projected is not None:
                result[key] = projected
    if "nativeAlarm" in value:
        result["nativeAlarm"] = _cue_native(value["nativeAlarm"]) or value["nativeAlarm"]
    observation = value.get("observation")
    if isinstance(observation, Mapping):
        result["observation"] = {
            key: observation[key]
            for key in ("state", "alarm", "selected", "investigations", "app")
            if key in observation
        }
    actions = value.get("actions")
    if isinstance(actions, Mapping):
        result["actions"] = {
            name: {
                key: row[key]
                for key in ("id", "kind", "status", "finishedAt", "error")
                if isinstance(row, Mapping) and key in row
            }
            for name, row in actions.items()
        }
    return hosted.scrub(result)


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    sub = command.add_subparsers(dest="verb", required=True)
    for verb in ("prepare", "status", "cleanup"):
        item = sub.add_parser(verb)
        item.add_argument("--session", required=True, help="private performance directory")
        item.add_argument("--new", action="store_true", help="create a new session (prepare only)")
        item.add_argument("--profile", default=os.environ.get("AWS_PROFILE"))
        item.add_argument("--http-timeout", type=float, default=20.0)
        item.add_argument("--action-timeout", type=float, default=30.0)
        item.add_argument("--max-alarm-age", type=float, default=300.0)
        item.add_argument("--recovery-window", type=float, default=300.0)
    return command


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.verb != "prepare" and args.new:
        print("presenter: --new is valid only for prepare", file=sys.stderr)
        return 2
    try:
        root = repo_root()
        session = _session_path(args)
        if args.verb == "prepare":
            result = _execute_prepare(args, root, session)
        elif args.verb == "status":
            result = _status(args, root, session)
        else:
            result = _cleanup(args, root, session)
        print(json.dumps(hosted.scrub(result), indent=2, sort_keys=True))
        return 0
    except (PresenterError, hosted.PreparationError, OSError, ValueError) as error:
        print(f"presenter: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
