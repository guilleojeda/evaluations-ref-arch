# Talk maintenance and deployment

The talk owns the storefront, controller, infrastructure, presenter adapter,
and operator commands under `talk/`. The reference agent and its lock remain
under `ref-arch/`. Root workflows keep their path and OIDC identity; deployment
jobs enter `talk/` for the hosted components and `ref-arch/` for the agent.

## Local checks

Use the pinned Node/npm versions from `.nvmrc` and `package.json`:

```sh
npm ci
npm run check -- app
npm run check -- controller
npm run check -- agent
npm run build
uv sync --project ref-arch --locked
uv run --offline --project ref-arch --locked python \
  ref-arch/examples/inventory-denial/test_public_example.py
```

The public reference check is credential-free. A live build or deployment
requires the approved AWS account, profile, region, and protected workflow;
those values belong in the private release record, not in this file.

## Release boundaries

- Runbook, cue, and recovery-only changes do not publish an agent or mutate
  hosted resources.
- Changes to `talk/app/`, `talk/controller/`, or their infrastructure use the
  corresponding talk deployment job and must preserve the deployed physical
  names, aliases, tables, roles, alarm, and domains.
- Changes to `ref-arch/`, the lock, the capture/checker, rubric, suite pointer,
  packaging, or release gate use the reference agent lane and its protected
  review. A passing offline example is not qualification.
- The trusted deployment workflow remains `.github/workflows/deploy.yml` on
  the approved deployment branch. Keep its exact OIDC subject and protected
  environment trust unchanged.
- To recover an already-published agent stack, dispatch `agent-infrastructure` on `demo-deploy`.
  This reconciles infrastructure without republishing the Runtime ZIP or endpoint.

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
