import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const tracked = execFileSync('git', ['ls-files'], { cwd: ROOT, encoding: 'utf8' })
  .split(/\r?\n/)
  .filter(Boolean);
const trackedSet = new Set(tracked);

function trackedPath(path) {
  assert.ok(trackedSet.has(path), `expected tracked path: ${path}`);
  assert.ok(existsSync(join(ROOT, path)), `tracked path is missing from the checkout: ${path}`);
  return join(ROOT, path);
}

function source(path) {
  return readFileSync(trackedPath(path), 'utf8');
}

function packageJson(path) {
  try {
    return JSON.parse(source(path));
  } catch (error) {
    assert.fail(`${path} must be valid JSON: ${error.message}`);
  }
}

function makeGitFixture(t) {
  const repository = mkdtempSync(join(tmpdir(), 'portable-presenter-routing-'));
  t.after(() => rmSync(repository, { recursive: true, force: true }));
  const git = (...args) => execFileSync('git', args, { cwd: repository, encoding: 'utf8' }).trim();
  git('init', '--quiet');
  git('config', 'user.name', 'portable presenter test');
  git('config', 'user.email', 'portable-presenter@example.invalid');
  let sequence = 0;

  function commit(paths) {
    const changedPaths = Array.isArray(paths) ? paths : [paths];
    for (const path of changedPaths) {
      const destination = join(repository, path);
      mkdirSync(dirname(destination), { recursive: true });
      sequence += 1;
      writeFileSync(destination, `${path}:${sequence}\n`);
    }
    git('add', '--all');
    git('commit', '--quiet', '--no-verify', '-m', changedPaths.join(', '));
    return git('rev-parse', 'HEAD');
  }

  return { repository, git, commit };
}

function affected(selector, repository, base, candidate) {
  const output = execFileSync(process.execPath, [selector, base, candidate], {
    cwd: repository,
    encoding: 'utf8',
  }).trim();
  return JSON.parse(output).sort();
}

function route(selector, repository, base, candidate) {
  const output = execFileSync(process.execPath, [selector, '--route', base, candidate], {
    cwd: repository,
    encoding: 'utf8',
  }).trim();
  return Object.fromEntries(output.split('\n').map((line) => {
    const split = line.indexOf('=');
    const value = line.slice(split + 1);
    return [line.slice(0, split), value === 'true' || value === 'false' ? value === 'true' : value];
  }));
}

