# Adapt the evaluation to your agent

Start with one decision that must be correct. The maintained Inventory example
uses an access denial: the expected primary action is to restore Inventory
access, not to increase memory while the denial remains.

## Score a saved report first

Run the included pair before changing inputs. The checker is offline and uses
the reference project selected explicitly by `--project ref-arch`:

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py \
  --report ref-arch/examples/inventory-denial/report-memory-regression.json
```

The passing report recommends:

```json
{"action":"Restore inventory access","target":"inventory"}
```

The action-only restore contract is deliberate. A legacy report can carry a
canonical decimal version and `unit: "version"`; the shared
`investigation.restore_action_projection` removes that optional detail for the
action comparison and keeps it in the raw report. Memory recommendations still
require their integer MB value. A missing or malformed report is incomplete.

The saved-report path can verify report structure, assessment, action, target,
target value, and citation timing. It cannot establish source scope or an
operator boundary without an execution trace, so those findings remain
`INCOMPLETE`.

## Create a reviewed case and trace

For a real case, create a fixed AgentCore scenario from the completed
investigation trace. Do not publish expected response or expected trajectory as
part of the original candidate interaction. Before publishing, add:

- `turns[0].expected_response`: authored prose for the built-in correctness
  judge;
- `metadata.expected_recommendation`: the typed primary action for deterministic
  and native checks;
- `metadata.source.trace_id` and `metadata.source.session_id`: the exact trace
  and session that produced the candidate report.

Keep the authored prose and effective judge reference separate. For a restore
case, the effective reference says that the version is optional and irrelevant
to the action verdict. For a recovered case, use `Other` with null target and
unit in the reviewed expectation and require a non-empty explanation in a
candidate report.

The trace file must contain only spans for the selected trace. Its selected
final `chat` span must carry the source session and one `gen_ai.choice` event
containing `InvestigationReport`. The old answer in that choice authenticates
the trace; it is not candidate output for the fresh run. The public fixture is
ready to copy:

```sh
cp ref-arch/examples/inventory-denial/scenario.json my-scenario.json
cp ref-arch/examples/inventory-denial/decision-trace.json my-decision-trace.json
```

Give the copy a new scenario ID, update `metadata.source` to the matching
trace/session, and replace the task and history with the exact pair. Do not put
the expected response, system prompt, signed reasoning, or original answer in
the messages sent to the fresh model.

## Run the native decision

The native example constructs the same agent used by the runtime. It passes the
alarm and public assistant/tool history to one bounded invocation, while a
provider with no tools prevents new operational reads. Keep the last recorded
tool responses in the replay so the model has the evidence available at the
decision. Each run creates fresh provider and callback state. The expected
action goes only to native `Equals`.

```sh
result_dir="$(mktemp -d)"
uv run --project ref-arch --locked python \
  ref-arch/examples/live-denial/strands_denial.py \
  --scenario my-scenario.json \
  --trace my-decision-trace.json \
  --result "$result_dir/strands-result.json"
```

The command prints scenario and trace digests, prompt identity, projected
expected and actual actions, native `Equals`, and the independent exact-action
verdict. Exit `0` means a completed match, `1` a completed wrong action, and
`2` incomplete input, model, or evaluator output. Use a new result path for
each attempt. A completed result is not rerun as an outer retry.

The model and evaluator are intentionally separate. A managed judge can return
an advisory label that differs from the deterministic action verdict. Preserve
both results and their explanations; do not rewrite the action result from the
judge label.

## Score the original trace

For a published AgentCore case, run the [original-trace scorer](examples/live-denial/README.md#prepare-the-two-inputs)
from a directory containing the downloaded scenario:

```sh
cd ref-arch/examples/live-denial
aws bedrock-agentcore-control list-dataset-examples \
  --dataset-id "$DATASET_ID" --dataset-version "$DATASET_VERSION" \
  --query 'examples[0]' --output json > denial-case.json
uv run --project ../.. --locked python -u score_denial.py
```

The scorer fetches the exact source trace, writes `original-trace.json`, reads
the completed `incident.report`, and calls `Builtin.Correctness` once for that
recorded interaction. It never invokes the investigating agent. The saved
`original-score.json` keeps the authored expected prose, effective judge
reference, raw actual recommendation, built-in score, and independent exact
action result. A missing report or a report from another trace is incomplete
before managed scoring.

## Use the same case in CI

Use the same scenario and trace bytes in the IDE and CI. The public workflow
checks the saved examples without AWS credentials. On a release candidate, the
trusted workflow downloads the reviewed pair from private storage and checks
both SHA-256 digests before running the native experiment.

Open the audience case job and find `strands_denial.py --scenario` and its
`--trace` argument. The job summary shows the expected and actual actions.
Restoring Inventory access passes. A primary recommendation of 512 MB fails.
If the result cannot be verified, the job reports INCOMPLETE. Both FAIL and
INCOMPLETE stop the release before package qualification. [Release workflow](../.github/workflows/deploy.yml)

## Full qualification

After the fast check passes, CI runs the checked ARM64 ZIP on the reviewed
denial and recovery cases. The deterministic findings must pass, and a
reviewer sees the advisory judge findings alongside the reports and sources.
The protected publication job verifies approval for that exact manifest and
the current release head before giving the publisher AWS access.
The final job reconciles the agent stack. [Deployment instructions](../talk/deployment.md)
