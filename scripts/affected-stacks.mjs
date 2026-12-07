#!/usr/bin/env node

import { execFileSync } from 'node:child_process';

const [base, candidate, mode] = process.argv.slice(2);

if (!base || !candidate || (mode && mode !== '--agent-infrastructure-only') || process.argv.length < 4 || process.argv.length > 5) {
  console.error('Usage: node scripts/affected-stacks.mjs <base> <candidate> [--agent-infrastructure-only]');
  process.exit(2);
}

let changed;
try {
  changed = execFileSync(
    'git',
    ['diff', '--name-only', '--no-renames', '-z', base, candidate],
    { encoding: 'utf8' },
  )
    .split('\0')
    .filter(Boolean);
} catch (error) {
  const detail = error?.stderr?.toString().trim();
  console.error(`Could not compare ${base} with ${candidate}${detail ? `: ${detail}` : '.'}`);
  process.exit(1);
}

const components = new Set();

function addAll() {
  components.add('app');
  components.add('controller');
  components.add('agent');
}

function componentPath(path, component) {
  return path === component || path.startsWith(`${component}/`)
    || path === `infrastructure/${component}`
    || path.startsWith(`infrastructure/${component}/`);
}

function referencePath(path) {
  return path === 'ref-arch' || path.startsWith('ref-arch/');
}

function documentationPath(path) {
  return /(?:^|\/)(?:README(?:\.[^/]*)?|[^/]+\.(?:md|mdx|rst|txt))$/i.test(path);
}

const componentScripts = new Map([
  ['scripts/deploy-app.sh', 'app'],
  ['scripts/check-app-change-set.mjs', 'app'],
  ['scripts/prepare-inventory-versions.mjs', 'app'],
  ['scripts/deploy-controller.sh', 'controller'],
  ['scripts/check-controller-change-set.mjs', 'controller'],
  ['scripts/deploy-agent.sh', 'agent'],
  ['scripts/check-agent-change-set.mjs', 'agent'],
  ['scripts/phase0-agent-asset.mjs', 'agent'],
  ['scripts/retire-agent-endpoint.py', 'agent'],
  ['scripts/setup-faulty-reference.py', 'agent'],
  ['ref-arch/publish-repaired.py', 'agent'],
  // Keep historical selectors compatible while old workflow references drain;
  // maintained sources and all current callers use ref-arch/.
  ['scripts/publish-repaired.py', 'agent'],
  ['ref-arch/release_gate.py', 'agent'],
  ['scripts/release_gate.py', 'agent'],
  ['ref-arch/qualify-repaired.py', 'agent'],
  ['scripts/qualify-repaired.py', 'agent'],
  ['scripts/early_audience_gate.py', 'agent'],
  ['scripts/prepare_audience_gate.py', 'agent'],
  ['ref-arch/examples/live-denial/strands_denial.py', 'agent'],
  ['ref-arch/examples/live-denial/strands_denial_io.py', 'agent'],
  ['ref-arch/examples/live-denial/score_denial.py', 'agent'],
  ['examples/live-denial/strands_denial.py', 'agent'],
  ['examples/live-denial/strands_denial_io.py', 'agent'],
  ['examples/live-denial/score_denial.py', 'agent'],
]);

for (const path of changed) {
  if (componentScripts.has(path)) {
    components.add(componentScripts.get(path));
    continue;
  }
  // Component sources and their stack definitions are independently releasable.
  if (!documentationPath(path)) {
    if (componentPath(path, 'app')) components.add('app');
    if (componentPath(path, 'controller')) components.add('controller');
    if (componentPath(path, 'agent')) components.add('agent');
    // The reference project is the maintained agent/evaluation implementation.
    // Its prose remains documentation-only through the shared predicate above;
    // executable inputs select the agent lane.
    if (referencePath(path)) components.add('agent');
  }

  // These inputs are consumed by every component check or deployment job.
  if (!documentationPath(path) && (
    path === '.nvmrc'
    || path === '.npmrc'
    || path === 'package.json'
    || path === 'package-lock.json'
    || path === 'npm-shrinkwrap.json'
    || path === 'uv.lock'
    || path === 'cdk.json'
    || path === 'tsconfig.json'
    || path === 'tsconfig.base.json'
    || /^\.(?:eslint|prettier)(?:\.[^/]+)?$/.test(path)
    || /^(?:esbuild|vite)\.config\.[^/]+$/.test(path)
    || path === '.github/workflows/deploy.yml'
    || path.startsWith('scripts/')
    || path.startsWith('tests/')
    || (path.startsWith('infrastructure/')
      && !/^infrastructure\/(?:app|controller|agent)(?:\/|$)/.test(path))
  )) {
    addAll();
  }
}

if (mode === '--agent-infrastructure-only') {
  const consumed = changed.filter((path) => !documentationPath(path));
  const agentInfrastructureOnly = consumed.length > 0
    && consumed.every((path) => path === 'agent/alarm_adapter.py'
      || path === 'infrastructure/agent'
      || path.startsWith('infrastructure/agent/'));
  console.log(agentInfrastructureOnly ? 'true' : 'false');
} else {
  console.log(JSON.stringify(['app', 'controller', 'agent'].filter((component) => components.has(component))));
}
