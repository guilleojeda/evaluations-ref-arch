import { CfnCondition, CfnOutput, CfnParameter, Duration, Fn, RemovalPolicy, type StackProps } from "aws-cdk-lib";
import * as agentcore from "aws-cdk-lib/aws-bedrockagentcore";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import { Asset } from "aws-cdk-lib/aws-s3-assets";
import { Construct } from "constructs";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { DemoStack } from "../src/stacks.js";
const ACCOUNT = "027224425948";
const REGION = "us-east-1";
const RUNTIME_NAME = "IncidentTriageDemoAgent";
const ADAPTER_NAME = "IncidentTriageDemoAlarmAdapter";
const ALARM_ARN = `arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:IncidentTriageDemoAppStage5xx`;
const EVIDENCE_BUCKET = `incident-triage-demo-evidence-${ACCOUNT}-${REGION}`;
// The Runtime receives concrete application identities explicitly.  Keep the
// existing logical resource names and archive keys; this boundary only makes
// the host scope reusable for a renamed deployment.
const RESOURCE_SCOPE_JSON = JSON.stringify({
  logGroups: {
    gateway: "/aws/apigateway/IncidentTriageDemoApp",
    checkout: "/aws/lambda/IncidentTriageDemoCheckout",
    inventory: "/aws/lambda/IncidentTriageDemoInventory",
  },
  functions: { checkout: "IncidentTriageDemoCheckout", inventory: "IncidentTriageDemoInventory" },
  gatewayName: "IncidentTriageDemoApp",
  apiStage: "$default",
  inventoryTable: "IncidentTriageDemoInventory",
  inventoryRoles: ["IncidentTriageDemoAppInventoryRole", "IncidentTriageDemoAppInventoryDeniedRole"],
  inventoryDenyPolicy: "IncidentTriageDemoInventoryReadDeny",
});
// Both named endpoints use Opus. Previously published Sonnet versions retain
// their original profile permission during reference rotation.
const MODEL_ID = "us.anthropic.claude-opus-5-5";
const HISTORICAL_MODEL_ID = "us.anthropic.claude-sonnet-4-6";
export class AgentStack extends DemoStack {
  constructor(scope: Construct, props: StackProps) {
    super(scope, "agent", props);
    const revision = new CfnParameter(this, "SourceRevisionInput", { type: "String", allowedPattern: "^[a-f0-9]{40}$" });
    revision.overrideLogicalId("SourceRevision");
    // The publisher, rather than an ordinary Runtime release, owns the
    // attested endpoint tuple.  Keep those values in explicit parameters so
    // a later stack update can carry the publisher's read-back unchanged.
    // Empty defaults are the deliberate pre-publication state; the adapter
    // fails closed until reference setup supplies a verified tuple.
    const publishedVersion = new CfnParameter(this, "PublishedVersionInput", {
      type: "String", default: "", allowedPattern: "^(?:[1-9][0-9]*)?$",
    });
    publishedVersion.overrideLogicalId("PublishedVersion");
    const publishedCodeRevision = new CfnParameter(this, "PublishedCodeRevisionInput", {
      type: "String", default: "", allowedPattern: "^(?:[a-f0-9]{40})?$",
    });
    publishedCodeRevision.overrideLogicalId("PublishedCodeRevision");
    const publishedArtifactDigest = new CfnParameter(this, "PublishedArtifactDigestInput", {
      type: "String", default: "", allowedPattern: "^(?:[a-f0-9]{64})?$",
    });
    publishedArtifactDigest.overrideLogicalId("PublishedArtifactDigest");
    const publishedRuntimeAssetBucket = new CfnParameter(this, "PublishedRuntimeAssetBucketInput", {
      // Valid placeholders keep CDK's CloudFormation validator quiet while
      // the explicit boolean below keeps them out of the initial Runtime.
      type: "String", default: "bootstrap-not-configured", allowedPattern: "^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$",
    });
    publishedRuntimeAssetBucket.overrideLogicalId("PublishedRuntimeAssetBucket");
    const publishedRuntimeAssetKey = new CfnParameter(this, "PublishedRuntimeAssetKeyInput", {
      type: "String", default: "bootstrap-not-configured.zip", allowedPattern: "^[^\\s]+$",
    });
    publishedRuntimeAssetKey.overrideLogicalId("PublishedRuntimeAssetKey");
    const publishedRuntimeCodeRevision = new CfnParameter(this, "PublishedRuntimeCodeRevisionInput", {
      type: "String", default: "0000000000000000000000000000000000000000", allowedPattern: "^[a-f0-9]{40}$",
    });
    publishedRuntimeCodeRevision.overrideLogicalId("PublishedRuntimeCodeRevision");
    const publishedRuntimeArtifactDigest = new CfnParameter(this, "PublishedRuntimeArtifactDigestInput", {
      type: "String", default: "0000000000000000000000000000000000000000000000000000000000000000", allowedPattern: "^[a-f0-9]{64}$",
    });
    publishedRuntimeArtifactDigest.overrideLogicalId("PublishedRuntimeArtifactDigest");
    const publishedRuntimeBootstrapEnabled = new CfnParameter(this, "PublishedRuntimeBootstrapEnabledInput", {
      type: "String", default: "false", allowedPattern: "^(?:true|false)$",
    });
    publishedRuntimeBootstrapEnabled.overrideLogicalId("PublishedRuntimeBootstrapEnabled");
    const bootstrapRuntimeConfigured = new CfnCondition(this, "BootstrapRuntimeConfigured", {
      expression: Fn.conditionEquals(publishedRuntimeBootstrapEnabled.valueAsString, "true"),
    });
    const bootstrapValue = (configured: string, initial: string) =>
      Fn.conditionIf(bootstrapRuntimeConfigured.logicalId, configured, initial) as unknown as string;
    const apiId = new CfnParameter(this, "AppHttpApiId", { type: "String", allowedPattern: "^[a-z0-9]+$" });
    const runtimeZip = resolve(process.cwd(), ".artifacts/agent/runtime.zip");
    const adapterZip = resolve(process.cwd(), ".artifacts/agent/alarm-adapter.zip");
    for (const artifact of [runtimeZip, adapterZip]) {
      if (!existsSync(artifact)) throw new Error(`Agent bundle is missing: ${artifact}`);
    }
    const artifactSha256 = createHash("sha256").update(readFileSync(runtimeZip)).digest("hex");
    const adapterArtifactSha256 = createHash("sha256").update(readFileSync(adapterZip)).digest("hex");
    const runtimeAsset = new Asset(this, "RuntimeZip", { path: runtimeZip });
    const runs = new dynamodb.Table(this, "RunTable", {
      tableName: "IncidentTriageDemoAgentRun", billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "sk", type: dynamodb.AttributeType.STRING },
      encryption: dynamodb.TableEncryption.AWS_MANAGED, removalPolicy: RemovalPolicy.RETAIN,
    });
    (runs.node.defaultChild as dynamodb.CfnTable).overrideLogicalId("RunTable");
    const runtimeArnPattern = `arn:aws:bedrock-agentcore:${REGION}:${ACCOUNT}:runtime/${RUNTIME_NAME}-*`;
    const runtimeRole = new iam.Role(this, "RuntimeRole", {
      roleName: "IncidentTriageDemoAgentRuntimeRole",
      assumedBy: new iam.ServicePrincipal("bedrock-agentcore.amazonaws.com", { conditions: { StringEquals: { "aws:SourceAccount": ACCOUNT }, ArnLike: { "aws:SourceArn": runtimeArnPattern } } }),
      permissionsBoundary: iam.ManagedPolicy.fromManagedPolicyArn(this, "RuntimeBoundary", `arn:aws:iam::${ACCOUNT}:policy/IncidentTriageDemoAgentRuntimeBoundary`),
    });
    const grant = (sid: string, actions: string[], resources: string[], conditions?: Record<string, Record<string, string>>) => runtimeRole.addToPolicy(new iam.PolicyStatement({ sid, actions, resources, conditions }));
    grant("SelectedModel", ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"], [
      `arn:aws:bedrock:${REGION}:${ACCOUNT}:inference-profile/${MODEL_ID}`,
      ...["us-east-1", "us-east-2", "us-west-2"].map((region) => `arn:aws:bedrock:${region}::foundation-model/anthropic.claude-opus-5-5`),
      `arn:aws:bedrock:${REGION}:${ACCOUNT}:inference-profile/${HISTORICAL_MODEL_ID}`,
      ...["us-east-1", "us-east-2", "us-west-2"].map((region) => `arn:aws:bedrock:${region}::foundation-model/anthropic.claude-sonnet-4-6`),
    ]);
    grant("OwnInvestigationRecords", ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"], [runs.tableArn]);
    grant("SanitizedSourceCapture", ["s3:PutObject"], [`arn:aws:s3:::${EVIDENCE_BUCKET}/agent-source/*`]);
    grant("AppLogs", ["logs:FilterLogEvents"], ["/aws/lambda/IncidentTriageDemoCheckout", "/aws/lambda/IncidentTriageDemoInventory", "/aws/apigateway/IncidentTriageDemoApp"].map((name) => `arn:aws:logs:${REGION}:${ACCOUNT}:log-group:${name}:*`));
    grant("AppMetricReads", ["cloudwatch:GetMetricData", "cloudwatch:GetMetricStatistics"], ["*"], { StringEquals: { "aws:RequestedRegion": REGION } });
    grant("AppFunctionConfiguration", ["lambda:GetFunctionConfiguration", "lambda:GetAlias", "lambda:GetFunctionConcurrency"], ["Checkout", "Inventory"].flatMap((name) => [`arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemo${name}`, `arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemo${name}:*`]));
    grant("InventoryPublishedVersions", ["lambda:ListVersionsByFunction"], [`arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoInventory`]);
    grant("InventoryRoleState", ["iam:GetRole", "iam:ListAttachedRolePolicies", "iam:ListRolePolicies", "iam:GetRolePolicy"], ["IncidentTriageDemoAppInventoryRole", "IncidentTriageDemoAppInventoryDeniedRole"].map((name) => `arn:aws:iam::${ACCOUNT}:role/${name}`));
    grant("InventoryReadDenyPolicy", ["iam:GetPolicy", "iam:GetPolicyVersion"], [`arn:aws:iam::${ACCOUNT}:policy/IncidentTriageDemoInventoryReadDeny`]);
    grant("InventoryResourcePolicy", ["dynamodb:GetResourcePolicy"], [`arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/IncidentTriageDemoInventory`]);
    grant("OrdinaryManagementHistory", ["cloudtrail:LookupEvents"], ["*"], { StringEquals: { "aws:RequestedRegion": REGION } });
    const runtimeLog = `arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/bedrock-agentcore/runtimes/${RUNTIME_NAME}-*`;
    grant("RuntimeLogGroups", ["logs:CreateLogGroup", "logs:DescribeLogStreams", "logs:PutResourcePolicy"], [runtimeLog]);
    grant("RuntimeLogStreams", ["logs:CreateLogStream", "logs:PutLogEvents"], [`${runtimeLog}:log-stream:*`]);
    grant("RuntimeLogDiscovery", ["logs:DescribeLogGroups"], [`arn:aws:logs:${REGION}:${ACCOUNT}:log-group:*`]);
    grant("NativeTraceExport", ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"], ["*"], { StringEquals: { "aws:RequestedRegion": REGION } });
    grant("RuntimeMetrics", ["cloudwatch:PutMetricData"], ["*"], { StringEquals: { "cloudwatch:namespace": "bedrock-agentcore" } });
    const runtime = new agentcore.CfnRuntime(this, "Runtime", {
      agentRuntimeName: RUNTIME_NAME, roleArn: runtimeRole.roleArn, tags: { Project: "IncidentTriageDemo", Component: "agent" },
      agentRuntimeArtifact: { codeConfiguration: { runtime: "PYTHON_3_13", entryPoint: ["opentelemetry-instrument", "main.py"], code: { s3: {
        bucket: bootstrapValue(publishedRuntimeAssetBucket.valueAsString, runtimeAsset.s3BucketName),
        prefix: bootstrapValue(publishedRuntimeAssetKey.valueAsString, runtimeAsset.s3ObjectKey),
      } } } },
      networkConfiguration: { networkMode: "PUBLIC" }, protocolConfiguration: "HTTP",
      lifecycleConfiguration: { idleRuntimeSessionTimeout: 300, maxLifetime: 600 },
      environmentVariables: {
        AGENT_RUN_TABLE: runs.tableName, AGENT_SOURCE_BUCKET: EVIDENCE_BUCKET, AGENT_SOURCE_PREFIX: "agent-source/",
        AGENT_ALARM_ARN: ALARM_ARN, AGENT_MODEL_ID: MODEL_ID, AGENT_ACCOUNT_ID: ACCOUNT, AGENT_REGION: REGION,
        AGENT_RUNTIME_NAME: RUNTIME_NAME,
        AGENT_CANDIDATE_ID: "faulty",
        AGENT_SOURCE_REVISION: bootstrapValue(publishedRuntimeCodeRevision.valueAsString, revision.valueAsString),
        AGENT_ARTIFACT_SHA256: bootstrapValue(publishedRuntimeArtifactDigest.valueAsString, artifactSha256),
        AGENT_ENDPOINT_NAME: "faulty", AGENT_APP_HTTP_API_ID: apiId.valueAsString,
        AGENT_RESOURCE_SCOPE_JSON: RESOURCE_SCOPE_JSON,
        OTEL_TRACES_SAMPLER: "always_on", OTEL_SERVICE_NAME: RUNTIME_NAME,
        OTEL_PYTHON_DISTRO: "aws_distro", OTEL_PYTHON_CONFIGURATOR: "aws_configurator", OTEL_EXPORTER_OTLP_PROTOCOL: "http/protobuf",
        AGENT_OBSERVABILITY_ENABLED: "true", OTEL_EXPORTER_OTLP_TRACES_ENDPOINT: `https://xray.${REGION}.amazonaws.com/v1/traces`, OTEL_AWS_APPLICATION_SIGNALS_ENABLED: "false",
        OTEL_TRACES_EXPORTER: "otlp", OTEL_LOGS_EXPORTER: "none", OTEL_METRICS_EXPORTER: "none", AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT: "true",
        UNIFIED_TRACES_DESTINATION_ENABLED: "true",
      },
    });
    runtime.node.addDependency(runtimeRole);
    // The named endpoint is publisher-owned after the one-time Phase19
    // cutover.  Keep its stable ARN derivation for adapter/controller
    // bindings, but do not let ordinary CloudFormation releases create,
    // repin, or delete the native endpoint.
    const endpointArns = [
      `${runtime.attrAgentRuntimeArn}/runtime-endpoint/faulty`,
      `${runtime.attrAgentRuntimeArn}/runtime-endpoint/repaired`,
    ];
    const logGroup = new logs.LogGroup(this, "AdapterLogGroup", { logGroupName: `/aws/lambda/${ADAPTER_NAME}`, retention: logs.RetentionDays.TWO_WEEKS, removalPolicy: RemovalPolicy.RETAIN });
    const adapterRole = new iam.Role(this, "AdapterRole", { roleName: "IncidentTriageDemoAlarmAdapterRole", assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"), permissionsBoundary: iam.ManagedPolicy.fromManagedPolicyArn(this, "AdapterBoundary", `arn:aws:iam::${ACCOUNT}:policy/IncidentTriageDemoAlarmAdapterBoundary`) });
    logGroup.grantWrite(adapterRole);
    adapterRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadSelectedPublication", actions: ["dynamodb:GetItem"], resources: [`arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/IncidentTriageDemoControllerRun`], conditions: { "ForAllValues:StringLike": { "dynamodb:LeadingKeys": ["AGENT_SELECTION"] } } }));
    adapterRole.addToPolicy(new iam.PolicyStatement({ sid: "ForwardSelectedRuntime", actions: ["bedrock-agentcore:InvokeAgentRuntime"], resources: [runtime.attrAgentRuntimeArn, ...endpointArns] }));
    const adapter = new lambda.Function(this, "AlarmAdapter", {
      functionName: ADAPTER_NAME, runtime: lambda.Runtime.PYTHON_3_13, architecture: lambda.Architecture.ARM_64,
      code: lambda.Code.fromAsset(adapterZip), handler: "alarm_adapter.handler", role: adapterRole,
      timeout: Duration.seconds(290), memorySize: 256, tracing: lambda.Tracing.ACTIVE, logGroup,
      // The publisher updates these parameters only after native endpoint and
      // adapter readback.  Ordinary Runtime releases carry them forward.
      environment: {
        AGENT_RUNTIME_ARN: runtime.attrAgentRuntimeArn,
        AGENT_SELECTION_TABLE: "IncidentTriageDemoControllerRun",
        AGENT_ALARM_ARN: ALARM_ARN,
      },
    });
    new lambda.EventInvokeConfig(this, "AlarmAdapterRetries", { function: adapter, maxEventAge: Duration.minutes(10), retryAttempts: 2 });
    new lambda.CfnPermission(this, "NativeAlarmPermission", { action: "lambda:InvokeFunction", functionName: adapter.functionArn, principal: "lambda.alarms.cloudwatch.amazonaws.com", sourceAccount: ACCOUNT, sourceArn: ALARM_ARN });
    new CfnOutput(this, "SourceRevision", { value: revision.valueAsString });
    new CfnOutput(this, "RuntimeId", { value: runtime.attrAgentRuntimeId });
    new CfnOutput(this, "RuntimeArn", { value: runtime.attrAgentRuntimeArn });
    new CfnOutput(this, "CloudFormationRuntimeVersion", { value: runtime.attrAgentRuntimeVersion, description: "Initial CloudFormation Runtime version; publisher-owned endpoint version is read back separately." });
    new CfnOutput(this, "FaultyEndpointArn", { value: endpointArns[0] });
    new CfnOutput(this, "EndpointName", { value: "faulty" });
    new CfnOutput(this, "AlarmAdapterArn", { value: adapter.functionArn });
    new CfnOutput(this, "AlarmAdapterCodeSha256", { value: adapterArtifactSha256, description: "SHA-256 of the checked alarm adapter ZIP currently deployed by this stack." });
    new CfnOutput(this, "RunTableName", { value: runs.tableName });
    new CfnOutput(this, "RuntimeAssetObjectKey", { value: bootstrapValue(publishedRuntimeAssetKey.valueAsString, runtimeAsset.s3ObjectKey) });
    new CfnOutput(this, "RuntimeArtifactSha256", { value: bootstrapValue(publishedRuntimeArtifactDigest.valueAsString, artifactSha256) });
    new CfnOutput(this, "PublishedRuntimeVersion", { value: publishedVersion.valueAsString });
    new CfnOutput(this, "PublishedCodeRevision", { value: publishedCodeRevision.valueAsString });
    new CfnOutput(this, "PublishedArtifactSha256", { value: publishedArtifactDigest.valueAsString });
    new CfnOutput(this, "PublishedRuntimeAssetBucket", { value: publishedRuntimeAssetBucket.valueAsString });
    new CfnOutput(this, "PublishedRuntimeAssetKey", { value: publishedRuntimeAssetKey.valueAsString });
    new CfnOutput(this, "PublishedRuntimeCodeRevision", { value: publishedRuntimeCodeRevision.valueAsString });
    new CfnOutput(this, "PublishedRuntimeArtifactSha256", { value: publishedRuntimeArtifactDigest.valueAsString });
    new CfnOutput(this, "PublishedRuntimeBootstrapEnabled", { value: publishedRuntimeBootstrapEnabled.valueAsString });
    new CfnOutput(this, "SourceCapturePrefix", { value: `s3://${EVIDENCE_BUCKET}/agent-source/` });
  }
}
