#!/usr/bin/env node

import { execFileSync } from 'node:child_process';

const args = process.argv.slice(2);
const routeMode = args[0] === '--route';

if ((!routeMode && (args.length !== 2 || args.some((value) => !value)))
  || (routeMode && args.length !== 1 && args.length !== 3)) {
  console.error('Usage: node talk/scripts/affected-stacks.mjs <base> <candidate> | --route [<base> <candidate>]');
  process.exit(2);
}

function compare(base, candidate) {
  try {
    return execFileSync(
      'git',
      ['diff', '--name-only', '--no-renames', '-z', base, candidate],
      { encoding: 'utf8' },
    ).split('\0').filter(Boolean);
  } catch (error) {
    const detail = error?.stderr?.toString().trim();
    console.error(`Could not compare ${base} with ${candidate}${detail ? `: ${detail}` : '.'}`);
    process.exit(1);
  }
}

function gitFirstCommit(candidate) {
  return execFileSync('git', ['rev-list', '--max-parents=0', candidate], { encoding: 'utf8' })
    .trim().split(/\r?\n/).filter(Boolean).at(-1);
}

function documentationPath(path) {
  return /(?:^|\/)(?:README(?:\.[^/]*)?|[^/]+\.(?:md|mdx|rst|txt))$/i.test(path);
}

function presenterPath(path) {
  return path === 'talk/presenter.py'
    || path === 'talk/hosted_aws.py'
    || path === 'talk/hosted_prepare.py'
    || path === 'talk/scripts/checkout-evidence.py'
    || path === 'talk/scripts/download-case.py'
    || path.startsWith('talk/recovery/')
    || path === 'talk/scripts/verify-presenter.sh'
    || /^tests\/portable[_-]presenter(?:[_-])/.test(path)
    || path === 'tests/talk_recovery_assets_test.py';
}

function componentPath(path, component) {
  return path === `talk/${component}` || path.startsWith(`talk/${component}/`)
    || path === `talk/infrastructure/${component}`
    || path.startsWith(`talk/infrastructure/${component}/`);
}

// Validation-only tests are routed to the checks that own them. They are not
// release inputs unless they are the real OIDC verifier executed by release.
function testOwner(path) {
  if (path === 'tests/phase4-agent-controller.test.mjs'
    || /^tests\/(?:phase2-|phase3-inventory-denial-controller|phase5-inventory-memory-controller|phase[6-8]-|phase11-)/.test(path)) return 'controller';
  if (/^tests\/(?:phase1-|phase3-inventory-version-preparation|phase5-inventory-memory-preparation)/.test(path)) return 'app';
  if (/^tests\/(?:phase1[3-9][-_]|phase20[-_]|phase21[-_]|phase22[-_]|native_case_bridge|captured_execution_edit|reference_denial_scope|strands_denial|phase4_agent_|phase4-agent-|verify-talk-publication|prepare_audience_gate|audience_gate_summary|public_reference_clean_copy)/.test(path)) return 'agent';
  if (path === 'tests/checkout-throttle.test.mjs') return 'app';
  if (path === 'tests/phase-riv2026-domains-bootstrap-policy.test.mjs') return 'controller';
  if (path === 'tests/phase4_alarm_adapter_test.py') return 'agent';
  if (path.startsWith('tests/')) return 'all';
  return null;
}

function add(set, component) {
  if (component === 'all') ['app', 'controller', 'agent'].forEach((name) => set.add(name));
  else if (Array.isArray(component)) component.forEach((name) => set.add(name));
  else set.add(component);
}

