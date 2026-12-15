#!/usr/bin/env python3
"""Read-only AWS boundary for the portable hosted presenter.

The presenter owns the controller's state-changing operations.  This module
only discovers the HTTPS origins, reads the two presenter credentials into
memory, and verifies the existing hosted baseline.  Every AWS call below is a
``describe``, ``get`` or ``scan`` operation; no reset, selection, deployment,
publish, invoke, or checkout path is exposed here.

The default resource names are deliberately the deployed demo names.  A
caller may supply a boto3 Session (which is useful for tests), but a normal
checkout should use ``AwsReadOnlyBoundary(profile=...)`` so boto3's normal
profile/credential chain remains authoritative.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import math
import re
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit


ACCOUNT_ID = "027224425948"
REGION = "us-east-1"
MODEL_ID = "us.anthropic.claude-opus-5-5"
DEFAULT_TABLE = "IncidentTriageDemoControllerRun"
DEFAULT_AGENT_TABLE = "IncidentTriageDemoAgentRun"
DEFAULT_ALARM_NAME = "IncidentTriageDemoAppStage5xx"
DEFAULT_RUNTIME_ARN = (
    "arn:aws:bedrock-agentcore:us-east-1:027224425948:"
    "runtime/IncidentTriageDemoAgent-7VWTOWDIs4"
)
STACK_NAMES = {
    "app": "IncidentTriageDemoApp",
    "controller": "IncidentTriageDemoController",
    "agent": "IncidentTriageDemoAgent",
}
FRIENDLY_ORIGINS = {
    "app": "store.riv2026.guilleojeda.com",
    "controller": "controller.riv2026.guilleojeda.com",
}
APP_BEARER_SECRET = "incident-triage-demo/controller/app-bearer"
CONTROLLER_BEARER_PARAMETER = "/incident-triage-demo/presenter/controller-operator-bearer"
MAX_CONFIGURATION_BYTES = 64_000
MAX_ORDER_ROWS = 10_000
HEX64 = re.compile(r"^[0-9a-f]{64}$", re.I)
HEX40 = re.compile(r"^[0-9a-f]{40}$", re.I)
RUNTIME_ARN = re.compile(
    r"^arn:aws:bedrock-agentcore:(?P<region>[a-z0-9-]+):(?P<account>\d{12}):"
    r"runtime/(?P<id>[A-Za-z0-9_-]+)$"
)
ENDPOINT_ARN = re.compile(
    r"^arn:aws:bedrock-agentcore:(?P<region>[a-z0-9-]+):(?P<account>\d{12}):"
    r"runtime/(?P<id>[A-Za-z0-9_-]+)/runtime-endpoint/(?P<name>[A-Za-z0-9_-]+)$"
)


class HostedAwsError(RuntimeError):
    """A fail-closed read-only hosted verification error."""


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise HostedAwsError(f"{label} is not an object")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HostedAwsError(f"{label} is missing")
    return value.strip()


def _int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HostedAwsError(f"{label} is not an integer")
    return value


def _timestamp(value: Any, label: str) -> str:
    """Require a real timezone-bearing timestamp and retain the source text."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise HostedAwsError(f"{label} has no timezone")
        return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    text = _text(value, label)
    normalized = text.replace("Z", "+00:00")
    if re.search(r"[+-]\d{4}$", normalized):
        normalized = normalized[:-5] + normalized[-5:-2] + ":" + normalized[-2:]
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError as error:
        raise HostedAwsError(f"{label} is not an ISO timestamp") from error
    if parsed.tzinfo is None:
        raise HostedAwsError(f"{label} has no timezone")
    return text


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _ddb_value(value: Any) -> Any:
    """Decode DynamoDB AttributeValue maps without importing a second SDK."""
    if not isinstance(value, Mapping) or len(value) != 1:
        return value
    key, payload = next(iter(value.items()))
    if key == "S":
        return payload
    if key == "N":
        try:
            return int(str(payload)) if re.fullmatch(r"-?\d+", str(payload)) else float(payload)
        except (TypeError, ValueError):
            return payload
    if key == "BOOL":
        return bool(payload)
    if key == "NULL":
        return None
    if key == "M" and isinstance(payload, Mapping):
        return {str(name): _ddb_value(item) for name, item in payload.items()}
    if key == "L" and isinstance(payload, list):
        return [_ddb_value(item) for item in payload]
    if key in {"SS", "NS", "BS"} and isinstance(payload, list):
        return list(payload)
    if key == "B":
        return payload
    return value


