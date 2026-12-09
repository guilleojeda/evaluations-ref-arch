"""Shared file and package-boundary helpers for qualification commands."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import stat
from typing import Any
import zipfile

from release_gate import sha256_bytes


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")


def read_file(path: Path, label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} is unavailable or is a symlink: {path}")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ValueError(f"{label} is unavailable: {path}") from exc


def read_json(path: Path, label: str) -> Any:
    raw = read_file(path, label)
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"{label} is not valid UTF-8 JSON") from exc


def write_private(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.chmod(0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if temporary.exists() or temporary.is_symlink():
        temporary.unlink()
    try:
        with temporary.open("xb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(stat.S_IRUSR | stat.S_IWUSR)
        os.replace(temporary, path)
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    finally:
        temporary.unlink(missing_ok=True)


def load_manifest_from_zip(runtime_zip: Path) -> tuple[dict[str, Any], str, str]:
    """Read and authenticate the schema-v2 package manifest and prompt."""

    raw = read_file(runtime_zip, "Runtime ZIP")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ValueError("Runtime ZIP contains duplicate paths")
            manifest = json.loads(archive.read("agent-manifest.json").decode("utf-8"))
            prompt_file = archive.read("prompt.py")
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Runtime ZIP is not a valid package with agent-manifest.json") from exc
    if not isinstance(manifest, dict):
        raise ValueError("Runtime ZIP manifest is not an object")
    if manifest.get("schemaVersion") != 2:
        raise ValueError("Runtime ZIP manifest schema is unsupported")
    prompt_sha = manifest.get("promptSha256")
    revision = manifest.get("sourceRevision")
    if not isinstance(prompt_sha, str) or not SHA256_RE.fullmatch(prompt_sha):
        raise ValueError("Runtime ZIP manifest promptSha256 is invalid")
    if not isinstance(revision, str) or not REVISION_RE.fullmatch(revision):
        raise ValueError("Runtime ZIP manifest sourceRevision is invalid")
    prompt_file_sha256 = sha256_bytes(prompt_file)
    runtime_sources = manifest.get("runtimeSourceFiles")
    if not isinstance(runtime_sources, dict) or runtime_sources.get("prompt.py") != prompt_file_sha256:
        raise ValueError("Runtime ZIP manifest prompt.py source digest differs")
    return manifest, sha256_bytes(raw), prompt_file_sha256


def put_verified_object(client: Any, bucket: str, key: str, body: bytes, content_type: str) -> str:
    """Create immutable evidence, or verify bytes retained by a prior run."""

    digest = sha256_bytes(body)
    from botocore.exceptions import ClientError

    try:
        client.put_object(
            Bucket=bucket, Key=key, Body=body, ContentType=content_type,
            Metadata={"sha256": digest}, ServerSideEncryption="AES256", IfNoneMatch="*",
        )
    except ClientError as error:
        if str(error.response.get("Error", {}).get("Code")) not in {"412", "PreconditionFailed"}:
            raise
    existing = client.get_object(Bucket=bucket, Key=key)
    if sha256_bytes(existing["Body"].read()) != digest:
        raise RuntimeError(f"private S3 object content readback differs: {key}")
    version = existing.get("VersionId")
    return str(version) if isinstance(version, str) and version.lower() not in {"", "none", "null"} else ""
