import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { preserveAgentRuntime } from "../../talk/scripts/preserve-agent-model-seed.mjs";

const APP_HTTP_API_ID = "404scbghri";
const HISTORICAL_AGENT_MODEL_ID = "us.anthropic.claude-sonnet-4-6";
const ACTIVE_AGENT_MODEL_ID = "us.anthropic.claude-opus-5-5";

function runtime({ model, old = false } = {}) {
  return {
    Type: "AWS::BedrockAgentCore::Runtime",
    Properties: {
      EnvironmentVariables: {
        AGENT_MODEL_ID: model,
        AGENT_ENDPOINT_NAME: "faulty",
        AGENT_CANDIDATE_ID: "faulty",
        AGENT_APP_HTTP_API_ID: { Ref: "AppHttpApiId" },
        ...(old ? {} : {
          AGENT_RUNTIME_NAME: "IncidentTriageDemoAgent",
          AGENT_RESOURCE_SCOPE_JSON: "{\"gatewayName\":\"IncidentTriageDemoApp\"}",
        }),
      },
      AgentRuntimeName: "IncidentTriageDemoAgent",
      AgentRuntimeArtifact: {
        CodeConfiguration: {
          Runtime: "PYTHON_3_13",
          EntryPoint: ["opentelemetry-instrument", "main.py"],
          Code: { S3: { Bucket: old ? "deployed-bucket" : "candidate-bucket", Prefix: old ? "deployed.zip" : "candidate.zip" } },
        },
      },
      LifecycleConfiguration: { IdleRuntimeSessionTimeout: 300, MaxLifetime: 600 },
      NetworkConfiguration: { NetworkMode: "PUBLIC" },
      ProtocolConfiguration: "HTTP",
      RoleArn: { "Fn::GetAtt": [old ? "DeployedRole" : "CandidateRole", "Arn"] },
      Tags: { Component: "agent", Project: "IncidentTriageDemo" },
    },
    DependsOn: [old ? "DeployedRole" : "CandidateRole"],
  };
}

function template(runtimeResource) {
  return {
    Parameters: {
      AppHttpApiId: { Type: "String", AllowedPattern: "^[a-z0-9]+$" },
    },
    Resources: {
      Runtime: runtimeResource,
      RunTable: { Type: "AWS::DynamoDB::Table" },
    },
    Outputs: {
      FaultyEndpointArn: { Value: "runtime-endpoint/faulty" },
      RepairedEndpointArn: { Value: "runtime-endpoint/repaired" },
    },
  };
}

test("existing reconciliation copies the exact old Runtime when synth adds publisher-owned environment fields", () => {
  const previous = template(runtime({ model: HISTORICAL_AGENT_MODEL_ID, old: true }));
  const candidate = template(runtime({ model: ACTIVE_AGENT_MODEL_ID }));
  assert.equal(previous.Resources.Runtime.Properties.EnvironmentVariables.AGENT_RUNTIME_NAME, undefined,
    "the old Runtime fixture must omit the newly synthesized name evidence");
  assert.equal(previous.Resources.Runtime.Properties.EnvironmentVariables.AGENT_RESOURCE_SCOPE_JSON, undefined,
    "the old Runtime fixture must omit the newly synthesized resource-scope evidence");
  assert.equal(candidate.Resources.Runtime.Properties.EnvironmentVariables.AGENT_RUNTIME_NAME, "IncidentTriageDemoAgent",
    "the clean candidate must retain positive Runtime name evidence");
  assert.ok(candidate.Resources.Runtime.Properties.EnvironmentVariables.AGENT_RESOURCE_SCOPE_JSON,
    "the clean candidate must retain positive resource-scope evidence");

  const result = preserveAgentRuntime(previous, candidate, APP_HTTP_API_ID, APP_HTTP_API_ID);
  assert.deepEqual(result.Resources.Runtime, previous.Resources.Runtime,
    "existing reconciliation must copy the entire deployed Runtime object");
  assert.equal(result.Resources.Runtime.Properties.EnvironmentVariables.AGENT_MODEL_ID, HISTORICAL_AGENT_MODEL_ID);
  assert.equal(result.Resources.Runtime.Properties.AgentRuntimeArtifact.CodeConfiguration.Code.S3.Prefix, "deployed.zip",
    "publisher-owned Runtime artifact fields must be preserved, not just the model seed");
  assert.deepEqual(result.Outputs, candidate.Outputs,
    "publisher endpoint identities remain unchanged");
  assert.equal(candidate.Resources.Runtime.Properties.EnvironmentVariables.AGENT_MODEL_ID, ACTIVE_AGENT_MODEL_ID,
    "the clean checked candidate is not mutated");
});

