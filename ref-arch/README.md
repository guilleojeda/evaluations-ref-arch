# Incident triage reference architecture

`ref-arch/` is a self-contained Python project for the Inventory access-denial
example. It contains the repaired agent, its four read-only tools, report
schema, deterministic checks, native Strands experiment, captured readers, and
release entry points. It runs independently of `talk/` and the presenter session.

The project uses Python 3.13, `uv==0.13.6`, streaming Strands `1.65.0`, and
the pinned US Opus 5.5 inference profile. Install its lock from the repository
root:

```sh
uv sync --project ref-arch --locked
```

## Score the saved reports without AWS

The committed case, source bundle, and reports are under
`ref-arch/examples/inventory-denial/`. The passing report recommends restoring
Inventory access. The regression recommends 512 MB, which leaves the access
denial in place. Both commands are read-only and make no model or AWS calls:

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py

uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py \
  --report ref-arch/examples/inventory-denial/report-memory-regression.json
```

The first command exits `0` with `Report checks: PASS`; the second exits `1`
with `Report checks: FAIL`. Report structure, assessment, action, target,
target value, and citation timing are printed separately. Source scope and
operator boundary remain `INCOMPLETE` because a saved report cannot prove which
tools were queried or whether an operator action was attempted.

The native saved-report wrapper exposes the same findings through Strands
Evaluations:

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/native.py
```

Restore action scoring uses the shared `restore_action_projection` from
`investigation.py`. Both the new action-only form
`{"action":"Restore inventory access","target":"inventory"}` and an older
version-bearing form are valid. The raw version is retained in receipts, but
it is not part of the action verdict. Memory recommendations retain their
normal unit and value checks. A missing report is incomplete, never a pass.

Run the offline contract check from the repository root.

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/test_public_example.py
```

This checks the passing report, the 512 MB regression, omitted and different
restore versions, and import resolution from the reference checkout rather
than the caller's current directory.

## Run one real native decision

The public synthetic input pair is committed as
`examples/inventory-denial/scenario.json` and
`examples/inventory-denial/decision-trace.json`. For `public.synthetic.inventory-denial.v1`,
all spans must match the trace ID. The final chat must match the source
session ID, as must any other span that includes one. The final chat can
return an `InvestigationReport` tool call or a native JSON report.

The native example uses the same `create_agent` factory as the runtime and
captured executor. It receives the alarm and the recorded assistant and tool
history through the last read. The example omits signed reasoning and the old
answer, and exposes no new read tools. It creates a fresh provider and callback
state for each run. One agent run can make additional Bedrock requests to
format or correct the structured response.

```sh
result_dir="$(mktemp -d)"
uv run --project ref-arch --locked python \
  ref-arch/examples/live-denial/strands_denial.py \
  --scenario ref-arch/examples/inventory-denial/scenario.json \
  --trace ref-arch/examples/inventory-denial/decision-trace.json \
  --result "$result_dir/strands-result.json"
```

The command prints the exact input digests, prompt identity, raw expected
and actual actions, native `Equals`, and independent `Exact action` result. Exit
`0` means the completed action matches; exit `1` means a completed wrong action;
exit `2` means incomplete input, model, or evaluator output. The result receipt
keeps the raw optional version and the input and prompt identities.

For a real incident, follow the [private download and scoring steps](examples/live-denial/README.md#score-the-original-answer).
The original-trace scorer writes `original-trace.json` and
`original-score.json`. It calls AgentCore's `Builtin.Correctness` only after it
has found a completed report on the selected trace, and records that built-in
judgment separately from the deterministic action result. The completed report
span must also carry the scenario's matching session identity. Authored prose stays
separate from the effective restore reference, which states that a version is
optional and irrelevant to the action check.

## Adapt and qualify

Use the [evaluation adaptation guide](adapt-evaluations.md) to replace
the synthetic task and trace with a reviewed pair. Keep the expected action in
evaluator input, pass only the task and evidence history to the agent, and use
new output paths for each run. The guide also describes the additional
credentials and protected evidence needed for full AgentCore qualification and
publication.

## Package the runtime

Run the packaging command from the root of a Git clone. It records the
commit in the ZIP manifest. A source archive needs the verified full commit
SHA in `AGENT_BUILD_SOURCE_REVISION`. The offline example needs neither
packaging nor cloud qualification.

The last two commands below show the inputs for qualification and approval.

```sh
uv run --project ref-arch --locked python ref-arch/package_runtime.py
uv run --project ref-arch --locked python ref-arch/qualify-repaired.py --help
uv run --project ref-arch --locked python ref-arch/release_gate.py --help
```

The talk calls this project directly. Its storefront, controller, private
captures, credentials, and deployment resources remain outside this directory.
