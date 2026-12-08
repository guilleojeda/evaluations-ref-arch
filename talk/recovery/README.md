# Offline recovery exhibit

Open [`index.html`](index.html) when a live browser, network, console, or
Actions page is unavailable. It is self-contained and intentionally excludes
the deck, raw traces, private case records, credentials, and editor tooling.

The historical Actions image is a reviewed public-safe member of the private
v18 presenter archive. The source archive is identified in
[`manifest.json`](manifest.json) by its exact object version and archive/member
SHA-256 values. The tracked image is checked against its member digest by:

```sh
python -m talk.recovery.verify_assets --root talk/recovery
```

The verifier is local-only. It does not fetch the private object, inspect AWS,
or treat a matching digest as proof that a live service is available. A setup
helper may fetch a selected private exhibit into the ignored session directory
after checking the same version and digest; it must never overwrite the
tracked code or runbooks.

The callable `prepare_assets(root, destination, client)` in
`verify_assets.py` is the setup boundary. Pass the tracked `talk/recovery`
directory, a private session `recovery/` directory, and an already configured
object client exposing versioned `get_object`. It requests only the bounded
compressed source-index range recorded in the manifest, verifies the exact
`ContentRange`, source VersionId, compressed digest, decompressed index digest,
and the PNG selected by the reviewed alt text before writing exactly:

- `opening-report.png` - the private recorded opening capture;
- `github-actions-run-384.jpg` - the tracked public-safe gate capture; and
- `index.html` - a portable copy of the compact index with a visible
  `Recorded` qualifier and local image references.

If all three files are already present and verified for the same source
VersionId, the callable returns `cached` without calling the client. A wrong
version, wrong range, altered capture, partial cache, external resource, or
full-archive/deck download fails closed. The whole ZIP remains available only
to the offline maintainer verifier and test fixture.
