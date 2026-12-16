import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';

const workflow = readFileSync(new URL('../../.github/workflows/deploy.yml', import.meta.url), 'utf8');

function workflowJob(name) {
  const match = workflow.match(new RegExp(`^  ${name}:\\n([\\s\\S]*?)(?=^  [\\w-]+: *$|(?![\\s\\S]))`, 'm'));
  assert.ok(match, `workflow is missing the ${name} job`);
  return match[1];
}

function verificationScript(name) {
  const path = new URL(`../../talk/scripts/${name}`, import.meta.url);
  assert.ok(existsSync(path), `${name} must be a maintained verification entry point`);
  return readFileSync(path, 'utf8');
}

function makeRoutingFixture(t, prefix = 'agent-selection-route-') {
  const repo = mkdtempSync(join(tmpdir(), `${prefix}repo-`));
  t.after(() => rmSync(repo, { recursive: true, force: true }));
  const outputDir = mkdtempSync(join(tmpdir(), `${prefix}output-`));
  t.after(() => rmSync(outputDir, { recursive: true, force: true }));
  const git = (...args) => execFileSync('git', args, { cwd: repo, encoding: 'utf8' }).trim();
  git('init', '--quiet');
  git('config', 'user.name', 'Release fixture');
  git('config', 'user.email', 'release@example.invalid');
  mkdirSync(join(repo, 'talk', 'scripts'), { recursive: true });
  copyFileSync(new URL('../../talk/scripts/affected-stacks.mjs', import.meta.url), join(repo, 'talk/scripts/affected-stacks.mjs'));

  function commit(files) {
    for (const [path, content] of Object.entries(files)) {
      mkdirSync(dirname(join(repo, path)), { recursive: true });
      writeFileSync(join(repo, path), content);
    }
    git('add', '.');
    git('-c', 'commit.gpgsign=false', 'commit', '--quiet', '-m', 'promotion fixture');
    return git('rev-parse', 'HEAD');
  }

  function pushRoute(base, head) {
    const shell = workflow.match(/      - name: Select changed components[\s\S]*?\n        run: \|\n((?:          [^\n]*\n|\n)+)/)[1]
      .replace(/^ {10}/gm, '')
      .replaceAll('${{ github.event_name }}', 'push')
      .replaceAll('${{ github.event.before }}', base)
      .replaceAll('${{ github.ref }}', 'refs/heads/demo-deploy')
      .replaceAll('${{ github.sha }}', head);
    const outputFile = join(outputDir, head);
    execFileSync('bash', ['-euo', 'pipefail', '-c', shell], {
      cwd: repo,
      env: {
        ...process.env,
        GITHUB_OUTPUT: outputFile,
        GITHUB_SHA: head,
        ROUTE_EVENT_NAME: 'push',
        ROUTE_REF: 'refs/heads/demo-deploy',
        ROUTE_SHA: head,
        ROUTE_BEFORE: base,
      },
    });
    return Object.fromEntries(readFileSync(outputFile, 'utf8').trim().split('\n').map((line) => {
      const split = line.indexOf('=');
      return [line.slice(0, split), line.slice(split + 1)];
    }));
  }

  return { commit, pushRoute, git };
}

function assertNoQualificationOrPublication(route, description) {
  assert.deepEqual(JSON.parse(route.deploy_components), [], `${description} must not select a deploy job`);
  assert.equal(route.qualification_required, 'false', `${description} must not enter qualification`);
}

test('moving a released input to a documentation path still routes its removal', (t) => {
  const { commit, pushRoute, git } = makeRoutingFixture(t);
  const base = commit({ 'ref-arch/prompt.py': 'candidate source' });
  git('mv', 'ref-arch/prompt.py', 'retired-prompt.md');
  const head = commit({});
  assert.match(git('diff', '-M', '--name-status', base, head), /^R100\s/);
  assert.equal(pushRoute(base, head).qualification_required, 'true');
});

