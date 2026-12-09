#!/usr/bin/env bash
set -euo pipefail

npm run check -- controller
node --test tests/portable-presenter-layout.test.mjs tests/portable-presenter-denial.test.mjs
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests -p 'portable_presenter_*test.py'
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python tests/talk_recovery_assets_test.py
