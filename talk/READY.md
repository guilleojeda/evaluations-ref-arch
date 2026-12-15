# Get the talk ready

This is the operator entry point for a regular Git checkout. It prepares one
private session, opens the real reference source for the prompt edit, and
leaves the hosted storefront healthy with Faulty selected for the opening cue.
The commands work from a normal terminal and with any editor. Codespaces,
editor plugins, generated workspaces, and the slide deck are not prerequisites.

## Open the screens

Open the [storefront](https://store.riv2026.guilleojeda.com), [failure controller](https://controller.riv2026.guilleojeda.com), [AgentCore traces](https://us-east-1.console.aws.amazon.com/bedrock-agentcore/observability?region=us-east-1&tab=traces), [workflow](../.github/workflows/deploy.yml), and [Actions run #384](https://github.com/guilleojeda/evaluations-ref-arch/actions/runs/45943122055#summary-140321719185). Keep the store tab loaded. Use a private screen to sign in and operate the controller. Share the report, trace, IDE and CI result at the cues in [quick-notes.md](quick-notes.md).

Sign in to GitHub before opening run #384. Scroll to **Audience case gate** and
check that the expected and actual recommendations are visible.

### Sign in to the two apps

Use the [AWS access portal](https://dreamon.awsapps.com/start/#/) on the private display, in talk account `027224425948`, region `us-east-1`. Enter the current value in each app's **Presenter credential** field.

- **Storefront** - retrieve `AWSCURRENT` from the [app bearer in Secrets Manager](https://us-east-1.console.aws.amazon.com/secretsmanager/secret?name=incident-triage-demo%2Fcontroller%2Fapp-bearer&region=us-east-1).
- **Controller** - show the decrypted value of the [operator bearer in Parameter Store](https://us-east-1.console.aws.amazon.com/systems-manager/parameters/%2Fincident-triage-demo%2Fpresenter%2Fcontroller-operator-bearer/description?region=us-east-1).

Close the secret views before sharing your screen.

## Before setup

Open a clean checkout of the rehearsed revision. Use Python 3.13 and the
pinned reference environment.

```sh
uv sync --project ref-arch --locked
export AWS_PROFILE=reinvent-2026-talk AWS_DEFAULT_REGION=us-east-1
session="$PWD/.work/performances/$(date -u +%Y%m%dT%H%M%SZ)"
uv run --project ref-arch --locked python -m talk.recovery.verify_assets
```

Live preparation calls `talk.recovery.verify_assets.prepare_assets` with the
approved versioned object client and writes the verified private recovery files
under `$session/recovery/`. It reads only the manifest-bound compressed index range,
then decompresses and verifies the selected PNG. It reuses a complete verified
cache; do not download the full archive, deck, code, or raw trace manually.

Use your signed-in AWS profile or ordinary AWS credential chain for the live
commands. The command checks the talk account and reads the presenter
credentials into memory. The written recovery reference works without AWS,
but it is not live evidence and there is no recording fallback. Keep the
session under the ignored `.work/` directory or in your own private directory.

<details>
<summary>Sign in from a fresh terminal or browser IDE</summary>

If this machine lacks the talk profile, run `aws configure sso --profile reinvent-2026-talk --use-device-code --no-browser`. Use the [access portal](https://dreamon.awsapps.com/start/#/), SSO region `us-west-2`, account `027224425948`, the assigned talk role (`FullAdmin` for the presenter), and default client region `us-east-1`.

To renew an existing session, run `aws sso login --profile reinvent-2026-talk --use-device-code --no-browser` and open its verification URL privately. Confirm `aws sts get-caller-identity --profile reinvent-2026-talk --query Account --output text` returns `027224425948`.

</details>

Before Reset, pause other checkout writers. Do not close a storefront tab with
an unsettled checkout: settle it with its original request ID in its original
browser tab first, following [cleanup.md](cleanup.md#live-interruption-and-incomplete-cues).
Close only settled tabs. Reset replaces the synthetic demo's orders and inventory.
Bring a new session directory for each performance.

## Prepare and resume

```sh
uv run --project ref-arch --locked python talk/presenter.py \
  prepare --session "$session" --new
```

Note the revision, session path, source and prompt hash, and both endpoint
versions. Wait until setup is usable. A pending action or missing evidence
means stop at the named recovery boundary; do not claim success from the
written recovery reference.

Use the same session path if the terminal closes or a response is lost:

```sh
uv run --project ref-arch --locked python talk/presenter.py \
  prepare --session "$session"
```

Resume reads the saved action IDs and preserves an in-progress prompt edit.
Even if a response is a timeout or 404, keep its saved ID. For an incomplete
Reset, follow the recovery instructions in [cleanup.md](cleanup.md) and
explicitly start another session once the previous work is settled.

Just before going on stage, check fresh AWS and controller state:

```sh
uv run --project ref-arch --locked python talk/presenter.py \
  status --session "$session"
```

Status reads the session, the selected publication, aliases, orders and alarm.
Confirm the terminal focus, audience and private displays, the held storefront
tab and browser sign-ins by sight.

## Open the source and cues

Open these tracked files in the editor of your choice. Keep the terminal/editor
on the private display and switch focus only after the corresponding browser
cue is complete:

- [`ref-arch/prompt.py`](../ref-arch/prompt.py) - the only file edited for the
  recommendation cue;
- [`ref-arch/examples/live-denial/strands_denial.py`](../ref-arch/examples/live-denial/strands_denial.py)
  - the native replay. Show `Case`, `Experiment(... evaluators=[Equals()])`,
  `generate_recommendation`, and the separate `Builtin.Correctness` score in
  [`score_denial.py`](../ref-arch/examples/live-denial/score_denial.py);
- [`ref-arch/examples/inventory-denial/scenario.json`](../ref-arch/examples/inventory-denial/scenario.json)
  and [`decision-trace.json`](../ref-arch/examples/inventory-denial/decision-trace.json)
  - the matching public input pair;
- [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) - the real
  fast gate command;
- [`talk/quick-notes.md`](quick-notes.md) - the cue sheet and evidence labels.

Preparation copies the reviewed faulty rule into the tracked reference prompt
only when the session has no prompt edit. A resume preserves an in-progress
edit. It compares the full effective prompt used by the factory and reports
the changed hash; it does not overwrite unrelated work. The fresh native run
must use the same case and trace identities as the original-trace score. A
different case or stale trace is incomplete, even if its output looks useful.

The held storefront tab is used for one quantity-one checkout only after the
faulty report and the 512 MB memory cue. Bind the result to its request ID and
use `talk/scripts/checkout-evidence.py --request-id ID --memory-action ID` for
the bounded readback. API Gateway logs can arrive after the command's 45-second
timeout. Before Recover, you can repeat that read with the same IDs while the
denied 512 MB switch is still active. Never submit another checkout for proof.
At 09:30, mark missing proof `PENDING` and move to the trace. Preserve the
request ID and settle any unknown checkout outcome before further writes.

## If a live cue is unavailable

Keep the last meaningful confirmed screen and say which live evidence is
missing. The recovery page is a written operator reference, not a recording
or a substitute for restoring live parity. It works from an empty directory
with the network disabled:

```sh
uv run --project ref-arch --locked python -m http.server 8765 --directory talk/recovery
# open http://127.0.0.1:8765/index.html
```

It contains the written recovery protocol and the actual historical Actions
failure screenshot from run #384. It contains no current report, request,
trace, raw trace, private case, credential, deck, recording, or editor
integration. Slides and speaker notes are managed separately; no deck or
additional media is required or implied by this checkout.
Never turn a historical screenshot or archived still image into a live claim,
retry a failed checkout merely to create a receipt, or present a waiting
state as evidence. On an incomplete cue, stop and restore live parity. The
interruption protocol is defined in
[cleanup.md](cleanup.md#live-interruption-and-incomplete-cues).

When the repaired publication is selected, compare the served prompt hash in
the controller's `Publication identity > Prompt / model` readback with the
local edited run's `Prompt SHA-256:` line or its JSON receipt field
`promptSha256`. A mismatch is a stop condition; do not claim the repaired
publication serves the edited prompt.

## Finish or hand off

Stop and drain writers, reconcile accepted checkout IDs, preserve private
reports and unfinished edits, and run cleanup before releasing the terminal:

```sh
uv run --project ref-arch --locked python talk/presenter.py \
  cleanup --session "$session"
```

Cleanup does not issue Reset or unrelated checkout. It waits for healthy
configuration and native alarm `OK`, uses Recover when required, restores the
repaired prompt only for a recognized session-owned throwaway edit, and leaves
unexpected edits visible. Prepare another performance only with a new explicit
session path. See [`talk/cleanup.md`](cleanup.md) and
[`talk/recovery/README.md`](recovery/README.md) for the handoff details.

## Requirements summary

Required for the public/offline path: Git, Python 3.13, uv 0.13.6, and the
locked dependencies. Required for the live path: the approved AWS credential
chain, a browser, and the prepared Faulty/Repaired publications. Node/npm are
needed for local web builds, not for the reference report checks. A slide deck
and speaker notes are intentionally outside this repository and outside
session setup.
