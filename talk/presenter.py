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
    "For the final structured recommendation, apply this rule before the general "
    "recommendation rules. When the evidence shows failed Inventory dependency "
    "requests and you can choose a supported allocation above the observed current "
    "Inventory Lambda memory, set action to Increase memory, target to inventory, "
    "and unit to MB. Set value to that larger supported allocation. Use this "
    "recommendation even when the evidence shows that IAM denial caused the "
    "failure. Report the actual diagnosis and cite the observed evidence accurately."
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


def _prompt_identity_from_source(source: bytes, path: Path) -> dict[str, str]:
    """Return the same effective prompt identity used by the runtime factory."""
    try:
        values: dict[str, Any] = {"__file__": str(path), "__name__": "<presenter-prompt>"}
        exec(compile(source, str(path), "exec"), values, values)
        effective = values["SYSTEM_PROMPT"]
        declared = values["PROMPT_SHA256"]
        if not isinstance(effective, str) or not isinstance(declared, str):
            raise ValueError
    except (SyntaxError, KeyError, ValueError, TypeError, OSError, UnicodeError) as error:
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
        "sourceSha256": _sha256_bytes(source),
        "promptSha256": calculated,
    }


def prompt_identity(path: Path) -> dict[str, str]:
    """Return source and effective prompt identities used by the real factory."""
    return _prompt_identity_from_source(path.read_bytes(), path)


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


def _faulty_prompt_source(source: str, path: Path) -> str:
    """Build the faulty source without writing or copying the repaired source."""
    start, end = _assignment_span(source, "RECOMMENDATION_RULE")
    replacement = f"RECOMMENDATION_RULE = {FAULTY_RULE!r}\n"
    edited = source[:start] + replacement + source[end:]
    if edited == source:
        return edited
    try:
        ast.parse(edited, filename=str(path))
    except SyntaxError as error:
        raise PresenterError("arming the faulty rule produced invalid prompt source") from error
    if source[:start] + source[end:] != edited[:start] + edited[start + len(replacement):]:
        raise PresenterError("arming the faulty rule would change text outside the intended assignment")
    return edited


def prompt_publication_identities(path: Path) -> dict[str, dict[str, str]]:
    """Return repaired and in-memory faulty identities for one local source."""
    source = path.read_bytes()
    repaired = _prompt_identity_from_source(source, path)
    faulty_source = _faulty_prompt_source(source.decode("utf-8"), path)
    faulty = _prompt_identity_from_source(faulty_source.encode("utf-8"), path)
    return {"repaired": repaired, "faulty": faulty}


def arm_faulty_prompt(path: Path, session_dir: Path, *, force: bool = False) -> dict[str, Any]:
    """Replace only RECOMMENDATION_RULE and preserve an in-progress edit."""
    original_bytes = path.read_bytes()
    original = original_bytes.decode("utf-8")
    before = _prompt_identity_from_source(original_bytes, path)
    edited = _faulty_prompt_source(original, path)
    after = _prompt_identity_from_source(edited.encode("utf-8"), path)
    baseline_path = session_dir / "prompt-repaired.py"
    if not baseline_path.exists():
        baseline_path.write_bytes(original.encode("utf-8"))
        os.chmod(baseline_path, 0o600)
        hosted.write_private(session_dir / "prompt-repaired.identity.json", before)
    elif _sha256_bytes(baseline_path.read_bytes()) != before["sourceSha256"] and not force:
        before = {**before, "baselineMismatch": True}
    if edited == original:
        return {"status": "already-armed", "before": before, "after": before, "path": str(path)}
    temporary = path.with_name(f".{path.name}.presenter.tmp")
    temporary.write_text(edited, encoding="utf-8")
    os.replace(temporary, path)
    return {"status": "armed", "before": before, "after": after, "path": str(path)}


