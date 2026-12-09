import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { test } from 'node:test';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

const workflow = readFileSync(new URL('../.github/workflows/deploy.yml', import.meta.url), 'utf8');
const deployAgent = readFileSync(new URL('../talk/scripts/deploy-agent.sh', import.meta.url), 'utf8');
const appTemplatePath = new URL('../.artifacts/app/cdk/IncidentTriageDemoApp.template.json', import.meta.url);
const agentTemplatePath = new URL('../.artifacts/agent/cdk/IncidentTriageDemoAgent.template.json', import.meta.url);

const account = '027224425948';
const region = 'us-east-1';
const releaseRef = 'refs/heads/demo-deploy';
const mainRef = 'refs/heads/main';
const alarmArn = `arn:aws:cloudwatch:${region}:${account}:alarm:IncidentTriageDemoAppStage5xx`;

function job(name) {
  const match = workflow.match(new RegExp(`^  ${name}:\\n([\\s\\S]*?)(?=^  [\\w-]+: *$|(?![\\s\\S]))`, 'm'));
  assert.ok(match, `workflow is missing the ${name} job`);
  return match[1];
}

function workflowDispatch() {
  const match = workflow.match(/^  workflow_dispatch:\n([\s\S]*?)\n  push:/m);
  assert.ok(match, 'workflow must retain a workflow_dispatch trigger');
  return match[1];
}

function routeScript() {
  const match = workflow.match(/      - name: Select changed components\n[\s\S]*?\n        run: \|\n(          node talk\/scripts\/affected-stacks\.mjs --route >> "\$GITHUB_OUTPUT"\n)/m);
  assert.ok(match, 'workflow must expose the route shell used by the dispatch tests');
  return match[1].replace(/^ {10}/gm, '');
}

function deployStepContaining(pattern, description) {
  const expression = new RegExp(
    `^      - name:[^\\n]+\\n(?:(?!^      - name:)[\\s\\S])*?${pattern.source}(?:(?!^      - name:)[\\s\\S])*(?=^      - name:|(?![\\s\\S]))`,
    'mi',
  );
  const match = job('deploy').match(expression);
  assert.ok(match, `deploy job is missing the ${description} step`);
  return match[0];
}

function expandedReferencePolicy() {
  const setup = deployStepContaining(/scripts\/[A-Za-z0-9_-]*reference[A-Za-z0-9_-]*\.(?:py|mjs|sh)/i, 'reference setup');
  const policyMarker = '            reference_policy="$(jq -cn';
  const policyStart = setup.indexOf(policyMarker);
  assert.notEqual(policyStart, -1, 'reference setup must construct a session policy');
  const credentialsStart = setup.indexOf('\n            credentials="', policyStart);
  assert.notEqual(credentialsStart, -1, 'reference setup must assume the role after constructing its session policy');
  const definitionsStart = setup.indexOf('            stack_arn=');
  assert.notEqual(definitionsStart, -1, 'reference setup must define its fixed policy resources');
  const definitions = setup.slice(definitionsStart, policyStart).trim();
  const assignment = setup.slice(policyStart, credentialsStart).trim();
  const shell = [
    'set -euo pipefail',
    'AWS_REGION=us-east-1',
    'AWS_ACCOUNT_ID=027224425948',
    'PHASE0_AGENT_STACK=IncidentTriageDemoAgent',
    'PHASE0_ASSET_BUCKET=cdk-evaltalk-assets-027224425948-us-east-1',
    definitions,
    assignment,
    'printf \'%s\' "$reference_policy"',
  ].join('\n');
  const result = spawnSync('bash', ['-euo', 'pipefail', '-c', shell], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr || 'reference policy shell failed');
  assert.equal(result.stderr, '', 'reference policy generation must not emit diagnostics');
  return JSON.parse(result.stdout);
}

function template(path, name) {
  assert.ok(existsSync(path), `${name} synthesized template is missing; run the normal component build/synth first`);
  return JSON.parse(readFileSync(path, 'utf8'));
}

