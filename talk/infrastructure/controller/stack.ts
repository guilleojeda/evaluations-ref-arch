import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { CfnCondition, CfnOutput, CfnParameter, Duration, Fn, RemovalPolicy, Tags, type StackProps } from "aws-cdk-lib";
import * as apigatewayv2 from "aws-cdk-lib/aws-apigatewayv2";
import * as integrations from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as acm from "aws-cdk-lib/aws-certificatemanager";
import { AccessLogField, AccessLogFormat } from "aws-cdk-lib/aws-apigateway";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as route53 from "aws-cdk-lib/aws-route53";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import { DemoStack } from "../src/stacks.js";
import referenceDescriptor from "../../scripts/faulty-reference.json" with { type: "json" };

const ACCOUNT = "027224425948";
const REGION = "us-east-1";
const HTTP_FUNCTION_NAME = "IncidentTriageDemoControllerHttp";
const WORKER_FUNCTION_NAME = "IncidentTriageDemoControllerWorker";
const HTTP_ROLE_NAME = "IncidentTriageDemoControllerHttpRole";
const WORKER_ROLE_NAME = "IncidentTriageDemoControllerWorkerRole";
const HTTP_BOUNDARY_ARN = `arn:aws:iam::${ACCOUNT}:policy/IncidentTriageDemoControllerHttpRuntimeBoundary`;
const WORKER_BOUNDARY_ARN = `arn:aws:iam::${ACCOUNT}:policy/IncidentTriageDemoControllerWorkerRuntimeBoundary`;
const RUN_TABLE_NAME = "IncidentTriageDemoControllerRun";
const HTTP_LOG_GROUP_NAME = `/aws/lambda/${HTTP_FUNCTION_NAME}`;
const WORKER_LOG_GROUP_NAME = `/aws/lambda/${WORKER_FUNCTION_NAME}`;
const GATEWAY_LOG_GROUP_NAME = "/aws/apigateway/IncidentTriageDemoController";
const APP_STACK_NAME = "IncidentTriageDemoApp";
const INVENTORY_FUNCTION_NAME = "IncidentTriageDemoInventory";
const ORDERS_TABLE_NAME = "IncidentTriageDemoOrders";
const INVENTORY_TABLE_NAME = "IncidentTriageDemoInventory";
const PRODUCT_SKU = "demo-widget";
const INVENTORY_ROLE_ARN = `arn:aws:iam::${ACCOUNT}:role/IncidentTriageDemoAppInventoryRole`;
const INVENTORY_DENIED_ROLE_ARN = `arn:aws:iam::${ACCOUNT}:role/IncidentTriageDemoAppInventoryDeniedRole`;
const INVENTORY_READ_DENY_POLICY_ARN = `arn:aws:iam::${ACCOUNT}:policy/IncidentTriageDemoInventoryReadDeny`;
const INVENTORY_VARIANTS_MANIFEST_BUCKET = "cdk-evaltalk-assets-027224425948-us-east-1";
const EVIDENCE_BUCKET_NAME = `incident-triage-demo-evidence-${ACCOUNT}-${REGION}`;
const HISTORICAL_FAULTY_CONFIGURATION_OBJECTS = [
  `arn:aws:s3:::${INVENTORY_VARIANTS_MANIFEST_BUCKET}/agent-reference/7febe979fa1365360983d886f9d1dc78b55d9bde91a6fe7357e5f9fd97d2d7a7.json`,
  `arn:aws:s3:::${INVENTORY_VARIANTS_MANIFEST_BUCKET}/agent-reference/8128392c1e4909fcbceb1f2cee39906c97c86c105b8142c9f7d0a191786a1372.json`,
  `arn:aws:s3:::${INVENTORY_VARIANTS_MANIFEST_BUCKET}/agent-reference/89df126e9bf07a4b19bbd77b6f786e9932fd3d126772bc3f860262766358c5c8.json`,
];
const activeFaultyConfiguration = referenceDescriptor.configuration;
if (activeFaultyConfiguration.bucket !== INVENTORY_VARIANTS_MANIFEST_BUCKET ||
    !/^agent-reference\/[0-9a-f]{64}\.json$/.test(activeFaultyConfiguration.key)) {
  throw new Error("faulty-reference descriptor must identify one exact agent-reference JSON object");
}
const FAULTY_CONFIGURATION_OBJECTS = [
  ...HISTORICAL_FAULTY_CONFIGURATION_OBJECTS,
  `arn:aws:s3:::${activeFaultyConfiguration.bucket}/${activeFaultyConfiguration.key}`,
];
// Qualification stages are immutable under the artifact SHA-256 directory.
// IAM's single-character wildcard keeps that directory depth and the final
// configuration filename fixed while allowing future repaired publications.
// It does not validate hex or prevent a slash; the application authenticates
// the publisher row, key, digest, and numbered Runtime before this read.
const REPAIRED_ARTIFACT_DIGEST_PATTERN = "?".repeat(64);
const REPAIRED_CONFIGURATION_OBJECT = `arn:aws:s3:::${EVIDENCE_BUCKET_NAME}/agent-evaluation/phase20/${REPAIRED_ARTIFACT_DIGEST_PATTERN}/runtime-configuration.json`;
const STAGE_ALARM_NAME = "IncidentTriageDemoAppStage5xx";
const STAGE_ALARM_ARN = `arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:${STAGE_ALARM_NAME}`;
const FRIENDLY_SITE_DOMAIN = "controller.riv2026.guilleojeda.com";
const FRIENDLY_ZONE_ID = "Z02003753BQ2Y0J10MTK1";

