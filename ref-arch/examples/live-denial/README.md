# Run the opening denial through native Strands

This example has two explicit inputs: one reviewed scenario and the matching
original decision trace. The scenario supplies the alarm task and evaluator-only
expected action. The trace supplies the read-only conversation through the
original decision. The fresh native run uses the same `investigation.create_agent`
factory as the deployed reference agent and receives no operational tools.

The committed synthetic pair is ready to inspect and bind:

- `../inventory-denial/scenario.json`
- `../inventory-denial/decision-trace.json`

The scenario ID is `public.synthetic.inventory-denial.v1`. The trace ID and
source session are recorded in its `metadata.source` object and are checked
against every span before model invocation. The original `InvestigationReport`
choice authenticates the selected decision, but its answer is never replayed as
candidate output.

## Prepare the two inputs

For a real denial, create a fixed AgentCore dataset scenario from the completed
investigation trace. Leave expected response and expected trajectory disabled
when creating the dataset. Before publishing, author both fields:

- `turns[0].expected_response` is the authored prose kept for the built-in
  correctness judge.
- `metadata.expected_recommendation` is the reviewed primary action used by the
  deterministic and native action checks.

For an ongoing Inventory access denial, the new contract is:

```json
{
  "action": "Restore inventory access",
  "target": "inventory"
}
```

Older cases may include a canonical version and `unit: "version"`. The shared
`restore_action_projection` accepts both forms and compares only action and
target. The raw version remains in the saved report or result receipt. A
recovered case uses `Other` with null target and unit plus a non-empty
explanation in the candidate report.

Download one published scenario and the exact trace it names. Keep the files in
a private run directory for a real incident:

```sh
export AWS_PROFILE=your-authorized-profile AWS_DEFAULT_REGION=us-east-1 AWS_PAGER=""
aws bedrock-agentcore-control list-dataset-examples \
  --dataset-id "$DATASET_ID" --dataset-version "$DATASET_VERSION" \
  --query 'examples[0]' --output json > denial-case.json
```

The original-trace scorer reads the trace named by the scenario, writes the
matching spans to `original-trace.json`, and records the built-in judgment and
independent action verdict in `original-score.json`:

```sh
uv run --project ref-arch --locked python -u \
  ref-arch/examples/live-denial/score_denial.py
```

This command needs the caller's CloudWatch and AgentCore evaluation access. It
does not invoke the investigating agent. It fails incomplete before managed
scoring when the selected trace has no completed report or when the report is
from another trace or its completed investigation span lacks the scenario's
session identity. The authored prose and effective judge reference are kept
as separate receipt fields. The effective restore reference explicitly says
that a version is optional and irrelevant to the action verdict, so a built-in
judge result is not confused with the deterministic action result.

## Run the native example

The public synthetic pair can be replayed with explicit paths from any working
directory. Installation and credentials are the caller's responsibility; the
native run makes one bounded Bedrock inference invocation using the pinned US
Opus 5.5 profile.

```sh
result_dir="$(mktemp -d)"
uv run --project ref-arch --locked python \
  ref-arch/examples/live-denial/strands_denial.py \
  --scenario ref-arch/examples/inventory-denial/scenario.json \
  --trace ref-arch/examples/inventory-denial/decision-trace.json \
  --result "$result_dir/strands-result.json"
```

The command prints the exact scenario and trace digests, prompt digest, source
session, projected expected and actual actions, native `Equals` result, and
independent `Exact action` verdict. It writes the same identities and raw
recommendation to the result receipt. Exit status is:

- `0` for a completed matching restore action;
- `1` for a completed wrong action, including a primary memory increase;
- `2` for an input, model, or evaluator result that is incomplete.

The model receives the alarm plus the public assistant and tool history before
the original final choice, followed by a short final-decision cue. Signed
`reasoningContent`, the original answer, system prompt, and reviewed expected
response are excluded. `NoNewReads.tools()` is empty, and a fresh provider and
callback state are created for each invocation. Strands may use its bounded
schema-formatting follow-up inside that one invocation; a completed answer is
never rerun as an outer retry.

`native_evaluator` and `exactAction` are intentionally separate. Native
`Equals` consumes the shared action projection; the exact action check uses the
same projection and retains the raw optional version. A managed correctness
label can disagree with the deterministic action verdict without changing that
verdict.

## Adapt the case

Copy both input files, assign a new `scenario_id`, and update the source trace
and session together. Keep the expected action only in scenario metadata. The
fresh model must not receive it. Replace the evidence-bearing assistant and
tool history with the exact trace for the new case and retain one final
`gen_ai.choice` containing `InvestigationReport`.

Run with explicit paths as above. Use a new result path for every attempt so a
failed or incomplete run cannot be mistaken for a later pass. The public
synthetic pair is deliberately offline data; a fresh native run needs Bedrock
access, while the saved-report example does not.
