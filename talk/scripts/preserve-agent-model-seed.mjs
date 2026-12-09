import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const RUNTIME_LOGICAL_ID = "Runtime";
const RUNTIME_TYPE = "AWS::BedrockAgentCore::Runtime";
const RUNTIME_NAME = "IncidentTriageDemoAgent";
export const HISTORICAL_AGENT_MODEL_ID = "us.anthropic.claude-sonnet-4-6";
export const ACTIVE_AGENT_MODEL_ID = "us.anthropic.claude-opus-5-5";
const APP_HTTP_API_PARAMETER = "AppHttpApiId";

function runtimeResource(template, label) {
  const runtime = template?.Resources?.[RUNTIME_LOGICAL_ID];
  if (!runtime || typeof runtime !== "object" || Array.isArray(runtime)) {
    throw new Error(`${label} template must contain the ${RUNTIME_LOGICAL_ID} resource`);
  }
  if (runtime.Type !== RUNTIME_TYPE) {
    throw new Error(`${label} Runtime must be ${RUNTIME_TYPE}`);
  }
  if (runtime.Properties?.AgentRuntimeName !== RUNTIME_NAME) {
    throw new Error(`${label} Runtime identity must be ${RUNTIME_NAME}`);
  }
  return runtime;
}

function runtimeModel(runtime, label) {
  const model = runtime.Properties?.EnvironmentVariables?.AGENT_MODEL_ID;
  if (typeof model !== "string") throw new Error(`${label} Runtime model seed must be a literal string`);
  return model;
}

function validateAppHttpApiBinding(runtime, label, expected) {
  const value = runtime.Properties?.EnvironmentVariables?.AGENT_APP_HTTP_API_ID;
  if (value && typeof value === "object" && !Array.isArray(value) &&
      value.Ref === APP_HTTP_API_PARAMETER && Object.keys(value).length === 1) return;
  if (value !== expected) throw new Error(`${label} Runtime ${APP_HTTP_API_PARAMETER} binding differs from the deployed app`);
}

/**
 * Reconcile an existing publisher-owned Runtime without asking CloudFormation
 * to interpret the current synth as a Runtime update.  The previous object is
 * copied in full because publisher-owned values include the model, artifact,
 * and any fields added by a newer synth.  The candidate's clean Runtime is
 * still validated for the expected ordinary-release identity and model before
 * it is replaced.
 */
export function preserveAgentRuntime(previousTemplate, candidateTemplate, previousAppHttpApiId, currentAppHttpApiId) {
  if (typeof previousAppHttpApiId !== "string" || typeof currentAppHttpApiId !== "string" ||
      previousAppHttpApiId !== currentAppHttpApiId) {
    throw new Error(`${APP_HTTP_API_PARAMETER} changed between the deployed stack and current app`);
  }

  const previousRuntime = runtimeResource(previousTemplate, "previous");
  const candidateRuntime = runtimeResource(candidateTemplate, "candidate");
  const previousModel = runtimeModel(previousRuntime, "previous");
  const candidateModel = runtimeModel(candidateRuntime, "candidate");
  if (candidateModel !== ACTIVE_AGENT_MODEL_ID) {
    throw new Error(`candidate Runtime AGENT_MODEL_ID must be ${ACTIVE_AGENT_MODEL_ID}`);
  }
  if (previousModel !== HISTORICAL_AGENT_MODEL_ID && previousModel !== ACTIVE_AGENT_MODEL_ID) {
    throw new Error(`unsupported previous Runtime AGENT_MODEL_ID ${JSON.stringify(previousModel)}`);
  }
  validateAppHttpApiBinding(previousRuntime, "previous", previousAppHttpApiId);
  validateAppHttpApiBinding(candidateRuntime, "candidate", currentAppHttpApiId);

  const preserved = structuredClone(candidateTemplate);
  preserved.Resources[RUNTIME_LOGICAL_ID] = structuredClone(previousRuntime);
  return preserved;
}

function readJson(path, label) {
  try {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    if (parsed?.TemplateBody && typeof parsed.TemplateBody === "object") return parsed.TemplateBody;
    if (typeof parsed?.TemplateBody === "string") return JSON.parse(parsed.TemplateBody);
    return parsed;
  } catch (error) {
    throw new Error(`cannot read ${label} template ${path}: ${error.message}`);
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) {
  const [previousPath, candidatePath, previousAppHttpApiId, currentAppHttpApiId] = process.argv.slice(2);
  if (!previousPath || !candidatePath || !previousAppHttpApiId || !currentAppHttpApiId || process.argv.length !== 6) {
    console.error("Usage: node talk/scripts/preserve-agent-model-seed.mjs <previous-template> <candidate-template> <previous-app-http-api-id> <current-app-http-api-id>");
    process.exit(1);
  }
  try {
    process.stdout.write(`${JSON.stringify(preserveAgentRuntime(
      readJson(previousPath, "previous"),
      readJson(candidatePath, "candidate"),
      previousAppHttpApiId,
      currentAppHttpApiId,
    ), null, 2)}\n`);
  } catch (error) {
    console.error(`Rejected agent Runtime reconciliation: ${error.message}`);
    process.exit(1);
  }
}