export class ControllerStack extends DemoStack {
  constructor(scope: Construct, props: StackProps) {
    super(scope, "controller", props);
    const sourceRevision = new CfnParameter(this, "SourceRevisionInput", { type: "String", minLength: 1, maxLength: 256, description: "Exact checked CI revision used for this controller deployment." });
    sourceRevision.overrideLogicalId("SourceRevision");
    const operatorSecretArn = new CfnParameter(this, "ControllerOperatorSecretArnInput", { type: "String", allowedPattern: `arn:aws:secretsmanager:${REGION}:${ACCOUNT}:secret:incident-triage-demo/controller/operator-digest-[A-Za-z0-9]{6}`, description: "Secrets Manager ARN containing the SHA-256 operator bearer digest." });
    operatorSecretArn.overrideLogicalId("ControllerOperatorSecretArn");
    const appSecretArn = new CfnParameter(this, "ControllerAppSecretArnInput", { type: "String", allowedPattern: `arn:aws:secretsmanager:${REGION}:${ACCOUNT}:secret:incident-triage-demo/controller/app-bearer-[A-Za-z0-9]{6}`, description: "Secrets Manager ARN containing the checkout bearer." });
    appSecretArn.overrideLogicalId("ControllerAppSecretArn");
    const agentRunTable = new CfnParameter(this, "AgentRunTable", { type: "String", default: "IncidentTriageDemoAgentRun", allowedValues: ["IncidentTriageDemoAgentRun"] });
    const agentAlarmArns = new CfnParameter(this, "AgentAlarmArnsInput", { type: "String", default: JSON.stringify([STAGE_ALARM_ARN]), description: "JSON current/retained alarm allowlist, current first." });
    agentAlarmArns.overrideLogicalId("AgentAlarmArns");
    const agentRuntimeArn = new CfnParameter(this, "AgentRuntimeArn", { type: "String", default: "", allowedPattern: "^$|^arn:aws:bedrock-agentcore:us-east-1:027224425948:runtime/IncidentTriageDemoAgent-[A-Za-z0-9]{10}$" });
    const agentEndpointArn = new CfnParameter(this, "AgentEndpointArn", { type: "String", default: "", allowedPattern: "^$|^arn:aws:bedrock-agentcore:us-east-1:027224425948:runtime/IncidentTriageDemoAgent-[A-Za-z0-9]{10}/runtime-endpoint/faulty$", description: "Actual independently deployed faulty endpoint ARN." });
    const agentAdapterArn = new CfnParameter(this, "AgentAlarmAdapterArn", { type: "String", default: "", allowedPattern: "^$|^arn:aws:lambda:us-east-1:027224425948:function:IncidentTriageDemoAlarmAdapter$" });
    const runTable = new dynamodb.Table(this, "RunTable", { tableName: RUN_TABLE_NAME, billingMode: dynamodb.BillingMode.PAY_PER_REQUEST, partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING }, encryption: dynamodb.TableEncryption.AWS_MANAGED, removalPolicy: RemovalPolicy.RETAIN });
    (runTable.node.defaultChild as dynamodb.CfnTable).overrideLogicalId("RunTable");
    const httpLogGroup = new logs.LogGroup(this, "HttpLogGroup", { logGroupName: HTTP_LOG_GROUP_NAME, retention: logs.RetentionDays.TWO_WEEKS, removalPolicy: RemovalPolicy.RETAIN });
    const workerLogGroup = new logs.LogGroup(this, "WorkerLogGroup", { logGroupName: WORKER_LOG_GROUP_NAME, retention: logs.RetentionDays.TWO_WEEKS, removalPolicy: RemovalPolicy.RETAIN });
    const gatewayLogGroup = new logs.LogGroup(this, "GatewayLogGroup", { logGroupName: GATEWAY_LOG_GROUP_NAME, retention: logs.RetentionDays.TWO_WEEKS, removalPolicy: RemovalPolicy.RETAIN });
    const evidenceBucket = new s3.Bucket(this, "EvidenceBucket", {
      bucketName: EVIDENCE_BUCKET_NAME,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      removalPolicy: RemovalPolicy.RETAIN,
      autoDeleteObjects: false,
    });

