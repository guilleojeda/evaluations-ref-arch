# Talk maintenance and deployment

The talk owns the storefront, controller, infrastructure, presenter adapter,
and operator commands under `talk/`. The reference agent and its lock remain
under `ref-arch/`. Root workflows keep their path and OIDC identity; deployment
jobs enter `talk/` for the hosted components and `ref-arch/` for the agent.

## Local checks

Use the pinned Node/npm versions from `.nvmrc` and `package.json`:

```sh
npm ci
npm run verify:app
npm run verify:controller
npm run verify:agent
npm run verify:presenter
npm run build
uv sync --project ref-arch --locked
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/test_public_example.py
```

The public reference check is credential-free. A live build or deployment
requires the approved AWS account, profile, region, and protected workflow;
those values belong in the private release record, not in this file.

The verification commands own their component build prerequisites and
acceptance suites. The ARM64-only native smoke check remains an Actions step
because it needs the supported runner architecture.

## Release boundaries

PRs and `main` run checks. A push to `demo-deploy` can deploy components whose
release inputs changed. Editing the presenter's case downloader runs the
presenter checks. Editing an ordinary test runs validation. Neither change by
itself ships a component. [Deployment workflow](../.github/workflows/deploy.yml)

| Release input or operation | What runs on `demo-deploy` |
| --- | --- |
| Store or controller source or stack | Build and deploy the affected component's checked assembly. |
| Agent prompt, lock, packaging, release gate or qualification inputs | Run the audience case, qualify the checked ZIP, obtain protected approval for its manifest, publish and reconcile the stack. |
| Agent infrastructure or alarm adapter alone | Reconcile the stack and adapter while preserving the serving Runtime and endpoints. |
| `reference-setup` dispatch | Set up Faulty from its reviewed archive. |

For an already-published agent whose stack reconciliation failed, dispatch
`agent-infrastructure` on `demo-deploy`. To rotate storefront credentials, use
the app dispatch with the current and next generation. AWS trust identifies
this workflow by its path, release branch and protected environment.

Before a protected publication, bind the source revision, prompt and lock
digests, package digest, evaluator identity, suite, review manifest, and exact
case/trace inputs. Read back the Runtime version, endpoint, object version,
and publisher-owned record. A partial write is incomplete until those values
agree. Keep older objects and historical receipts immutable.

## Presenter assets

Slides and speaker notes are distributed separately. The tracked recovery exhibit includes the only screen capture needed for setup. Its exact private
source version and member digest are in [`recovery/manifest.json`](recovery/manifest.json);
`recovery/verify_assets.py` performs a local integrity check. An asset helper
may read that private version into the ignored session directory, but must not
install another copy of the code or overwrite a tracked runbook.
