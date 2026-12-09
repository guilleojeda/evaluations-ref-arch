import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';

const workflow = readFileSync(new URL('../.github/workflows/deploy.yml', import.meta.url), 'utf8');
const selector = new URL('../talk/scripts/affected-stacks.mjs', import.meta.url).pathname;
const githubIam = readFileSync(new URL('../talk/infrastructure/bootstrap/github-iam.yaml', import.meta.url), 'utf8');
const demoRef = 'refs/heads/demo-deploy';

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

function requireMatch(value, pattern, message) {
  assert.match(value, pattern, message);
}

function requireAbsent(value, pattern, message) {
  assert.doesNotMatch(value, pattern, message);
}

function routeScript() {
  const match = workflow.match(/      - name: Select changed components\n[\s\S]*?\n        run: \|\n([\s\S]*?)(?=^      - name:)/m);
  assert.ok(match, 'workflow must expose its route shell');
  return match[1].replace(/^ {10}/gm, '');
}

function runDispatch({ component = 'agent', ref = demoRef, rotationFrom = '', rotationTo = '' } = {}) {
  const directory = mkdtempSync(join(tmpdir(), 'phase20-route-'));
  const output = join(directory, 'route-output');
  const rendered = routeScript()
    .replaceAll('${{ github.event_name }}', 'workflow_dispatch')
    .replaceAll('${{ github.ref }}', ref)
    .replaceAll('${{ github.sha }}', 'a'.repeat(40));
  const result = spawnSync('bash', ['-euo', 'pipefail', '-c', rendered], {
    cwd: new URL('..', import.meta.url).pathname,
    encoding: 'utf8',
    env: {
      ...process.env,
      GITHUB_OUTPUT: output,
      DISPATCH_COMPONENT: component,
      DISPATCH_ROTATION_FROM: rotationFrom,
      DISPATCH_ROTATION_TO: rotationTo,
    },
  });
  const outputText = existsSync(output) ? readFileSync(output, 'utf8') : '';
  rmSync(directory, { recursive: true, force: true });
  return { result, outputText };
}

function runAgentDispatch(options = {}) {
  return runDispatch({ component: 'agent', ...options });
}

function makeRepository() {
  const directory = mkdtempSync(join(tmpdir(), 'phase20-affected-'));
  const git = (...args) => execFileSync('git', args, { cwd: directory, encoding: 'utf8' }).trim();
  git('init', '--quiet');
  git('config', 'user.name', 'Phase 20 fixture');
  git('config', 'user.email', 'phase20@example.invalid');
  const commit = (path) => {
    const destination = join(directory, path);
    execFileSync('mkdir', ['-p', destination.slice(0, destination.lastIndexOf('/'))]);
    writeFileSync(destination, `${path}\n`);
    git('add', path);
    git('-c', 'commit.gpgsign=false', 'commit', '--quiet', '--no-verify', '-m', path);
    return git('rev-parse', 'HEAD');
  };
  const affected = (base, candidate) => JSON.parse(execFileSync(process.execPath, [selector, base, candidate], {
    cwd: directory,
    encoding: 'utf8',
  }));
  const agentInfrastructureOnly = (base, candidate) => execFileSync(process.execPath, [selector, base, candidate, '--agent-infrastructure-only'], {
    cwd: directory,
    encoding: 'utf8',
  }).trim();
  return { directory, commit, affected, agentInfrastructureOnly };
}

function needs(jobBody) {
  const line = jobBody.match(/^    needs:\s*(.*)$/m)?.[1]?.trim() ?? '';
  const inline = line.match(/[A-Za-z0-9_-]+/g) ?? [];
  const block = jobBody.match(/^    needs:\s*\n((?:      -\s*[A-Za-z0-9_-]+\s*\n)+)/m)?.[1] ?? '';
  return [...new Set([...inline, ...[...block.matchAll(/-\s*([A-Za-z0-9_-]+)/g)].map((match) => match[1])])];
}