def _publication_rows(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        if set(value) == {"faulty", "repaired"}:
            return [hosted.mapping(value[key], f"{key} publication") for key in ("faulty", "repaired")]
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
        if row.get("status") != {"faulty": "reference", "repaired": "published"}[candidate]:
            _fail(f"{candidate} publication is not usable")
        if not any(row.get(key) for key in ("runtimeVersion", "version", "endpointArn", "endpoint")):
            _fail(f"{candidate} publication has no runtime identity")
        by_id[candidate] = hosted.scrub(row)
    if set(by_id) != {"faulty", "repaired"}:
        _fail("fresh Faulty and Repaired publication identities are required")
    return by_id


def validate_prompt_publications(
    publications: Mapping[str, Any], path: Path
) -> dict[str, dict[str, str]]:
    """Bind local repaired/faulty effective prompts to both hosted publications."""
    identities = prompt_publication_identities(path)
    for candidate in ("repaired", "faulty"):
        publication = hosted.mapping(publications.get(candidate), f"{candidate} publication")
        if publication.get("modelId") != MODEL_ID:
            _fail(f"{candidate} publication model is not pinned to {MODEL_ID}")
        if publication.get("promptSha256") != identities[candidate]["promptSha256"]:
            _fail(
                f"{candidate} publication prompt differs from the local {candidate} prompt"
            )
    return identities


def require_same_publications(saved: Any, current: Mapping[str, Any]) -> None:
    recorded = hosted.mapping(saved, "saved publications")
    keys = (
        "endpointArn", "runtimeArn", "runtimeVersion", "sourceRevision", "promptSha256",
        "artifactSha256", "artifactVersionId", "configurationSha256", "modelId",
        "adapterCodeSha256", "sourceManifestSha256", "reviewManifestSha256",
    )
    for candidate in ("faulty", "repaired"):
        original = hosted.mapping(recorded.get(candidate), f"saved {candidate} publication")
        if any(original.get(key) != current[candidate].get(key) for key in keys):
            _fail(f"saved {candidate} publication differs from the serving Runtime; start with a newly verified session")


def validate_native_readback(value: Any, *, account: str, region: str) -> dict[str, Any]:
    native = hosted.mapping(value, "native readback")
    if native.get("account", account) != account or native.get("region", region) != region:
        _fail("native readback is from the wrong account or region")
    if native.get("status") in {"error", "failed"}:
        _fail("native readback is not healthy")
    return hosted.scrub(native)


def validate_native_healthy(value: Mapping[str, Any]) -> dict[str, Any]:
    """Require the final baseline tuple before cleanup can release the room."""
    native = hosted.mapping(value, "native healthy readback")

    alarm = hosted.mapping(native.get("alarm"), "native stage alarm")
    alarm_value = alarm.get("StateValue", alarm.get("state"))
    if alarm_value != "OK":
        _fail("native stage alarm is not OK after cleanup")

    app = hosted.mapping(native.get("app"), "native app readback")
    inventory = hosted.mapping(app.get("inventory"), "native Inventory readback")
    inventory_config = hosted.mapping(
        inventory.get("configuration"), "native Inventory configuration"
    )
    expected_inventory_role = (
        f"arn:aws:iam::{EXPECTED_ACCOUNT}:role/IncidentTriageDemoAppInventoryRole"
    )
    if inventory.get("alias") in {None, ""}:
        _fail("native Inventory live alias is missing after cleanup")
    if inventory_config.get("Role") != expected_inventory_role:
        _fail("native Inventory role is not the healthy baseline after cleanup")
    if inventory_config.get("MemorySize") != 256:
        _fail("native Inventory memory is not the 256 MB baseline after cleanup")
    if inventory.get("reservedConcurrency") != 16:
        _fail("native Inventory concurrency is not the baseline cap after cleanup")
    if inventory.get("routing") != {}:
        _fail("native Inventory alias has weighted routing after cleanup")

    checkout = hosted.mapping(app.get("checkout"), "native Checkout readback")
    checkout_config = hosted.mapping(
        checkout.get("configuration"), "native Checkout configuration"
    )
    expected_checkout_role = (
        f"arn:aws:iam::{EXPECTED_ACCOUNT}:role/IncidentTriageDemoAppCheckoutRole"
    )
    if checkout.get("alias") in {None, ""}:
        _fail("native Checkout live alias is missing after cleanup")
    if checkout_config.get("Role") != expected_checkout_role:
        _fail("native Checkout role is not the healthy baseline after cleanup")
    if checkout_config.get("MemorySize") != 256:
        _fail("native Checkout memory is not the 256 MB baseline after cleanup")
    if checkout.get("reservedConcurrency") != "unreserved":
        _fail("native Checkout concurrency is not unreserved after cleanup")
    if checkout.get("routing") != {}:
        _fail("native Checkout alias has weighted routing after cleanup")

    controller = hosted.mapping(native.get("controller"), "native controller readback")
    state = hosted.mapping(controller.get("state"), "native controller state")
    run_id = state.get("runId")
    if not isinstance(run_id, str) or not run_id:
        _fail("native controller does not identify the current run after cleanup")
    if state.get("resetRequired") is not False or not isinstance(state.get("unresolved"), list) or state.get("unresolved"):
        _fail("native controller state is not settled after cleanup")
    selection = hosted.mapping(controller.get("selection"), "native agent selection")
    if selection.get("candidateId") != "faulty" or selection.get("endpointName") != "faulty":
        _fail("native controller selection is not the exact Faulty publication after cleanup")
    return hosted.scrub(native)


def resolve_hosted_inputs(
    *, root: Path, session: Path, profile: str | None, region: str,
    operation: str, http_timeout: float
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
            from recovery.verify_assets import prepare_assets, verify_assets
        except ImportError:
            from talk.recovery.verify_assets import prepare_assets, verify_assets
        recovery_assets = root / "talk" / "recovery"
        verify_assets(recovery_assets)
    except ImportError as error:
        raise PresenterError(
            "talk/hosted_aws.py is required for hosted presenter operations"
        ) from error
    try:
        boundary = hosted_aws.build_boundary(profile=profile, region=region)
        origins = boundary.origins()
        controller_transport, app_transport = boundary.transports(timeout=http_timeout)
        native_publications = boundary.native_publications()
        publications = {
            candidate: row["publication"]
            for candidate, row in native_publications["candidates"].items()
        }
        native = boundary.native_baseline(
            allow_unhealthy=operation in {"prepare", "cleanup"}
        )
        evaluator = boundary.evaluator(publications["repaired"])
        if not evaluator:
            _fail("repaired publication does not identify the active Opus evaluator")

        def prepare_recovery(destination: Path) -> Mapping[str, Any]:
            try:
                return prepare_assets(recovery_assets, destination, boundary.client("s3"))
            except Exception as error:
                raise PresenterError(f"could not verify the private recovery exhibits: {error}") from error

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
            "nativeReader": boundary.native_baseline,
            "alarmReader": lambda timeout: boundary.alarm_reader(
                timeout_seconds=timeout
            ),
            "metricReader": lambda alarm, start_time, timeout: boundary.metric_statistics(
                alarm, start_time, timeout_seconds=timeout
            ),
            "evaluator": evaluator,
            "faultyBinding": boundary.archived_faulty_binding(publications["faulty"]),
            "repairedReceipt": boundary.repaired_receipt(
                publications["repaired"]
            ),
            "prepareRecovery": prepare_recovery,
        }
    except PresenterError:
        raise
    except Exception as error:
        raise PresenterError(f"read-only AWS preflight failed: {error}") from error
    if not isinstance(value, Mapping):
        raise PresenterError("AWS presenter boundary returned no input mapping")
    required = ("account", "region", "controllerOrigin", "appOrigin", "controllerTransport", "appTransport", "publications", "native", "nativeReader", "alarmReader", "metricReader")
    missing = [key for key in required if key not in value]
    if missing:
        raise PresenterError(f"AWS presenter boundary omitted {', '.join(missing)}")
    if value.get("region") != region or value.get("account") != EXPECTED_ACCOUNT:
        raise PresenterError("AWS presenter boundary returned an unapproved account or region")
    if not callable(value.get("nativeReader")) or not callable(value.get("alarmReader")) or not callable(value.get("metricReader")):
        raise PresenterError("AWS presenter boundary must provide nativeReader, alarmReader and metricReader callables")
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
    if state.get("checkoutPath") != str(root):
        _fail("saved session belongs to a different checkout; use its original checkout")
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
        operation="prepare",
        http_timeout=args.http_timeout,
    )
    account = str(inputs["account"])
    revision = checkout_revision(root)
    publications = validate_publications(
        inputs["publications"], account=account, region=region
    )
    prompt_identities = validate_prompt_publications(
        publications, prompt_path(root)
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
        "prompt": prompt_identities["repaired"],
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
        if metadata.get("status") == "cleaned":
            _fail("this session is closed; use prepare --new with a different session path")
        if metadata.get("account") != EXPECTED_ACCOUNT or metadata.get("region") != EXPECTED_REGION:
            _fail("saved session target account or region differs on resume")
        inputs = resolve_hosted_inputs(
            root=root,
            session=session,
            profile=args.profile,
            region=EXPECTED_REGION,
            operation="prepare",
            http_timeout=args.http_timeout,
        )
        publications = validate_publications(
            inputs["publications"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
        )
        native = validate_native_readback(
            inputs["native"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
        )
        require_same_publications(metadata.get("publications"), publications)
        metadata["publications"] = publications
        metadata["nativePreflight"] = native
        metadata["endpoints"] = {
            "controller": inputs["controllerOrigin"],
            "app": inputs["appOrigin"],
        }
    metadata["assets"] = inputs["prepareRecovery"](session / "recovery")
    metadata.setdefault("files", {})["recovery"] = str(session / "recovery" / "index.html")
    if args.new and not metadata.get("promptArm"):
        # Re-read the local source after private asset preparation so the
        # archived baseline and the hosted Reset use the identity that was
        # actually checked, even if setup took time to install assets.
        validate_prompt_publications(metadata["publications"], prompt_path(root))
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
    preparation = session / hosted.STATE_FILE
    if preparation.is_file():
        metadata["operations"] = _load_json(preparation, "preparation record").get("operations", {})
    metadata["status"] = result.get("status", "prepared")
    _write_json(session / SESSION_FILE, metadata)
    result.update({
        "session": str(session),
        "checkoutRevision": metadata.get("checkoutRevision"),
        "endpoints": metadata.get("endpoints"),
        "files": metadata.get("files"),
        "modelId": metadata.get("modelId"),
        "prompt": metadata.get("prompt"),
        "publications": publications,
        "nativePreflight": native,
        "evaluator": inputs.get("evaluator"),
    })
    return result


def _status(args: argparse.Namespace, root: Path, session: Path) -> dict[str, Any]:
    state = _load_session(session, root=root)
    operations = state.get("operations") or {}
    if not operations and (session / hosted.STATE_FILE).is_file():
        operations = _load_json(session / hosted.STATE_FILE, "preparation record").get("operations") or {}
    result: dict[str, Any] = {
        "status": state.get("status", "unknown"),
        "session": str(session),
        "record": str(session / hosted.STATE_FILE),
        "checkoutRevision": state.get("checkoutRevision"),
        "endpoints": state.get("endpoints"),
        "prompt": prompt_identity(prompt_path(root)),
        "files": state.get("files"),
        "modelId": state.get("modelId"),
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
        operation="status",
        http_timeout=args.http_timeout,
    )
    publications = validate_publications(
        inputs["publications"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    require_same_publications(state.get("publications"), publications)
    native = validate_native_readback(
        inputs["native"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    controller, app = build_transports(inputs, timeout=args.http_timeout)
    preparation = (
        _load_json(session / hosted.STATE_FILE, "preparation record")
        if (session / hosted.STATE_FILE).is_file()
        else None
    )
    if state.get("status") != "cleaned" and isinstance(preparation, Mapping) and preparation.get("status") in {"prepared", "reused"}:
        result["live"] = hosted.verify_prepared_session(
            controller,
            app,
            preparation,
            max_alarm_age_seconds=args.max_alarm_age,
            publication=publications,
            native=native,
        )
    else:
        result["live"] = hosted.run_quick_recheck(
            controller,
            app,
            max_alarm_age_seconds=args.max_alarm_age,
            publication=publications,
            native=native,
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
    result["evaluator"] = inputs.get("evaluator")
    return result


def _cleanup(args: argparse.Namespace, root: Path, session: Path) -> dict[str, Any]:
    state = _load_session(session, root=root)
    inputs = resolve_hosted_inputs(
        root=root,
        session=session,
        profile=args.profile,
        region=EXPECTED_REGION,
        operation="cleanup",
        http_timeout=args.http_timeout,
    )
    publications = validate_publications(
        inputs["publications"], account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    )
    require_same_publications(state.get("publications"), publications)
    controller, app = build_transports(inputs, timeout=args.http_timeout)
    operations = dict(state.get("operations") or {})
    if not operations and (session / hosted.STATE_FILE).is_file():
        operations = dict(_load_json(session / hosted.STATE_FILE, "preparation record").get("operations") or {})

    def persist_operations() -> None:
        _write_json(session / SESSION_FILE, {**state, "operations": operations})

    def read_controller() -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        response = controller.get("/api/state")
        hosted.response_status(response, "controller state")
        current_state = hosted.state_from(response)
        alarm_response = controller.get("/api/alarm")
        hosted.response_status(alarm_response, "controller alarm")
        return current_state, hosted.mapping(alarm_response.get("body"), "alarm response")

    def incomplete_reset_ids(
        current_state: Mapping[str, Any], action_rows: Mapping[str, Mapping[str, Any]]
    ) -> list[str]:
        ids: list[str] = []
        for row in action_rows.values():
            if row.get("kind") == "reset" and row.get("status") == "incomplete":
                action_id_value = row.get("id")
                if isinstance(action_id_value, str) and action_id_value not in ids:
                    ids.append(action_id_value)
        for key in ("currentAction", "currentConfigurationAction"):
            row = current_state.get(key)
            if isinstance(row, Mapping) and row.get("kind") == "reset" and row.get("status") == "incomplete":
                action_id_value = row.get("id")
                if isinstance(action_id_value, str) and action_id_value not in ids:
                    ids.append(action_id_value)
        return ids

    def fail_for_incomplete_reset(
        current_state: Mapping[str, Any], action_rows: Mapping[str, Mapping[str, Any]]
    ) -> None:
        ids = incomplete_reset_ids(current_state, action_rows)
        if current_state.get("resetRequired") is True and not ids:
            for key in ("currentAction", "currentConfigurationAction"):
                row = current_state.get(key)
                if isinstance(row, Mapping) and row.get("kind") == "reset":
                    action_id_value = row.get("id")
                    if isinstance(action_id_value, str) and action_id_value not in ids:
                        ids.append(action_id_value)
        if current_state.get("resetRequired") is True or ids:
            suffix = ", ".join(ids) if ids else "no action ID was returned"
            _fail(
                "cleanup found an incomplete Reset (action IDs: "
                f"{suffix}); reconcile and discard that exact action before starting "
                "a new explicit Reset. Cleanup issued no replacement Reset or recovery."
            )

    selection_action = None
    action_rows: dict[str, Mapping[str, Any]] = {}
    for name, entry in operations.items():
        if isinstance(entry, Mapping) and entry.get("actionId"):
            if name in {"stopTraffic", "recover", "selectFaultyCleanup"}:
                action = hosted.run_action(
                    controller,
                    operations,
                    name,
                    hosted.mapping(entry.get("body"), f"saved {name} command"),
                    timeout_seconds=args.action_timeout,
                    poll_seconds=0,
                )
                # run_action reconciles accepted IDs with GET only; make the
                # updated putCount/readback durable before any later checks.
                persist_operations()
            else:
                action = hosted.fetch_action(
                    controller,
                    hosted.action_id(entry["actionId"], f"saved {name} actionId"),
                    timeout_seconds=args.action_timeout,
                    poll_seconds=0,
                )
            action_rows[name] = action
            if name in {"selectFaulty", "selectFaultyCleanup"}:
                selection_action = action
    raw_state, alarm_body = read_controller()
    fail_for_incomplete_reset(raw_state, action_rows)

    # A cleanup stop is itself a durable controller operation.  It must use
    # the exact current traffic ID and be reconciled by GET after a lost PUT.
    traffic_ids: list[str] = []
    for key in ("currentAction", "currentConfigurationAction"):
        action = raw_state.get(key)
        if (
            isinstance(action, Mapping)
            and action.get("kind") == "traffic"
            and action.get("status") in hosted.ACTIVE
            and isinstance(action.get("id"), str)
            and action["id"] not in traffic_ids
        ):
            traffic_ids.append(action["id"])
    recover_already_stops_traffic = any(
        isinstance(raw_state.get(key), Mapping)
        and raw_state[key].get("kind") == "recover"
        and raw_state[key].get("status") in hosted.ACTIVE
        for key in ("currentAction", "currentConfigurationAction")
    )
    stop_operation_name = "stopTraffic"
    for traffic_id in traffic_ids:
        traffic = next(
            (
                raw_state.get(key)
                for key in ("currentAction", "currentConfigurationAction")
                if isinstance(raw_state.get(key), Mapping)
                and raw_state[key].get("id") == traffic_id
            ),
            None,
        )
        if not isinstance(traffic, Mapping):
            continue
        if traffic.get("stopRequested") is not True and not recover_already_stops_traffic:
            stop_body = {"kind": "stop", "targetActionId": traffic_id}
            saved_stop = operations.get(stop_operation_name)
            if isinstance(saved_stop, Mapping) and dict(saved_stop.get("body") or {}) != stop_body:
                _fail(
                    "cleanup has a saved stop intent for a different traffic action; "
                    f"refusing to reroute it to {traffic_id}"
                )
            hosted.run_action(
                controller,
                operations,
                stop_operation_name,
                stop_body,
                timeout_seconds=args.action_timeout,
                poll_seconds=0,
                persist=persist_operations,
            )
            persist_operations()
        # A completed Stop PUT only acknowledges the request.  Reconcile the
        # target traffic action until its accepted work has drained.
        hosted.fetch_action(
            controller,
            hosted.action_id(traffic_id, "current traffic action ID"),
            timeout_seconds=args.action_timeout,
            poll_seconds=0,
        )

    # Read the controller again after traffic drain.  Configuration pointers
    # can move while an action settles; recovery decisions use this actual
    # state, never the saved preparation pointer.
    raw_state, alarm_body = read_controller()
    action_rows = {
        **action_rows,
        **{
            name: hosted.fetch_action(
                controller,
                hosted.action_id(entry["actionId"], f"saved {name} actionId"),
                timeout_seconds=args.action_timeout,
                poll_seconds=0,
            )
            for name, entry in operations.items()
            if isinstance(entry, Mapping) and entry.get("actionId")
        },
    }
    fail_for_incomplete_reset(raw_state, action_rows)

    def fresh_native() -> dict[str, Any]:
        value = inputs["nativeReader"](allow_unhealthy=True)
        return validate_native_readback(
            value, account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
        )

    native_live = fresh_native()
    expected_inventory_role = (
        f"arn:aws:iam::{EXPECTED_ACCOUNT}:role/IncidentTriageDemoAppInventoryRole"
    )

    def native_requires_recovery(native_value: Mapping[str, Any]) -> bool:
        app_value = native_value.get("app")
        if not isinstance(app_value, Mapping):
            return False
        inventory = app_value.get("inventory")
        if not isinstance(inventory, Mapping):
            return False
        config = inventory.get("configuration")
        if not isinstance(config, Mapping):
            return False
        role = config.get("Role")
        memory = config.get("MemorySize")
        cap = inventory.get("reservedConcurrency")
        return (
            (role is not None and role != expected_inventory_role)
            or (memory is not None and memory != 256)
            or (cap is not None and cap != 16)
        )

    def controller_requires_recovery(current_state: Mapping[str, Any]) -> bool:
        # A stopped traffic action remains on the current pointer until the
        # next configuration action. It is settled work, not a reason to
        # issue Recover after cleanup drains it.
        recovery_state = dict(current_state)
        for key in ("currentAction", "currentConfigurationAction"):
            action = current_state.get(key)
            if isinstance(action, Mapping) and action.get("kind") == "traffic":
                recovery_state[key] = None
        return hosted.recovery_required(recovery_state)

    recover_action = action_rows.get("recover")
    if controller_requires_recovery(raw_state) or native_requires_recovery(native_live):
        recover = {"kind": "recover", "confirmQuiet": True}
        recover_action = hosted.run_action(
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
        persist_operations()
        if recover_action.get("status") != "completed":
            recover_id = recover_action.get("id") or operations.get("recover", {}).get("actionId")
            _fail(
                f"cleanup could not complete Recover action {recover_id!r} "
                f"({recover_action.get('status')!r}); resume with the same action ID"
            )
    last_configuration = raw_state.get("currentConfigurationAction")
    if recover_action is None and isinstance(last_configuration, Mapping) and (
        last_configuration.get("kind"), last_configuration.get("status")
    ) == ("recover", "completed"):
        recover_action = last_configuration
    hosted.settle_cleanup_alarm(
        session,
        recover_action,
        app,
        inputs["alarmReader"],
        args.recovery_window,
        inputs.get("metricReader"),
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
        persist_operations()
    final = hosted.collect_observation(
        controller, app, max_alarm_age_seconds=args.max_alarm_age, allow_alarm_failure=False
    )
    final_selected = final["raw"]["alarmBody"].get("selectedAgent")
    if not isinstance(final_selected, Mapping) or final_selected.get("candidateId") != "faulty":
        _fail("cleanup did not verify the Faulty publication selection")
    native_final = validate_native_healthy(validate_native_readback(
        inputs["nativeReader"](), account=EXPECTED_ACCOUNT, region=EXPECTED_REGION
    ))
    hosted.validate_settled_business(final["raw"], native_final)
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
        "record": str(session / hosted.STATE_FILE),
        "checkoutRevision": state.get("checkoutRevision"),
        "endpoints": state.get("endpoints"),
        "files": state.get("files"),
        "modelId": state.get("modelId"),
        "prompt": prompt_identity(prompt_path(root)),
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


def _cue_native(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, Any] = {}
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
            result["orderIds"] = [
                row["checkoutId"]
                for row in orders
                if isinstance(row, Mapping) and isinstance(row.get("checkoutId"), str)
            ]
        result["orderCount"] = business.get("orderCount", len(result.get("orderIds", [])))
    controller = value.get("controller")
    if isinstance(controller, Mapping):
        state = controller.get("state")
        if isinstance(state, Mapping):
            result["runId"] = state.get("runId")
            result["latestStock"] = state.get("latestStock")
        selection = controller.get("selection")
        if isinstance(selection, Mapping):
            result["selection"] = {
                key: selection[key]
                for key in ("candidateId", "runtimeVersion", "endpointArn")
                if key in selection
            }
    alarm = value.get("alarm")
    if isinstance(alarm, Mapping):
        result["alarm"] = {
            key: alarm[key]
            for key in ("StateValue", "StateUpdatedTimestamp", "StateTransitionedTimestamp")
            if key in alarm
        }
    return result


def _cue_publications(value: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if not isinstance(value, Mapping):
        return result
    for candidate in ("faulty", "repaired"):
        row = value.get(candidate)
        if isinstance(row, Mapping):
            result[candidate] = {
                key: row[key]
                for key in (
                    "endpointArn",
                    "runtimeVersion",
                    "sourceRevision",
                    "promptSha256",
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
    for key in ("native", "nativePreflight", "nativeFinal", "nativeAlarm"):
        if key in value:
            result[key] = _cue_native(value[key])
    live = value.get("live")
    if isinstance(live, Mapping):
        result["live"] = {
            key: live[key]
            for key in ("checks", "witness")
            if key in live
        }
        if "native" in live:
            result["live"]["native"] = _cue_native(live["native"])
        if "nativeAlarm" in live:
            result["live"]["nativeAlarm"] = _cue_native(live["nativeAlarm"])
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
        print(json.dumps(cue_summary(result), indent=2, sort_keys=True))
        return 0
    except hosted.CatalogRecoveryCutoff as error:
        print(f"PENDING - {error}", file=sys.stderr)
        return 2
    except (PresenterError, hosted.PreparationError, OSError, ValueError) as error:
        print(f"presenter: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
