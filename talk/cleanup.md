# Talk cleanup

Cleanup is a settlement operation, not a second preparation. It leaves the
hosted app and controller in a healthy, known state, preserves private
evidence, and keeps the active prompt edit visible until the presenter has
saved it. It does not delete deployments, branches, endpoint publications, or
historical records.

Run it after a performance and after an interrupted rehearsal:

```sh
uv run --project ref-arch --locked python talk/presenter.py \
  cleanup --session "$session"
```

The command must be run against the same checkout revision and session used by
preparation. A new session is never inferred from a missing or partial record.

## 1. Stop activity and settle outcomes

- Stop controller writers and unrelated storefront tabs. A closed browser does
  not stop a server-side writer.
- Inspect every submitted action and checkout. Reconcile accepted IDs with a
  bounded read; a timeout or one 404 does not prove that no write happened.
- Preserve each request body, action ID, response status, and final readback in
  the private session. Do not issue a second checkout to replace an unknown
  result.
- Stop at the first pending or ambiguous operation. Resume cleanup with the
  same session and operation ID; do not send Reset or Recover by guesswork.

The presenter may use the controller UI for readback, or the read-only helpers
under `talk/scripts/`. Keep credentials and raw traces out of terminal output
that will be shared with the audience.

## 2. Recover the hosted state

After writes are settled, verify all of the following independently:

- the live alias and selected publication are the approved pair;
- Inventory is healthy at the baseline memory and the Repaired/Faulty
  identities match the private session record;
- stock and order reads are settled and match the action receipts;
- the native alarm is `OK`, with a current eligible datapoint; and
- no writer remains active.

When a completed Recover leaves the alarm at `OK` but its state transition is
still older than the Recover boundary, cleanup reads the alarm's exact
configured API Gateway 5xx metric. It accepts only the latest completed
post-boundary 60-second period with positive `SampleCount` and zero `Sum`.
Missing, stale, or newer-error metric data remains pending; this read does not
rewrite `StateReasonData` or extend the cleanup cutoff.

If access is still denied or an action left incomplete work, use the existing
controller Recover operation and save its verification checkout. A Recover
readback is not a substitute for the original failed request. If a Reset ended
incomplete, drain and reconcile it first, then recover with the controller's
normal operation and an explicit new preparation session.

Cleanup never sends an unrelated checkout, changes a branch, deletes an
endpoint, or repairs a publication. Keep the existing serving pair available
for another performance.

## 3. Preserve the session and prompt edit

Before releasing the workspace, save a private inventory containing:

- checkout revision and session identity;
- action and checkout IDs with exact bodies and outcomes;
- case, trace, report, score, prompt, and asset digests;
- live/historical/archived-image/pending status for every cue;
- publication, alarm, configuration, order, and stock readbacks; and
- any unfinished prompt edit and any cue stopped as pending.

Exclude credentials, environment files, Git metadata, dependency directories,
raw private evidence not required by the session record, and generated web
builds. The tracked tree should contain only reviewed public-safe text and the
small recovery reference.

If the session armed a throwaway faulty rule, archive the before/after bytes in
the private session and restore the repaired source only after the archive is
complete. Leave an unexpected or unrelated edit untouched and report it. A
resume must be able to distinguish a session-owned edit from another person's
work.

## Live interruption and incomplete cues

Hold the last meaningful confirmed screen. If a service, browser, network, or
Actions page is unavailable, say which live evidence is missing. There is no
recording fallback. [`recovery/index.html`](recovery/index.html) is a written
operator reference with the actual historic #384 Actions screenshot; it does
not include a current report, request, trace, raw trace payloads, private case
records, credentials, or slides, and it cannot substitute for restoring live
parity.

If the interruption happened during a mutating request, keep the exact intent
and reconcile that ID after restart. If it happened during a read-only alarm or
catalog wait, preserve the original cutoff and resume without extending it.
At the cutoff, report `PENDING` and stop issuing setup writes. Do not retry a
checkout or present a historical screenshot or archived report still image as
the missing live result.

## 4. Prepare again

After cleanup reports healthy aliases, settled business state, no writers, and
native alarm `OK`, start another performance explicitly with a distinct session
directory. Run the normal preparation command with `--new`; do not reuse a
finished session's Reset or readiness identity. Verify that the new session
has its own action IDs and exactly its authorized verification orders before
leaving Faulty selected.
