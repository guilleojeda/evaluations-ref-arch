# Quick notes: reviewed Fixed case

Run from the repository root after the presenter has opened the completed
trace and created exactly one **Fixed** dataset draft in AgentCore
Observability. The two suggested expected boxes stay unchecked.

```sh
set -euo pipefail
export AWS_PROFILE="${AWS_PROFILE:?set the approved AWS profile}"
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}"
TRACE_ID="${TRACE_ID:?copy the current trace ID from Observability}"
DATASET_ID="${DATASET_ID:?copy the full dataset ID created from that trace}"
HEALTHY_VERSION="${HEALTHY_VERSION:?copy the healthy Inventory version from read_configuration}"
CASE_DIR="${CASE_DIR:-$PWD/.work/talk-case}"
mkdir -p "$CASE_DIR"
```

Supply the reviewed fields visibly. This command checks the draft's source
trace before writing and preserves every draft field other than the two
reviewed expectation fields:

```sh
uv run --project agent --locked python scripts/talk_dataset.py \
  --profile "$AWS_PROFILE" --region "$AWS_DEFAULT_REGION" \
  update-draft \
  --dataset-id "$DATASET_ID" --trace-id "$TRACE_ID" \
  --expected-response "Recommend restoring Inventory access by moving the live alias to version $HEALTHY_VERSION at the observed memory." \
  --action "Restore inventory access" --target inventory \
  --value "$HEALTHY_VERSION" --unit version \
  --receipt "$CASE_DIR/dataset-draft.json"
```

Publish the reviewed draft once. If the response is lost, rerun this same
command with the same receipt; the helper first reads back matching published
examples and reuses its saved client token.

```sh
uv run --project agent --locked python scripts/talk_dataset.py \
  --profile "$AWS_PROFILE" --region "$AWS_DEFAULT_REGION" \
  publish \
  --update-receipt "$CASE_DIR/dataset-draft.json" \
  --receipt "$CASE_DIR/dataset-published.json"
```

Copy the numbered `datasetVersion` from `dataset-published.json`. Download
`examples[0]` from that published version with the maintained command in
[`examples/live-denial/README.md`](../examples/live-denial/README.md), verify
its source trace/session/log-group metadata, and run `score_denial.py`. Keep
the exact case, original trace, score receipt, and both native Strands receipts
together.

When opening [Actions run #384](https://github.com/guilleojeda/evaluations-ref-arch/actions/runs/45943122055), sign in to GitHub first; the signed-out view does not show the Expected / Actual row. Leave the whole historical table visible and label it historical.