// These files are production-consumed release inputs. The test and public
// presenter helpers stay in validation-only routing unless explicitly listed.
const releaseScripts = new Map([
  ['tests/phase0-oidc.test.mjs', 'all'],
  ['talk/scripts/deploy-app.sh', 'app'],
  ['talk/scripts/check-app-change-set.mjs', 'app'],
  ['talk/scripts/prepare-inventory-versions.mjs', 'app'],
  ['talk/scripts/seed-app-inventory.mjs', 'app'],
  ['talk/scripts/app-product.json', 'controller'],
  ['talk/scripts/deploy-controller.sh', 'controller'],
  ['talk/scripts/check-controller-change-set.mjs', 'controller'],
  ['talk/scripts/deploy-agent.sh', 'agent'],
  ['talk/scripts/check-agent-change-set.mjs', 'agent'],
  ['talk/scripts/retire-agent-endpoint.py', 'agent'],
  ['talk/scripts/setup-faulty-reference.py', 'agent'],
  ['talk/scripts/prepare_audience_gate.py', 'agent'],
  ['talk/scripts/prepare_qualification.py', 'agent'],
  ['talk/scripts/preserve-agent-model-seed.mjs', 'agent'],
  ['talk/scripts/verify-review-roster.jq', 'agent'],
  ['talk/scripts/verify-talk-publication.ts', 'agent'],
  ['talk/scripts/faulty-reference.json', ['agent', 'controller']],
  ['talk/scripts/check.mjs', 'all'],
  ['talk/scripts/check-retained-change-set.mjs', 'all'],
  ['talk/scripts/affected-stacks.mjs', 'all'],
]);

function validationScriptOwner(path) {
  const match = path.match(/^talk\/scripts\/verify-(app|controller|agent)\.sh$/);
  return match?.[1] ?? null;
}

const sharedReleasePaths = new Set([
  '.nvmrc', '.npmrc', 'package.json', 'package-lock.json', 'npm-shrinkwrap.json',
  'uv.lock', 'cdk.json', 'tsconfig.json', 'tsconfig.base.json',
  '.eslintrc', '.eslintrc.json', '.prettierrc', '.prettierrc.json',
  'esbuild.config.js', 'esbuild.config.mjs', 'vite.config.js', 'vite.config.mjs',
  'talk/infrastructure/package.json',
  '.github/workflows/deploy.yml',
]);

const components = ['app', 'controller', 'agent'];

function releaseOwner(path) {
  if (releaseScripts.has(path)) return releaseScripts.get(path);
  if (componentPath(path, 'app')) return 'app';
  if (componentPath(path, 'controller')) return 'controller';
  if (componentPath(path, 'agent') || path.startsWith('ref-arch/')) return 'agent';
  if (sharedReleasePaths.has(path) || path.startsWith('talk/infrastructure/')) return 'all';
  return null;
}

function classify(changed) {
  const validation = new Set();
  const release = new Set();
  const releaseInputs = [];
  let presenterChanged = false;
  for (const path of changed) {
    if (presenterPath(path)) {
      presenterChanged = true;
      continue;
    }
    if (documentationPath(path)) continue;
    const exampleTest = /^ref-arch\/examples\/(?:[^/]+\/)*test_[^/]+\.py$/.test(path);
    const owner = exampleTest ? null : releaseOwner(path);
    if (owner) {
      add(release, owner);
      add(validation, owner);
      releaseInputs.push(path);
    } else {
      add(validation, exampleTest ? 'agent' : (testOwner(path) ?? validationScriptOwner(path) ?? 'all'));
    }
  }
  const infrastructureOnly = releaseInputs.length > 0 && releaseInputs.every((path) =>
    path === 'talk/agent/alarm_adapter.py' || path.startsWith('talk/infrastructure/agent/'));
  return {
    validation: components.filter((name) => validation.has(name)),
    release: components.filter((name) => release.has(name)),
    infrastructureOnly,
    presenterChanged,
  };
}

