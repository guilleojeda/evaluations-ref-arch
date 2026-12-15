#!/usr/bin/env bash
set -euo pipefail

# The controller infrastructure assertions consume the app assembly, so build
# both owners before exercising the controller acceptance boundary.
npm run check -- app
npm run check -- controller
node --test \
  tests/phase2-controller-deploy.test.mjs \
  tests/phase2-controller-handler.test.mjs \
  tests/phase3-inventory-denial-controller.test.mjs \
  tests/phase5-inventory-memory-controller.test.mjs \
  tests/phase6-controller-recovery.test.mjs \
  tests/phase6-controller-recovery-display.test.mjs \
  tests/phase6-controller-recovery-infrastructure.test.mjs \
  tests/phase7-controller-request-limits.test.mjs \
  tests/phase8-controller-reset.test.mjs \
  tests/phase8-controller-reset-infrastructure.test.mjs \
  tests/phase-riv2026-domains-bootstrap-policy.test.mjs \
  tests/phase11-controller-credential-rotation.test.mjs
node --test --test-name-pattern="^controller evidence" tests/phase3-inventory-denial-infrastructure.test.mjs
node --test tests/phase4-agent-controller.test.mjs
node --test --test-name-pattern="^controller can read" tests/phase4-agent-infrastructure.test.mjs
node --test tests/portable-presenter-denial.test.mjs
uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase4_release_bindings_test.py' -k controller