test('presenter-only changes select the portable presenter check without component release work', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'presenter-only-');
  const base = commit({ 'README.md': 'baseline' });
  const candidate = commit({ 'talk/scripts/download-case.py': 'presenter-only validation' });
  const route = pushRoute(base, candidate);

  assert.equal(route.presenter_changed, 'true', 'download-case.py must select the portable presenter check');
  const presenterCheck = workflowJob('presenter-check');
  assert.match(presenterCheck, /needs\.route\.outputs\.presenter_changed == 'true'/,
    'presenter_changed must run the portable presenter check job');
  assert.match(presenterCheck, /npm run verify:presenter/,
    'presenter check must invoke its maintained verification command');
  assert.match(verificationScript('verify-presenter.sh'), /node --test tests\/presenter\/\*\.test\.mjs/,
    'presenter verification must execute the portable presenter tests');
  assert.deepEqual(JSON.parse(route.check_components), [],
    'presenter-only changes must not build unrelated app/controller components');
  assert.deepEqual(JSON.parse(route.agent_components), [],
    'presenter-only changes must not package or check the agent');
  assertNoQualificationOrPublication(route, 'presenter-only changes');
});

test('agent validation-only changes select their owning check without a release route', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'agent-validation-');
  const base = commit({ 'README.md': 'baseline' });
  const candidate = commit({ 'tests/agent/agent_runtime_test.py': 'agent validation only' });
  const route = pushRoute(base, candidate);

  assert.equal(route.presenter_changed, 'false', 'agent validation must not select the presenter check');
  const agentCheck = workflowJob('check-agent');
  assert.match(agentCheck, /npm run verify:agent/,
    'the selected agent check must invoke its maintained verification command');
  assert.match(verificationScript('verify-agent.sh'), /discover -s tests -p '\*_test\.py'/,
    'agent verification must execute the agent runtime validation');
  assert.deepEqual(JSON.parse(route.check_components), [],
    'agent-owned validation must not build unrelated app/controller components');
  assert.deepEqual(JSON.parse(route.agent_components), ['agent'],
    'agent-owned validation must select the ARM64 agent check');
  assertNoQualificationOrPublication(route, 'agent-owned validation');
});

test('the live OIDC verifier remains a shared release input', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'oidc-release-');
  const base = commit({ 'README.md': 'baseline' });
  const candidate = commit({ 'tests/release/oidc.test.mjs': 'live OIDC verifier' });
  const route = pushRoute(base, candidate);

  assert.deepEqual(JSON.parse(route.check_components).sort(), ['app', 'controller'],
    'the live OIDC verifier must retain app/controller checks');
  assert.deepEqual(JSON.parse(route.agent_components), ['agent'],
    'the live OIDC verifier must retain the ARM64 agent check');
  assert.deepEqual(JSON.parse(route.deploy_components).sort(), ['app', 'controller'],
    'the live OIDC verifier must remain a release input for app/controller lanes');
  assert.equal(route.qualification_required, 'true',
    'the live OIDC verifier must retain the agent qualification route');
});

test('adapter plus validation changes remain agent-infrastructure-only', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'adapter-validation-');
  const base = commit({ 'README.md': 'baseline' });
  const candidate = commit({
    'talk/agent/alarm_adapter.py': 'adapter change',
    'tests/agent/agent_runtime_test.py': 'agent validation only',
  });
  const route = pushRoute(base, candidate);

  assert.deepEqual(JSON.parse(route.check_components), [],
    'adapter plus agent validation must not build unrelated app/controller components');
  assert.deepEqual(JSON.parse(route.agent_components), ['agent'],
    'adapter plus agent validation must select the ARM64 agent check');
  assert.deepEqual(JSON.parse(route.deploy_components), ['agent'],
    'adapter plus agent validation must retain the infrastructure-only agent deployment');
  assert.equal(route.agent_infrastructure_only, 'true',
    'validation-only test files must not defeat the adapter infrastructure fast path');
  assert.equal(route.qualification_required, 'false',
    'adapter plus agent validation must not enter qualification');
});

test('a real prompt plus validation change still requires qualification', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'prompt-validation-');
  const base = commit({ 'README.md': 'baseline' });
  const candidate = commit({
    'ref-arch/prompt.py': 'new candidate source',
    'tests/agent/agent_runtime_test.py': 'agent validation with candidate',
  });
  const route = pushRoute(base, candidate);

  assert.deepEqual(JSON.parse(route.check_components), [],
    'prompt plus agent validation must not build unrelated app/controller components');
  assert.deepEqual(JSON.parse(route.agent_components), ['agent'],
    'prompt plus agent validation must select the ARM64 agent check');
  assert.deepEqual(JSON.parse(route.deploy_components), [],
    'prompt plus agent validation must defer agent deployment until qualification/publication');
  assert.equal(route.agent_infrastructure_only, 'false',
    'a prompt change must not use the infrastructure-only path');
  assert.equal(route.qualification_required, 'true',
    'a real prompt change must retain qualification when a validation test is present');
});

