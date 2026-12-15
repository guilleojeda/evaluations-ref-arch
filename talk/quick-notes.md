# Quick notes

Prepare the session with [READY.md](READY.md). Keep the signed-in store tab open with **Demo Widget**, quantity **1**. Keep credentials and controller actions on your private display.

## Opening denial

1. With the evaluation preamble still projected, privately verify **Faulty**, **256 MB**, and **Other checkout writers are paused**. Click **Activate Inventory denial** once. Switch to the held [storefront](https://store.riv2026.guilleojeda.com) and introduce the store while the agent investigates.
2. In the [controller](https://controller.riv2026.guilleojeda.com), open **View full report** for this activation. Show the primary recommendation. If it proposes **Increase memory** to **512 MB**, privately select **512 MB > Select memory**. Verify **Inventory evidence** shows **512 MB** and **Denied**. If the recommendation or either readback differs, skip the checkout and go to the trace.
3. In the original store tab click **Place order** once. Show the actual response and **Server ID** in Request history immediately. For a 502, start the read-only check:

   ```sh
   uv run --project ref-arch --locked python talk/scripts/checkout-evidence.py --request-id REQUEST_ID
   ```

4. While the logs arrive, ask **"Did the agent miss the clue, or did it see the clue and still recommend the wrong fix?"** Copy the report's trace ID.
   - If the check times out after 45 seconds, rerun only the read with the **same Server ID** while 512 MB and Denied are still active. Never repeat the checkout.
   - At 09:30, mark missing proof pending and move on.
5. Save the report, Server ID and proof or pending status. Recover privately once the checkout outcome is settled. In [AgentCore Observability](https://us-east-1.console.aws.amazon.com/bedrock-agentcore/observability?region=us-east-1&tab=traces), open that trace and show the denied read and **read_configuration > Output**.

## Author the matching case

In [AgentCore Observability](https://us-east-1.console.aws.amazon.com/bedrock-agentcore/observability?region=us-east-1&tab=traces),
open the trace for the completed opening investigation. Choose **Add to dataset**,
create a new **Fixed** dataset with a unique name for this performance, and
leave the suggested expected-output boxes unchecked. Keep the name you entered
and copy the investigation's trace ID.
Switch to your editor. Ask which action the agent should have recommended.
Save the audience's requirement in `$session/review.json`:

```json
{
  "expected_response": "Recommend restoring Inventory access.",
  "expected_recommendation": {"action": "Restore inventory access", "target": "inventory"}
}
```

Run this from the checkout. It applies those two fields to the selected
trace's draft, publishes version 1, and downloads that version for scoring.
If the command is interrupted, rerun it with the same IDs and review file.

```sh
DATASET_NAME='name-you-entered-in-the-console'
TRACE_ID='opening-investigation-trace-id'
uv run --project ref-arch --locked python talk/scripts/download-case.py \
  --dataset-name "$DATASET_NAME" --trace "$TRACE_ID" --review "$session/review.json" \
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
3. Open [the workflow](../.github/workflows/deploy.yml) and find `strands_denial.py` in the audience case job. Show the same `--scenario` and `--trace` arguments you used in the IDE. Then point to the package qualification job that depends on this result.
4. Open [Actions run #384](https://github.com/guilleojeda/evaluations-ref-arch/actions/runs/45943122055#summary-140321719185). An earlier push put the memory recommendation back. Show the denial row: expected **Restore inventory access**, actual **Increase memory, 512 MB**. The build passed, the action check failed, and GitHub skipped qualification and publication. The version shown in this historical row is optional in the current check.

If GitHub is unavailable, use the [screenshot of that same historical run](recovery/index.html). For a missing live result, mark that cue pending and continue with material independent of it. Finish with [cleanup](cleanup.md).
