#!/usr/bin/env bash
set -euo pipefail

# Agent acceptance reads the app/controller assemblies as well as its own
# package. Keep their normal component checks as explicit prerequisites while
# the ARM64-only native smoke command remains in the workflow.
npm run check -- app
npm run check -- controller
npm run check -- agent

node --test tests/phase0-routing.test.mjs tests/phase12-demo-deploy-routing.test.mjs
node --test tests/phase19-reference-routing.test.mjs

PYTHONPATH=ref-arch uv run --project ref-arch --locked python -m unittest discover -s tests -p 'phase4_*_test.py'
PYTHONPATH=ref-arch uv run --project ref-arch --locked python -m unittest discover -s tests -p 'phase13_*_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase14_*_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase15_deterministic_checks_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase16_*_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'native_case_bridge_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase17_comparison_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'captured_execution_edit_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase18_*_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase19_*_test.py'
node --test --test-name-pattern="^(agent stack|adapter only)" tests/phase4-agent-infrastructure.test.mjs
node --test tests/phase4-agent-release.test.mjs tests/phase4-agent-model-seed.test.mjs
node --test tests/phase19-agent-migration.test.mjs
node --test tests/phase20-gate-routing.test.mjs tests/phase20-qualification-scope.test.mjs
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase20_*_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'reference_denial_scope_test.py'
node --test tests/phase21-*.test.mjs
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase21_*_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase22_package_execution_test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'phase22_review_roster_test.py'
npx --no-install tsx --test tests/verify-talk-publication.test.mjs
