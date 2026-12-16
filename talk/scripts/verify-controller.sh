#!/usr/bin/env bash
set -euo pipefail

# The controller infrastructure assertions also consume the app assembly.
npm run check -- app
npm run check -- controller
node --test tests/controller/*.test.mjs
node --test --test-name-pattern="^controller evidence" tests/release/inventory-denial-infrastructure.test.mjs
node --test --test-name-pattern="^controller can read" tests/agent/infrastructure.test.mjs
node --test tests/presenter/denial.test.mjs
uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'release_bindings_test.py' -k controller