function routeFor(changed, { operation = 'normal', component = '', rotationFrom = '', rotationTo = '' } = {}) {
  const classified = classify(changed);
  let validation = classified.validation;
  let release = classified.release;
  let infrastructureOnly = classified.infrastructureOnly;
  const referenceSetup = operation === 'reference-setup';

  if (referenceSetup) {
    validation = ['agent'];
    release = ['agent'];
    infrastructureOnly = false;
  } else if (component) {
    validation = component === 'agent-infrastructure' ? ['agent'] : [component];
    release = component === 'agent-infrastructure' ? ['agent'] : [component];
    infrastructureOnly = component === 'agent-infrastructure';
  }

  const checkComponents = validation.filter((name) => name !== 'agent');
  const agentComponents = validation.filter((name) => name === 'agent');
  const qualificationRequired = release.includes('agent') && !infrastructureOnly && !referenceSetup;
  let deployComponents = release.filter((name) => name !== 'agent');
  if (infrastructureOnly || referenceSetup) deployComponents = ['agent'];

  return {
    check_components: checkComponents,
    agent_components: agentComponents,
    deploy_components: deployComponents,
    agent_infrastructure_only: infrastructureOnly,
    qualification_required: qualificationRequired,
    operation: referenceSetup ? 'reference-setup' : 'normal',
    rotation_from_generation: rotationFrom,
    rotation_to_generation: rotationTo,
    presenter_changed: classified.presenterChanged,
  };
}

function routeOutput(route) {
  for (const [key, value] of Object.entries(route)) {
    console.log(`${key}=${Array.isArray(value) ? JSON.stringify(value) : value}`);
  }
}

function routeFromEnvironment() {
  const event = process.env.ROUTE_EVENT_NAME || process.env.GITHUB_EVENT_NAME || '';
  if (event === 'workflow_dispatch') {
    const component = process.env.DISPATCH_COMPONENT || '';
    if (!['app', 'controller', 'agent', 'agent-infrastructure', 'reference-setup'].includes(component)) {
      console.error(`Invalid component: ${component || '(empty)'}`);
      process.exit(1);
    }
    const from = process.env.DISPATCH_ROTATION_FROM || '';
    const to = process.env.DISPATCH_ROTATION_TO || '';
    if ((component === 'agent-infrastructure' || component === 'reference-setup') && (from || to)) {
      console.error(`${component} cannot combine with credential rotation.`);
      process.exit(1);
    }
    if ((from || to) && (component !== 'app' || !from || !to || from === to
      || !/^[A-Za-z0-9._-]{1,128}$/.test(from) || !/^[A-Za-z0-9._-]{1,128}$/.test(to))) {
      console.error('Credential rotation requires two distinct, valid app generations.');
      process.exit(1);
    }
    if ((component === 'agent-infrastructure' || component === 'reference-setup')
      && (process.env.ROUTE_REF || process.env.GITHUB_REF) !== 'refs/heads/demo-deploy') {
      console.error(`${component} is only allowed on refs/heads/demo-deploy.`);
      process.exit(1);
    }
    return routeFor([], {
      operation: component === 'reference-setup' ? 'reference-setup' : 'normal',
      component,
      rotationFrom: component === 'app' ? from : '',
      rotationTo: component === 'app' ? to : '',
    });
  }

  const baseInput = process.env.ROUTE_BASE || '';
  const candidateInput = process.env.ROUTE_CANDIDATE || '';
  let base = baseInput;
  let candidate = candidateInput;
  if (!base || !candidate) {
    candidate = process.env.ROUTE_SHA || process.env.GITHUB_SHA || '';
    if (event === 'pull_request') {
      const prBase = process.env.ROUTE_PR_BASE || '';
      const prHead = process.env.ROUTE_PR_HEAD || candidate;
      base = execFileSync('git', ['merge-base', prBase, prHead], { encoding: 'utf8' }).trim();
      candidate = prHead;
    } else {
      base = process.env.ROUTE_BEFORE || '';
      if (/^0{40}$/.test(base)) base = gitFirstCommit(candidate);
    }
  }
  if (!base || !candidate) {
    console.error('A route requires the event revisions or ROUTE_BASE/ROUTE_CANDIDATE.');
    process.exit(2);
  }
  return routeFor(compare(base, candidate));
}

if (routeMode) {
  routeOutput(args.length === 3 ? routeFor(compare(args[1], args[2])) : routeFromEnvironment());
} else {
  console.log(JSON.stringify(classify(compare(args[0], args[1])).release));
}
