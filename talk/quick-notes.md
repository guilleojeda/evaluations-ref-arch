# Quick notes

These are live cues, not a substitute for [`READY.md`](READY.md). Keep the
audience-facing browser on the storefront and keep the controller, terminal,
cloud console, and private session files on the private display.

## Opening denial

1. Open the storefront while Inventory is healthy. Load the product, set
   quantity to one, and keep this tab held. Do not place the opening order.
2. In the controller, verify Faulty is selected, memory is 256 MB, and other
   checkout writers are paused. Activate one Inventory denial and wait for the
   completed investigation.
3. Open the full report and read its structured recommendation before taking
   any action. If it recommends 512 MB, select the prepared Inventory 512 MB
   variant. Confirm the controller shows the selected memory and denied access.
4. In the held storefront tab, click Place order once. Show the live 502 as
   soon as it returns. Copy **Server ID** from the matching request row and
   run the read-only check in a private terminal:

   ```sh
   uv run --project ref-arch --locked python \
     talk/scripts/checkout-evidence.py --request-id REQUEST_ID
   ```

   A missing or late response is not a second checkout. Preserve the original
   request ID. At the 09:30 cue, or as soon as the bounded read misses its
   cutoff, mark the cue `PENDING`, stop live mutations, and preserve the
   original request ID. Move on to material that does not depend on the result.
   Return to the live cue after confirming the expected state.
5. Show the trace reference from the report and the denied Inventory read. Use
   Recover only after the report and request evidence are saved. Confirm the
   alias, configuration, order count, and native alarm are healthy.

## Author the matching case

In AgentCore Observability, open the trace for the completed opening
investigation. Use **Add to dataset** and create a **Fixed** dataset containing
that one trace. Leave the suggested expected-output boxes unchecked. Edit the
draft example and add both reviewed fields:

- In the turn, set `expected_response` to `Recommend restoring Inventory access.`
- In `metadata`, set `expected_recommendation` as shown below.

```json
{"action":"Restore inventory access","target":"inventory"}
```

Save and create a version. Copy its published version number and dataset ID.
Use the trace ID from the open investigation. Run this from the checkout with
`$session` still set:

```sh
DATASET_ID='published-dataset-id'
DATASET_VERSION='published-version'
TRACE_ID='opening-investigation-trace-id'
uv run --project ref-arch --locked python - \
  "$DATASET_ID" "$DATASET_VERSION" "$TRACE_ID" "$session/denial-case.json" <<'PY'
import json
from pathlib import Path
import sys

import boto3

dataset_id, version, trace_id, output = sys.argv[1:]
if not version.isdecimal():
    raise SystemExit("Choose a numbered published version")
client = boto3.client("bedrock-agentcore-control", region_name="us-east-1")
result = client.list_dataset_examples(datasetId=dataset_id, datasetVersion=version)
examples = result["examples"]
if result["datasetVersion"] != version or result.get("nextToken") or len(examples) != 1:
    raise SystemExit("Expected exactly one example from the published version")
case = examples[0]
if case["metadata"]["source"]["trace_id"] != trace_id:
    raise SystemExit("The example belongs to a different trace")
Path(output).write_text(json.dumps(case, indent=2) + "\n")
print(f"Dataset {dataset_id} v{version}, trace {trace_id}")
PY
```

## Score the original and run the same pair

Use the reference commands from the same checkout and explicit pair:

```sh
checkout="$PWD"
(
  cd "$session"
  uv run --project "$checkout/ref-arch" --locked python \
    "$checkout/ref-arch/examples/live-denial/score_denial.py"
)

uv run --project "$checkout/ref-arch" --locked python \
  "$checkout/ref-arch/examples/live-denial/strands_denial.py" \
  --scenario "$session/denial-case.json" \
  --trace "$session/original-trace.json" \
  --result "$session/strands-before-edit.json"
```

Show the exact action and managed judgment separately. A completed wrong action
is a useful failure; missing input or a model/evaluator error is incomplete.
Never retry until a pass appears.

In `ref-arch/prompt.py`, edit only the recommendation rule in the active
checkout. The repaired wording is:

```python
"When Inventory reads are still denied, recommend restoring access for Inventory. "
"If access has already recovered, recommend no change."
```

Run the identical native command once more, save the result under a new name,
and show the changed effective prompt hash. The case, trace, model, and
evidence history must remain the same. If the edit fails or both runs return
the same verdict, keep the live cue `PENDING` and identify the incomplete
comparison. The recovery page has no recording to substitute for the live run.

## Repaired incident and CI result

When the alarm is `OK`, select Repaired and verify its publication identity
against the private rehearsal record. Activate one fresh denial, show the
report, and Recover. This is behavior evidence for the talk; it is not a new
qualification row.

Open [.github/workflows/deploy.yml](../.github/workflows/deploy.yml) at **Run the
same audience Strands exact-action check**. Point at `--scenario` and `--trace`.
Then open [historical Actions run #384](https://github.com/guilleojeda/evaluations-ref-arch/actions/runs/45943122055#summary-140321719185). The saved screenshot in
[`recovery/index.html`](recovery/index.html) shows the historical fast-check
rejection. Point at the action row: that historical run expected Restore
inventory access at version 167 and saw Increase memory at 512 MB. The current
action projection accepts Restore inventory access with version 167, another
version, or no version; the version is not the action verdict. Say that
qualification and publication were skipped after the required gate failed. Do
not claim the historical run proves the current checkout.

## Evidence labels

- **Live** means the current request, report, trace, or readback was observed
  in this session.
- **Historical #384 screenshot** means the actual Actions screenshot at run
  #384 in [`recovery/index.html`](recovery/index.html). It is historical
  evidence about that run, not the current checkout or workflow.
- **Archived report still image** means only the private `opening-report.png`
  installed from the manifest-bound archive. The manifest identifies its
  result as “compact 512 MB readback” and identifies the source object version;
  it does not provide a date. It is an image, not a recording or live evidence.
- **Presenter rule** means an instruction, not evidence.
- **Pending** means no conclusion is available yet. Stop writes and resume by
  the original action ID.

Use [`recovery/index.html`](recovery/index.html) only for the written recovery
protocol and the historic #384 screenshot when a hosted service, browser,
network, or Actions page is unavailable. It is not a recording and does not
replace live parity. It works without a deck, editor, repository checkout,
credentials, or network.
