# Talk readiness

This checklist covers the live Fixed-case handoff. It does not create a
dataset, invoke an agent, or change the demo until the presenter has selected
the trace and supplied the reviewed expectation.

## Before the cue

1. Use the approved AWS profile and `us-east-1`; verify the account with
   `aws sts get-caller-identity`. Keep credentials, trace IDs, and dataset IDs
   out of screenshots and shared notes.
2. Open AgentCore Observability > Traces in an authenticated AWS Console tab.
   Leave the storefront and failure-controller tabs available separately.
3. Confirm the completed investigation trace and read its
   `read_configuration` output. The healthy Inventory version and its exact
   memory are evidence inputs; do not copy an old version from a previous
   performance.
4. Open the signed-in GitHub Actions run #384 and leave the full
   **Expected / Actual** table visible. The signed-out page omits that row.
   Treat this as historical CI evidence, not the current live score.

## Fixed-case handoff

In Observability, select the current trace and choose **Add to dataset > Create
new dataset > Fixed**. Leave **Enable expected response** and **Enable
expected trajectory** unchecked. Record the full dataset ID returned by the
console and keep the selected trace ID visible.

From the repository root, run the two commands in
[quick-notes.md](quick-notes.md). The presenter supplies the expected prose,
action, target, healthy version, and unit from the reviewed trace. The helper
verifies the draft source trace before the first control-plane write and edits
only `turns[0].expected_response` and
`metadata.expected_recommendation`. It writes a private state file before the
request so rerunning after a lost response reconciles instead of submitting a
second update or version.

Do not score a DRAFT. Continue only after the publish receipt contains a
numbered version and the published example still has exactly the selected
trace ID. Use the public [live-denial scorer](../examples/live-denial/README.md)
with that published ID/version, then run the native Strands comparison from
the same case and original trace.

## If the terminal or browser disconnects

Keep the same dataset ID, trace ID, receipt path, and state path. Rerun the
same helper command after credentials are restored. A source-trace mismatch,
multiple draft examples, changed non-review fields, or a version that cannot
be read back is incomplete; preserve the receipt and stop rather than
creating another dataset or selecting another trace.