function resourcesOf(resources, type) {
  return Object.entries(resources ?? {}).filter(([, resource]) => resource.Type === type);
}

function references(value, logicalId) {
  return JSON.stringify(value).includes(`"${logicalId}"`);
}

function oneResource(resources, type, predicate, message) {
  const matches = resourcesOf(resources, type).filter(([, resource]) => predicate(resource));
  assert.equal(matches.length, 1, message);
  return matches[0];
}

function requireMatch(value, pattern, message) {
  assert.match(value, pattern, message);
}

function requireAbsent(value, pattern, message) {
  const text = value === undefined ? '' : typeof value === 'string' ? value : JSON.stringify(value) ?? '';
  assert.doesNotMatch(text, pattern, message);
}

test('ordinary push, check, and manual component routing remains on the existing release contract', () => {
  const trigger = workflow.match(/^on:\n([\s\S]*?)\n^env:/m)?.[1] ?? '';
  const push = trigger.match(/  push:\n([\s\S]*)/m)?.[1] ?? '';
  assert.deepEqual(new Set([...push.matchAll(/^\s+- (main|demo-deploy)\s*$/gm)].map((match) => match[1])),
    new Set(['main', 'demo-deploy']),
    'normal checks must still run on main and demo-deploy pushes');

  const check = job('check');
  const deploy = job('deploy');
  requireMatch(check, /github\.event_name\s*==\s*['"]pull_request['"]/, 'pull requests remain check-only');
  requireMatch(check, /github\.ref\s*==\s*['"]refs\/heads\/main['"]/, 'main remains checkable');
  requireMatch(check, /github\.ref\s*==\s*['"]refs\/heads\/demo-deploy['"]/, 'demo-deploy remains checkable');
  requireMatch(deploy, /github\.event_name\s*==\s*['"]push['"]\s*\|\|\s*github\.event_name\s*==\s*['"]workflow_dispatch['"]/, 'only push/manual events may publish');
  requireMatch(deploy, /github\.ref\s*==\s*['"]refs\/heads\/demo-deploy['"]/, 'publishing is pinned to demo-deploy');
  requireAbsent(deploy, /refs\/heads\/main/, 'main must never publish cloud stacks');
  requireAbsent(deploy, /fallback|use[-_ ]reference|reference[-_]setup.*failed/i,
    'a failed candidate must not be silently replaced by a reference artifact');

  const dispatch = workflowDispatch();
  for (const component of ['app', 'controller', 'agent']) {
    requireMatch(dispatch, new RegExp(`- ${component}\\b`), `${component} must remain independently dispatchable`);
  }
  requireMatch(dispatch, /reference-setup/, 'the fixed reference-setup operation must be explicit in the dispatch contract');
});

test('the route shell accepts only the fixed reference-setup operation on trusted demo-deploy', (t) => {
  const script = routeScript();
  const directory = mkdtempSync(join(tmpdir(), 'phase19-route-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const outputFor = (eventName, ref, component, rotationFrom = '', rotationTo = '') => {
    const output = join(directory, `${eventName}-${ref.endsWith('main') ? 'main' : 'demo'}-${component}`);
    const rendered = script
      .replaceAll('${{ github.event_name }}', eventName)
      .replaceAll('${{ github.ref }}', ref)
      .replaceAll('${{ github.sha }}', 'a'.repeat(40));
    const result = spawnSync('bash', ['-euo', 'pipefail', '-c', rendered], {
      encoding: 'utf8',
      env: {
        ...process.env,
        GITHUB_OUTPUT: output,
        ROUTE_EVENT_NAME: eventName,
        ROUTE_REF: ref,
        ROUTE_SHA: 'a'.repeat(40),
        DISPATCH_COMPONENT: component,
        DISPATCH_ROTATION_FROM: rotationFrom,
        DISPATCH_ROTATION_TO: rotationTo,
      },
    });
    return { output, result };
  };

  const ordinary = outputFor('workflow_dispatch', releaseRef, 'agent');
  assert.equal(ordinary.result.status, 0, ordinary.result.stderr);
  assert.match(readFileSync(ordinary.output, 'utf8'), /components=\["agent"\]/);

  const reference = outputFor('workflow_dispatch', releaseRef, 'reference-setup');
  assert.equal(reference.result.status, 0, reference.result.stderr);
  assert.match(readFileSync(reference.output, 'utf8'), /components=\["agent"\]/,
    'reference setup must run the agent check/publish lane, not an arbitrary component');

  const wrongBranch = outputFor('workflow_dispatch', mainRef, 'reference-setup');
  assert.notEqual(wrongBranch.result.status, 0,
    'reference setup must be rejected before any main-branch cloud path is selected');

  const invalid = outputFor('workflow_dispatch', releaseRef, 'reference-setup-with-extra-input');
  assert.notEqual(invalid.result.status, 0,
    'reference setup must not accept a caller-selected or decorated operation name');

  const rotatedReference = outputFor('workflow_dispatch', releaseRef, 'reference-setup', 'old-generation', 'new-generation');
  assert.notEqual(rotatedReference.result.status, 0,
    'reference setup must reject app-only credential rotation inputs');
});

test('normal agent publication is structurally separate from the one-time reference setup', () => {
  const deploy = job('deploy');
  const normal = deployStepContaining(/operation != ['"]reference-setup['"][\s\S]*?bash talk\/scripts\/deploy-agent\.sh/, 'ordinary agent publication');
  const setup = deployStepContaining(/scripts\/[A-Za-z0-9_-]*reference[A-Za-z0-9_-]*\.(?:py|mjs|sh)/i, 'reference setup');
  const fixedBootstrap = deployStepContaining(/PHASE20_FIXED_BOOTSTRAP/, 'fixed reference stack bootstrap');

  requireMatch(normal, /if:[\s\S]*?matrix\.component\s*==\s*['"]agent['"]/,
    'normal agent publication retains its component guard');
  requireMatch(normal,
    /(?:needs\.route\.outputs\.(?:mode|operation)\s*!=\s*['"]reference-setup['"]|needs\.route\.outputs\.reference_setup\s*!=\s*['"]true['"]|inputs\.component\s*!=\s*['"]reference-setup['"])/,
    'normal agent publication must explicitly exclude reference setup with a negative operation guard');
  requireAbsent(normal, /scripts\/[A-Za-z0-9_-]*reference[A-Za-z0-9_-]*\.(?:py|mjs|sh)|--(?:candidate|endpoint|runtime|sha|uri)|\$\{\{\s*inputs\./i,
    'normal publication must not invoke the reference setup implementation');
  requireMatch(normal, /bash talk\/scripts\/deploy-agent\.sh/, 'normal agent publication must use the checked release shell');

  requireMatch(fixedBootstrap, /if:[\s\S]*?operation\s*==\s*['"]reference-setup['"]/, 'fixed reference bootstrap must be reference-setup guarded');
  requireMatch(fixedBootstrap, /PHASE20_AGENT_INFRASTRUCTURE_ONLY=true/, 'fixed reference bootstrap must use the no-candidate asset path');
  for (const name of ['PHASE20_FIXED_RUNTIME_BUCKET', 'PHASE20_FIXED_RUNTIME_KEY', 'PHASE20_FIXED_RUNTIME_REVISION', 'PHASE20_FIXED_RUNTIME_SHA256']) {
    requireMatch(fixedBootstrap, new RegExp(`${name}=`), `fixed reference bootstrap must pass the reviewed ${name} tuple`);
  }
  requireMatch(fixedBootstrap, /bash talk\/scripts\/deploy-agent\.sh/, 'fixed reference bootstrap must use the shared stack initializer');

  requireMatch(setup, /if:[\s\S]*?matrix\.component\s*==\s*['"]agent['"]/,
    'reference setup must retain its agent component guard');
  requireMatch(setup,
    /(?:needs\.route\.outputs\.(?:mode|operation)\s*==\s*['"]reference-setup['"]|needs\.route\.outputs\.reference_setup\s*==\s*['"]true['"]|inputs\.component\s*==\s*['"]reference-setup['"])/,
    'reference setup must require the positive fixed operation guard');
  const stepTrusted = /github\.event_name\s*==\s*['"]workflow_dispatch['"]/.test(setup) &&
    /github\.ref\s*==\s*['"]refs\/heads\/demo-deploy['"]/.test(setup);
  const jobTrusted = /github\.event_name\s*==\s*['"]push['"]\s*\|\|\s*github\.event_name\s*==\s*['"]workflow_dispatch['"]/.test(deploy) &&
    /github\.ref\s*==\s*['"]refs\/heads\/demo-deploy['"]/.test(deploy);
  assert.ok(stepTrusted || jobTrusted,
    'reference setup must be guarded by workflow_dispatch/demo-deploy directly or by the verified deploy-job trust boundary');
  requireMatch(setup, /if: .*reference[-_]setup/, 'reference setup must have an explicit dispatch-mode guard');
  requireMatch(setup, /scripts\/[A-Za-z0-9_-]*reference[A-Za-z0-9_-]*\.(?:py|mjs|sh)/i,
    'reference setup must use a dedicated fixed-reference helper');
  requireMatch(setup, /endpoint_collection_arn=.*runtime-endpoint\/\*[\s\S]*CreateAgentRuntimeEndpoint[\s\S]*Resource:\$endpoint_collection/,
    'reference setup must scope endpoint creation to the designated Runtime endpoint collection');
  requireMatch(setup, /CreateAgentRuntimeEndpoint[\s\S]*Resource:\[\$runtime,\$endpoint\]/,
    'reference setup must retain the designated Runtime and concrete endpoint create scope required by the service');
  requireMatch(setup,
    /Action:\["bedrock-agentcore:GetAgentRuntime\*","bedrock-agentcore:UpdateAgentRuntime\*","bedrock-agentcore:CreateAgentRuntimeEndpoint"\],Resource:\[\$runtime,\$endpoint\]/,
    'reference setup must keep Runtime reads/updates on the Runtime and concrete faulty endpoint resources');
  requireAbsent(setup, /DeleteAgentRuntimeEndpoint|delete_agent_runtime_endpoint/,
    'reference setup must not grant or invoke endpoint deletion');
  requireMatch(setup, /table_key_arn=.*2a020640-e95b-4bec-8ae7-3f6d9fcb8e0d/,
    'reference setup must include the ControllerRun table CMK for the encrypted publication record');
  requireMatch(setup,
    /Action:\["kms:Encrypt","kms:Decrypt"\],Resource:\[\$lambda_key,\$bootstrap_key,\$table_key\]/,
    'reference setup must retain the existing KMS grants while adding only the ControllerRun CMK');
  requireMatch(setup, /status\s*==\s*["']ready["'][\s\S]*status\s*==\s*["']partial["']|status\s*==\s*["']partial["'][\s\S]*status\s*==\s*["']ready["']/,
    'reference setup must accept a verified recoverable partial preflight for retirement to classify');
  requireAbsent(setup, /github\.sha|inputs\.(?:component|rotation_from_generation|rotation_to_generation)|rotation_(?:from|to)|--(?:candidate|endpoint|runtime|sha|uri)/i,
    'reference setup must use fixed reviewed inputs without candidate or rotation arguments');

  requireAbsent(deployAgent, /reference[-_]setup|setup-agent-reference|setup-reference|REFERENCE_(?:SETUP|ARCHIVE)/i,
    'the ordinary deploy shell must never enter the reference path');
  requireAbsent(deployAgent, /(?:update|create|delete)_agent_runtime_endpoint/,
    'ordinary releases must never repin, create, or delete the fixed endpoint');
});

test('trusted reference session expands to the complete fixed permission set under the STS limit', () => {
  const policy = expandedReferencePolicy();
  const runtime = `arn:aws:bedrock-agentcore:${region}:${account}:runtime/IncidentTriageDemoAgent-??????????`;
  const endpoint = `${runtime}/runtime-endpoint/faulty`;
  const endpointCollection = `${runtime}/runtime-endpoint/*`;
  const table = `arn:aws:dynamodb:${region}:${account}:table/IncidentTriageDemoControllerRun`;
  const lambda = `arn:aws:lambda:${region}:${account}:function:IncidentTriageDemoAlarmAdapter`;
  const runtimeRole = `arn:aws:iam::${account}:role/IncidentTriageDemoAgentRuntimeRole`;
  const lambdaKey = `arn:aws:kms:${region}:${account}:key/9d894f12-dc33-4332-bb3e-df489928914b`;
  const bootstrapKey = `arn:aws:kms:${region}:${account}:key/b292b95c-709f-42c6-aa42-b934ba2c6f07`;
  const tableKey = `arn:aws:kms:${region}:${account}:key/2a020640-e95b-4bec-8ae7-3f6d9fcb8e0d`;
  const find = (predicate, message) => {
    const matches = policy.Statement.filter(predicate);
    assert.equal(matches.length, 1, message);
    return matches[0];
  };

  assert.equal(policy.Version, '2012-10-17');
  assert.equal(policy.Statement.length, 9);
  assert.deepEqual(find((statement) => statement.Action.includes('cloudformation:ExecuteChangeSet'),
    'reference policy must retain the complete change-set permission set'), {
    Effect: 'Allow',
    Action: ['cloudformation:DescribeStacks', 'cloudformation:ListStackResources', 'cloudformation:GetTemplate',
      'cloudformation:DescribeChangeSet', 'cloudformation:CreateChangeSet', 'cloudformation:ExecuteChangeSet'],
    Resource: [`arn:aws:cloudformation:${region}:${account}:stack/IncidentTriageDemoAgent/*`,
      `arn:aws:cloudformation:${region}:${account}:changeSet/*/*`],
  });
  assert.deepEqual(find((statement) => statement.Action.includes('s3:GetObject'),
    'reference policy must retain versioned reference-object reads'), {
    Effect: 'Allow',
    Action: ['s3:GetObject', 's3:GetObjectVersion'],
    Resource: `arn:aws:s3:::cdk-evaltalk-assets-${account}-us-east-1/agent-reference/*`,
  });
  assert.deepEqual(find((statement) => statement.Action.includes('bedrock-agentcore:UpdateAgentRuntime*'),
    'reference policy must retain Runtime and exact endpoint maintenance'), {
    Effect: 'Allow',
    Action: ['bedrock-agentcore:GetAgentRuntime*', 'bedrock-agentcore:UpdateAgentRuntime*',
      'bedrock-agentcore:CreateAgentRuntimeEndpoint'],
    Resource: [runtime, endpoint],
  });
  assert.deepEqual(find((statement) => statement.Resource === endpointCollection,
    'reference policy must authorize endpoint creation against the service collection'), {
    Effect: 'Allow',
    Action: 'bedrock-agentcore:CreateAgentRuntimeEndpoint',
    Resource: endpointCollection,
  });
  assert.deepEqual(find((statement) => statement.Action === 'bedrock-agentcore:ListAgentRuntimeVersions',
    'reference policy must retain the required unscoped version-list read'), {
    Effect: 'Allow',
    Action: 'bedrock-agentcore:ListAgentRuntimeVersions',
    Resource: '*',
  });
  assert.deepEqual(find((statement) => statement.Action.includes('lambda:UpdateFunctionConfiguration'),
    'reference policy must retain adapter attestation updates'), {
    Effect: 'Allow',
    Action: ['lambda:GetFunctionConfiguration', 'lambda:UpdateFunctionConfiguration'],
    Resource: lambda,
  });
  assert.deepEqual(find((statement) => statement.Action.includes('dynamodb:PutItem'),
    'reference policy must retain the single publication record read/write'), {
    Effect: 'Allow',
    Action: ['dynamodb:GetItem', 'dynamodb:PutItem'],
    Resource: table,
  });
  assert.deepEqual(find((statement) => statement.Action === 'iam:PassRole',
    'reference policy must retain the exact Runtime role pass'), {
    Effect: 'Allow',
    Action: 'iam:PassRole',
    Resource: runtimeRole,
  });
  assert.deepEqual(find((statement) => statement.Action.includes('kms:Decrypt'),
    'reference policy must retain both existing KMS grants and the ControllerRun CMK'), {
    Effect: 'Allow',
    Action: ['kms:Encrypt', 'kms:Decrypt'],
    Resource: [lambdaKey, bootstrapKey, tableKey],
  });
  assert.equal(policy.Statement.some((statement) => JSON.stringify(statement).includes('DeleteAgentRuntimeEndpoint')), false,
    'reference policy must not include endpoint deletion');
  assert.ok(Buffer.byteLength(JSON.stringify(policy), 'utf8') <= 2048,
    'the fully expanded reference session policy must fit the STS 2048-byte limit');
});

test('synthesized agent CFN relinquishes endpoint ownership while preserving stable outputs and protected resources', () => {
  const agent = template(agentTemplatePath, 'agent');
  const { Resources, Outputs } = agent;
  assert.equal(resourcesOf(Resources, 'AWS::BedrockAgentCore::RuntimeEndpoint').length, 0,
    'the normal agent stack must no longer own a RuntimeEndpoint');
  const [runtimeId, runtime] = oneResource(Resources, 'AWS::BedrockAgentCore::Runtime', () => true,
    'the agent stack must retain exactly one Runtime');
  assert.equal(runtime.Properties.AgentRuntimeName, 'IncidentTriageDemoAgent');
  const [tableId, table] = oneResource(Resources, 'AWS::DynamoDB::Table',
    ({ Properties }) => Properties.TableName === 'IncidentTriageDemoAgentRun',
    'the agent stack must retain its durable run table');
  assert.equal(table.DeletionPolicy, 'Retain');
  assert.equal(table.UpdateReplacePolicy, 'Retain');

  assert.equal(Outputs?.EndpointName?.Value, 'faulty', 'the stable endpoint name output must remain faulty');
  const endpointOutput = Outputs?.FaultyEndpointArn?.Value;
  assert.ok(endpointOutput, 'the stack must continue exposing the stable endpoint ARN');
  assert.match(JSON.stringify(endpointOutput), /runtime-endpoint\/faulty/,
    'the endpoint ARN must be derived from the stable Runtime ARN and fixed endpoint name');
  assert.ok(references(endpointOutput, runtimeId),
    'the endpoint output must reference the retained Runtime, not a removed CFN endpoint');
  requireAbsent(JSON.stringify(endpointOutput), /FaultyEndpoint/,
    'the stable endpoint output must not depend on the removed CFN logical resource');
  assert.ok(references(Outputs.RuntimeArn?.Value, runtimeId), 'RuntimeArn output must remain available');
  assert.ok(references(Outputs.RuntimeId?.Value, runtimeId), 'RuntimeId output must remain available');
  assert.ok(references(Outputs.RunTableName?.Value, tableId), 'run table output must remain available');

  const [adapterId, adapter] = oneResource(Resources, 'AWS::Lambda::Function',
    ({ Properties }) => Properties.FunctionName === 'IncidentTriageDemoAlarmAdapter',
    'the adapter Lambda identity must remain stable');
  assert.equal(adapter.Properties.FunctionName, 'IncidentTriageDemoAlarmAdapter');
  const vars = adapter.Properties.Environment?.Variables ?? {};
  if (Object.hasOwn(vars, 'AGENT_ENDPOINT_NAME')) {
    assert.equal(vars.AGENT_ENDPOINT_NAME, 'faulty');
  } else {
    assert.match(JSON.stringify({ Parameters: agent.Parameters, Outputs }), /faulty/,
      'publisher-owned adapter bindings must remain represented by stable stack parameters/outputs');
  }
  if (Object.hasOwn(vars, 'AGENT_RUNTIME_ARN')) {
    assert.ok(references(vars.AGENT_RUNTIME_ARN, runtimeId), 'adapter must retain the Runtime identity');
  } else {
    assert.ok(references(Outputs.RuntimeArn?.Value, runtimeId),
      'publisher-owned adapter bindings must retain the Runtime identity through a stable output');
  }
  requireAbsent(JSON.stringify(vars.AGENT_SOURCE_REVISION), /SourceRevision/,
    'normal releases must not rewrite the publisher-owned adapter environment to the checked revision');
  requireAbsent(JSON.stringify(vars.AGENT_RUNTIME_ARN), /FaultyEndpoint/,
    'adapter must not reference the removed CFN endpoint logical resource');
  assert.ok(resourcesOf(Resources, 'AWS::Logs::LogGroup').some(([, resource]) =>
    resource.Properties.LogGroupName === '/aws/lambda/IncidentTriageDemoAlarmAdapter' &&
    resource.DeletionPolicy === 'Retain' && resource.UpdateReplacePolicy === 'Retain'),
  'adapter logs must remain protected while endpoint ownership changes');

  const endpointResourceValues = JSON.stringify(Resources);
  const endpointOutputValues = JSON.stringify(Object.values(Outputs ?? {}));
  requireAbsent(endpointResourceValues, /FaultyEndpoint/, 'no CFN resource may reference the removed endpoint');
  requireAbsent(endpointOutputValues, /FaultyEndpoint/, 'no CFN output value may reference the removed endpoint');

  for (const parameter of [
    'PublishedRuntimeAssetBucket', 'PublishedRuntimeAssetKey',
    'PublishedRuntimeCodeRevision', 'PublishedRuntimeArtifactDigest',
    'PublishedRuntimeBootstrapEnabled',
  ]) {
    assert.ok(agent.Parameters?.[parameter], `${parameter} must preserve the deployed Runtime bootstrap tuple`);
  }
  const runtimeText = JSON.stringify(runtime.Properties);
  assert.match(runtimeText, /PublishedRuntimeAssetKey/,
    'ordinary releases must source Runtime code from the preserved bootstrap tuple when configured');
  assert.match(runtimeText, /PublishedRuntimeCodeRevision/,
    'ordinary releases must preserve Runtime source identity separately from stack SourceRevision');
});

test('normal template releases preserve native alarm routing to the stable adapter ARN', () => {
  const app = template(appTemplatePath, 'app');
  const agent = template(agentTemplatePath, 'agent');
  const [, alarm] = oneResource(app.Resources, 'AWS::CloudWatch::Alarm',
    ({ Properties }) => Properties.AlarmName === 'IncidentTriageDemoAppStage5xx',
    'the existing native stage alarm must remain');
  assert.equal(alarm.Properties.Namespace, 'AWS/ApiGateway');
  assert.equal(alarm.Properties.MetricName, '5xx');
  assert.equal(alarm.Properties.Period, 60);
  assert.deepEqual(alarm.Properties.Dimensions?.find(({ Name }) => Name === 'Stage'),
    { Name: 'Stage', Value: '$default' });

  const [adapterId, adapter] = oneResource(agent.Resources, 'AWS::Lambda::Function',
    ({ Properties }) => Properties.FunctionName === 'IncidentTriageDemoAlarmAdapter',
    'the stable adapter function must remain present');
  const permission = oneResource(agent.Resources, 'AWS::Lambda::Permission',
    ({ Properties }) => Properties.Principal === 'lambda.alarms.cloudwatch.amazonaws.com' &&
      references(Properties.FunctionName, adapterId),
    'the native alarm service must retain permission to invoke the stable adapter');
  assert.equal(permission[1].Properties.SourceArn, alarmArn,
    'alarm invocation must remain scoped to the exact existing stage alarm');

  const adapterParameter = Object.keys(app.Parameters ?? {})
    .find((key) => /alarm.*adapter.*arn|adapter.*arn/i.test(key));
  assert.ok(adapterParameter, 'app must retain the explicit cross-stack adapter ARN input');
  assert.ok(JSON.stringify(app.Resources).includes(adapterParameter),
    'the alarm action must still consume the adapter ARN input');
});
