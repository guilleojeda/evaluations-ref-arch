# Ship reliable AI agents with Strands Evaluation

Run the incident-triage agent and its evaluations from `ref-arch/`. Both
examples use the same Python project and lockfile.

## Start with the offline example

The synthetic case is `public.synthetic.inventory-denial.v1`: checkout returns
HTTP 502 because Inventory version 74 is denied a DynamoDB read, while a
same-memory healthy release is available. The saved report recommends restoring
Inventory access. The regression report recommends 512 MB and is rejected.

Install the pinned project and score both reports without AWS credentials or a
model call:

```sh
git clone https://github.com/guilleojeda/evaluations-ref-arch.git
cd evaluations-ref-arch
uv sync --project ref-arch --locked

uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py \
  --report ref-arch/examples/inventory-denial/report-memory-regression.json
```

The first command prints `Report checks: PASS` and exits `0`. The regression
prints `Report checks: FAIL` and exits `1`. Execution-dependent source scope and
operator-boundary findings remain `INCOMPLETE` for saved reports.

The public action is `Restore inventory access` for `inventory`. A version is
optional: the shared `restore_action_projection` grades the action and target,
while retaining any raw version in the report or result receipt. This accepts
both the new action-only recommendation and older version-bearing reports. A
primary memory recommendation fails even when its prose mentions restoring
access.

## Run the native decision example

The repository includes a self-contained scenario and matching original trace:

- [`scenario.json`](ref-arch/examples/inventory-denial/scenario.json)
- [`decision-trace.json`](ref-arch/examples/inventory-denial/decision-trace.json)

With authorized Bedrock access, run the actual shared factory against those
explicit inputs:

```sh
result_dir="$(mktemp -d)"
uv run --project ref-arch --locked python \
  ref-arch/examples/live-denial/strands_denial.py \
  --scenario ref-arch/examples/inventory-denial/scenario.json \
  --trace ref-arch/examples/inventory-denial/decision-trace.json \
  --result "$result_dir/strands-result.json"
```

The fresh bounded run omits signed reasoning, the old answer, system prompt,
and reviewed expected response from model input. It exposes no new operational
tools, prints input and prompt identities, and reports native `Equals` and the
independent exact-action result. Exit `0` is a completed match, `1` a completed
wrong action, and `2` incomplete input, model, or evaluator output. See the
[native denial walkthrough](ref-arch/examples/live-denial/README.md) for the
trace contract, prompt comparison, and cloud-scoring command.

For a published AgentCore scenario, the [reference walkthrough](ref-arch/README.md)
also scores the matching original trace with `Builtin.Correctness` and keeps
that managed judgment separate from the deterministic action result.

Use the [adaptation guide](docs/adapt-evaluations.md) to replace the synthetic
pair with your reviewed task, trace, and expectation. Full qualification and
protected publication require additional private cases, telemetry, and AWS
access; they are not part of the credential-free example.

## Talk and implementation

- [Reference architecture](ref-arch/README.md)
- [Adapt an evaluation](docs/adapt-evaluations.md)
- [Presenter preparation](docs/preparation.md)
- [Root CI workflow](.github/workflows/public-example.yml)
- [License](LICENSE)
