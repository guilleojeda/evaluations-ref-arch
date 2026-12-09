# Quick notes

Prepare the session with [READY.md](READY.md). Keep the signed-in store tab open with **Demo Widget**, quantity **1**. Keep credentials and controller actions on your private display.

## Opening denial

1. With the evaluation preamble still projected, privately verify **Faulty**, **256 MB**, and **Other checkout writers are paused**. Click **Activate Inventory denial** once. Switch to the held [storefront](https://store.riv2026.guilleojeda.com) and introduce the store while the agent investigates.
2. In the [controller](https://controller.riv2026.guilleojeda.com), open **View full report** for this activation. Show the primary recommendation. If it proposes **Increase memory** to **512 MB**, privately select **512 MB > Select memory**. Verify **Inventory evidence** shows **512 MB** and **Denied**. If the recommendation or either readback differs, skip the checkout and go to the trace.
3. In the original store tab click **Place order** once. Show the actual response and the **Server ID** in Request history. For the read-only AWS check, run:

   ```sh
   uv run --project ref-arch --locked python talk/scripts/checkout-evidence.py --request-id REQUEST_ID
   ```

   If evidence is still pending at the cutoff, keep the request ID and move on. Do not submit another checkout.
4. Ask **“Did the agent miss the clue, or did it see the clue and still recommend the wrong fix?”** Copy the report's trace ID. Recover privately after saving the report and request evidence. In [AgentCore Observability](https://us-east-1.console.aws.amazon.com/bedrock-agentcore/observability?region=us-east-1&tab=traces), open that trace and show the denied read and **read_configuration > Output**.

## Author the matching case

In [AgentCore Observability](https://us-east-1.console.aws.amazon.com/bedrock-agentcore/observability?region=us-east-1&tab=traces),
open the trace for the completed opening investigation. Use **Add to dataset**
and create a **Fixed** dataset containing that one trace. Leave the suggested
expected-output boxes unchecked. Edit the draft example and add both reviewed
fields:

- In the turn, set `expected_response` to `Recommend restoring Inventory access.`
- In `metadata`, set `expected_recommendation` as shown below.

```json
{"action":"Restore inventory access","target":"inventory"}
```

Save and create a version. Copy its dataset ID and the trace ID from the open
investigation. The command below uses published version `1`; substitute the
actual published version number if the UI assigned another one. Run it from
the checkout with `$session` still set:

```sh
DATASET_ID='published-dataset-id'
DATASET_VERSION='1'  # Enter the numbered version you published.
TRACE_ID='opening-investigation-trace-id'
uv run --project ref-arch --locked python talk/scripts/download-case.py \
  --dataset "$DATASET_ID" --version "$DATASET_VERSION" --trace "$TRACE_ID" \
  --output "$session/denial-case.json"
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

Show **Exact action** and **AgentCore** for the original answer. Open `score_denial.py` at `Builtin.Correctness`. In `strands_denial.py`, point to three places:

1. `Case(...)` takes the task and the reviewed recommendation.
2. `select_decision` and `public_decision_messages` select the same trace through the last tool response, leaving out the previous answer.
3. `generate_recommendation` calls the agent. `Experiment(..., evaluators=[Equals()])` checks its fresh recommendation. Show **Expected**, **Actual** and **Native Equals**.

In `ref-arch/prompt.py`, select and replace the entire `RECOMMENDATION_RULE =`
assignment in the active checkout, including its parentheses or existing
single-line string. Save only this replacement:

```python
RECOMMENDATION_RULE = (
    "When Inventory reads are still denied, recommend restoring access for Inventory. "
    "If access has already recovered, recommend no change."
)
```

Run this identical native command once more, explicitly saving a fresh result
under a different name:

```sh
checkout="$PWD"
uv run --project "$checkout/ref-arch" --locked python \
  "$checkout/ref-arch/examples/live-denial/strands_denial.py" \
  --scenario "$session/denial-case.json" \
  --trace "$session/original-trace.json" \
  --result "$session/strands-after-edit.json"
```

Show **Expected**, **Actual** and **Native Equals** again. The case and trace hashes should be identical to the first run, and the prompt hash should have changed. Show the actual verdict, including an unexpected one. Save the edited run's prompt hash for the controller.

## Repaired incident and CI result

1. Wait for **Access healthy** and alarm **OK**. Privately select **Repaired > Apply agent**. Verify **Next alarm** shows Repaired and **Publication identity > Prompt / model** matches the edited run. If the hashes differ, skip the claim that the same prompt is hosted.
2. Activate one fresh denial. Share the new report and read its primary action. Recover privately and confirm **Access healthy** and **OK**.
3. Open [the workflow](../.github/workflows/deploy.yml) at **Run the same audience Strands exact-action check**. Point to the `--scenario` and `--trace` arguments.
4. Open [Actions run #384](https://github.com/guilleojeda/evaluations-ref-arch/actions/runs/45943122055#summary-140321719185). An earlier push put the memory recommendation back. Show the denial row: expected **Restore inventory access**, actual **Increase memory, 512 MB**. The build passed, the action check failed, and GitHub skipped qualification and publication. The version shown in this historical row is optional in the current check.

If GitHub is unavailable, use the [screenshot of that same historical run](recovery/index.html). For a missing live result, mark that cue pending and continue with material independent of it. Finish with [cleanup](cleanup.md).
