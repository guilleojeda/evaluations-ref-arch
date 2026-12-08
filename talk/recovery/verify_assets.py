"""Verify and privately prepare the presenter recovery exhibit.

The default check is local-only. ``--source-archive`` is an optional
maintainer check for an exact private ZIP readback. Normal preparation reads
one byte range for the private recovery index and installs only the reviewed
opening image and local exhibit.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import tempfile
import zipfile
import zlib
from typing import Any, Mapping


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


def _manifest(root: Path) -> dict[str, Any]:
    try:
        value = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AssetError("recovery manifest is unreadable") from exc
    if not isinstance(value, dict):
        raise AssetError("recovery manifest is not an object")
    if value.get("format") != "talk-recovery-assets.v1":
        raise AssetError("unsupported recovery manifest format")
    return value


def _source_path(member: Mapping[str, Any]) -> str:
    try:
        return f'{member["archivePrefix"]}/{member["archiveMember"]}'
    except KeyError as exc:
        raise AssetError("source member is missing its archive path") from exc


def _source_bytes(archive: zipfile.ZipFile, member: Mapping[str, Any]) -> bytes:
    path = _source_path(member)
    try:
        data = archive.read(path)
    except KeyError as exc:
        raise AssetError(f"source member missing: {path}") from exc
    expected_digest = member.get("sha256")
    expected_bytes = member.get("bytes")
    if _digest(data) != expected_digest or len(data) != expected_bytes:
        raise AssetError(f"source member mismatch: {path}")
    return data


class _OpeningCaptureParser(HTMLParser):
    def __init__(self, alt: str):
        super().__init__(convert_charrefs=True)
        self.alt = alt
        self.matches: list[bytes] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img":
            return
        values = dict(attrs)
        if values.get("alt") != self.alt:
            return
        source = values.get("src") or ""
        prefix = "data:image/png;base64,"
        if not source.startswith(prefix):
            raise AssetError("opening capture is not an inline PNG")
        try:
            self.matches.append(base64.b64decode(source[len(prefix):], validate=True))
        except ValueError as exc:
            raise AssetError("opening capture is not valid base64") from exc


def _opening_capture(index: bytes, member: Mapping[str, Any]) -> bytes:
    parser = _OpeningCaptureParser(str(member.get("selectorAlt", "")))
    try:
        parser.feed(index.decode("utf-8"))
        parser.close()
    except UnicodeDecodeError as exc:
        raise AssetError("source recovery index is not UTF-8") from exc
    if len(parser.matches) != 1:
        raise AssetError("source recovery index has no unique opening capture")
    capture = parser.matches[0]
    if _digest(capture) != member.get("sha256") or len(capture) != member.get("bytes"):
        raise AssetError("opening capture digest or size mismatch")
    return capture


def verify_assets(root: Path, source_archive: Path | None = None) -> dict[str, object]:
    """Verify local members and, when provided, the exact private source ZIP."""

    index_path = root / "index.html"
    manifest = _manifest(root)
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
                _source_bytes(archive, member)
        if source_archive:
            index_member = manifest["sourceIndex"]
            source_index = _source_bytes(archive, index_member)
            start = index_member["rangeStart"]
            end = start + index_member["compressedBytes"]
            if _inflate_index(source_bytes[start:end], index_member) != source_index:
                raise AssetError("recovery source range does not match the reviewed ZIP member")
            _opening_capture(source_index, manifest["openingCapture"])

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


def _object_body(response: Mapping[str, Any], size: int) -> bytes:
    body = response.get("Body")
    if body is None or not hasattr(body, "read"):
        raise AssetError("versioned recovery object has no readable body")
    try:
        data = body.read(size + 1)
    finally:
        body.close()
    if not isinstance(data, bytes):
        raise AssetError("versioned recovery object body is not bytes")
    return data


def _inflate_index(compressed: bytes, member: Mapping[str, Any]) -> bytes:
    if len(compressed) != member["compressedBytes"] or _digest(compressed) != member["compressedSha256"]:
        raise AssetError("versioned recovery index range digest or size mismatch")
    try:
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        index = inflater.decompress(compressed, member["bytes"] + 1)
    except zlib.error as exc:
        raise AssetError("could not decompress the reviewed recovery index range") from exc
    if not inflater.eof or inflater.unused_data or len(index) != member["bytes"] or _digest(index) != member["sha256"]:
        raise AssetError("versioned recovery index digest or size mismatch")
    return index


def _private_index(public_index: str, source_version: str) -> str:
    marker = '<section id="private-recorded-opening">'
    if marker in public_index:
        return public_index
    insert = (
        '\n    <section id="private-recorded-opening">\n'
        '      <h2>Private recorded opening</h2>\n'
        '      <div class="banner"><strong>Recorded:</strong> exact opening report capture\n'
        '        from the verified presenter archive. This image is not a live result.</div>\n'
        '      <figure>\n'
        '        <img src="opening-report.png" alt="Recorded opening report capture: compact 512 MB readback">\n'
        '        <figcaption>Recorded opening report capture. The live request and its\n'
        '          readback remain separate session evidence.</figcaption>\n'
        '      </figure>\n'
        f'      <p class="label">Recorded source version: {source_version}</p>\n'
        '    </section>\n'
    )
    if "</main>" not in public_index:
        raise AssetError("portable recovery index has no main element")
    return public_index.replace("</main>", insert + "  </main>", 1)


def _cached_private_assets(
    destination: Path, manifest: Mapping[str, Any], source_version: str, expected_index: str
) -> dict[str, object] | None:
    index = destination / "index.html"
    opening = destination / "opening-report.png"
    screenshot = destination / "github-actions-run-384.jpg"
    files = (index, opening, screenshot)
    if not all(path.is_file() for path in files):
        if any(path.exists() for path in files):
            raise AssetError("private recovery asset cache is incomplete")
        return None
    index_text = index.read_text(encoding="utf-8")
    if index_text != expected_index:
        raise AssetError("private recovery index cache is not the verified portable copy")
    opening_member = manifest["openingCapture"]
    screenshot_member = next(
        member for member in manifest["members"] if member["path"] == "github-actions-run-384.jpg"
    )
    _check_file(opening, opening_member["sha256"], opening_member["bytes"])
    _check_file(screenshot, screenshot_member["sha256"], screenshot_member["bytes"])
    return {
        "status": "cached",
        "destination": str(destination),
        "files": ["index.html", "opening-report.png", "github-actions-run-384.jpg"],
        "sourceVersionId": source_version,
    }


def prepare_assets(root: Path, destination: Path, client: Any) -> dict[str, object]:
    """Install verified private recovery assets into an ignored session path.

    ``client`` must expose ``get_object(Bucket=, Key=, VersionId=, Range=)``. The
    caller owns credential/profile setup. Existing complete, digest-checked
    assets are reused without calling the client. A partial or altered cache
    fails closed instead of overwriting session evidence.
    """

    root = root.expanduser().resolve()
    destination = destination.expanduser().resolve()
    if root == destination or root in destination.parents:
        raise AssetError("private recovery destination must be outside tracked assets")
    manifest = _manifest(root)
    source = manifest.get("source")
    if not isinstance(source, Mapping) or not isinstance(source.get("versionId"), str):
        raise AssetError("manifest source has no concrete version")
    source_version = source["versionId"]
    portable_index = _private_index((root / "index.html").read_text(encoding="utf-8"), source_version)
    if "http://" in portable_index or "https://" in portable_index or "data:" in portable_index:
        raise AssetError("portable private recovery index contains external content")
    cached = _cached_private_assets(destination, manifest, source_version, portable_index) if destination.exists() else None
    if cached is not None:
        return cached

    member = manifest["sourceIndex"]
    start = member["rangeStart"]
    size = member["compressedBytes"]
    end = start + size - 1
    if start < 0 or size <= 0 or end >= source["bytes"]:
        raise AssetError("reviewed recovery range lies outside its source object")
    response = client.get_object(
        Bucket=source["bucket"], Key=source["key"], VersionId=source_version,
        Range=f"bytes={start}-{end}",
    )
    if response.get("VersionId") != source_version or response.get("ContentRange") != f"bytes {start}-{end}/{source['bytes']}":
        body = response.get("Body")
        if body is not None:
            body.close()
        raise AssetError("versioned recovery range readback differs from the manifest")
    source_index = _inflate_index(_object_body(response, size), member)
    opening_capture = _opening_capture(source_index, manifest["openingCapture"])

    screenshot_member = next(
        member for member in manifest["members"] if member["path"] == "github-actions-run-384.jpg"
    )
    screenshot = (root / screenshot_member["path"]).read_bytes()
    if _digest(screenshot) != screenshot_member["sha256"] or len(screenshot) != screenshot_member["bytes"]:
        raise AssetError("tracked recovery screenshot changed before private install")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".recovery-", dir=destination.parent) as staging:
        pending = Path(staging)
        for name, content in (("opening-report.png", opening_capture), ("github-actions-run-384.jpg", screenshot), ("index.html", portable_index.encode("utf-8"))):
            path = pending / name
            path.write_bytes(content)
            path.chmod(0o600)
        os.replace(pending, destination)
    cached = _cached_private_assets(destination, manifest, source_version, portable_index)
    if cached is None:
        raise AssetError("private recovery assets were not installed")
    return {**cached, "status": "installed"}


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
