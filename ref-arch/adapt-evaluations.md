# Adapt the evaluation to your agent

Start with one decision that must be correct. The maintained Inventory example
uses an access denial: the expected primary action is to restore Inventory
access, not to increase memory while the denial remains.

## Score a saved report first

After [installation](README.md), run both checks from the repository root.
The second command deliberately exits with code 1.

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py \
  --report ref-arch/examples/inventory-denial/report-memory-regression.json
```

For the passing report, the action check compares these two fields.

```json
{"action":"Restore inventory access","target":"inventory"}
```

The saved report also names version 75. The action check ignores that
optional version. Memory recommendations still require an integer MB value.
Missing files and invalid JSON are incomplete. A readable report that
violates the schema fails `report_structure`.

The saved-report path can verify report structure, assessment, action, target,
target value, and citation timing. It cannot establish source scope or an
operator boundary without an execution trace, so those findings remain
`INCOMPLETE`.

## Create a reviewed case and trace

Choose one of these ways to prepare the two files.

- **Recorded incident.** Follow [Score the original answer](examples/live-denial/README.md#score-the-original-answer)
  to download one scenario and fetch its trace privately. Keep the resulting
  `run_dir` for the native decision below.
- **Synthetic example.** From the repository root, copy the fixtures into a
  new private directory. Only edit the copies.

```sh
mkdir -p .work
run_dir="$(mktemp -d "$PWD/.work/denial.XXXXXXXX")"
(
  set -eu
  cp ref-arch/examples/inventory-denial/scenario.json "${run_dir:?}/denial-case.json"
  cp ref-arch/examples/inventory-denial/decision-trace.json "$run_dir/original-trace.json"
)
```

For a new synthetic case, change `scenario_id`, then update the task and the
recorded conversation together. The user message in the trace must match
`turns[0].input`. Keep these fields in the scenario:

- `metadata.source.trace_id` and `metadata.source.session_id` identify the
  source decision. All spans must belong to the trace. The final chat must
  match the session and contain one `gen_ai.choice` event with either an
  `InvestigationReport` tool call or a JSON report matching the same schema.
- `metadata.expected_recommendation` is the structured action used by Strands
  and the exact action check. To represent recovery, use
  `{"action":"Other","target":null,"unit":null}`. The candidate must explain
  that choice in a non-empty `value`.
- `turns[0].expected_response` is the reviewed wording for scoring the
  original trace with AgentCore. The native action check only needs the
  structured expectation. The synthetic trace works for replay without
  access to CloudWatch.

Keep the original final choice in the trace for selecting the decision.
Pair each evidence tool call with its result using `toolUseId`. The fresh
model receives the task and conversation through the last evidence result.
Replay excludes signed reasoning, later drafts, formatting requests, the
original report and the expected answer.

## Run the native decision

Use your own Bedrock access to the US Opus 5.5 inference profile. From the
repository root in the same terminal, run the following block. Each run saves
a separate result beside the private inputs. Keep terminal output private
when replaying a real trace.

```sh
(
  set -eu
  result_dir="$(mktemp -d "${run_dir:?}/decision.XXXXXXXX")"
  uv run --project ref-arch --locked python \
    ref-arch/examples/live-denial/strands_denial.py \
    --scenario "$run_dir/denial-case.json" \
    --trace "$run_dir/original-trace.json" \
    --result "$result_dir/strands-result.json"
)
```

The command prints the input and prompt digests, raw expected and actual
actions, native `Equals` and the exact action verdict. You can see a version
in the output even though the comparison ignores it. Exit 0 means a match,
1 means a completed wrong action and 2 means an incomplete run.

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

The hosted workflow runs the checked ARM64 ZIP against two denials and a
recovery. Scoring and calibration use the same [Opus 5.5 judge](agentcore_evaluation.py).
It returns one `semantic_quality` verdict and explains its decision. A pass
requires a supported diagnosis and accurate evidence. The action check
runs separately. The earlier walkthrough uses `Builtin.Correctness` to
score the original trace.

To provision the custom judge in your own account, set
`AGENT_EVALUATION_ACCOUNT_ID` to your 12-digit account ID and
`AGENT_EVALUATION_REGION` to the target region. Use credentials allowed to
list, create and read AgentCore evaluators. This optional command creates
or reuses an AWS resource. Run it from the repository root only if you
want to set up cloud qualification.

```sh
mkdir -p .work
judge_dir="$(mktemp -d "$PWD/.work/judge.XXXXXXXX")"
uv run --project ref-arch --locked python ref-arch/evaluate_case.py provision \
  > "${judge_dir:?}/evaluator.json"
```

Check that provisioning succeeded. Keep `evaluator.json` for both scoring
and calibration. Each run checks the pinned model and configuration against
the live evaluator.

Use your own reviewed cases, captured evidence, evaluator descriptor and
telemetry settings. The hosted workflow pins the private suite and evaluator
by digest in [qualification-input.json](../talk/agent/qualification-input.json).
See [the qualification command](qualify-repaired.py) for the inputs and
[deployment instructions](../talk/deployment.md) for the protected workflow.

All required checks must pass. A missing judge verdict or explanation also
blocks release. A completed negative verdict goes to the reviewer alongside
the reports and sources. Publication requires approval of that exact review
manifest and a matching release commit.

## Check the judge against a human review

Choose a saved session and review it yourself. For example, a report can
diagnose the denial correctly but cite an event after the cutoff. Give
that report one expected verdict in your private `control.json`.

```json
{"expected":{"verdict":"fail","reason":"The cited event occurred after the cutoff."}}
```

The control also needs `kind` set to `calibration_control`, an `id`, a
`group`, a `provenance` object describing the source, and the session's
`sessionId`, `traceId` and full `sessionSpans`. Use the reviewed case's
[assertions](agentcore_evaluation.py) for `assertions`. The command adds
timing evidence and keeps the human verdict and reason out of the request.

```sh
uv run --project ref-arch --locked python ref-arch/evaluate_case.py calibrate \
  --evaluator "${judge_dir:?}/evaluator.json" --control "$judge_dir/control.json" \
  --output-root "$judge_dir/results"
```

Exit 0 means the verdicts agree, including when both say `fail`. Exit 1
means they disagree. Exit 2 means the comparison could not be made.
Read the judge's explanation even when the verdicts match.

## Read a saved result

Run `evaluate_case.py show --run RUN_DIRECTORY` to see all attempts for
a captured execution. Use `show --receipt PATH_TO_RESULT_JSON` for one
score or calibration result. Both work offline and preserve the original
findings, including older separate diagnosis and grounding verdicts.
Older evaluator descriptors cannot start a new evaluation.
