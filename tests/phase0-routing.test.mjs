import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const selector = fileURLToPath(new URL('../talk/scripts/affected-stacks.mjs', import.meta.url));

test('the CI selector identifies component, shared, and documentation changes across revisions', (t) => {
  assert.ok(existsSync(selector), 'talk/scripts/affected-stacks.mjs is missing');
  const repository = mkdtempSync(join(tmpdir(), 'demo-ci-routing-'));
  t.after(() => rmSync(repository, { recursive: true, force: true }));

  const git = (...args) => execFileSync('git', args, { cwd: repository, encoding: 'utf8' }).trim();
  git('init', '--quiet');

  function commit(path) {
    const destination = join(repository, path);
    mkdirSync(dirname(destination), { recursive: true });
    writeFileSync(destination, `${path}\n`);
    git('add', path);
    git('-c', 'user.name=CI fixture', '-c', 'user.email=ci@example.invalid',
      '-c', 'commit.gpgsign=false', 'commit', '--quiet', '--no-verify', '-m', path);
    return git('rev-parse', 'HEAD');
  }

  function affected(base, candidate) {
    const output = execFileSync(process.execPath, [selector, base, candidate], {
      cwd: repository,
      encoding: 'utf8',
    });
    return JSON.parse(output).sort();
  }

  const baseline = commit('README.md');
  const docs = commit('docs/example.md');
  const componentDocs = commit('talk/agent/README.md');
  const app = commit('talk/app/web/café.tsx');
  const controller = commit('talk/controller/api/example.ts');
  const agent = commit('talk/agent/example.py');
  const agentStack = commit('talk/infrastructure/agent/example.ts');
  const shared = commit('package-lock.json');
  const agentRelease = commit('talk/scripts/deploy-agent.sh');
  const agentCutover = commit('talk/scripts/retire-agent-endpoint.py');
  const referenceSetup = commit('talk/scripts/setup-faulty-reference.py');
  const referenceDescriptor = commit('talk/scripts/faulty-reference.json');
  const appRelease = commit('talk/scripts/deploy-app.sh');
  const controllerRelease = commit('talk/scripts/deploy-controller.sh');
  const oidcProbe = commit('.github/workflows/oidc-negative.yml');
  const releaseWorkflow = commit('.github/workflows/deploy.yml');
  const submittedCase = commit('examples/live-denial/strands_denial.py');
  const exactAction = commit('examples/live-denial/score_denial.py');
  const caseSelection = commit('talk/scripts/early_audience_gate.py');
  const nativeAudienceRegistration = commit('talk/scripts/prepare_audience_gate.py');
  const referenceNotes = commit('ref-arch/README.md');
  const referencePrompt = commit('ref-arch/prompt.py');
  const referenceLock = commit('ref-arch/uv.lock');
  const referenceGate = commit('ref-arch/release_gate.py');
  const referenceFastCheck = commit('ref-arch/examples/live-denial/strands_denial.py');


  assert.deepEqual(affected(baseline, docs), []);
  assert.deepEqual(affected(docs, componentDocs), []);
  assert.deepEqual(affected(componentDocs, app), ['app']);
  assert.deepEqual(affected(app, controller), ['controller']);
  assert.deepEqual(affected(controller, agent), ['agent']);
  assert.deepEqual(affected(agent, agentStack), ['agent']);
  assert.deepEqual(affected(agentStack, shared), ['agent', 'app', 'controller']);
  assert.deepEqual(affected(shared, agentRelease), ['agent']);
  assert.deepEqual(affected(agentRelease, agentCutover), ['agent']);
  assert.deepEqual(affected(agentCutover, referenceSetup), ['agent']);
  assert.deepEqual(affected(referenceSetup, referenceDescriptor), ['agent', 'controller'],
    'the active descriptor feeds both agent publication and controller IAM synthesis');
  assert.deepEqual(affected(referenceDescriptor, appRelease), ['app']);
  assert.deepEqual(affected(appRelease, controllerRelease), ['controller']);
  assert.deepEqual(affected(controllerRelease, oidcProbe), [],
    'a temporary STS-only proof workflow must not start a product release');
  assert.deepEqual(affected(oidcProbe, releaseWorkflow), ['agent', 'app', 'controller']);
  assert.deepEqual(affected(releaseWorkflow, submittedCase), ['agent']);
  assert.deepEqual(affected(submittedCase, exactAction), ['agent']);
  assert.deepEqual(affected(exactAction, caseSelection), ['agent']);
  assert.deepEqual(affected(caseSelection, nativeAudienceRegistration), ['agent']);
  assert.deepEqual({
    notes: affected(nativeAudienceRegistration, referenceNotes),
    prompt: affected(referenceNotes, referencePrompt),
    lock: affected(referencePrompt, referenceLock),
    gate: affected(referenceLock, referenceGate),
    fastCheck: affected(referenceGate, referenceFastCheck),
  }, { notes: [], prompt: ['agent'], lock: ['agent'], gate: ['agent'], fastCheck: ['agent'] });

  assert.deepEqual(affected(baseline, controller), ['app', 'controller'],
    'an earlier relevant change remains visible when comparing with the last successful revision');
});
