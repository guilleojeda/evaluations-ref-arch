#!/usr/bin/env bash
set -euo pipefail

npm run check -- controller
node --test tests/presenter/*.test.mjs
PYTHONPATH=ref-arch uv run --offline --project ref-arch --locked python -m unittest discover -s tests/presenter -t tests -p '*_test.py'