test('the presenter checkout owns live components while ref-arch owns the agent and evaluation', () => {
  for (const directory of ['talk/app', 'talk/controller', 'talk/infrastructure', 'talk/scripts', 'talk/agent']) {
    assert.ok(tracked.some((path) => path === directory || path.startsWith(`${directory}/`)),
      `the presenter-owned ${directory} directory must be tracked`);
  }

  for (const path of [
    'talk/app/package.json',
    'talk/controller/package.json',
    'talk/infrastructure/package.json',
    'talk/scripts/affected-stacks.mjs',
    'talk/scripts/check.mjs',
    'talk/agent/alarm_adapter.py',
    'talk/READY.md',
    'talk/quick-notes.md',
    'talk/cleanup.md',
    'ref-arch/prompt.py',
    'ref-arch/uv.lock',
    'ref-arch/deterministic_checks.py',
    'ref-arch/qualify-repaired.py',
    'ref-arch/package_runtime.py',
  ]) {
    trackedPath(path);
  }

  const packageOwners = ['package.json', 'talk/package.json']
    .filter((path) => trackedSet.has(path))
    .map((path) => ({ path, root: dirname(path), package: packageJson(path) }));
  const workspaces = packageOwners.flatMap(({ root, package: manifest }) => {
    const entries = Array.isArray(manifest.workspaces)
      ? manifest.workspaces.flatMap((entry) => Array.isArray(entry) ? entry : [entry])
      : [];
    return entries.map((entry) => ({ root, entry }));
  });
  for (const component of ['app', 'controller', 'infrastructure']) {
    assert.ok(workspaces.some(({ root, entry }) =>
      entry === component || entry === `talk/${component}` ||
      entry === `${component}/**` || entry === `talk/${component}/**` ||
      join(root, entry) === join('talk', component)),
    `a maintained npm package must own the talk/${component} workspace`);
  }
  assert.ok(packageOwners.some(({ package: manifest }) => typeof manifest.scripts?.check === 'string'),
    'the established npm check must remain available from root or the talk package');

  const rootComponentFiles = tracked.filter((path) =>
    /^(?:app|controller|infrastructure|scripts|agent)\//.test(path));
  assert.deepEqual(rootComponentFiles, [],
    'maintained presenter code must not remain duplicated at repository root');

  const talkAgentFiles = tracked.filter((path) => path.startsWith('talk/agent/'));
  assert.ok(talkAgentFiles.some((path) => path.endsWith('alarm_adapter.py')),
    'talk/agent must retain the demo adapter');
  assert.deepEqual(
    talkAgentFiles.filter((path) => /(?:^|\/)(?:pyproject\.toml|uv\.lock|(?:prompt|investigation|deterministic_checks|evaluate_case|captured_execution|agentcore_evaluation|release_gate|strands_evaluators)\.py)$/.test(path)),
    [],
    'talk/agent must not become a second maintained reference implementation',
  );

  for (const path of ['ref-arch/prompt.py', 'ref-arch/uv.lock', 'ref-arch/deterministic_checks.py',
    'ref-arch/qualify-repaired.py']) {
    assert.ok(trackedSet.has(path), `reference implementation must retain ${path}`);
  }
});

test('maintained checkout does not retain the old slide or S0-S5 launcher/checkpoint system', () => {
  const maintained = tracked.filter((path) => !path.startsWith('tests/'));
  const forbiddenPaths = maintained.filter((path) =>
    path === 'TALK-STAGE.md'
      || /(?:^|\/)(?:checkpoints(?:\.[^/]*)?|slides?(?:[-_].*)?|decks?(?:[-_].*)?|talk[-_]?(?:session|archive|stage))(?:\/|$)/i.test(path)
      || /(?:^|\/)(?:talk-session|talk_archive|talk_stage)\.(?:py|mjs|js|sh)$/.test(path));
  assert.deepEqual(forbiddenPaths, [],
    'maintained paths must not preserve slide/deck/stage or S0-S5 launcher/checkpoint machinery');

  const activeRunbooksAndLaunchers = maintained.filter((path) =>
    /\.(?:md|mdx|rst|txt|json|ya?ml|mjs|cjs|js|ts|tsx|py|sh|jq|toml|patch)$/i.test(path)
      && (path === 'README.md'
      || path.startsWith('talk/')
      || path.startsWith('scripts/')
      || path.startsWith('.github/workflows/')
      || /^(?:docs\/(?:attendee-guide|cleanup|deployment|demo-progression|demo-script|preparation|talk-plan)\.md)$/.test(path)));
  const forbiddenReferences = activeRunbooksAndLaunchers.filter((path) => {
    const text = readFileSync(join(ROOT, path), 'utf8');
    // Do not mistake ordinary AWS S3 references for the retired S0-S5 stage
    // labels. A stage marker is followed by an explicit stage/workspace term.
    return /(?:TALK-STAGE\.md|talk\/checkpoints\.json|talk-session\.py|talk_archive|talk_stage\.py|\bS[0-2]\b|\bS[4-5]\b|\bS3\b(?=\s+(?:stage|workspace|checkpoint|handoff|launcher|starting|source)))/.test(text);
  });
  assert.deepEqual(forbiddenReferences, [],
    'maintained callers and instructions must not point at the retired checkpoint stages');
});

test('trusted root workflow keeps its identity and public example CI remains read-only', () => {
  const deploy = source('.github/workflows/deploy.yml');
  assert.match(deploy, /^name:\s*\S/m, 'trusted deployment workflow must remain at the repository root');
  assert.match(deploy, /PHASE0_EXPECTED_OIDC_SUBJECT:[^\n]*\.github\/workflows\/deploy\.yml@refs\/heads\/demo-deploy/,
    'the trusted OIDC subject must continue to identify the root deploy workflow');
  assert.ok(
    /talk\/scripts\/affected-stacks\.mjs/.test(deploy)
      || (/working-directory:\s*talk/.test(deploy) && /scripts\/affected-stacks\.mjs/.test(deploy)),
    'trusted routing must invoke the presenter-owned selector',
  );
  assert.match(deploy, /(?:talk\/scripts\/|working-directory:\s*talk)/,
    'trusted deployment steps must enter the presenter-owned checkout');
  assert.doesNotMatch(deploy, /talk\/.github\/workflows\//,
    'the trusted workflow must not be duplicated under talk');

  const publicWorkflow = source('.github/workflows/public-example.yml');
  assert.match(publicWorkflow, /pull_request:/, 'public example must run on pull requests');
  assert.match(publicWorkflow, /permissions:\s*\n\s+contents:\s*read/m,
    'public example CI must request read-only repository access');
  assert.match(publicWorkflow, /ref-arch\//,
    'public example CI must exercise the standalone reference project');
  assert.doesNotMatch(publicWorkflow, /id-token:\s*write|configure-aws-credentials|\baws\s+(?:s3|cloudformation|sts|lambda|bedrock)|\bcdk\s+deploy|put-object|delete-object/i,
    'public example CI must not acquire cloud credentials or mutate deployed resources');
});

test('talk/scripts/affected-stacks.mjs routes the moved components and reference inputs in a real Git tree', (t) => {
  const selector = trackedPath('talk/scripts/affected-stacks.mjs');
  const { repository, commit } = makeGitFixture(t);
  const baseline = commit('README.md');

  const cases = [
    ['talk/READY.md', []],
    ['talk/quick-notes.md', []],
    ['talk/cleanup.md', []],
    ['talk/app/src/inventory.ts', ['app']],
    ['talk/infrastructure/app/stack.ts', ['app']],
    ['talk/scripts/deploy-app.sh', ['app']],
    ['talk/controller/src/store.ts', ['controller']],
    ['talk/controller/src/investigations.ts', ['controller']],
    ['talk/infrastructure/controller/stack.ts', ['controller']],
    ['talk/scripts/deploy-controller.sh', ['controller']],
    ['talk/agent/alarm_adapter.py', ['agent']],
    ['talk/infrastructure/agent/stack.ts', ['agent']],
    ['talk/infrastructure/src/stacks.ts', ['agent', 'app', 'controller']],
    ['talk/scripts/deploy-agent.sh', ['agent']],
    ['talk/scripts/prepare_audience_gate.py', ['agent']],
    ['talk/agent/audience-input.json', ['agent']],
    ['talk/agent/qualification-input.json', ['agent']],
    ['ref-arch/prompt.py', ['agent']],
    ['ref-arch/uv.lock', ['agent']],
    ['ref-arch/deterministic_checks.py', ['agent']],
    ['ref-arch/agentcore_evaluation.py', ['agent']],
    ['ref-arch/captured_execution.py', ['agent']],
    ['ref-arch/qualify-repaired.py', ['agent']],
    ['ref-arch/release_gate.py', ['agent']],
    ['ref-arch/publish-repaired.py', ['agent']],
    ['ref-arch/package_runtime.py', ['agent']],
    ['ref-arch/examples/inventory-denial/run.py', ['agent']],
    ['ref-arch/examples/live-denial/score_denial.py', ['agent']],
    ['talk/scripts/verify-review-roster.jq', ['agent']],
    ['talk/scripts/faulty-reference.json', ['agent', 'controller']],
    ['.github/workflows/public-example.yml', []],
    ['.github/workflows/deploy.yml', ['agent', 'app', 'controller']],
    ...['package.json', 'talk/package.json']
      .filter((path) => trackedSet.has(path))
      .map((path) => [path, ['agent', 'app', 'controller']]),
    ['talk/infrastructure/package.json', ['agent', 'app', 'controller']],
  ];

  let previous = baseline;
  for (const [path, expected] of cases) {
    const candidate = commit(path);
    assert.deepEqual(affected(selector, repository, previous, candidate), expected,
      `${path} must route to ${JSON.stringify(expected)}`);
    previous = candidate;
  }

  const mixedAdapterAndPrompt = commit(['talk/agent/alarm_adapter.py', 'ref-arch/prompt.py']);
  assert.deepEqual(affected(selector, repository, previous, mixedAdapterAndPrompt), ['agent'],
    'a mixed adapter and reference-prompt change remains in the agent lane');
  assert.equal(route(selector, repository, previous, mixedAdapterAndPrompt).agent_infrastructure_only, false,
    'a mixed adapter and prompt change requires the full agent lane');

  const adapterOnly = commit('talk/agent/alarm_adapter.py');
  assert.equal(route(selector, repository, mixedAdapterAndPrompt, adapterOnly).agent_infrastructure_only, true,
    'adapter-only changes retain the agent-infrastructure fast path');
  const controllerChange = commit('talk/controller/src/store.ts');
  assert.equal(route(selector, repository, adapterOnly, controllerChange).agent_infrastructure_only, false,
    'controller changes must not use the agent-infrastructure-only fast path');
});
