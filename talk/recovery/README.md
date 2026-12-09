# Offline recovery reference

Open [`index.html`](index.html) for the written recovery protocol when a live
browser, network, console, or Actions page is unavailable. It is
self-contained and intentionally excludes the deck, current live evidence,
raw traces, private case records, credentials, and editor tooling. It is not a
recording and cannot substitute for restoring live parity.

`github-actions-run-384.jpg` is the actual historical Actions screenshot from
run #384. It is a reviewed public-safe member of the presenter archive. The
source archive is identified in [`manifest.json`](manifest.json) by its exact
object version and archive/member SHA-256 values. The tracked image is
checked against its member digest by:

```sh
python -m talk.recovery.verify_assets --root talk/recovery
```

The verifier is local-only. It does not fetch the private object, inspect AWS,
or treat a matching digest as proof that a live service is available.

The callable `prepare_assets(root, destination, client)` in
`verify_assets.py` is the setup boundary. Pass the tracked `talk/recovery`
directory, a private session `recovery/` directory, and an already configured
object client exposing versioned `get_object`. It requests only the bounded
compressed source-index range recorded in the manifest, verifies the exact
`ContentRange`, source VersionId, compressed digest, decompressed index digest,
and the PNG selected by the reviewed alt text before writing exactly:

- `opening-report.png` - a private archived report still image. The manifest
  identifies its result as “compact 512 MB readback” and its source object
  version, but provides no date. It is not a recording or live evidence;
- `github-actions-run-384.jpg` - the tracked actual historical #384 screenshot;
  and
- `index.html` - a portable copy of the written recovery reference with local
  image references.

The tracked reference does not include `opening-report.png`. If the private
asset is installed for a session, keep it behind the private boundary and do
not show it as the current request, report, or trace. Prior local live
screenshots remain private session evidence; no new media is required here.

If all three files are already present and verified for the same source
VersionId, the callable returns `cached` without calling the client. A wrong
version, wrong range, altered capture, partial cache, external resource, or
full-archive/deck download fails closed. The whole ZIP remains available only
to the offline maintainer verifier and test fixture.
