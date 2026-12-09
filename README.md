# Ship reliable AI agents with Strands Evaluation

This repository separates the public evaluation reference from the hosted talk
demo. Start with the reference project for a credential-free example, or open
the presenter runbook when you are operating the demo.

## Run the public example

The synthetic case `public.synthetic.inventory-denial.v1` models a checkout
failure caused by a denied Inventory read. The saved passing report recommends
restoring Inventory access; the regression report recommends 512 MB and is
rejected.

Install the pinned reference project and score both reports without AWS
credentials or a model call:

```sh
uv sync --project ref-arch --locked

uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/run.py \
  --report ref-arch/examples/inventory-denial/report-memory-regression.json
```

The first command prints `Report checks: PASS` and exits `0`. The regression
prints `Report checks: FAIL` and exits `1`. Saved reports cannot prove their
tool trace or operator boundary, so those findings remain `INCOMPLETE`.

The reference README documents the native Strands decision example and its
explicit scenario and trace inputs. It requires the caller's Bedrock access
only for the fresh inference path.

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
