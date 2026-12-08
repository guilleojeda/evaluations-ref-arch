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
