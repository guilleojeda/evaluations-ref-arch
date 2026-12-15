# Ship reliable AI agents with Strands Evaluation

A checkout failed because Inventory lost read access. The agent recommended
more memory. Can your evaluation catch that mistake, even if the report
correctly explains the outage?

Start with [the reference architecture](ref-arch/README.md) or run the
example below. The [presenter runbook](talk/READY.md) is for operating the
hosted demo.

## Run the public example

Use **Python 3.13** and **uv 0.13.6**. The project requires that exact uv
version. From the repository root, install the locked dependencies once.

```sh
uv --version
uv sync --project ref-arch --locked
```

Both commands below score saved reports for the same synthetic case,
`public.synthetic.inventory-denial.v1`. They work offline without AWS
credentials or a model call.

The report that recommends restoring Inventory access prints
`Report checks: PASS` and exits with code 0.

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py
```

The regression recommends 512 MB. Expect `Report checks: FAIL` and exit
code 1. Look for the failed `action` and `target_value` checks.

```sh
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py \
  --report ref-arch/examples/inventory-denial/report-memory-regression.json
```

Both results show `INCOMPLETE` for source scope and operator activity. A
saved answer alone cannot show which tools the agent called. You can also
[score the reports with Strands or generate a fresh decision](ref-arch/README.md).
Only the fresh decision needs Bedrock access.

- [Reference architecture and runnable examples](ref-arch/README.md)
- [Adapt the evaluation to another reviewed case](ref-arch/adapt-evaluations.md)
- [Public example workflow](.github/workflows/public-example.yml)
- [Release workflow: native Strands check, package qualification and protected publication](.github/workflows/deploy.yml)

## Operate the talk

The storefront, controller, deployment helpers and presenter workflow live in
`talk/`. Start with [talk/READY.md](talk/READY.md) in an ordinary Git checkout.
The runbook works with any editor and does not require Codespaces, an editor
CLI, a generated workspace, or the slide deck. It stores session state and
private evidence in an ignored directory.

- [Presenter readiness and terminal commands](talk/READY.md)
- [Live cue notes](talk/quick-notes.md)
- [Cleanup and recovery](talk/cleanup.md)
- [Offline recovery reference](talk/recovery/index.html)

Presentation slides and raw incident traces are distributed separately. They
are not needed for the public reference example or the offline recovery path.

## License

See [LICENSE](LICENSE).