function roleTargets(jobBody) {
  return [...jobBody.matchAll(/role-to-assume:\s*([^\n]+)|--role-arn\s+([^\s]+)/gi)]
    .map((match) => (match[1] ?? match[2]).replace(/["'`,)]/g, '').trim())
    .filter(Boolean);
}

function steps(jobBody) {
  return jobBody.split(/(?=^      - name:)/m).filter((block) => /^      - name:/m.test(block));
}

function stepIndex(jobBody, pattern) {
  return steps(jobBody).findIndex((block) => pattern.test(block));
}

function runStepIndex(jobBody, pattern) {
  return stepIndex(jobBody, new RegExp(`^\\s+run:[\\s\\S]*${pattern.source}`, pattern.flags.includes('i') ? 'im' : 'm'));
}

function buildJob() {
  const matches = Object.entries(jobs()).filter(([, body]) =>
    /ubuntu-24\.04-arm/.test(body) && /actions\/upload-artifact/.test(body));
  assert.equal(matches.length, 1, `expected one ARM64 artifact build, found ${matches.map(([name]) => name).join(', ')}`);
  return matches[0];
}

function gateJob(buildName) {
  const matches = Object.entries(jobs()).filter(([name, body]) =>
    name !== buildName
    && /environment:\s*demo-evaluation/.test(body)
    && !/environment:\s*repaired-publication/.test(body)
    && !/matrix\.component/.test(body)
    && /actions\/download-artifact/.test(body)
    && /id-token:\s*write/.test(body)
    && needs(body).includes(buildName));
  assert.equal(matches.length, 1, `expected one non-publishing quality gate, found ${matches.map(([name]) => name).join(', ')}`);
  return matches[0];
}

function publicationJob(gateName) {
  const matches = Object.entries(jobs()).filter(([name, body]) =>
    /environment:\s*repaired-publication/.test(body) && needs(body).includes(gateName));
  assert.equal(matches.length, 1, `expected one protected publish job, found ${matches.map(([name]) => name).join(', ')}`);
  return matches[0];
}

test('normal agent dispatch and changed-file routing remain observable', () => {
  const dispatch = runAgentDispatch();
  assert.equal(dispatch.result.status, 0, dispatch.result.stderr);
  requireMatch(dispatch.outputText, /components=\["agent"\]/, 'agent dispatch must select only the agent component');
  requireMatch(dispatch.outputText, /operation=normal/, 'agent dispatch must select the normal operation');
  requireMatch(dispatch.outputText, /reference_setup=false/, 'agent dispatch must not select maintenance');
  requireMatch(dispatch.outputText, /qualification_required=true/, 'normal agent dispatch must enter qualification');
  requireMatch(dispatch.outputText, /reconcile_after_gate=true/, 'normal agent dispatch must reconcile the existing stack after publication');
  requireMatch(routeScript(), /affected-stacks\.mjs/, 'pushes must use the changed-file selector');
});

test('manual agent infrastructure recovery reuses the checked agent matrix without qualification', () => {
  const dispatch = runDispatch({ component: 'agent-infrastructure' });
  assert.equal(dispatch.result.status, 0, dispatch.result.stderr);
  requireMatch(dispatch.outputText, /components=\["agent"\]/);
  requireMatch(dispatch.outputText, /check_components=\[\]/);
  requireMatch(dispatch.outputText, /agent_components=\["agent"\]/);
  requireMatch(dispatch.outputText, /deploy_components=\["agent"\]/);
  requireMatch(dispatch.outputText, /agent_infrastructure_only=true/);
  requireMatch(dispatch.outputText, /qualification_required=false/);
  requireMatch(dispatch.outputText, /reconcile_after_gate=false/);
  requireMatch(dispatch.outputText, /operation=normal/);

  const wrongRef = runDispatch({ component: 'agent-infrastructure', ref: 'refs/heads/main' });
  assert.notEqual(wrongRef.result.status, 0, 'infrastructure recovery must reject non-release refs');
  assert.match(wrongRef.result.stderr, /only allowed on refs\/heads\/demo-deploy/);

  const rotated = runDispatch({ component: 'agent-infrastructure', rotationFrom: 'generation-a', rotationTo: 'generation-b' });
  assert.notEqual(rotated.result.status, 0, 'infrastructure recovery must reject app credential rotation');
  assert.match(rotated.result.stderr, /cannot combine with credential rotation/);
});

test('agent deployment uses the checked CloudFormation assembly without candidate asset side work', () => {
  const deploy = jobs()['deploy'];
  const evaluate = jobs()['evaluate-agent'];
  const publication = jobs()['publish-repaired'];
  const reconciliation = jobs()['reconcile-agent'];
  assert.equal(existsSync(new URL('../talk/scripts/phase0-agent-asset.mjs', import.meta.url)), false,
    'the retired candidate asset resolver must not remain as an entry point');
  requireAbsent(deploy, /Resolve the checked agent file asset|Check agent publisher ownership before candidate asset publication|Publish and verify the checked agent file asset/,
    'the unreachable candidate asset resolution, ownership, and upload blocks must be removed');
  requireMatch(deploy, /Deploy and finalize the checked agent assembly[\s\S]*?bash talk\/scripts\/deploy-agent\.sh/,
    'normal agent deployment must remain an explicit CloudFormation-owned call');
  requireMatch(deploy, /PHASE20_AGENT_INFRASTRUCTURE_ONLY: \$\{\{ needs\.route\.outputs\.agent_infrastructure_only \}\}/,
    'infrastructure recovery must use the existing deploy-agent infrastructure-only switch');
  const fixedBootstrap = steps(deploy).find((block) => /Bootstrap the fixed reference stack from its reviewed archive/.test(block));
  assert.ok(fixedBootstrap, 'the fixed reference bootstrap must remain explicit');
  requireMatch(fixedBootstrap, /PHASE20_AGENT_INFRASTRUCTURE_ONLY=true/,
    'fixed reference bootstrap must keep its infrastructure-only asset guard');
  requireMatch(evaluate, /qualification_required == 'true'/,
    'evaluation must remain limited to qualified normal agent dispatches');
  requireMatch(publication, /needs\.evaluate-agent\.result == 'success'/,
    'protected publication must remain gated by successful evaluation');
  requireMatch(reconciliation, /reconcile_after_gate == 'true'/,
    'post-publication reconciliation must remain limited to normal protected publication');
});

test('documentation-only changes stay outside consumed runtime and evaluation inputs', () => {
  const repository = makeRepository();
  try {
    let previous = repository.commit('README.md');
    for (const [path, expected, message] of [
      ['docs/deployment.md', [], 'operator documentation is not a component input'],
      ['docs/evaluations.md', [], 'evaluation prose is not itself a model input'],
      ['ref-arch/prompt.py', ['agent'], 'the packaged prompt is consumed at runtime'],
      ['ref-arch/agent-manifest.json', ['agent'], 'the packaged identity manifest is consumed at runtime'],
      ['ref-arch/reviewed_cases.py', ['agent'], 'reviewed cases are consumed by evaluation'],
      ['ref-arch/deterministic_checks.py', ['agent'], 'the deterministic policy is consumed by evaluation'],
      ['tests/phase18_strands_experiment_test.py', ['app', 'controller', 'agent'], 'tests remain offline component-build inputs'],
    ]) {
      const candidate = repository.commit(path);
      assert.deepEqual(repository.affected(previous, candidate).sort(), expected.sort(), message);
      previous = candidate;
    }
  } finally {
    rmSync(repository.directory, { recursive: true, force: true });
  }
});

test('agent infrastructure-only changes retain stack reconciliation without candidate qualification', () => {
  const repository = makeRepository();
  try {
    const previous = repository.commit('README.md');
    const infrastructure = repository.commit('talk/infrastructure/agent/stack.ts');
    assert.deepEqual(repository.affected(previous, infrastructure), ['agent']);
    assert.equal(repository.agentInfrastructureOnly(previous, infrastructure), 'true');
    const adapter = repository.commit('talk/agent/alarm_adapter.py');
    assert.equal(repository.agentInfrastructureOnly(infrastructure, adapter), 'true');
    const candidate = repository.commit('ref-arch/prompt.py');
    assert.equal(repository.agentInfrastructureOnly(adapter, candidate), 'false');
  } finally {
    rmSync(repository.directory, { recursive: true, force: true });
  }
});

test('qualification summary exposes only allowlisted criterion and verified private evidence for rejection', () => {
  const evaluate = jobs()['evaluate-agent'];
  const summaryStep = steps(evaluate).find((block) => /Publish only the safe qualification handoff/.test(block));
  assert.ok(summaryStep, 'evaluation must have a safe summary step');
  const match = summaryStep.match(/\n        run: \|\n([\s\S]*)$/);
  assert.ok(match, 'safe summary step must execute a shell script');
  const bucket = 'incident-triage-demo-evidence-027224425948-us-east-1';
  const artifact = 'a'.repeat(64);
  const manifest = 'b'.repeat(64);
  const prefix = `agent-evaluation/phase20/${artifact}/guilleojeda/12345/1/${manifest}`;
  const consoleUrl = `https://s3.console.aws.amazon.com/s3/buckets/${bucket}?region=us-east-1&prefix=${prefix}/`;
  const script = match[1]
    .replace(/^ {10}/gm, '')
    .replaceAll('${{ steps.artifact.outputs.artifact_sha256 }}', artifact)
    .replaceAll('${{ env.PHASE20_EVIDENCE_BUCKET }}', bucket);
  const directory = mkdtempSync(join(tmpdir(), 'phase20-summary-'));
  try {
    const run = (status, verdict, reason) => {
      const qualification = join(directory, `${status}.json`);
      const output = join(directory, `${status}.output`);
      const summary = join(directory, `${status}.summary`);
      writeFileSync(qualification, JSON.stringify({
        status,
        verdict,
        reason,
        artifact: { sha256: artifact },
        reviewManifestSha256: manifest,
        privateReview: {
          s3: {
            bucket,
            prefix,
            qualificationKey: `${prefix}/qualification.json`,
            consoleUrl,
          },
        },
      }));
      const result = spawnSync('bash', ['-euo', 'pipefail', '-c', script], {
        cwd: new URL('..', import.meta.url).pathname,
        encoding: 'utf8',
        env: {
          ...process.env,
          QUALIFICATION_PATH: qualification,
          GITHUB_OUTPUT: output,
          GITHUB_STEP_SUMMARY: summary,
          AWS_REGION: 'us-east-1',
        },
      });
      assert.equal(result.status, 0, result.stderr);
      return readFileSync(summary, 'utf8');
    };

    const rejected = run('rejected', 'reject', 'private.case.s5: deterministic check failed: action');
    assert.match(rejected, /Safe failed criterion: Required deterministic criterion failed: action/);
    assert.match(rejected, /Artifact SHA-256: a{64}/);
    assert.match(rejected, /Review manifest SHA-256: b{64}/);
    assert.match(rejected, /authenticated AWS Console.*s3\.console\.aws\.amazon\.com/);
    assert.doesNotMatch(rejected, /private\.case\.s5|deterministic check failed: action/);

    const privacyCounterexample = run('hostile_status', 'private-verdict', 'private.case.s5: deterministic check failed: secret');
    assert.match(privacyCounterexample, /Machine qualification did not produce an eligible review handoff/);
    assert.match(privacyCounterexample, /Status: unknown/);
    assert.match(privacyCounterexample, /Machine verdict: unavailable/);
    assert.doesNotMatch(privacyCounterexample, /private\.case\.s5|secret/);

    const pending = run('review_required', 'review_required', 'deterministic checks and advisory results are complete');
    assert.match(pending, /eligible, pending protected review/);
    assert.match(pending, /authenticated AWS Console.*s3\.console\.aws\.amazon\.com/);
    assert.doesNotMatch(pending, /deterministic checks and advisory results are complete/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('quality gate and protected publication use isolated roles, dependencies, and the pending artifact', () => {
  const [buildName, build] = buildJob();
  const [gateName, gate] = gateJob(buildName);
  const [publicationName, publication] = publicationJob(gateName);
  const reconciliation = jobs()['reconcile-agent'];
  assert.ok(reconciliation, 'mixed agent changes must retain a post-publication stack reconciliation job');
  requireMatch(reconciliation, /needs:\s*\[route, check-agent, publish-repaired\]/,
    'agent reconciliation must wait for the protected publisher while remaining separate from app/controller deployment');
  requireMatch(reconciliation, /PHASE20_AGENT_INFRASTRUCTURE_ONLY:\s*['"]true['"]/,
    'agent reconciliation must prune the ungated Runtime asset path');
  requireMatch(reconciliation, /bash talk\/scripts\/deploy-agent\.sh/, 'agent reconciliation must use the existing stack/adapter release shell');

  requireMatch(build, /runtime\.zip/, 'the ARM64 build must produce the Runtime ZIP');
  requireMatch(build, /actions\/upload-artifact/, 'the build must retain its checked artifact');
  requireAbsent(build, /id-token:\s*write|configure-aws-credentials|aws sts assume-role/i,
    'the ARM64 build must remain credential-free');

  requireMatch(gate, /actions\/download-artifact/, 'the gate must consume the checked artifact');
  requireMatch(gate, /(?:configure-aws-credentials|sts assume-role)/,
    'the gate must acquire an evaluation session');
  const frozenInputReadback = steps(gate).find((block) => /Retrieve and verify the frozen private evaluation inputs/.test(block));
  assert.ok(frozenInputReadback, 'the evaluation gate must verify the frozen evaluator descriptor');
  requireMatch(frozenInputReadback, /client\(['"]bedrock-agentcore-control['"]\)\.get_evaluator/,
    'evaluator descriptor readback must use the AgentCore control-plane client');
  requireAbsent(frozenInputReadback, /client\(['"]bedrock-agentcore['"]\)\.get_evaluator/,
    'evaluator descriptor readback must not use the inference client');
  const evaluationOidc = steps(gate).find((block) => /Verify the evaluation OIDC case/.test(block));
  assert.ok(evaluationOidc, 'the evaluation gate must exercise its native OIDC trust case');
  requireMatch(evaluationOidc, /PHASE0_OIDC_ROLE_ARN:\s*\$\{\{\s*env\.PHASE20_EVALUATION_ROLE_ARN\s*\}\}/,
    'the evaluation OIDC probe must target the isolated evaluation role');
  requireMatch(evaluationOidc, /PHASE0_OIDC_ENVIRONMENT:\s*demo-evaluation/,
    'the evaluation OIDC probe must carry the demo-evaluation environment binding');
  requireMatch(evaluationOidc, /PHASE0_DENIED_OIDC_ROLE_ARNS:\s*\$\{\{\s*env\.PHASE0_DEPLOY_ROLE_ARN\s*\}\},\$\{\{\s*env\.PHASE20_PUBLISHER_ROLE_ARN\s*\}\}/,
    'the evaluation OIDC probe must deny both legacy and repaired publisher WebIdentity targets');
  requireAbsent(evaluationOidc, /PHASE0_OIDC_ROLE_ARN:\s*\$\{\{\s*env\.PHASE0_DEPLOY_ROLE_ARN/,
    'the evaluation OIDC probe must not test the broad deployment role');
  const diagnostics = steps(gate).find((block) => /Preserve private qualification diagnostics/.test(block));
  assert.ok(diagnostics, 'qualification failures must have a private diagnostic path');
  requireMatch(diagnostics, /s3api put-object/, 'qualification diagnostics must be retained in private S3');
  requireAbsent(diagnostics, /actions\/upload-artifact|cat\s+.*qualification\.(?:stderr|summary)/i,
    'qualification diagnostics must not be published as a public artifact or echoed raw');
  const nativeCrashEvidence = steps(gate).find((block) => /Preserve private native experiment on crash without a receipt/.test(block));
  assert.ok(nativeCrashEvidence, 'a no-receipt qualification crash must retain native experiment evidence privately');
  requireMatch(nativeCrashEvidence, /steps\.qualification\.outputs\.qualification\s*==\s*['"]['"]/,
    'native experiment retention must be limited to crashes without a receipt');
  requireMatch(nativeCrashEvidence, /tar[\s\S]*experiments/, 'native crash evidence must archive only the durable experiment directory');
  requireMatch(nativeCrashEvidence, /--if-none-match\s+['"]\*['"]/, 'native crash evidence must use a conditional immutable write');
  requireAbsent(nativeCrashEvidence, /actions\/upload-artifact|tar[\s\S]*\.artifacts|tar[\s\S]*node_modules|tar[\s\S]*home/i,
    'native crash evidence must exclude runner packages and unrelated files');
  requireMatch(gate, /id:\s*review_readback[\s\S]*Publish only the safe qualification handoff[\s\S]*steps\.review_readback\.outcome\s*==\s*['"]success['"]/,
    'public qualification summary must require a successful private manifest readback');
  assert.ok(runStepIndex(gate, /(?:sha256sum|sha256|artifactSha256)/i) >= 0,
    'the gate must record package identity in an executed check');
  requireAbsent(gate, /continue-on-error:\s*true/i, 'machine rejection/incompleteness must fail the gate');
  const gateRoles = roleTargets(gate);
  const publicationRoles = roleTargets(publication);
  assert.ok(gateRoles.length > 0, 'the gate must identify its AWS role');
  assert.ok(publicationRoles.length > 0, 'the publisher must identify its AWS role');
  // The protected job may use the isolated evaluation role for its private
  // S3 readback before approval verification. It must never acquire the
  // publisher role until that precredential gate has completed.
  assert.ok(gateRoles.every((target) => !/PHASE20_PUBLISHER_ROLE_ARN|IncidentTriageDemoGitHubRepairedPublisher/.test(target)),
    'the evaluation gate must not acquire the publishing role');
  requireAbsent(gate, /(?:role-to-assume|--role-arn)[^\n]*(?:PHASE0_DEPLOY_ROLE_ARN|CDK_DEPLOY_ROLE_ARN|CDK_FILE_PUBLISHING_ROLE_ARN)/,
    'the evaluation session must not acquire the existing broad deployment roles');

  requireMatch(publication, /^    environment:\s*repaired-publication\s*$/m,
    'publication must use the native protected environment');
  requireMatch(publication, /actions\/download-artifact/, 'publication must consume the same-run artifact');
  requireAbsent(publication, /actions\/upload-artifact/, 'publication must not produce a replacement artifact');
  requireAbsent(workflow, /phase20-qualification-\$\{\{ github\.sha \}\}/,
    'private qualification evidence must not cross jobs as a public Actions artifact');
  const downloadPosition = stepIndex(publication, /actions\/download-artifact/);
  const digestPosition = runStepIndex(publication, /(?:sha256sum|sha256|artifactSha256)/i);
  const privateReadPosition = stepIndex(publication, /PHASE20_EVALUATION_ROLE_ARN/);
  const publisherCredentialPosition = stepIndex(publication, /role-to-assume:\s*\$\{\{\s*env\.PHASE20_PUBLISHER_ROLE_ARN/);
  const clearancePosition = stepIndex(publication, /Clear the private qualification before publisher credentials/);
  const approvalPosition = stepIndex(publication, /Verify protected approval and current head before publisher credentials/);
  requireMatch(publication, /ref-arch\/protected_clearance\.py/,
    'publication must run the purpose-built private clearance owner');
  requireMatch(publication, /python -m release_gate verify-approval/,
    'publication must use the release gate owner for the exact approval history');
  requireAbsent(publication, /python - <<['"]?PY/,
    'publication must not duplicate approval policy in a workflow heredoc');
  assert.ok(clearancePosition >= 0 && approvalPosition > clearancePosition,
    'private clearance must precede GitHub approval verification');
  assert.ok(downloadPosition >= 0 && downloadPosition < digestPosition && privateReadPosition < publisherCredentialPosition && digestPosition < publisherCredentialPosition,
    'publication must download and verify the pending artifact before publishing credentials');
  if (/always\(\)/.test(publication)) {
    requireMatch(publication, new RegExp(`needs\\.${gateName}\\.result\\s*==\\s*['"]success['"]`),
      'an always-running publisher must still require the gate result');
  }
  assert.notEqual(publicationName, gateName, 'protected publication must be a separate job');

  requireMatch(workflow, /PHASE0_EXPECTED_OIDC_SUBJECT:[^\n]*refs\/heads\/demo-deploy/,
    'the authoritative workflow identity must remain pinned to demo-deploy');
  requireMatch(githubIam, /token\.actions\.githubusercontent\.com:aud:\s*sts\.amazonaws\.com/,
    'OIDC trust must require the GitHub audience');
  requireMatch(githubIam, /token\.actions\.githubusercontent\.com:sub:[^\n]*refs\/heads\/demo-deploy/,
    'OIDC trust must require the trusted demo-deploy workflow subject');
  requireAbsent(githubIam, /workflow_ref:[^\n]*refs\/heads\/(?:main|master)/,
    'OIDC trust must not accept main or another branch');
});
