import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

const guard = fileURLToPath(new URL('../../talk/scripts/check-agent-change-set.mjs', import.meta.url));
const stackName = 'IncidentTriageDemoAgent';
const accountRegion = 'arn:aws:cloudformation:us-east-1:027224425948';
// Publishers own the endpoints. Only the stack's table and log group may be imported.
const checkedTemplate = { Resources: {
  RunTable: {
    Type: 'AWS::DynamoDB::Table',
    Properties: { TableName: 'IncidentTriageDemoAgentRun' },
    DeletionPolicy: 'Retain',
    UpdateReplacePolicy: 'Retain',
  },
  AdapterLogGroupABC: {
    Type: 'AWS::Logs::LogGroup',
    Properties: { LogGroupName: '/aws/lambda/IncidentTriageDemoAlarmAdapter' },
    DeletionPolicy: 'Retain',
    UpdateReplacePolicy: 'Retain',
  },
  Runtime: {
    Type: 'AWS::BedrockAgentCore::Runtime',
    Properties: { AgentRuntimeName: 'IncidentTriageDemoAgent' },
  },
  OtherResource: {
    Type: 'AWS::S3::Bucket',
    Properties: { BucketName: 'unrelated-fixture-resource' },
  },
} };

const description = {
  ChangeSetId: `${accountRegion}:changeSet/agent-release/22222222-2222-4222-8222-222222222222`,
  StackId: `${accountRegion}:stack/${stackName}/11111111-1111-4111-8111-111111111111`,
  StackName: stackName,
  Status: 'CREATE_COMPLETE',
  ExecutionStatus: 'AVAILABLE',
};

function change(logicalId, action, resourceType, replacement, extra = {}) {
  return {
    Type: 'Resource',
    ResourceChange: {
      Action: action,
      LogicalResourceId: logicalId,
      ResourceType: resourceType,
      ...(replacement === undefined ? {} : { Replacement: replacement }),
      ...extra,
    },
  };
}

function tableChange(action = 'Modify', replacement = 'False') {
  return change('RunTable', action, 'AWS::DynamoDB::Table', replacement);
}

function runtimeChange(action = 'Modify', replacement = 'False') {
  return change('Runtime', action, 'AWS::BedrockAgentCore::Runtime', replacement);
}

function run(changes, { flags = [], template = checkedTemplate, overrides = {} } = {}) {
  const directory = mkdtempSync(join(tmpdir(), 'reference-agent-guard-'));
  try {
    const templatePath = join(directory, 'checked-template.json');
    writeFileSync(templatePath, JSON.stringify(template));
    const args = [guard, ...flags, templatePath];
    const result = spawnSync(process.execPath, args, {
      input: JSON.stringify({ ...description, Changes: changes, ...overrides }),
      encoding: 'utf8',
      timeout: 10_000,
    });
    assert.ifError(result.error);
    assert.notEqual(result.status, null, 'the agent change-set guard must complete');
    assert.doesNotMatch(result.stderr, /MODULE_NOT_FOUND/, 'the agent change-set guard must be implemented');
    return result;
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test('ordinary agent releases retain the existing safety contract and cannot detach or repin', () => {
  const sameRevision = { Parameters: [{ ParameterKey: 'SourceRevision', ParameterValue: 'a'.repeat(40) }] };
  assert.equal(run([tableChange(), runtimeChange()], { overrides: sameRevision }).status, 0);

  const endpoint = 'AWS::BedrockAgentCore::RuntimeEndpoint';
  const removal = change('FaultyEndpoint', 'Remove', endpoint, undefined, {
    PhysicalResourceId: 'arn:aws:bedrock-agentcore:us-east-1:027224425948:runtime/IncidentTriageDemoAgent-7VWTOWDIs4/runtime-endpoint/faulty',
  });
  for (const flags of [[], ['--infrastructure-only'], ['--reference-cutover']]) {
    assert.notEqual(run([removal], { flags }).status, 0);
  }
  assert.notEqual(run([], { template: { Resources: { ...checkedTemplate.Resources, Endpoint: { Type: endpoint } } } }).status, 0);
  const rejected = [
    change('RepairedEndpoint', 'Remove', endpoint),
    change('OtherEndpoint', 'Add', endpoint),
    change('OtherEndpoint', 'Modify', endpoint, 'False'),
    change('Runtime', 'Remove', 'AWS::BedrockAgentCore::Runtime'),
    change('FaultyEndpoint', 'Add', 'AWS::BedrockAgentCore::RuntimeEndpoint', 'False'),
    change('FaultyEndpoint', 'Modify', 'AWS::BedrockAgentCore::RuntimeEndpoint', 'False'),
    change('FaultyEndpoint', 'Modify', 'AWS::BedrockAgentCore::RuntimeEndpoint', 'True'),
    change('Runtime', 'Modify', 'AWS::BedrockAgentCore::Runtime', 'True'),
    change('Runtime', 'Modify', 'AWS::BedrockAgentCore::Runtime', 'Conditional'),
    change('RunTable', 'Modify', 'AWS::DynamoDB::Table', 'True'),
    change('RunTable', 'Remove', 'AWS::DynamoDB::Table'),
    change('AdapterLogGroupABC', 'Remove', 'AWS::Logs::LogGroup'),
    change('OtherResource', 'Remove', 'AWS::S3::Bucket'),
    change('OtherResource', 'Modify', 'AWS::S3::Bucket', 'True'),
  ];
  for (const rejectedChange of rejected) {
    const result = run([rejectedChange]);
    assert.notEqual(result.status, 0, JSON.stringify(rejectedChange));
  }
});