def _ddb_item(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    # boto3 low-level clients return AttributeValues, while a resource/table
    # fake may return already-unmarshalled values.  Detect the former by the
    # one-key type marker shape.
    return {str(key): _ddb_value(item) for key, item in value.items()}


def scrub(value: Any, depth: int = 0) -> Any:
    """Bound and redact values before a presenter receipt can persist them."""
    if depth > 10:
        return "<depth limit>"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if re.search(r"authorization|bearer|credential|password|secret|token|access.?key|private.?key|cookie", name, re.I):
                result[name] = "<redacted>"
            else:
                result[name] = scrub(item, depth + 1)
        return result
    if isinstance(value, list):
        return [scrub(item, depth + 1) for item in value[:256]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value if not isinstance(value, str) else value[:8192]
    return str(value)[:8192]


def credential_from_value(value: Any, source: str) -> str:
    """Parse the known single-value secret formats without exposing the value."""
    if isinstance(value, Mapping):
        for key in ("bearer", "token", "value", "password"):
            if isinstance(value.get(key), str):
                value = value[key]
                break
    if isinstance(value, str):
        candidate = value.strip()
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, Mapping):
            for key in ("bearer", "token", "value", "password"):
                if isinstance(parsed.get(key), str):
                    candidate = parsed[key].strip()
                    break
        if candidate and not any(char.isspace() for char in candidate):
            return candidate
    raise HostedAwsError(f"AWS presenter credential from {source} has an unexpected shape")


def _secret_value(client: Any, identifier: str) -> str:
    try:
        response = client.get_secret_value(SecretId=identifier, VersionStage="AWSCURRENT")
    except Exception as error:
        raise HostedAwsError("presenter app credential could not be read") from error
    value = response.get("SecretString")
    if value is None and response.get("SecretBinary") is not None:
        value = response.get("SecretBinary")
    return credential_from_value(value, "Secrets Manager")


def _parameter_value(client: Any, identifier: str) -> str:
    try:
        response = client.get_parameter(Name=identifier, WithDecryption=True)
    except Exception as error:
        raise HostedAwsError("presenter controller credential could not be read") from error
    value = _mapping(response.get("Parameter"), "SSM parameter")
    return credential_from_value(value.get("Value"), "SSM Parameter Store")


@dataclass(frozen=True)
class AwsBoundaryConfig:
    profile: str | None = None
    region: str = REGION
    account: str = ACCOUNT_ID
    app_stack: str = STACK_NAMES["app"]
    controller_stack: str = STACK_NAMES["controller"]
    agent_stack: str = STACK_NAMES["agent"]
    controller_table: str = DEFAULT_TABLE
    agent_table: str = DEFAULT_AGENT_TABLE
    app_bearer_secret: str = APP_BEARER_SECRET
    controller_bearer_parameter: str = CONTROLLER_BEARER_PARAMETER
    runtime_arn: str | None = DEFAULT_RUNTIME_ARN
    max_orders: int = MAX_ORDER_ROWS
    alarm_name: str = DEFAULT_ALARM_NAME


def _load_boto3() -> Any:
    try:
        import boto3  # type: ignore
    except ImportError as error:
        raise HostedAwsError("boto3 is required; run through the locked ref-arch environment") from error
    return boto3


class AwsReadOnlyBoundary:
    """Scoped read-only AWS facade used by the presenter session owner."""

    def __init__(self, config: AwsBoundaryConfig | None = None, *, profile: str | None = None, region: str | None = None, session: Any | None = None):
        base = config or AwsBoundaryConfig()
        if profile is not None or region is not None:
            base = AwsBoundaryConfig(**{**base.__dict__, "profile": profile if profile is not None else base.profile, "region": region or base.region})
        if base.region != REGION or base.account != ACCOUNT_ID:
            raise HostedAwsError(f"unsupported AWS target {base.account}/{base.region}; expected {ACCOUNT_ID}/{REGION}")
        self.config = base
        if session is None:
            session = _load_boto3().Session(profile_name=base.profile, region_name=base.region)
        self.session = session
        self._clients: dict[str, Any] = {}

    def client(self, service: str) -> Any:
        if service not in self._clients:
            try:
                self._clients[service] = self.session.client(service, region_name=self.config.region)
            except Exception as error:
                raise HostedAwsError(f"AWS {service} read client is unavailable") from error
        return self._clients[service]

    def caller(self) -> dict[str, Any]:
        try:
            value = dict(self.client("sts").get_caller_identity())
        except Exception as error:
            raise HostedAwsError("AWS caller identity could not be read") from error
        if value.get("Account") != self.config.account:
            raise HostedAwsError("AWS caller identity is from the wrong account")
        return scrub({"Account": value.get("Account"), "Arn": value.get("Arn"), "UserId": value.get("UserId")})

    def stack(self, name: str) -> dict[str, Any]:
        if name not in {self.config.app_stack, self.config.controller_stack, self.config.agent_stack}:
            raise HostedAwsError("CloudFormation stack is outside the talk target")
        try:
            response = self.client("cloudformation").describe_stacks(StackName=name)
        except Exception as error:
            raise HostedAwsError(f"CloudFormation {name} could not be read") from error
        stacks = response.get("Stacks")
        if not isinstance(stacks, list) or len(stacks) != 1:
            raise HostedAwsError(f"CloudFormation {name} returned an unexpected stack count")
        row = _mapping(stacks[0], f"CloudFormation {name}")
        if row.get("StackStatus") not in {"CREATE_COMPLETE", "UPDATE_COMPLETE"}:
            raise HostedAwsError(f"CloudFormation {name} is not stable")
        stack_id = _text(row.get("StackId"), f"CloudFormation {name} StackId")
        if not re.match(rf"^arn:aws:cloudformation:{re.escape(self.config.region)}:{self.config.account}:stack/{re.escape(name)}/", stack_id):
            raise HostedAwsError(f"CloudFormation {name} is from the wrong account or region")
        outputs = row.get("Outputs", [])
        if not isinstance(outputs, list):
            raise HostedAwsError(f"CloudFormation {name} outputs are malformed")
        output_map = {str(item.get("OutputKey")): item.get("OutputValue") for item in outputs if isinstance(item, Mapping) and item.get("OutputKey")}
        params = {str(item.get("ParameterKey")): item.get("ParameterValue") for item in row.get("Parameters", []) if isinstance(item, Mapping) and item.get("ParameterKey")}
        return scrub({"name": name, "status": row.get("StackStatus"), "stackId": stack_id, "sourceRevision": output_map.get("SourceRevision"), "outputs": output_map, "parameters": params})

    @staticmethod
    def _origin(value: Any, label: str, *, component: str, expected_site: bool = False) -> str:
        origin = _text(value, label).rstrip("/")
        parsed = urlsplit(origin)
        try:
            port = parsed.port
        except ValueError as error:
            raise HostedAwsError(f"{label} has an invalid port") from error
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host or port is not None or parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise HostedAwsError(f"{label} must be an HTTPS origin without a path or credential")
        friendly = FRIENDLY_ORIGINS[component]
        if host == friendly or re.fullmatch(r"[a-z0-9][a-z0-9-]*\.execute-api\.us-east-1\.amazonaws\.com", host) or (component == "app" and re.fullmatch(r"[a-z0-9][a-z0-9-]*\.cloudfront\.net", host)):
            return f"https://{parsed.netloc}"
        raise HostedAwsError(f"{label} authority is not an approved hosted domain")

    def origins(self, stacks: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
        values = stacks or {"app": self.stack(self.config.app_stack), "controller": self.stack(self.config.controller_stack)}
        result: dict[str, Any] = {}
        for component in ("app", "controller"):
            row = _mapping(values.get(component), f"{component} stack")
            outputs = _mapping(row.get("outputs"), f"{component} stack outputs")
            site = self._origin(outputs.get("SiteUrl"), f"{component} SiteUrl", component=component)
            friendly = outputs.get("FriendlySiteUrl")
            friendly_origin = self._origin(friendly, f"{component} FriendlySiteUrl", component=component) if friendly is not None else None
            api = outputs.get("ApiUrl")
            api_origin = self._origin(api, f"{component} ApiUrl", component=component) if api is not None else None
            result[component] = {"preferred": friendly_origin or site, "friendly": friendly_origin, "site": site, "api": api_origin, "source": "FriendlySiteUrl" if friendly_origin else "SiteUrl"}
        return result

    def credentials(self) -> dict[str, str]:
        """Read the known app Secret and operator SSM value into memory only."""
        return {
            "app": _secret_value(self.client("secretsmanager"), self.config.app_bearer_secret),
            "controller": _parameter_value(self.client("ssm"), self.config.controller_bearer_parameter),
        }

    def transports(self, *, timeout: float = 20.0) -> tuple[Any, Any]:
        """Build controller/app HTTP transports without persisting credentials."""
        try:
            from .hosted_prepare import HttpTransport
        except ImportError:
            from hosted_prepare import HttpTransport
        origins = self.origins()
        credentials = self.credentials()
        return (
            HttpTransport(origins["controller"]["preferred"], credentials["controller"], timeout=timeout),
            HttpTransport(origins["app"]["preferred"], credentials["app"], timeout=timeout),
        )

    def _publication(self, candidate: str) -> dict[str, Any]:
        if candidate not in {"faulty", "repaired"}:
            raise HostedAwsError("Agent publication candidate is not allowed")
        try:
            response = self.client("dynamodb").get_item(TableName=self.config.controller_table, Key={"pk": {"S": f"AGENT_PUBLICATION#{candidate}"}}, ConsistentRead=True)
        except Exception as error:
            raise HostedAwsError(f"publisher-owned {candidate} publication could not be read") from error
        row = _ddb_item(response.get("Item"))
        if row.get("pk") != f"AGENT_PUBLICATION#{candidate}" or row.get("candidateId") != candidate:
            raise HostedAwsError(f"publisher-owned {candidate} publication identity is invalid")
        expected_status = "reference" if candidate == "faulty" else "published"
        if row.get("status") != expected_status or row.get("endpointName") != candidate:
            raise HostedAwsError(f"publisher-owned {candidate} publication status or endpoint is invalid")
        runtime_arn = _text(row.get("runtimeArn"), f"{candidate} runtimeArn")
        endpoint_arn = _text(row.get("endpointArn"), f"{candidate} endpointArn")
        runtime = RUNTIME_ARN.fullmatch(runtime_arn)
        endpoint = ENDPOINT_ARN.fullmatch(endpoint_arn)
        if not runtime or not endpoint or runtime.group("account") != self.config.account or runtime.group("region") != self.config.region or endpoint.group("account") != self.config.account or endpoint.group("region") != self.config.region or endpoint.group("id") != runtime.group("id") or endpoint.group("name") != candidate:
            raise HostedAwsError(f"{candidate} publication ARN identity is invalid")
        if self.config.runtime_arn and runtime_arn != self.config.runtime_arn:
            raise HostedAwsError(f"{candidate} publication differs from the fixed Runtime")
        version = _text(row.get("runtimeVersion"), f"{candidate} runtimeVersion")
        if not re.fullmatch(r"[1-9]\d*", version):
            raise HostedAwsError(f"{candidate} runtimeVersion is invalid")
        for key, pattern in (("artifactSha256", HEX64), ("configurationSha256", HEX64), ("sourceSha256", HEX64), ("promptSha256", HEX64), ("sourceRevision", HEX40), ("adapterCodeSha256", HEX64)):
            if not pattern.fullmatch(_text(row.get(key), f"{candidate} {key}")):
                raise HostedAwsError(f"{candidate} {key} is invalid")
        if _text(row.get("modelId"), f"{candidate} modelId") != MODEL_ID:
            raise HostedAwsError(f"{candidate} is not pinned to the Opus model")
        for key in ("alarmArn", "adapterArn", "artifactVersionId"):
            _text(row.get(key), f"{candidate} {key}")
        if candidate == "faulty" and not HEX64.fullmatch(_text(row.get("sourceManifestSha256"), "faulty sourceManifestSha256")):
            raise HostedAwsError("faulty publication has no valid source manifest")
        if candidate == "repaired":
            for key in ("caseSetSha256", "reportIdentitiesSha256", "experimentId", "reviewEnvironment", "reviewRunId", "reviewManifestSha256", "reviewer"):
                _text(row.get(key), f"repaired {key}")
            if row.get("reviewEnvironment") != "repaired-publication" or not HEX64.fullmatch(row["reviewManifestSha256"]):
                raise HostedAwsError("repaired publication lacks its protected review identity")
        return scrub(dict(row))

    def publications(self) -> dict[str, dict[str, Any]]:
        """Read both publisher-owned records and verify their immutable identity."""
        return {candidate: self._publication(candidate) for candidate in ("faulty", "repaired")}

    @staticmethod
    def _runtime_identity(runtime_arn: str) -> tuple[str, str, str]:
        match = RUNTIME_ARN.fullmatch(runtime_arn)
        if not match:
            raise HostedAwsError("Runtime ARN is malformed")
        return match.group("region"), match.group("account"), match.group("id")

    def _get_runtime_endpoint(self, publication: Mapping[str, Any]) -> dict[str, Any]:
        _, _, runtime_id = self._runtime_identity(_text(publication.get("runtimeArn"), "runtimeArn"))
        candidate = _text(publication.get("candidateId"), "candidateId")
        try:
            endpoint = dict(self.client("bedrock-agentcore-control").get_agent_runtime_endpoint(agentRuntimeId=runtime_id, endpointName=candidate))
        except Exception as error:
            raise HostedAwsError(f"{candidate} native Runtime endpoint could not be read") from error
        if endpoint.get("agentRuntimeArn") != publication.get("runtimeArn") or endpoint.get("agentRuntimeEndpointArn") != publication.get("endpointArn") or endpoint.get("name", endpoint.get("id")) != candidate or endpoint.get("status") != "READY" or str(endpoint.get("liveVersion")) != str(publication.get("runtimeVersion")) or (endpoint.get("targetVersion") is not None and str(endpoint.get("targetVersion")) != str(endpoint.get("liveVersion"))):
            raise HostedAwsError(f"{candidate} native endpoint is not READY on its published version")
        return scrub(endpoint)

    @staticmethod
    def _approved_configuration(value: Any) -> dict[str, Any]:
        source = _mapping(value, "Runtime configuration")
        config = source.get("runtimeConfiguration") if isinstance(source.get("runtimeConfiguration"), Mapping) else source
        config = _mapping(config, "Runtime configuration")
        names = ("agentRuntimeArtifact", "environmentVariables", "lifecycleConfiguration", "metadataConfiguration", "networkConfiguration", "protocolConfiguration", "roleArn")
        if any(name not in config for name in names):
            raise HostedAwsError("Runtime configuration omits an approved member")
        return {name: config[name] for name in names}

    @staticmethod
    def _normalize_runtime_artifact(value: Mapping[str, Any], native: Mapping[str, Any]) -> dict[str, Any]:
        configured = json.loads(json.dumps(value))
        try:
            configured["agentRuntimeArtifact"]["codeConfiguration"]["code"]["s3"] = json.loads(json.dumps(native["agentRuntimeArtifact"]["codeConfiguration"]["code"]["s3"]))
        except (KeyError, TypeError, json.JSONDecodeError) as error:
            raise HostedAwsError("Runtime serving artifact is malformed") from error
        return configured

    def _get_runtime(self, publication: Mapping[str, Any]) -> dict[str, Any]:
        runtime_arn = _text(publication.get("runtimeArn"), "runtimeArn")
        _, _, runtime_id = self._runtime_identity(runtime_arn)
        candidate = _text(publication.get("candidateId"), "candidateId")
        version = _text(publication.get("runtimeVersion"), "runtimeVersion")
        try:
            runtime = dict(self.client("bedrock-agentcore-control").get_agent_runtime(agentRuntimeId=runtime_id, agentRuntimeVersion=version))
        except Exception as error:
            raise HostedAwsError(f"{candidate} native Runtime could not be read") from error
        if runtime.get("agentRuntimeArn") != runtime_arn or str(runtime.get("agentRuntimeVersion")) != version or runtime.get("status") != "READY":
            raise HostedAwsError(f"{candidate} native Runtime is not READY on its published version")
        expected_env = {"AGENT_CANDIDATE_ID": candidate, "AGENT_ENDPOINT_NAME": candidate, "AGENT_ARTIFACT_SHA256": publication.get("artifactSha256"), "AGENT_SOURCE_REVISION": publication.get("sourceRevision"), "AGENT_MODEL_ID": MODEL_ID, "AGENT_ALARM_ARN": publication.get("alarmArn")}
        env = _mapping(runtime.get("environmentVariables"), f"{candidate} Runtime environment")
        for key, expected in expected_env.items():
            if env.get(key) != expected:
                raise HostedAwsError(f"{candidate} Runtime environment {key} differs from its publication")
        artifact = _mapping(_mapping(runtime.get("agentRuntimeArtifact"), "Runtime artifact").get("codeConfiguration"), "Runtime code configuration")
        code = _mapping(artifact.get("code"), "Runtime code")
        serving = _mapping(code.get("s3"), "Runtime serving locator")
        expected_bucket = f"cdk-evaltalk-assets-{self.config.account}-{self.config.region}"
        expected_key = f"agent-reference/{publication['artifactSha256']}.zip" if candidate == "faulty" else f"agent-qualified/{publication['artifactSha256']}.zip"
        if serving.get("bucket") != expected_bucket or serving.get("prefix", serving.get("key")) != expected_key or serving.get("versionId") != publication.get("artifactVersionId"):
            raise HostedAwsError(f"{candidate} Runtime is not serving the published immutable artifact")
        config_bucket = expected_bucket if candidate == "faulty" else f"incident-triage-demo-evidence-{self.config.account}-{self.config.region}"
        config_key = f"agent-reference/{publication['configurationSha256']}.json" if candidate == "faulty" else f"agent-evaluation/phase20/{publication['artifactSha256']}/runtime-configuration.json"
        kwargs: dict[str, Any] = {"Bucket": config_bucket, "Key": config_key, "Range": f"bytes=0-{MAX_CONFIGURATION_BYTES}"}
        if candidate == "faulty":
            kwargs["VersionId"] = publication.get("configurationVersionId")
        try:
            obj = self.client("s3").get_object(**kwargs)
            body = obj.get("Body")
            raw = body.read(MAX_CONFIGURATION_BYTES + 1) if body is not None else b""
        except Exception as error:
            raise HostedAwsError(f"{candidate} Runtime configuration could not be read") from error
        if len(raw) > MAX_CONFIGURATION_BYTES:
            raise HostedAwsError(f"{candidate} Runtime configuration exceeds the bounded read limit")
        if _sha256(raw) != str(publication.get("configurationSha256", "")).lower():
            raise HostedAwsError(f"{candidate} Runtime configuration digest differs from its publication")
        if candidate == "faulty" and obj.get("VersionId") != publication.get("configurationVersionId"):
            raise HostedAwsError("faulty Runtime configuration VersionId changed during readback")
        try:
            configured = self._approved_configuration(json.loads(raw.decode("utf-8")))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise HostedAwsError(f"{candidate} Runtime configuration is not valid JSON") from error
        actual = self._approved_configuration(runtime)
        if self._normalize_runtime_artifact(configured, runtime) != actual:
            raise HostedAwsError(f"{candidate} Runtime configuration differs from native readback")
        runtime_summary = {
            key: runtime.get(key)
            for key in ("agentRuntimeArn", "agentRuntimeId", "agentRuntimeVersion", "status", "roleArn", "createdAt", "lastUpdatedAt")
            if key in runtime
        }
        runtime_summary["environment"] = {key: env.get(key) for key in expected_env}
        runtime_summary["serving"] = {key: serving.get(key) for key in ("bucket", "prefix", "key", "versionId") if key in serving}
        configuration_summary = {
            "members": ["agentRuntimeArtifact", "environmentVariables", "lifecycleConfiguration", "metadataConfiguration", "networkConfiguration", "protocolConfiguration", "roleArn"],
            "environment": {key: env.get(key) for key in expected_env},
            "roleArn": configured.get("roleArn"),
        }
        return scrub({"runtime": runtime_summary, "configuration": configuration_summary, "configurationSha256": _sha256(raw), "configurationVersionId": obj.get("VersionId")})

    def native_publications(self) -> dict[str, Any]:
        """Fresh DDB + native endpoint + numbered Runtime/configuration proof."""
        result: dict[str, Any] = {"observedAt": _now(), "readOnly": True, "account": self.config.account, "region": self.config.region, "candidates": {}}
        for candidate, publication in self.publications().items():
            result["candidates"][candidate] = {"publication": publication, "endpoint": self._get_runtime_endpoint(publication), "runtime": self._get_runtime(publication)}
        return scrub(result)

    def archived_faulty_binding(self, publication: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Read the immutable source-manifest witness for the faulty reference."""
        publication = publication or self._publication("faulty")
        bucket = f"cdk-evaltalk-assets-{self.config.account}-{self.config.region}"
        key = f"agent-reference/{publication['sourceManifestSha256']}.json"
        try:
            obj = self.client("s3").get_object(
                Bucket=bucket,
                Key=key,
                VersionId=publication.get("sourceManifestVersionId"),
            )
            raw = obj["Body"].read(256_001)
        except Exception as error:
            raise HostedAwsError("archived faulty source manifest could not be read") from error
        if len(raw) > 256_000 or _sha256(raw) != publication.get("sourceManifestSha256") or obj.get("VersionId") != publication.get("sourceManifestVersionId"):
            raise HostedAwsError("archived faulty source manifest identity differs from its publication")
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise HostedAwsError("archived faulty source manifest is not valid JSON") from error
        return scrub({"candidateId": "faulty", "bucket": bucket, "key": key, "versionId": obj.get("VersionId"), "sha256": _sha256(raw), "manifest": manifest})

    def evaluator(self, publication: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        """Read the pinned evaluator when a repaired publication identifies one."""
        publication = publication or self._publication("repaired")
        evaluator_id = None
        receipt_read = self.repaired_receipt(publication, include_objects=False)
        receipt = receipt_read.get("receipt") if isinstance(receipt_read, Mapping) else None
        evaluator = receipt.get("evaluator") if isinstance(receipt, Mapping) else None
        descriptor = evaluator.get("descriptor") if isinstance(evaluator, Mapping) else None
        if isinstance(descriptor, Mapping):
            evaluator_id = descriptor.get("evaluatorId")
            if not evaluator_id and isinstance(descriptor.get("configuration"), Mapping):
                evaluator_id = descriptor["configuration"].get("evaluatorId")
        if not isinstance(evaluator_id, str) or not evaluator_id:
            return None
        try:
            value = dict(self.client("bedrock-agentcore-control").get_evaluator(evaluatorId=evaluator_id, includedData="ALL_DATA"))
        except Exception as error:
            raise HostedAwsError("pinned evaluator could not be read") from error
        if value.get("status") != "ACTIVE":
            raise HostedAwsError("pinned evaluator is not ACTIVE")
        config = json.dumps(value.get("evaluatorConfig"), sort_keys=True)
        if MODEL_ID not in config:
            raise HostedAwsError("pinned evaluator is not using the Opus judge")
        return scrub(value)

    def _s3_json(self, bucket: str, key: str, *, max_bytes: int = 2_000_000) -> tuple[dict[str, Any], bytes]:
        try:
            obj = self.client("s3").get_object(Bucket=bucket, Key=key)
            raw = obj["Body"].read(max_bytes + 1)
        except Exception as error:
            raise HostedAwsError("protected qualification object could not be read") from error
        if len(raw) > max_bytes:
            raise HostedAwsError("protected qualification object exceeds the bounded read limit")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise HostedAwsError("protected qualification object is not valid JSON") from error
        return dict(_mapping(value, "protected qualification object")), raw

    def _list_keys(self, bucket: str, prefix: str) -> list[str]:
        keys: list[str] = []
        token: dict[str, Any] = {}
        while True:
            try:
                response = self.client("s3").list_objects_v2(Bucket=bucket, Prefix=prefix, **token)
            except Exception as error:
                raise HostedAwsError("protected qualification index could not be listed") from error
            rows = response.get("Contents", [])
            if isinstance(rows, list):
                keys.extend(str(row["Key"]) for row in rows if isinstance(row, Mapping) and isinstance(row.get("Key"), str))
            if not response.get("IsTruncated"):
                return keys
            continuation = response.get("NextContinuationToken")
            if not continuation:
                raise HostedAwsError("protected qualification index pagination is malformed")
            token = {"ContinuationToken": continuation}

    def repaired_receipt(self, publication: Mapping[str, Any] | None = None, *, include_objects: bool = True) -> dict[str, Any]:
        """Read the existing protected repaired receipt and canonical manifest."""
        publication = publication or self._publication("repaired")
        bucket = f"incident-triage-demo-evidence-{self.config.account}-{self.config.region}"
        prefix = f"agent-evaluation/phase20/{publication['artifactSha256']}/{publication['reviewer']}/{publication['reviewRunId']}/"
        matches = [key for key in self._list_keys(bucket, prefix) if key.endswith(f"/{publication['reviewManifestSha256']}/qualification.json")]
        if len(matches) != 1:
            raise HostedAwsError(f"expected one protected repaired receipt, found {len(matches)}")
        receipt_key = matches[0]
        receipt, receipt_raw = self._s3_json(bucket, receipt_key)
        if receipt.get("status") not in {"review_required", "eligible"} or receipt.get("candidateId") != "repaired" or receipt.get("modelId") != MODEL_ID or receipt.get("reviewManifestSha256") != publication.get("reviewManifestSha256"):
            raise HostedAwsError("protected repaired receipt does not match the publication")
        private_review = _mapping(receipt.get("privateReview"), "protected receipt privateReview")
        locator = _mapping(private_review.get("s3"), "protected receipt S3 locator")
        manifest_key = _text(locator.get("manifestKey"), "protected receipt manifestKey")
        if locator.get("bucket") != bucket or locator.get("qualificationKey") != receipt_key or locator.get("prefix") != receipt_key[: -len("/qualification.json")]:
            raise HostedAwsError("protected receipt locator is inconsistent")
        result: dict[str, Any] = {"bucket": bucket, "receiptKey": receipt_key, "receiptSha256": _sha256(receipt_raw), "manifestKey": manifest_key, "manifestSha256": publication.get("reviewManifestSha256"), "receipt": receipt}
        if include_objects:
            manifest, manifest_raw = self._s3_json(bucket, manifest_key)
            # This is the same identity projection used by
            # ref-arch/qualify-repaired.py's verify-manifest command.  Keep
            # the projection here so the live read remains independent of a
            # subprocess, but do not invent a second manifest format.
            identity = {key: manifest.get(key) for key in (
                "schemaVersion", "candidateId", "artifactSha256", "promptFileSha256",
                "packageManifest", "suiteSha256", "caseIdentities", "evaluatorSha256",
                "experimentId", "reportIdentities", "runtimeConfigurationSha256",
                "sourceOrigin", "runtimeOrigin", "runtime", "tooling", "snapshot",
                "canonicalRecordSha256", "showExperimentSha256", "policy", "github",
                "contentFiles",
            )}
            if _sha256_json(identity) != publication.get("reviewManifestSha256"):
                raise HostedAwsError("protected review manifest digest differs from its publication")
            result["manifest"] = manifest
            result["manifestBytesSha256"] = _sha256(manifest_raw)
        return scrub(result)

    def native_baseline(self, *, allow_unhealthy: bool = False) -> dict[str, Any]:
        """Fresh app/controller baseline using only bounded native reads."""
        caller = self.caller()
        app = self.stack(self.config.app_stack)
        controller = self.stack(self.config.controller_stack)
        agent = self.stack(self.config.agent_stack)
        app_outputs = _mapping(app["outputs"], "app stack outputs")
        controller_outputs = _mapping(controller["outputs"], "controller stack outputs")
        origins = self.origins({"app": app, "controller": controller})
        inventory_name = _text(app_outputs.get("InventoryFunctionName"), "InventoryFunctionName")
        checkout_name = _text(app_outputs.get("CheckoutFunctionName"), "CheckoutFunctionName")
        inventory_table = _text(app_outputs.get("InventoryTableName"), "InventoryTableName")
        orders_table = _text(app_outputs.get("OrdersTableName"), "OrdersTableName")
        sku = _text(app_outputs.get("ProductSku"), "ProductSku")
        alarm_name = _text(app_outputs.get("StageAlarmName"), "StageAlarmName")
        inventory_alias = self.client("lambda").get_alias(FunctionName=inventory_name, Name="live")
        checkout_alias = self.client("lambda").get_alias(FunctionName=checkout_name, Name="live")
        inventory_version = _text(inventory_alias.get("FunctionVersion"), "Inventory live version")
        checkout_version = _text(checkout_alias.get("FunctionVersion"), "Checkout live version")
        inventory_config = self.client("lambda").get_function_configuration(FunctionName=inventory_name, Qualifier=inventory_version)
        checkout_config = self.client("lambda").get_function_configuration(FunctionName=checkout_name, Qualifier=checkout_version)
        try:
            inventory_cap = self.client("lambda").get_function_concurrency(FunctionName=inventory_name).get("ReservedConcurrentExecutions")
        except Exception as error:
            raise HostedAwsError("Inventory reserved concurrency could not be read") from error
        try:
            checkout_cap_value = self.client("lambda").get_function_concurrency(FunctionName=checkout_name).get("ReservedConcurrentExecutions")
            checkout_cap = "unreserved" if checkout_cap_value is None else checkout_cap_value
        except Exception as error:
            # An unreserved function has no concurrency record.  Preserve this
            # as a readback fact, but reject unrelated failures.
            code = getattr(error, "response", {}).get("Error", {}).get("Code") if hasattr(error, "response") else None
            if code == "ResourceNotFoundException":
                checkout_cap = "unreserved"
            else:
                raise HostedAwsError("Checkout concurrency could not be read") from error
        if inventory_alias.get("RoutingConfig") or checkout_alias.get("RoutingConfig"):
            raise HostedAwsError("live aliases have weighted routing")
        inventory_memory = inventory_config.get("MemorySize")
        inventory_cap_ok = isinstance(inventory_cap, int) and not isinstance(inventory_cap, bool) and 16 <= inventory_cap <= 64
        if allow_unhealthy:
            if not isinstance(inventory_memory, int) or isinstance(inventory_memory, bool) or inventory_memory <= 0 or not inventory_cap_ok:
                raise HostedAwsError("Inventory native memory/cap readback is invalid")
        elif inventory_memory != 256 or inventory_cap != 16:
            raise HostedAwsError("Inventory native memory/cap does not match the baseline")
        checkout_memory = checkout_config.get("MemorySize")
        if allow_unhealthy:
            if not isinstance(checkout_memory, int) or isinstance(checkout_memory, bool) or checkout_memory <= 0 or checkout_cap not in {"unreserved"}:
                raise HostedAwsError("Checkout native configuration readback is invalid")
        elif checkout_memory != 256 or checkout_cap != "unreserved":
            raise HostedAwsError("Checkout native configuration does not match the baseline")
        if not allow_unhealthy and (
            inventory_version != app_outputs.get("InventoryLiveVersion")
            or checkout_version != app_outputs.get("CheckoutLiveVersion")
            or inventory_config.get("Role") != app_outputs.get("InventoryRoleArn")
        ):
            raise HostedAwsError("native aliases or Inventory role differ from the deployed healthy baseline")
        # IAM reads prove the caller can inspect the configured capability and
        # keep the result bounded to the two runtime roles.
        permissions: dict[str, Any] = {}
        for label, config in (("inventory", inventory_config), ("checkout", checkout_config)):
            role_arn = _text(config.get("Role"), f"{label} function Role")
            role_name = role_arn.rsplit("/", 1)[-1]
            try:
                role = self.client("iam").get_role(RoleName=role_name).get("Role", {})
                attached = self.client("iam").list_attached_role_policies(RoleName=role_name).get("AttachedPolicies", [])
                inline = self.client("iam").list_role_policies(RoleName=role_name).get("PolicyNames", [])
            except Exception as error:
                raise HostedAwsError(f"{label} role capabilities could not be read") from error
            permissions[label] = {"roleArn": role.get("Arn", role_arn), "attachedPolicyNames": [row.get("PolicyName") for row in attached if isinstance(row, Mapping)], "inlinePolicyNames": list(inline) if isinstance(inline, list) else []}
        dynamo = self.client("dynamodb")
        try:
            inventory_item = _ddb_item(dynamo.get_item(TableName=inventory_table, Key={"sku": {"S": sku}}, ConsistentRead=True).get("Item"))
            orders: list[dict[str, Any]] = []
            scan_kwargs: dict[str, Any] = {"TableName": orders_table, "ConsistentRead": True}
            while True:
                response = dynamo.scan(**scan_kwargs)
                rows = response.get("Items", [])
                if isinstance(rows, list):
                    orders.extend(_ddb_item(row) for row in rows)
                if len(orders) > self.config.max_orders:
                    raise HostedAwsError("Orders read exceeded its bounded limit")
                if not response.get("LastEvaluatedKey"):
                    break
                scan_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        except HostedAwsError:
            raise
        except Exception as error:
            raise HostedAwsError("native Inventory or Orders readback failed") from error
        if not inventory_item or inventory_item.get("sku") != sku or not isinstance(inventory_item.get("availableQuantity"), int) or not _text(inventory_item.get("productVersion"), "native productVersion"):
            raise HostedAwsError("native Inventory item readback is incomplete")
        try:
            state = _ddb_item(dynamo.get_item(TableName=self.config.controller_table, Key={"pk": {"S": "STATE"}}, ConsistentRead=True).get("Item"))
            selection = _ddb_item(dynamo.get_item(TableName=self.config.controller_table, Key={"pk": {"S": "AGENT_SELECTION"}}, ConsistentRead=True).get("Item"))
        except Exception as error:
            raise HostedAwsError("controller state readback failed") from error
        alarm_response = self.client("cloudwatch").describe_alarms(AlarmNames=[alarm_name])
        alarms = alarm_response.get("MetricAlarms", [])
        if not isinstance(alarms, list) or len(alarms) != 1:
            raise HostedAwsError("native stage alarm is missing or ambiguous")
        alarm = _mapping(alarms[0], "native stage alarm")
        for key in ("StateUpdatedTimestamp", "StateTransitionedTimestamp"):
            _timestamp(alarm.get(key), f"alarm {key}")
        if (alarm.get("StateValue") != "OK" and not (allow_unhealthy and alarm.get("StateValue") == "ALARM")) or alarm.get("ActionsEnabled") is not True:
            raise HostedAwsError("native stage alarm is not OK with actions enabled")
        try:
            history_response = self.client("cloudwatch").describe_alarm_history(AlarmName=alarm_name, HistoryItemType="StateUpdate", MaxRecords=20)
        except Exception as error:
            raise HostedAwsError("native alarm recovery history could not be read") from error
        history = []
        for row in history_response.get("AlarmHistoryItems", []) if isinstance(history_response.get("AlarmHistoryItems", []), list) else []:
            if isinstance(row, Mapping):
                history_row = {key: row[key] for key in ("AlarmHistoryItemType", "HistorySummary", "HistoryData") if key in row}
                if "Timestamp" in row:
                    history_row["Timestamp"] = _timestamp(row["Timestamp"], "alarm history Timestamp")
                history.append(history_row)
        alarm_summary = {key: alarm[key] for key in ("AlarmName", "AlarmArn", "StateValue", "ActionsEnabled") if key in alarm}
        alarm_summary["StateUpdatedTimestamp"] = _timestamp(alarm.get("StateUpdatedTimestamp"), "alarm StateUpdatedTimestamp")
        alarm_summary["StateTransitionedTimestamp"] = _timestamp(alarm.get("StateTransitionedTimestamp"), "alarm StateTransitionedTimestamp")
        alarm_summary["history"] = history
        controller_state = state.get("data", state)
        result = {
            "schema": "phase3-hosted-native-baseline-v1",
            "readOnly": True,
            "observedAt": _now(),
            "account": caller["Account"],
            "region": self.config.region,
            "caller": caller,
            "origins": origins,
            "deployment": {"app": app, "controller": controller, "agent": agent},
            "permissions": permissions,
            "app": {
                "inventory": {
                    "functionName": inventory_name,
                    "alias": inventory_version,
                    "routing": inventory_alias.get("RoutingConfig") or {},
                    "configuration": {key: inventory_config.get(key) for key in ("Role", "MemorySize", "Version", "CodeSha256")},
                    "reservedConcurrency": inventory_cap,
                },
                "checkout": {
                    "functionName": checkout_name,
                    "alias": checkout_version,
                    "routing": checkout_alias.get("RoutingConfig") or {},
                    "configuration": {key: checkout_config.get(key) for key in ("Role", "MemorySize", "Version", "CodeSha256")},
                    "reservedConcurrency": checkout_cap,
                },
                "inventoryItem": inventory_item,
                "orders": orders,
                "orderCount": len(orders),
            },
            # Keep the old native-readback shape as a stable presenter
            # contract while exposing the exact order rows above.
            "business": {
                "inventory": {
                    "sku": inventory_item.get("sku"),
                    "availableQuantity": inventory_item.get("availableQuantity"),
                    "productVersion": inventory_item.get("productVersion"),
                },
                "orders": orders,
                "orderCount": len(orders),
            },
            "controller": {"tableName": self.config.controller_table, "state": controller_state, "selection": selection},
            "alarm": alarm_summary,
        }
        return scrub(result)

    def _cloudwatch_with_timeout(self, timeout_seconds: float | None, label: str) -> Any:
        cloudwatch = self.client("cloudwatch")
        if timeout_seconds is None:
            return cloudwatch
        try:
            seconds = float(timeout_seconds)
        except (TypeError, ValueError) as error:
            raise HostedAwsError(f"{label} timeout is invalid") from error
        if not math.isfinite(seconds) or seconds <= 0:
            raise HostedAwsError(f"{label} timeout must be positive")
        try:
            from botocore.config import Config  # type: ignore
            return self.session.client(
                "cloudwatch",
                region_name=self.config.region,
                config=Config(
                    connect_timeout=max(1, math.ceil(seconds)),
                    read_timeout=max(1, math.ceil(seconds)),
                    retries={"max_attempts": 1},
                ),
            )
        except Exception as error:
            raise HostedAwsError(f"{label} timeout client could not be created") from error

    def native_alarm(self, *, include_history: bool = False, max_history: int = 20, timeout_seconds: float | None = None) -> dict[str, Any]:
        """Read only the CloudWatch alarm, suitable for bounded recovery polls.

        Unlike ``native_baseline`` this does not touch CloudFormation, Lambda,
        DynamoDB, IAM, or AgentCore.  ``StateReasonData`` is retained so the
        caller can identify the real evaluated zero bucket after a prior
        incident instead of treating a fresh OK display as recovery proof.
        """
        name = self.config.alarm_name
        cloudwatch = self._cloudwatch_with_timeout(timeout_seconds, "native alarm")
        try:
            response = cloudwatch.describe_alarms(AlarmNames=[name])
        except Exception as error:
            raise HostedAwsError("native stage alarm could not be read") from error
        alarms = response.get("MetricAlarms", [])
        if not isinstance(alarms, list) or len(alarms) != 1:
            raise HostedAwsError("native stage alarm is missing or ambiguous")
        row = dict(_mapping(alarms[0], "native stage alarm"))
        if row.get("AlarmName") != name or row.get("StateValue") not in {"OK", "ALARM", "INSUFFICIENT_DATA"}:
            raise HostedAwsError("native stage alarm identity or state is invalid")
        for key in ("StateUpdatedTimestamp", "StateTransitionedTimestamp"):
            row[key] = _timestamp(row.get(key), f"alarm {key}")
        result: dict[str, Any] = {"readOnly": True, "observedAt": _now(), "alarm": row}
        if include_history:
            try:
                history_response = cloudwatch.describe_alarm_history(AlarmName=name, HistoryItemType="StateUpdate", MaxRecords=max_history)
            except Exception as error:
                raise HostedAwsError("native alarm recovery history could not be read") from error
            history: list[dict[str, Any]] = []
            rows = history_response.get("AlarmHistoryItems", [])
            for history_item in rows if isinstance(rows, list) else []:
                if not isinstance(history_item, Mapping):
                    continue
                item = {key: history_item[key] for key in ("AlarmHistoryItemType", "HistorySummary", "HistoryData") if key in history_item}
                if "Timestamp" in history_item:
                    item["Timestamp"] = _timestamp(history_item["Timestamp"], "alarm history Timestamp")
                history.append(item)
            result["history"] = history
        return scrub(result)

    def alarm_reader(self, timeout_seconds: float | None = None) -> Mapping[str, Any]:
        """Return the raw CloudWatch alarm row for hosted_prepare recovery."""
        return _mapping(self.native_alarm(timeout_seconds=timeout_seconds).get("alarm"), "native alarm")

    def metric_statistics(
        self,
        alarm: Mapping[str, Any],
        start_time: dt.datetime,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Read the configured alarm metric for a bounded cleanup fallback.

        The alarm row is the source of truth for the namespace, metric name,
        dimensions and period.  This read is intentionally separate from
        ``native_alarm`` so cleanup can use a completed metric bucket when an
        unchanged OK transition still carries old ``StateReasonData``.
        """
        row = alarm.get("alarm") if isinstance(alarm.get("alarm"), Mapping) else alarm
        metric_alarm = _mapping(row, "native stage alarm")
        namespace = _text(metric_alarm.get("Namespace"), "alarm Namespace")
        metric_name = _text(metric_alarm.get("MetricName"), "alarm MetricName")
        period = _int(metric_alarm.get("Period"), "alarm Period")
        if period != 60:
            raise HostedAwsError("native stage alarm metric period is not 60 seconds")
        dimensions_value = metric_alarm.get("Dimensions")
        if not isinstance(dimensions_value, list) or not dimensions_value:
            raise HostedAwsError("native stage alarm metric dimensions are missing")
        dimensions: list[dict[str, str]] = []
        for index, value in enumerate(dimensions_value):
            dimension = _mapping(value, f"alarm dimension {index}")
            dimensions.append({
                "Name": _text(dimension.get("Name"), f"alarm dimension {index} Name"),
                "Value": _text(dimension.get("Value"), f"alarm dimension {index} Value"),
            })
        if not isinstance(start_time, dt.datetime) or start_time.tzinfo is None:
            raise HostedAwsError("metric start time has no timezone")
        end_time = dt.datetime.now(dt.timezone.utc)
        if start_time.astimezone(dt.timezone.utc) >= end_time:
            raise HostedAwsError("metric start time is not before the current time")
        cloudwatch = self._cloudwatch_with_timeout(timeout_seconds, "native metric")
        try:
            response = cloudwatch.get_metric_statistics(
                Namespace=namespace,
                MetricName=metric_name,
                Dimensions=dimensions,
                StartTime=start_time.astimezone(dt.timezone.utc),
                EndTime=end_time,
                Period=period,
                Statistics=["Sum", "SampleCount"],
            )
        except Exception as error:
            raise HostedAwsError("native stage metric could not be read") from error
        if not isinstance(response, Mapping):
            raise HostedAwsError("native stage metric response is malformed")
        datapoints = response.get("Datapoints", [])
        if not isinstance(datapoints, list):
            raise HostedAwsError("native stage metric datapoints are malformed")
        normalized: list[dict[str, Any]] = []
        for index, value in enumerate(datapoints):
            point = dict(_mapping(value, f"native metric datapoint {index}"))
            if "Timestamp" in point:
                point["Timestamp"] = _timestamp(point["Timestamp"], "native metric Timestamp")
            normalized.append(point)
        return scrub({
            "readOnly": True,
            "observedAt": _now(),
            "Namespace": namespace,
            "MetricName": metric_name,
            "Dimensions": dimensions,
            "Period": period,
            "Datapoints": normalized,
        })

    def snapshot(self) -> dict[str, Any]:
        """Collect the complete bounded preflight proof used by the presenter."""
        # Resolve both known bearer values before declaring the hosted
        # boundary ready.  Values stay in the local variables of
        # ``credentials``/``transports`` and are represented here only by
        # their source and availability.
        self.credentials()
        publications = self.publications()
        native = self.native_publications()
        baseline = self.native_baseline()
        alarm = self.native_alarm(include_history=True)
        faulty_binding = self.archived_faulty_binding(publications["faulty"])
        receipt = self.repaired_receipt(publications["repaired"])
        evaluator = self.evaluator(publications["repaired"])
        return scrub({"schema": "phase3-hosted-aws-snapshot-v1", "readOnly": True, "observedAt": _now(), "account": self.config.account, "region": self.config.region, "caller": self.caller(), "origins": baseline.get("origins"), "credentials": {"available": True, "sources": {"app": "secretsmanager:AWSCURRENT", "controller": "ssm:SecureString"}, "stored": False}, "publications": publications, "nativePublications": native, "faultyBinding": faulty_binding, "repairedReceipt": receipt, "evaluator": evaluator, "nativeAlarm": alarm, "nativeBaseline": baseline})


# Small function aliases keep presenter wiring simple and make the boundary
# straightforward to exercise without constructing the full snapshot.
def build_boundary(*, profile: str | None = None, region: str = REGION, session: Any | None = None, **kwargs: Any) -> AwsReadOnlyBoundary:
    return AwsReadOnlyBoundary(AwsBoundaryConfig(profile=profile, region=region, **kwargs), session=session)


def native_readback(*, profile: str | None = None, region: str = REGION, session: Any | None = None, **kwargs: Any) -> dict[str, Any]:
    return build_boundary(profile=profile, region=region, session=session, **kwargs).snapshot()


__all__ = [
    "ACCOUNT_ID", "REGION", "MODEL_ID", "AwsBoundaryConfig", "AwsReadOnlyBoundary", "HostedAwsError",
    "APP_BEARER_SECRET", "CONTROLLER_BEARER_PARAMETER", "credential_from_value", "build_boundary", "native_readback", "scrub",
]
