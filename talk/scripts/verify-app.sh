#!/usr/bin/env bash
set -euo pipefail

npm run check -- app
node --test \
  tests/phase1-deploy.test.mjs \
  tests/phase1-checkout-handler.test.mjs \
  tests/checkout-throttle.test.mjs \
  tests/phase3-inventory-version-preparation.test.mjs \
  tests/phase5-inventory-memory-preparation.test.mjs
node --test --test-name-pattern="^app " tests/phase3-inventory-denial-infrastructure.test.mjs
uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase4_release_bindings_test.py' -k app
