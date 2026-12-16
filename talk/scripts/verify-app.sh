#!/usr/bin/env bash
set -euo pipefail

npm run check -- app
node --test tests/app/*.test.mjs
node --test --test-name-pattern="^app " tests/release/inventory-denial-infrastructure.test.mjs
uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'release_bindings_test.py' -k app
