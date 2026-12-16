import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { test } from 'node:test';

const workflow = readFileSync(new URL('../../.github/workflows/deploy.yml', import.meta.url), 'utf8');
const selector = new URL('../../talk/scripts/affected-stacks.mjs', import.meta.url).pathname;
const githubIam = readFileSync(new URL('../../talk/infrastructure/bootstrap/github-iam.yaml', import.meta.url), 'utf8');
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
  const match = workflow.match(/      - name: Select changed components\n[\s\S]*?\n        run: \|\n(          node talk\/scripts\/affected-stacks\.mjs --route >> "\$GITHUB_OUTPUT"\n)/m);
  assert.ok(match, 'workflow must expose its route shell');
  return match[1].replace(/^ {10}/gm, '');
}

function runDispatch({ component = 'agent', ref = demoRef, rotationFrom = '', rotationTo = '' } = {}) {
  const directory = mkdtempSync(join(tmpdir(), 'qualification-route-'));
  const output = join(directory, 'route-output');
  const rendered = routeScript()
    .replaceAll('${{ github.event_name }}', 'workflow_dispatch')
    .replaceAll('${{ github.ref }}', ref)
    .replaceAll('${{ github.sha }}', 'a'.repeat(40));
  const result = spawnSync('bash', ['-euo', 'pipefail', '-c', rendered], {
    cwd: new URL('../..', import.meta.url).pathname,
    encoding: 'utf8',
    env: {
      ...process.env,
      GITHUB_OUTPUT: output,
      ROUTE_EVENT_NAME: 'workflow_dispatch',
      ROUTE_REF: ref,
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
  const directory = mkdtempSync(join(tmpdir(), 'qualification-affected-'));
  const git = (...args) => execFileSync('git', args, { cwd: directory, encoding: 'utf8' }).trim();
  git('init', '--quiet');
  git('config', 'user.name', 'Qualification fixture');
  git('config', 'user.email', 'qualification@example.invalid');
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
  const agentInfrastructureOnly = (base, candidate) => Object.fromEntries(execFileSync(process.execPath, [selector, '--route', base, candidate], {
    cwd: directory,
    encoding: 'utf8',
  }).trim().split('\n').map((line) => {
    const split = line.indexOf('=');
    const value = line.slice(split + 1);
    return [line.slice(0, split), value === 'true' || value === 'false' ? value === 'true' : value];
  })).agent_infrastructure_only ? 'true' : 'false';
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

function stepRun(jobBody, pattern) {
  const block = steps(jobBody).find((candidate) => pattern.test(candidate));
  assert.ok(block, `missing workflow step matching ${pattern}`);
  const match = block.match(/\n        run: \|\n([\s\S]*?)(?=\n      - name:|$)/);
  assert.ok(match, `step ${pattern} must expose an executable shell block`);
  return match[1].replace(/^ {10}/gm, '');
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
  requireMatch(dispatch.outputText, /operation=normal/, 'agent dispatch must select the normal operation');
  requireMatch(dispatch.outputText, /qualification_required=true/, 'normal agent dispatch must enter qualification');
  requireMatch(dispatch.outputText, /deploy_components=\[\]/, 'normal agent dispatch must defer agent deployment until publication');
  requireMatch(routeScript(), /affected-stacks\.mjs/, 'pushes must use the changed-file selector');
});

test('manual agent infrastructure recovery reuses the checked agent matrix without qualification', () => {
  const dispatch = runDispatch({ component: 'agent-infrastructure' });
  assert.equal(dispatch.result.status, 0, dispatch.result.stderr);
  requireMatch(dispatch.outputText, /check_components=\[\]/);
  requireMatch(dispatch.outputText, /agent_components=\["agent"\]/);
  requireMatch(dispatch.outputText, /deploy_components=\["agent"\]/);
  requireMatch(dispatch.outputText, /agent_infrastructure_only=true/);
  requireMatch(dispatch.outputText, /qualification_required=false/);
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
  assert.equal(existsSync(new URL('../../talk/scripts/phase0-agent-asset.mjs', import.meta.url)), false,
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
  requireMatch(reconciliation, /qualification_required == 'true'/,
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
      ['tests/agent/strands_experiment_test.py', [], 'tests remain validation-only component inputs'],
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

test('qualification summary renders the public review summary through its owner command', () => {
  const evaluate = jobs()['evaluate-agent'];
  const summaryStep = steps(evaluate).find((block) => /Publish only the safe qualification handoff/.test(block));
  assert.ok(summaryStep, 'evaluation must have a safe summary step');
  requireMatch(summaryStep, /ref-arch\/qualify-repaired\.py handoff/);
  requireMatch(summaryStep, /--summary-output "\$GITHUB_STEP_SUMMARY"/);
  requireMatch(summaryStep, /--github-output "\$GITHUB_OUTPUT"/);

  const directory = mkdtempSync(join(tmpdir(), 'qualification-summary-'));
  const qualification = join(directory, 'qualification.json');
  const summary = join(directory, 'summary.md');
  const output = join(directory, 'output');
  const artifact = 'a'.repeat(64);
  const manifest = 'b'.repeat(64);
  const prefix = `agent-evaluation/phase20/${artifact}/guilleojeda/12345/1/${manifest}`;
  const bucket = 'incident-triage-demo-evidence-027224425948-us-east-1';
  writeFileSync(qualification, JSON.stringify({
    status: 'rejected',
    verdict: 'reject',
    reason: 'private.case.denial: deterministic check failed: action',
    artifact: { sha256: artifact },
    reviewManifestSha256: manifest,
    privateReview: { s3: {
      bucket,
      prefix,
      qualificationKey: `${prefix}/qualification.json`,
      consoleUrl: `https://s3.console.aws.amazon.com/s3/buckets/${bucket}?region=us-east-1&prefix=${prefix}/`,
    } },
  }));
  try {
    const result = spawnSync('python3', [
      'ref-arch/qualify-repaired.py', 'handoff',
      '--qualification', qualification, '--artifact-sha256', artifact,
      '--expected-bucket', bucket, '--summary-output', summary, '--github-output', output,
      '--region', 'us-east-1',
    ], {
      cwd: new URL('../..', import.meta.url).pathname,
      encoding: 'utf8',
      env: { ...process.env, PYTHONPATH: 'ref-arch' },
    });
    assert.equal(result.status, 0, result.stderr);
    const rendered = readFileSync(summary, 'utf8');
    assert.match(rendered, /### Repaired agent qualification summary/);
    assert.match(rendered, /Safe failed criterion: Required deterministic criterion failed: action/);
    assert.doesNotMatch(rendered, /private\.case\.denial|deterministic check failed/);
    assert.match(readFileSync(output, 'utf8'), /qualification_sha256=[0-9a-f]{64}/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

function fakeUv(directory) {
  const bin = join(directory, 'bin');
  mkdirSync(bin);
  const executable = join(bin, 'uv');
  writeFileSync(executable, `#!/bin/sh
case "${'${FAKE_UV_MODE:-}'}" in
  prepare)
    if [ "${'${FAKE_PREPARE_RESULT:-prepared}'}" = malformed ]; then
      printf '%s\\n' '{"status":"error","reason":"private preparation detail"}'
    else
      printf '%s\\n' '{"status":"prepared","artifact_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
    fi
    ;;
  qualify)
    if [ "${'${FAKE_RECEIPT:-missing}'}" = malformed ]; then
      printf '%s' '{}' > "${'${QUALIFICATION_ROOT}'}/repaired-qualification.json"
    fi
    printf '%s\\n' '{"status":"review_required"}'
    ;;
  handoff)
    exit 1
    ;;
  *)
    exit 99
    ;;
esac
`);
  chmodSync(executable, 0o755);
  return bin;
}

function runWorkflowShell(script, env) {
  return spawnSync('bash', ['-euo', 'pipefail', '-c', script], {
    cwd: new URL('../..', import.meta.url).pathname,
    encoding: 'utf8',
    env,
  });
}

test('fresh qualification preparation creates its root and fails safely on malformed preparation', () => {
  const evaluate = jobs()['evaluate-agent'];
  const preparation = stepRun(evaluate, /Prepare reviewed inputs and private qualification staging/);
  const directory = mkdtempSync(join(tmpdir(), 'qualification-prepare-step-'));
  try {
    const bin = fakeUv(directory);
    const prepareRoot = join(directory, 'runner-temp', 'qualification-inputs');
    const qualificationRoot = join(directory, 'runner-temp', 'qualification');
    const base = {
      ...process.env,
      PATH: `${bin}:${process.env.PATH}`,
      FAKE_UV_MODE: 'prepare',
      PREPARE_ROOT: prepareRoot,
      QUALIFICATION_ROOT: qualificationRoot,
      GITHUB_OUTPUT: join(directory, 'github-output'),
      AWS_REGION: 'us-east-1',
      INPUT_BUCKET: 'private-evidence',
      INPUT_POINTER: join(directory, 'pointer.json'),
      ARTIFACT_PATH: join(directory, 'runtime.zip'),
      REFERENCE_PATH: join(directory, 'reference.json'),
      RUNTIME_TEMPLATE: join(directory, 'template.json'),
      SOURCE_REVISION: 'a'.repeat(40),
      ALARM_ARN: 'arn:alarm',
    };
    const prepared = runWorkflowShell(preparation, base);
    assert.equal(prepared.status, 0, prepared.stderr);
    assert.ok(existsSync(prepareRoot), 'preparation must create its output root before redirecting output');

    const malformed = runWorkflowShell(preparation, { ...base, FAKE_PREPARE_RESULT: 'malformed' });
    assert.notEqual(malformed.status, 0, 'malformed preparation must fail the step');
    assert.match(malformed.stderr, /failed before evaluation/);
    assert.doesNotMatch(malformed.stderr, /private preparation detail/);
    assert.match(readFileSync(join(qualificationRoot, 'qualification.stderr.log'), 'utf8'), /private preparation detail/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('missing or malformed receipts and handoff failures fail closed on a fresh runner', () => {
  const evaluate = jobs()['evaluate-agent'];
  const qualification = stepRun(evaluate, /Run the checked package qualification/);
  const handoff = stepRun(evaluate, /Publish only the safe qualification handoff/)
    .replaceAll('${{ steps.artifact.outputs.artifact_sha256 }}', 'a'.repeat(64))
    .replaceAll('${{ env.PHASE20_EVIDENCE_BUCKET }}', 'private-evidence');
  const failClosed = stepRun(evaluate, /Fail closed on rejected or incomplete qualification/);
  const directory = mkdtempSync(join(tmpdir(), 'qualification-step-'));
  try {
    const bin = fakeUv(directory);
    for (const receiptMode of ['missing', 'malformed']) {
      const qualificationRoot = join(directory, `runner-${receiptMode}`, 'qualification');
      const output = join(directory, `runner-${receiptMode}`, 'github-output');
      const result = runWorkflowShell(qualification, {
        ...process.env,
        PATH: `${bin}:${process.env.PATH}`,
        FAKE_UV_MODE: 'qualify',
        FAKE_RECEIPT: receiptMode,
        QUALIFICATION_ROOT: qualificationRoot,
        GITHUB_OUTPUT: output,
        RUNTIME_ZIP: join(directory, 'runtime.zip'),
        SUITE_PATH: join(directory, 'suite.json'),
        EVALUATOR_PATH: join(directory, 'evaluator.json'),
        RUNTIME_CONFIGURATION: join(directory, 'runtime-configuration.json'),
        ARTIFACT_SPEC: join(directory, 'artifact-spec.json'),
        SOURCE_SPEC: join(directory, 'source-spec.json'),
        CONFIGURATION_SPEC: join(directory, 'configuration-spec.json'),
        ADAPTER_SPEC: join(directory, 'adapter.json'),
        CONTROLLER_SPEC: join(directory, 'controller.json'),
        EVIDENCE_BUCKET: 'private-evidence',
        EVIDENCE_PREFIX: `agent-evaluation/phase20/${'a'.repeat(64)}`,
        ALARM_ARN: 'arn:alarm',
        GITHUB_SHA: 'a'.repeat(40),
      });
      assert.equal(result.status, 0, result.stderr);
      const outputText = readFileSync(output, 'utf8');
      assert.match(outputText, /qualification=\n/);
      assert.match(outputText, /exit_status=2\n/);
      assert.match(readFileSync(join(qualificationRoot, 'qualification.stderr.log'), 'utf8'), /no valid receipt/);
      const failed = runWorkflowShell(failClosed, {
        ...process.env, QUALIFY_STATUS: '2', REVIEW_READBACK_STATUS: 'skipped', RECEIPT_STATUS: 'skipped',
      });
      assert.equal(failed.status, 2, failed.stderr);
    }

    const handoffRoot = join(directory, 'handoff', 'qualification');
    mkdirSync(handoffRoot, { recursive: true });
    const qualificationPath = join(handoffRoot, 'repaired-qualification.json');
    writeFileSync(qualificationPath, '{}');
    const handoffResult = runWorkflowShell(handoff, {
      ...process.env,
      PATH: `${bin}:${process.env.PATH}`,
      FAKE_UV_MODE: 'handoff',
      QUALIFICATION_PATH: qualificationPath,
      GITHUB_OUTPUT: join(directory, 'handoff-output'),
      GITHUB_STEP_SUMMARY: join(directory, 'handoff-summary'),
      AWS_REGION: 'us-east-1',
    });
    assert.equal(handoffResult.status, 1);
    assert.match(handoffResult.stderr, /handoff validation failed/);
    const handoffFailed = runWorkflowShell(failClosed, {
      ...process.env, QUALIFY_STATUS: '0', REVIEW_READBACK_STATUS: 'success', RECEIPT_STATUS: 'failure',
    });
    assert.equal(handoffFailed.status, 2, handoffFailed.stderr);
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
  const frozenInputReadback = steps(gate).find((block) => /Prepare reviewed inputs and private qualification staging/.test(block));
  assert.ok(frozenInputReadback, 'the evaluation gate must verify the frozen evaluator descriptor');
  requireMatch(frozenInputReadback, /talk\/scripts\/prepare_qualification\.py/,
    'talk qualification preparation must use its maintained command');
  requireAbsent(frozenInputReadback, /bedrock-agentcore['"]\)\.get_evaluator/,
    'qualification preparation must not use the inference client');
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
  requireMatch(diagnostics, /qualify-repaired\.py preserve-diagnostics/, 'qualification diagnostics must be retained by the qualification command');
  requireMatch(diagnostics, /--diagnostic-root/, 'qualification diagnostics must identify the private root');
  requireAbsent(diagnostics, /actions\/upload-artifact|cat\s+.*qualification\.(?:stderr|summary)/i,
    'qualification diagnostics must not be published as a public artifact or echoed raw');
  requireMatch(gate, /id:\s*review_readback[\s\S]*Publish only the safe qualification handoff[\s\S]*steps\.review_readback\.outcome\s*==\s*['"]success['"]/,
    'public qualification summary must require a successful private manifest readback');
  const failClosed = steps(gate).find((block) => /Fail closed on rejected or incomplete qualification/.test(block));
  assert.ok(failClosed, 'qualification failures must have a final fail-closed step');
  requireMatch(failClosed, /REVIEW_READBACK_STATUS|steps\.review_readback\.outcome/, 'readback failure must fail the gate');
  requireMatch(failClosed, /RECEIPT_STATUS|steps\.receipt\.outcome/, 'handoff failure must fail the gate');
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
  requireAbsent(workflow, /qualification-\$\{\{ github\.sha \}\}/,
    'private qualification evidence must not cross jobs as a public Actions artifact');
  const downloadPosition = stepIndex(publication, /actions\/download-artifact/);
  const digestPosition = runStepIndex(publication, /(?:sha256sum|sha256|artifactSha256)/i);
  const privateReadPosition = stepIndex(publication, /PHASE20_EVALUATION_ROLE_ARN/);
  const publisherCredentialPosition = stepIndex(publication, /role-to-assume:\s*\$\{\{\s*env\.PHASE20_PUBLISHER_ROLE_ARN/);
  const clearancePosition = stepIndex(publication, /Clear the private qualification before publisher credentials/);
  const approvalPosition = stepIndex(publication, /Verify protected approval and current head before publisher credentials/);
  const publisherBoundaryPosition = stepIndex(publication, /Recheck protected head immediately before publication/);
  const publishPosition = stepIndex(publication, /Publish the reviewed repaired candidate/);
  requireMatch(publication, /ref-arch\/qualify-repaired\.py clear-private/,
    'publication must run the qualification owner for private clearance');
  requireMatch(publication, /python -m release_gate verify-approval/,
    'publication must use the release gate owner for the exact approval history');
  requireMatch(publication, /gh api --paginate --slurp .*\/approvals/,
    'publication must preserve paginated approval history');
  requireAbsent(publication, /python - <<['"]?PY/,
    'publication must not duplicate approval policy in a workflow heredoc');
  assert.ok(clearancePosition >= 0 && approvalPosition > clearancePosition,
    'private clearance must precede GitHub approval verification');
  assert.ok(publisherBoundaryPosition > publisherCredentialPosition && publishPosition > publisherBoundaryPosition,
    'the protected head must be rechecked after publisher credentials and before mutation');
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