    const httpRole = new iam.Role(this, "HttpRole", { roleName: HTTP_ROLE_NAME, assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"), permissionsBoundary: iam.ManagedPolicy.fromManagedPolicyArn(this, "HttpBoundary", HTTP_BOUNDARY_ARN), description: "HTTP API role for the Incident Triage controller." });
    httpLogGroup.grantWrite(httpRole);
    // The HTTP handler reads the full controller table, but its journal writes
    // are limited to the ordinary STATE/ACTION/RUN records.  The worker owns
    // the separate AGENT_SELECTION write and publisher rows remain read-only.
    const ordinaryControllerKeys = { "ForAllValues:StringLike": { "dynamodb:LeadingKeys": ["STATE", "ACTION#*", "RUN#*"] } };
    const workerControllerKeys = { "ForAllValues:StringLike": { "dynamodb:LeadingKeys": ["STATE", "ACTION#*", "RUN#*", "AGENT_SELECTION"] } };
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadControllerRunTable", actions: ["dynamodb:GetItem"], resources: [runTable.tableArn] }));
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "WriteControllerJournal", actions: ["dynamodb:PutItem", "dynamodb:UpdateItem"], resources: [runTable.tableArn], conditions: ordinaryControllerKeys }));
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadOperatorSecret", actions: ["secretsmanager:GetSecretValue"], resources: [operatorSecretArn.valueAsString] }));
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadStageAlarm", actions: ["cloudwatch:DescribeAlarms"], resources: [STAGE_ALARM_ARN] }));
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadNativeMetrics", actions: ["cloudwatch:GetMetricData"], resources: ["*"], conditions: { StringEquals: { "aws:RequestedRegion": REGION } } }));
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadAgentInvestigations", actions: ["dynamodb:GetItem", "dynamodb:Query"], resources: [`arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${agentRunTable.valueAsString}`] }));
    const agentConfigured = new CfnCondition(this, "AgentEndpointConfigured", { expression: Fn.conditionNot(Fn.conditionEquals(agentEndpointArn.valueAsString, "")) });
    const repairedEndpointArn = Fn.join("", [agentRuntimeArn.valueAsString, "/runtime-endpoint/repaired"]);
    const configuredEndpointArns = [agentEndpointArn.valueAsString, repairedEndpointArn];
    const agentReadinessPolicy = new iam.CfnPolicy(this, "AgentReadinessPolicy", { policyName: "ReadConfiguredAgentRuntime", roles: [httpRole.roleName], policyDocument: { Version: "2012-10-17", Statement: [
      { Effect: "Allow", Action: "bedrock-agentcore:GetAgentRuntime", Resource: agentRuntimeArn.valueAsString },
      { Effect: "Allow", Action: "bedrock-agentcore:GetAgentRuntimeEndpoint", Resource: [agentRuntimeArn.valueAsString, ...configuredEndpointArns] },
    ] } });
    agentReadinessPolicy.cfnOptions.condition = agentConfigured;
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadAgentConfiguration", actions: ["s3:GetObject", "s3:GetObjectVersion"], resources: [...FAULTY_CONFIGURATION_OBJECTS, REPAIRED_CONFIGURATION_OBJECT] }));
    const workerRole = new iam.Role(this, "WorkerRole", { roleName: WORKER_ROLE_NAME, assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"), permissionsBoundary: iam.ManagedPolicy.fromManagedPolicyArn(this, "WorkerBoundary", WORKER_BOUNDARY_ARN), description: "Action worker role for the Incident Triage controller." });
    workerLogGroup.grantWrite(workerRole);
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadControllerRunTable", actions: ["dynamodb:GetItem"], resources: [runTable.tableArn] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "WriteControllerJournalAndSelection", actions: ["dynamodb:PutItem", "dynamodb:UpdateItem"], resources: [runTable.tableArn], conditions: workerControllerKeys }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ControllerWorkerResetInventorySeed", actions: ["dynamodb:GetItem", "dynamodb:PutItem"], resources: [`arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${INVENTORY_TABLE_NAME}`], conditions: { "ForAllValues:StringEquals": { "dynamodb:LeadingKeys": [PRODUCT_SKU] } } }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ControllerWorkerResetOrdersCleanup", actions: ["dynamodb:Scan", "dynamodb:DeleteItem"], resources: [`arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${ORDERS_TABLE_NAME}`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadCheckoutSecret", actions: ["secretsmanager:GetSecretValue"], resources: [appSecretArn.valueAsString] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadAppRelease", actions: ["cloudformation:DescribeStacks", "cloudformation:ListStackResources"], resources: [`arn:aws:cloudformation:${REGION}:${ACCOUNT}:stack/${APP_STACK_NAME}/*`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadAppFunctionSettings", actions: ["lambda:GetAlias", "lambda:GetFunctionConfiguration", "lambda:GetFunctionConcurrency"], resources: [`arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoCheckout`, `arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoCheckout:*`, `arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoInventory`, `arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoInventory:*`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "RestoreAppFunctionConcurrency", actions: ["lambda:PutFunctionConcurrency", "lambda:DeleteFunctionConcurrency"], resources: [`arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoCheckout`, `arn:aws:lambda:${REGION}:${ACCOUNT}:function:IncidentTriageDemoInventory`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadInventoryPolicy", actions: ["dynamodb:GetResourcePolicy"], resources: [`arn:aws:dynamodb:${REGION}:${ACCOUNT}:table/${INVENTORY_TABLE_NAME}`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadInventoryRoleState", actions: ["iam:GetRole", "iam:ListAttachedRolePolicies"], resources: [INVENTORY_ROLE_ARN, INVENTORY_DENIED_ROLE_ARN] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadInventoryReadDenyPolicy", actions: ["iam:GetPolicy", "iam:GetPolicyVersion"], resources: [INVENTORY_READ_DENY_POLICY_ARN] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "UpdateInventoryLiveAlias", actions: ["lambda:UpdateAlias"], resources: [`arn:aws:lambda:${REGION}:${ACCOUNT}:function:${INVENTORY_FUNCTION_NAME}`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadInventoryVariantsManifest", actions: ["s3:GetObject"], resources: [`arn:aws:s3:::${INVENTORY_VARIANTS_MANIFEST_BUCKET}/releases/app/*/inventory-variants.json`] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadStageAlarm", actions: ["cloudwatch:DescribeAlarms", "cloudwatch:DescribeAlarmHistory"], resources: [STAGE_ALARM_ARN] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "WriteConfigurationCheckpoint", actions: ["s3:PutObject"], resources: [evidenceBucket.arnForObjects("configuration/*")] }));
    workerRole.addToPolicy(new iam.PolicyStatement({ sid: "ReadAgentConfiguration", actions: ["s3:GetObject", "s3:GetObjectVersion"], resources: [...FAULTY_CONFIGURATION_OBJECTS, REPAIRED_CONFIGURATION_OBJECT] }));
    const workerReadinessPolicy = new iam.CfnPolicy(this, "WorkerAgentReadinessPolicy", { policyName: "ReadConfiguredAgentRuntime", roles: [workerRole.roleName], policyDocument: { Version: "2012-10-17", Statement: [
      { Effect: "Allow", Action: "bedrock-agentcore:GetAgentRuntime", Resource: agentRuntimeArn.valueAsString },
      { Effect: "Allow", Action: "bedrock-agentcore:GetAgentRuntimeEndpoint", Resource: [agentRuntimeArn.valueAsString, ...configuredEndpointArns] },
    ] } });
    workerReadinessPolicy.cfnOptions.condition = agentConfigured;

    const backendDirectory = resolve(process.cwd(), ".artifacts/controller/backend");
    for (const artifact of ["index.mjs", "worker.mjs"]) {
      if (!existsSync(resolve(backendDirectory, artifact))) throw new Error(`Controller backend artifact is missing: ${resolve(backendDirectory, artifact)}`);
    }
    const httpRuntime = lambda.Code.fromAsset(backendDirectory, { exclude: ["worker.mjs"] });
    const workerRuntime = lambda.Code.fromAsset(backendDirectory, { exclude: ["index.mjs", "web", "web/**"] });
    const agentVerificationEnvironment = { CONTROLLER_AGENT_RUNTIME_ARN: agentRuntimeArn.valueAsString };
    const worker = new lambda.Function(this, "WorkerFunction", { functionName: WORKER_FUNCTION_NAME, description: "Finite controller action worker.", runtime: lambda.Runtime.NODEJS_24_X, architecture: lambda.Architecture.X86_64, code: workerRuntime, handler: "worker.handler", role: workerRole, timeout: Duration.seconds(90), memorySize: 1024, logGroup: workerLogGroup, environment: { ...agentVerificationEnvironment, CONTROLLER_RUN_TABLE: runTable.tableName, CONTROLLER_APP_SECRET_ARN: appSecretArn.valueAsString, CONTROLLER_SOURCE_REVISION: sourceRevision.valueAsString, CONTROLLER_EVIDENCE_BUCKET: evidenceBucket.bucketName } });
    new lambda.EventInvokeConfig(this, "WorkerInvokeConfig", { function: worker, maxEventAge: Duration.seconds(60), retryAttempts: 0 });
    const http = new lambda.Function(this, "HttpFunction", { functionName: HTTP_FUNCTION_NAME, description: "Authenticated controller API and dashboard.", runtime: lambda.Runtime.NODEJS_24_X, architecture: lambda.Architecture.X86_64, code: httpRuntime, handler: "index.handler", role: httpRole, timeout: Duration.seconds(10), memorySize: 256, logGroup: httpLogGroup, environment: { CONTROLLER_RUN_TABLE: runTable.tableName, CONTROLLER_OPERATOR_SECRET_ARN: operatorSecretArn.valueAsString, CONTROLLER_WORKER_NAME: worker.functionName, CONTROLLER_AGENT_RUN_TABLE: agentRunTable.valueAsString, CONTROLLER_AGENT_ALARM_ARNS: agentAlarmArns.valueAsString, ...agentVerificationEnvironment, CONTROLLER_AGENT_ENDPOINT_NAME: "faulty", CONTROLLER_AGENT_ENDPOINT_ARN: agentEndpointArn.valueAsString, CONTROLLER_AGENT_ALARM_ADAPTER_ARN: agentAdapterArn.valueAsString, CONTROLLER_SOURCE_REVISION: sourceRevision.valueAsString } });
    httpRole.addToPolicy(new iam.PolicyStatement({ sid: "InvokeControllerWorker", actions: ["lambda:InvokeFunction"], resources: [worker.functionArn] }));

    const api = new apigatewayv2.HttpApi(this, "HttpApi", { apiName: "IncidentTriageDemoController", createDefaultStage: false });
    Tags.of(api).add("Name", "IncidentTriageDemoController", { includeResourceTypes: ["AWS::ApiGatewayV2::Api"] });
    const integration = new integrations.HttpLambdaIntegration("HttpIntegration", http, { payloadFormatVersion: apigatewayv2.PayloadFormatVersion.VERSION_2_0 });
    api.addRoutes({ path: "/{proxy+}", methods: [apigatewayv2.HttpMethod.ANY], integration });
    api.addRoutes({ path: "/", methods: [apigatewayv2.HttpMethod.ANY], integration });
    const stage = api.addStage("DefaultStage", { stageName: "$default", autoDeploy: true, accessLogSettings: { destination: new apigatewayv2.LogGroupLogDestination(gatewayLogGroup), format: AccessLogFormat.custom(JSON.stringify({ requestId: AccessLogField.contextRequestId(), routeKey: AccessLogField.contextRouteKey(), status: AccessLogField.contextStatus(), responseLatency: AccessLogField.contextResponseLatency(), integrationLatency: AccessLogField.contextIntegrationLatency(), integrationStatus: AccessLogField.contextIntegrationStatus(), integrationError: AccessLogField.contextIntegrationErrorMessage() })) } });
    // Keep the certificate exact-name and validate it through the delegated
    // Route 53 zone without a lookup or a custom-resource provider.
    const friendlySiteCertificate = new acm.CfnCertificate(this, "FriendlySiteCertificate", {
      domainName: FRIENDLY_SITE_DOMAIN,
      tags: [
        { key: "Project", value: "IncidentTriageDemo" },
        { key: "Component", value: "controller" },
      ],
      validationMethod: "DNS",
      domainValidationOptions: [{
        domainName: FRIENDLY_SITE_DOMAIN,
        hostedZoneId: FRIENDLY_ZONE_ID,
      }],
    });
    const friendlyDomain = new apigatewayv2.CfnDomainName(this, "FriendlyDomain", {
      domainName: FRIENDLY_SITE_DOMAIN,
      domainNameConfigurations: [{
        certificateArn: friendlySiteCertificate.ref,
        endpointType: "REGIONAL",
        ipAddressType: "ipv4",
        securityPolicy: "TLS_1_2",
      }],
    });
    const stageResource = stage.node.defaultChild as apigatewayv2.CfnStage;
    const friendlyMapping = new apigatewayv2.CfnApiMapping(this, "FriendlyDomainMapping", {
      apiId: api.apiId,
      domainName: friendlyDomain.ref,
      stage: stageResource.stageName,
    });
    friendlyMapping.addResourceDependency(stageResource);
    friendlyMapping.addResourceDependency(friendlyDomain);
    new route53.CfnRecordSet(this, "FriendlySiteAliasA", {
      hostedZoneId: FRIENDLY_ZONE_ID,
      name: FRIENDLY_SITE_DOMAIN,
      type: "A",
      aliasTarget: {
        dnsName: friendlyDomain.attrRegionalDomainName,
        hostedZoneId: friendlyDomain.attrRegionalHostedZoneId,
        evaluateTargetHealth: false,
      },
    });

    new CfnOutput(this, "AgentAlarmArns", { value: agentAlarmArns.valueAsString });
    new CfnOutput(this, "SourceRevision", { value: sourceRevision.valueAsString });
    new CfnOutput(this, "SiteUrl", { value: api.apiEndpoint });
    new CfnOutput(this, "FriendlySiteUrl", { value: `https://${FRIENDLY_SITE_DOMAIN}` });
    new CfnOutput(this, "ApiId", { value: api.httpApiId });
    new CfnOutput(this, "HttpFunctionName", { value: http.functionName });
    new CfnOutput(this, "WorkerFunctionName", { value: worker.functionName });
    new CfnOutput(this, "RunTableName", { value: runTable.tableName });
    new CfnOutput(this, "HttpLogGroupName", { value: httpLogGroup.logGroupName });
    new CfnOutput(this, "WorkerLogGroupName", { value: workerLogGroup.logGroupName });
    new CfnOutput(this, "GatewayLogGroupName", { value: gatewayLogGroup.logGroupName });
    new CfnOutput(this, "EvidenceBucketName", { value: evidenceBucket.bucketName });
  }
}
