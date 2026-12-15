# Run the opening denial through native Strands

This example has two explicit inputs: one reviewed scenario and the matching
original decision trace. The scenario supplies the alarm task and evaluator-only
expected action. The trace supplies the conversation through the last
evidence read. The fresh native run uses the same `investigation.create_agent`
factory as the deployed reference agent and receives no operational tools.

The committed synthetic pair is ready for [a native run](#run-the-native-example).

- `../inventory-denial/scenario.json`
- `../inventory-denial/decision-trace.json`

The scenario ID is `public.synthetic.inventory-denial.v1`. The runner checks
the trace ID on every span. The final chat must include the source session ID.
Other spans may omit it, but a conflicting ID makes the replay incomplete.
A cancelled run or a reply arriving at or after the 240-second deadline also
returns INCOMPLETE (exit 2).

## Prepare the two inputs

For a real denial, create a Fixed AgentCore dataset scenario from the completed
investigation trace. Leave the suggested expected response and trajectory
disabled. Before publishing a numbered version, add the reviewed response to
`turns[0].expected_response` and the following action to
`metadata.expected_recommendation`.

```json
{"action": "Restore inventory access", "target": "inventory"}
```

Keep the original task and its `Started:` timestamp, trace ID, session ID and
CloudWatch log group. The [adaptation guide](../../adapt-evaluations.md)
explains how the two evaluators use these fields.

### Score the original answer

Use an AWS CLI with `bedrock-agentcore-control list-dataset-examples`
support. Your credentials must allow reading the dataset and CloudWatch
spans and calling AgentCore Evaluations. Set `AWS_DEFAULT_REGION`, `DATASET_ID`,
`DATASET_VERSION` and `SCENARIO_ID` in your terminal. Choose the published
version number and the exact scenario ID for the incident.

Run this entire block from the repository root on a private screen. The
subshell runs the scorer in a new private directory under the ignored
`.work/` folder. The case, raw spans and judge explanation can contain
sensitive data. Keep them out of commits and public logs.

```sh
checkout="$PWD"
mkdir -p "$checkout/.work"
run_dir="$(mktemp -d "$checkout/.work/denial.XXXXXXXX")"
(
  set -eu
  cd "${run_dir:?}"
  aws bedrock-agentcore-control list-dataset-examples \
    --dataset-id "${DATASET_ID:?}" --dataset-version "${DATASET_VERSION:?}" \
    --query "examples[?scenario_id=='${SCENARIO_ID:?}'] | [0]" \
    --output json > denial-case.json
  uv run --project "$checkout/ref-arch" --locked python -u \
    "$checkout/ref-arch/examples/live-denial/score_denial.py"
)
```

The scorer reads the completed report from the selected trace. It saves
`original-trace.json` and `original-score.json` next to `denial-case.json`.
It checks the action and asks `Builtin.Correctness` to score the recorded
answer without rerunning the agent. For a restore action the judge gets a
reference that explicitly makes the version optional. The receipt preserves
both this reference and the original wording.

If the download or scoring fails, stop and check the input and permissions.
Start a new directory by rerunning the entire block. After success, use
[the native decision command](../../adapt-evaluations.md#run-the-native-decision)
in the same terminal with the same `run_dir`.

## Run the native example

To try just the synthetic pair, run this from the repository root after
[installation](../../README.md). You need Bedrock access to the US Opus 5.5
inference profile. A single agent run can make additional model requests
for structured output.

```sh
result_dir="$(mktemp -d)"
uv run --project ref-arch --locked python \
  ref-arch/examples/live-denial/strands_denial.py \
  --scenario ref-arch/examples/inventory-denial/scenario.json \
  --trace ref-arch/examples/inventory-denial/decision-trace.json \
  --result "$result_dir/strands-result.json"
```

The command prints the exact scenario and trace digests, prompt digest, source
session, raw expected and actual actions, native `Equals` result, and
independent `Exact action` verdict. It writes the same identities and raw
recommendation to the result receipt. Exit status is:

- `0` for a completed matching restore action;
- `1` for a completed wrong action, including a primary memory increase;
- `2` for an input, model, or evaluator result that is incomplete.

The final choice can contain an `InvestigationReport` tool call or a native
JSON report. The new model receives the alarm and matched evidence calls
and results. Replay excludes subsequent drafts and formatting turns, signed
`reasoningContent`, the original answer, the original system prompt and the
reviewed expected response. `NoNewReads.tools()` is empty, and a fresh provider and
callback state are created for each invocation. Strands may use its bounded
schema-formatting follow-up inside that one invocation; a completed answer is
never rerun as an outer retry.

`nativeEvaluator` and `exactAction` are intentionally separate. Native
`Equals` consumes the shared action projection; the exact action check uses the
same projection and retains the raw optional version. A managed correctness
label can disagree with the deterministic action verdict without changing that
verdict.

Use `--safe-output` for a redacted JSON result and verdict on stdout.
Keep stderr private. It can contain SDK diagnostics and streamed model text.
The [adaptation guide](../../adapt-evaluations.md) shows how to replay your
own inputs.
