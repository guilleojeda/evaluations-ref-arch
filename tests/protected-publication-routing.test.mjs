import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const workflow = readFileSync(new URL('../.github/workflows/deploy.yml', import.meta.url), 'utf8');

function jobs() {
  const lines = workflow.split('\n');
  const starts = lines.flatMap((line, index) => {
    const match = line.match(/^  ([A-Za-z0-9_-]+):\s*$/);
    return match ? [{ name: match[1], index }] : [];
  });
  return Object.fromEntries(starts.map(({ name, index }, offset) => [
    name,
    lines.slice(index, starts[offset + 1]?.index ?? lines.length).join('\n'),
  ]));
}

function steps(job) {
  return job.split(/(?=^      - name:)/m).filter((block) => /^      - name:/m.test(block));
}

function step(job, pattern) {
  const match = steps(job).find((block) => pattern.test(block));
  assert.ok(match, `missing protected-publication step matching ${pattern}`);
  return match;
}

function indexOfStep(job, pattern) {
  return steps(job).findIndex((block) => pattern.test(block));
}

test('protected publication delegates private review clearance and keeps serving authority explicit', () => {
  const publication = jobs()['publish-repaired'];
  assert.ok(publication, 'protected publication job is required');

  const readback = step(publication, /Fetch the private qualification and complete review tree/);
  const clearance = step(publication, /Verify ZIP, qualification, branch head, and protected review before publisher credentials/);
  const publish = step(publication, /Publish the reviewed repaired candidate/);

  assert.match(readback, /id:\s*review_readback/);
  assert.match(readback, /qualify-repaired\.py fetch-private/);
  assert.match(readback, /echo "qualification=.*GITHUB_OUTPUT/);
  assert.match(readback, /echo "review_root=.*GITHUB_OUTPUT/);
  assert.match(clearance, /steps\.review_readback\.outputs\.qualification/);
  assert.match(clearance, /steps\.review_readback\.outputs\.review_root/);
  assert.match(clearance, /qualify-repaired\.py verify-private/);
  assert.match(clearance, /--current-head \"\$EXPECTED_HEAD\"/);
  assert.match(clearance, /sha256sum \"\$ZIP_PATH\"/);
  assert.doesNotMatch(clearance, /PRIVATE_REVIEW_INDEX|index_manifest_sha256|\.manifestSha256/,
    'the qualifier owns private-review manifest validation');

  const publisherCredentials = indexOfStep(publication, /Assume the protected publisher role/);
  const approval = indexOfStep(publication, /gh api --paginate .*\/approvals/);
  const privateVerification = indexOfStep(publication, /qualify-repaired\.py verify-private/);
  assert.ok(privateVerification >= 0 && privateVerification < publisherCredentials,
    'private evidence must be cleared before publisher credentials');
  assert.ok(approval >= 0 && approval < publisherCredentials,
    'the exact protected approval must be checked before publisher credentials');

  assert.match(publication, /^    environment:\s*repaired-publication\s*$/m);
  assert.match(publication, /actions\/download-artifact/);
  assert.match(publication, /role-to-assume:\s*\$\{\{ env\.PHASE20_PUBLISHER_ROLE_ARN \}\}/);
  assert.match(publication, /PHASE20_CURRENT_HEAD:/);
  assert.match(publish, /ref-arch\/publish-repaired\.py/);
  assert.match(publish, /PHASE20_ARTIFACT_PATH:/);
});
