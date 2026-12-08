"""Verify the small, public-safe offline presenter exhibit.

The default check is local-only.  ``--source-archive`` is an optional
maintainer check for an exact private ZIP readback; it never downloads or
prints archive members.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import zipfile


class AssetError(ValueError):
    """Raised when the tracked exhibit is not the reviewed asset."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_file(path: Path, expected_digest: str, expected_bytes: int) -> dict[str, object]:
    if not path.is_file():
        raise AssetError(f"missing asset: {path}")
    data = path.read_bytes()
    digest = _digest(data)
    if digest != expected_digest:
        raise AssetError(f"digest mismatch for {path.name}: {digest}")
    if len(data) != expected_bytes:
        raise AssetError(f"size mismatch for {path.name}: {len(data)}")
    return {"path": path.name, "sha256": digest, "bytes": len(data)}


def verify_assets(root: Path, source_archive: Path | None = None) -> dict[str, object]:
    """Verify local members and, when provided, the exact private source ZIP."""

    manifest_path = root / "manifest.json"
    index_path = root / "index.html"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != "talk-recovery-assets.v1":
        raise AssetError("unsupported recovery manifest format")
    policy = manifest.get("policy", {})
    if policy.get("rawPrivateEvidenceTracked") is not False:
        raise AssetError("manifest permits raw private evidence")
    if policy.get("deckTracked") is not False:
        raise AssetError("manifest permits a deck")
    if policy.get("networkRequired") is not False:
        raise AssetError("manifest requires network access")
    if not index_path.is_file():
        raise AssetError("missing recovery index")
    index = index_path.read_text(encoding="utf-8")
    if "http://" in index or "https://" in index or "data:" in index:
        raise AssetError("offline index contains an external or embedded resource")

    checked: list[dict[str, object]] = []
    with zipfile.ZipFile(source_archive) if source_archive else _NullZip() as archive:
        if source_archive:
            source = manifest["source"]
            source_bytes = source_archive.read_bytes()
            if len(source_bytes) != source["bytes"] or _digest(source_bytes) != source["sha256"]:
                raise AssetError("source archive does not match its exact receipt")
        for member in manifest.get("members", []):
            local_path = root / member["path"]
            checked.append(_check_file(local_path, member["sha256"], member["bytes"]))
            if source_archive:
                source_path = f'{member["archivePrefix"]}/{member["archiveMember"]}'
                try:
                    source_bytes = archive.read(source_path)
                except KeyError as exc:
                    raise AssetError(f"source member missing: {source_path}") from exc
                if _digest(source_bytes) != member["sha256"] or len(source_bytes) != member["bytes"]:
                    raise AssetError(f"source member mismatch: {source_path}")

    return {
        "status": "ok",
        "index": str(index_path),
        "members": checked,
        "sourceReadback": bool(source_archive),
    }


class _NullZip:
    def __enter__(self) -> "_NullZip":
        return self

    def __exit__(self, *_: object) -> None:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).parent)
    parser.add_argument("--source-archive", type=Path)
    args = parser.parse_args()
    try:
        result = verify_assets(args.root.resolve(), args.source_archive.resolve() if args.source_archive else None)
    except (AssetError, OSError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