test('an app release keeps its deploy route when an agent validation test changes with it', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'app-with-agent-test-');
  const base = commit({ 'README.md': 'baseline' });
  const route = pushRoute(base, commit({
    'talk/app/src/inventory.ts': 'app runtime',
    'tests/agent/agent_runtime_test.py': 'agent validation',
    'talk/scripts/download-case.py': 'presenter check',
  }));

  assert.deepEqual(JSON.parse(route.check_components), ['app']);
  assert.deepEqual(JSON.parse(route.agent_components), ['agent']);
  assert.deepEqual(JSON.parse(route.deploy_components), ['app']);
  assert.equal(route.qualification_required, 'false');
  assert.equal(route.presenter_changed, 'true');
});

test('ordinary app and controller validation changes run checks without hosted release work', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'ordinary-component-test-');
  let base = commit({ 'README.md': 'baseline' });
  const app = pushRoute(base, commit({ 'tests/app/deploy.test.mjs': 'app validation' }));
  assert.deepEqual(JSON.parse(app.check_components), ['app']);
  assert.deepEqual(JSON.parse(app.agent_components), []);
  assert.deepEqual(JSON.parse(app.deploy_components), []);
  assert.equal(app.qualification_required, 'false');

  base = commit({ 'README.md': 'next baseline' });
  const controller = pushRoute(base, commit({ 'tests/controller/deploy.test.mjs': 'controller validation' }));
  assert.deepEqual(JSON.parse(controller.check_components), ['controller']);
  assert.deepEqual(JSON.parse(controller.agent_components), []);
  assert.deepEqual(JSON.parse(controller.deploy_components), []);
  assert.equal(controller.qualification_required, 'false');
});

test('opt-in live tests select their owning checks without deploying', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'live-test-routing-');
  let base = commit({ 'README.md': 'baseline' });
  for (const [file, checks, agent] of [
    ['app-checkout', ['app'], []],
    ['controller-traffic', ['controller'], []],
    ['agent-investigation', [], ['agent']],
    ['inventory-denial', ['app', 'controller'], ['agent']],
  ]) {
    const head = commit({ [`tests/live/${file}.test.mjs`]: 'live test' });
    const route = pushRoute(base, head);
    assert.deepEqual(JSON.parse(route.check_components), checks);
    assert.deepEqual(JSON.parse(route.agent_components), agent);
    assertNoQualificationOrPublication(route, file);
    base = head;
  }
});

test('existing mixed component promotion behavior remains unchanged', (t) => {
  const { commit, pushRoute } = makeRoutingFixture(t, 'mixed-promotion-');
  const initial = commit({ 'ref-arch/prompt.py': 'faulty source' });
  const feature = commit({
    'talk/agent/alarm_adapter.py': 'route from selection',
    'talk/infrastructure/agent/stack.ts': 'selector settings and legacy env',
    'talk/controller/src/backend.ts': 'authenticated selection',
    'tests/agent/endpoint-selection.test.mjs': 'selector tests',
  });
  const mixed = pushRoute(initial, feature);
  assert.ok(JSON.parse(mixed.deploy_components).includes('controller'));
  assert.ok(!JSON.parse(mixed.deploy_components).includes('agent'));
  assert.equal(mixed.qualification_required, 'true');

  const cleanup = commit({ 'talk/infrastructure/agent/stack.ts': 'selector settings only' });
  const infra = pushRoute(feature, cleanup);
  assert.deepEqual(JSON.parse(infra.deploy_components), ['agent']);
  assert.equal(infra.agent_infrastructure_only, 'true');
  assert.equal(infra.qualification_required, 'false');

  const newPrompt = commit({ 'ref-arch/prompt.py': 'changed candidate' });
  const withPrompt = pushRoute(feature, newPrompt);
  assert.equal(withPrompt.agent_infrastructure_only, 'false');
  assert.equal(withPrompt.qualification_required, 'true');
  assert.ok(!JSON.parse(withPrompt.deploy_components).includes('agent'));
});
