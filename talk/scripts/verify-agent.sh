#!/usr/bin/env bash
set -euo pipefail

# Agent acceptance reads the app/controller assemblies as well as its own
# package. Keep their normal component checks as explicit prerequisites while
# the ARM64-only native smoke command remains in the workflow.
npm run check -- app
npm run check -- controller
npm run check -- agent

# Discover Python checks in one process, including the public audience receipt.
export PYTHONPATH=ref-arch
uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p '*_test.py'
uv run --offline --project ref-arch --locked python ref-arch/examples/live-denial/test_score_denial.py
uv run --offline --project ref-arch --locked python ref-arch/examples/inventory-denial/test_public_example.py

node --import tsx --test \
  tests/phase0-routing.test.mjs tests/phase12-demo-deploy-routing.test.mjs \
  tests/phase19-*.test.mjs tests/phase20-*.test.mjs tests/phase21-*.test.mjs \
  tests/phase4-agent-{infrastructure,model-seed,release}.test.mjs \
  tests/verify-talk-publication.test.mjs