test("active Opus and fresh checked templates remain byte-equivalent", () => {
  const candidate = template(runtime({ model: ACTIVE_AGENT_MODEL_ID }));
  assert.deepEqual(preserveAgentRuntime(candidate, candidate, APP_HTTP_API_ID, APP_HTTP_API_ID), candidate);
  assert.equal(candidate.Resources.Runtime.Properties.EnvironmentVariables.AGENT_MODEL_ID, ACTIVE_AGENT_MODEL_ID);
});

test("Runtime identity, accepted model seeds, and app binding are validated", () => {
  const previous = template(runtime({ model: HISTORICAL_AGENT_MODEL_ID, old: true }));
  const candidate = template(runtime({ model: ACTIVE_AGENT_MODEL_ID }));

  const wrongType = structuredClone(previous);
  wrongType.Resources.Runtime.Type = "AWS::Lambda::Function";
  assert.throws(() => preserveAgentRuntime(wrongType, candidate, APP_HTTP_API_ID, APP_HTTP_API_ID), /Runtime must be AWS/);

  const wrongIdentity = structuredClone(previous);
  wrongIdentity.Resources.Runtime.Properties.AgentRuntimeName = "OtherAgent";
  assert.throws(() => preserveAgentRuntime(wrongIdentity, candidate, APP_HTTP_API_ID, APP_HTTP_API_ID), /identity/);

  assert.throws(() => preserveAgentRuntime(previous, candidate, APP_HTTP_API_ID, "other-api"), /AppHttpApiId.*changed/);

  const wrongBinding = structuredClone(previous);
  wrongBinding.Resources.Runtime.Properties.EnvironmentVariables.AGENT_APP_HTTP_API_ID = "other-api";
  assert.throws(() => preserveAgentRuntime(wrongBinding, candidate, APP_HTTP_API_ID, APP_HTTP_API_ID), /binding differs/);

  const unsupportedPrevious = template(runtime({ model: "another-model", old: true }));
  assert.throws(() => preserveAgentRuntime(unsupportedPrevious, candidate, APP_HTTP_API_ID, APP_HTTP_API_ID), /unsupported previous/);
  const unsupportedCandidate = template(runtime({ model: HISTORICAL_AGENT_MODEL_ID }));
  assert.throws(() => preserveAgentRuntime(previous, unsupportedCandidate, APP_HTTP_API_ID, APP_HTTP_API_ID), /candidate Runtime AGENT_MODEL_ID/);
});

test("deployment shell invokes exact Runtime preservation only in existing infrastructure-only mode", () => {
  const deploy = readFileSync(new URL("../../talk/scripts/deploy-agent.sh", import.meta.url), "utf8");
  assert.match(deploy, /infrastructure_only" == true && "\$fresh_stack" == false/);
  assert.match(deploy, /get-template --stack-name "\$stack" --template-stage Original/);
  assert.match(deploy, /preserve-agent-model-seed\.mjs/);
  assert.match(deploy, /preserve-agent-model-seed\.mjs "\$previous_template" "\$candidate_path" "\$existing_app_api_id" "\$app_api_id"/);
  assert.match(deploy, /existing_app_api_id=.*stack_parameter AppHttpApiId/);
  assert.match(deploy, /if \[\[ "\$infrastructure_only" == true && "\$fresh_stack" == false \]\]/);
});

test("CLI preserves a live Runtime without changing named publisher outputs", () => {
  const directory = mkdtempSync(join(tmpdir(), "agent-model-seed-"));
  try {
    const previousPath = join(directory, "previous.json");
    const candidatePath = join(directory, "candidate.json");
    writeFileSync(previousPath, JSON.stringify(template(runtime({ model: HISTORICAL_AGENT_MODEL_ID, old: true }))));
    writeFileSync(candidatePath, JSON.stringify(template(runtime({ model: ACTIVE_AGENT_MODEL_ID }))));
    const helper = fileURLToPath(new URL("../../talk/scripts/preserve-agent-model-seed.mjs", import.meta.url));
    const result = spawnSync(process.execPath, [helper, previousPath, candidatePath, APP_HTTP_API_ID, APP_HTTP_API_ID], { encoding: "utf8" });
    assert.equal(result.status, 0, result.stdout + result.stderr);
    const preserved = JSON.parse(result.stdout);
    assert.equal(preserved.Resources.Runtime.Properties.EnvironmentVariables.AGENT_MODEL_ID, HISTORICAL_AGENT_MODEL_ID);
    assert.equal(preserved.Resources.Runtime.Properties.AgentRuntimeArtifact.CodeConfiguration.Code.S3.Prefix, "deployed.zip");
    assert.deepEqual(preserved.Outputs, template(runtime({ model: ACTIVE_AGENT_MODEL_ID })).Outputs);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
