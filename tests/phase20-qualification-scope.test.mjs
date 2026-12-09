import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const workflow = readFileSync(new URL('../.github/workflows/deploy.yml', import.meta.url), 'utf8');
const faultyReference = JSON.parse(readFileSync(new URL('../talk/scripts/faulty-reference.json', import.meta.url), 'utf8'));

function scopeValidationScript() {
  const match = workflow.match(/^          resource_scope_json=.*?\n(?=          # The evaluation role)/ms);
  assert.ok(match, 'workflow must expose the Runtime resource-scope validation block');
  const script = match[0].replace(/^ {10}/gm, '');
  assert.match(script, /uv run --offline --project ref-arch --locked python -c/);
  return script;
}

function runScopeValidation(scope) {
  const runtimeResource = {
    Properties: {
      EnvironmentVariables: {
        AGENT_RESOURCE_SCOPE_JSON: JSON.stringify(scope),
      },
    },
  };
  const script = [
    'set -euo pipefail',
    'runtime_resource="$RUNTIME_RESOURCE"',
    scopeValidationScript(),
  ].join('\n');
  return spawnSync('bash', ['-euo', 'pipefail', '-c', script], {
    cwd: new URL('..', import.meta.url),
    encoding: 'utf8',
    env: { ...process.env, RUNTIME_RESOURCE: JSON.stringify(runtimeResource) },
  });
}

test('the qualification workflow validates valid and malformed Runtime scopes with locked ref-arch', () => {
  const validScope = JSON.parse(faultyReference.runtimeConfiguration.environmentVariables.AGENT_RESOURCE_SCOPE_JSON);
  const valid = runScopeValidation(validScope);
  assert.equal(valid.status, 0, valid.stderr);

  const malformedScope = {
    ...validScope,
    functions: { ...validScope.functions, checkout: `${validScope.functions.checkout} malformed` },
  };
  const malformed = runScopeValidation(malformedScope);
  assert.notEqual(malformed.status, 0, 'malformed Runtime scope must fail closed');
  assert.match(malformed.stderr, /resource scope functions\.checkout contains whitespace/);
});
