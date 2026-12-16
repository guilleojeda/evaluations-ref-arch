import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const faultyReference = JSON.parse(readFileSync(new URL('../../talk/scripts/faulty-reference.json', import.meta.url), 'utf8'));

function runScopeValidation(scope) {
  const script = `
import json
import os
from prepare_qualification import _build_runtime_configuration

scope = json.loads(os.environ["SCOPE"])
template = {"Resources": {"Runtime": {"Type": "AWS::BedrockAgentCore::Runtime", "Properties": {
    "AgentRuntimeName": "IncidentTriageDemoAgent",
    "EnvironmentVariables": {"AGENT_RUNTIME_NAME": "IncidentTriageDemoAgent", "AGENT_RESOURCE_SCOPE_JSON": json.dumps(scope)},
}}}}
reference = {"runtimeConfiguration": {
    "agentRuntimeArtifact": {"codeConfiguration": {"code": {"s3": {}}}},
    "environmentVariables": {},
}}
_build_runtime_configuration(reference=reference, template=template, bucket="bucket", artifact_key="key", artifact_version="", source_revision="a" * 40, artifact_sha="b" * 64, alarm_arn="arn:alarm")
`;
  return spawnSync('uv', ['run', '--offline', '--project', 'ref-arch', '--locked', 'python', '-c', script], {
    cwd: new URL('../..', import.meta.url).pathname,
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: 'talk/scripts:ref-arch', SCOPE: JSON.stringify(scope) },
  });
}

test('the qualification command validates valid and malformed Runtime scopes with locked ref-arch', () => {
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
