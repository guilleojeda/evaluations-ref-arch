#!/usr/bin/env node

import { execFileSync } from 'node:child_process';

const [base, candidate, mode] = process.argv.slice(2);

if (!base || !candidate || (mode && mode !== '--agent-infrastructure-only') || process.argv.length < 4 || process.argv.length > 5) {
  console.error('Usage: node talk/scripts/affected-stacks.mjs <base> <candidate> [--agent-infrastructure-only]');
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
  return path === `talk/${component}` || path.startsWith(`talk/${component}/`)
    || path === `talk/infrastructure/${component}`
    || path.startsWith(`talk/infrastructure/${component}/`);
}

function referencePath(path) {
  return path === 'ref-arch' || path.startsWith('ref-arch/');
}

function documentationPath(path) {
  return /(?:^|\/)(?:README(?:\.[^/]*)?|[^/]+\.(?:md|mdx|rst|txt))$/i.test(path);
}

const componentScripts = new Map([
  ['talk/scripts/deploy-app.sh', 'app'],
  ['talk/scripts/check-app-change-set.mjs', 'app'],
  ['talk/scripts/prepare-inventory-versions.mjs', 'app'],
  ['talk/scripts/deploy-controller.sh', 'controller'],
  ['talk/scripts/check-controller-change-set.mjs', 'controller'],
  ['talk/scripts/deploy-agent.sh', 'agent'],
  ['talk/scripts/check-agent-change-set.mjs', 'agent'],
  ['talk/scripts/phase0-agent-asset.mjs', 'agent'],
  ['talk/scripts/retire-agent-endpoint.py', 'agent'],
  ['talk/scripts/setup-faulty-reference.py', 'agent'],
  ['talk/scripts/early_audience_gate.py', 'agent'],
  ['talk/scripts/prepare_audience_gate.py', 'agent'],
  ['talk/scripts/preserve-agent-model-seed.mjs', 'agent'],
  ['talk/scripts/verify-review-roster.jq', 'agent'],
  ['talk/scripts/verify-talk-publication.ts', 'agent'],
  // The descriptor is consumed by both the fixed-reference agent workflow and
  // the controller IAM stack's exact active configuration grant.
  ['talk/scripts/faulty-reference.json', ['agent', 'controller']],
  ['talk/scripts/seed-app-inventory.mjs', 'app'],
  ['talk/scripts/app-product.json', 'controller'],
  ['talk/scripts/check.mjs', 'all'],
  ['talk/scripts/check-retained-change-set.mjs', 'all'],
  ['talk/scripts/affected-stacks.mjs', 'all'],
  ['ref-arch/publish-repaired.py', 'agent'],
  // Keep historical selectors compatible while old workflow references drain;
  // maintained sources and all current callers use ref-arch/.
  ['talk/scripts/publish-repaired.py', 'agent'],
  ['ref-arch/release_gate.py', 'agent'],
  ['talk/scripts/release_gate.py', 'agent'],
  ['ref-arch/qualify-repaired.py', 'agent'],
  ['talk/scripts/qualify-repaired.py', 'agent'],
  ['ref-arch/examples/live-denial/strands_denial.py', 'agent'],
  ['ref-arch/examples/live-denial/strands_denial_io.py', 'agent'],
  ['ref-arch/examples/live-denial/score_denial.py', 'agent'],
  ['examples/live-denial/strands_denial.py', 'agent'],
  ['examples/live-denial/strands_denial_io.py', 'agent'],
  ['examples/live-denial/score_denial.py', 'agent'],
]);

for (const path of changed) {
  if (componentScripts.has(path)) {
    const component = componentScripts.get(path);
    if (component === 'all') addAll();
    else if (Array.isArray(component)) component.forEach((name) => components.add(name));
    else components.add(component);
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
    || path.startsWith('talk/scripts/')
    || path.startsWith('tests/')
    || (path.startsWith('talk/infrastructure/')
      && !/^talk\/infrastructure\/(?:app|controller|agent)(?:\/|$)/.test(path))
  )) {
    addAll();
  }
}

if (mode === '--agent-infrastructure-only') {
  const consumed = changed.filter((path) => !documentationPath(path));
  const agentInfrastructureOnly = consumed.length > 0
    && consumed.every((path) => path === 'talk/agent/alarm_adapter.py'
      || path === 'talk/infrastructure/agent'
      || path.startsWith('talk/infrastructure/agent/'));
  console.log(agentInfrastructureOnly ? 'true' : 'false');
} else {
  console.log(JSON.stringify(['app', 'controller', 'agent'].filter((component) => components.has(component))));
}
