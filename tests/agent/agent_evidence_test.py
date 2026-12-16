"""Focused provider-boundary checks for the evidence tools."""

from __future__ import annotations

import json
import sys
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from botocore.exceptions import ClientError

AGENT_DIR = Path(__file__).resolve().parents[2] / "ref-arch"
TESTS_DIR = AGENT_DIR.parent / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from evidence import EvidenceTools
from investigation import EvidenceCitation
from support.agent_fakes import (
    ALARM_ARN,
    SECRET_SENTINELS,
    SOURCE_BUCKET,
    SOURCE_PREFIX,
    FakeAWSBoundary,
)


class _DynamoPolicyClient:
    def __init__(self, boundary: "_DynamoPolicyBoundary") -> None:
        self.boundary = boundary

    def get_resource_policy(self, **request):
        self.boundary.dynamodb_policy_calls.append(request)
        return {
            "Policy": json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [{"Effect": "Deny", "Action": "dynamodb:GetItem", "Resource": "*"}],
                }
            )
        }


class _DynamoPolicyBoundary(FakeAWSBoundary):
    def __init__(self) -> None:
        super().__init__()
        self.dynamodb_policy_calls: list[dict[str, object]] = []

    def client(self, service_name: str, **kwargs):
        if service_name == "dynamodb":
            return _DynamoPolicyClient(self)
        return super().client(service_name, **kwargs)


class _DynamoPolicyErrorClient:
    def __init__(self, error_code: str) -> None:
        self.error_code = error_code

    def get_resource_policy(self, **request):
        raise ClientError({"Error": {"Code": self.error_code, "Message": "controlled provider response"}}, "GetResourcePolicy")


class _DynamoPolicyErrorBoundary(FakeAWSBoundary):
    def __init__(self, error_code: str) -> None:
        super().__init__()
        self.error_code = error_code

    def client(self, service_name: str, **kwargs):
        if service_name == "dynamodb":
            return _DynamoPolicyErrorClient(self.error_code)
        return super().client(service_name, **kwargs)


class _LambdaConcurrencyErrorClient:
    def __init__(self, boundary: FakeAWSBoundary, delegate) -> None:
        self.boundary, self.delegate = boundary, delegate

    def __getattr__(self, operation):
        return getattr(self.delegate, operation)

    def get_function_concurrency(self, **request):
        self.boundary.calls.append(("lambda", "get_function_concurrency", request))
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "controlled provider response"}}, "GetFunctionConcurrency")


class EvidenceProviderTests(unittest.TestCase):
    def make_tools(self, boundary: FakeAWSBoundary | None = None, **provider_settings):
        boundary = boundary or FakeAWSBoundary()
        charges: list[int] = []
        tools = EvidenceTools(
            boundary,
            account_id="123456789012",
            region="us-east-1",
            app_http_api_id="api-123456",
            source_bucket=SOURCE_BUCKET,
            source_prefix=SOURCE_PREFIX,
            run_id="evidence-test-run",
            alarm_arn=ALARM_ARN,
            transition_at="2026-11-09T23:10:00.000Z",
            started_at="2026-11-09T23:10:01.000Z",
            deadline_monotonic=time.monotonic() + 60,
            charge_tool_call=lambda: charges.append(1),
            **provider_settings,
        )
        return tools, boundary, charges

    def test_public_surface_is_four_decorated_tools_and_each_call_is_charged(self):
        tools, boundary, charges = self.make_tools()
        self.assertEqual(
            ["search_logs", "read_metrics", "read_configuration", "read_change_history"],
            [item.tool_name for item in tools.tools()],
        )
        tools.search_logs(resource="inventory")
        tools.read_metrics(resource="inventory")
        tools.read_configuration(resource="inventory")
        tools.read_change_history(resource="inventory")
        self.assertEqual(4, len(charges))
        self.assertTrue(boundary.calls)
        self.assertTrue(all("Controller" not in json.dumps(request, default=str) for _, _, request in boundary.calls))

    def test_read_only_tools_use_the_supplied_resource_scope(self):
        boundary = _DynamoPolicyBoundary()
        scope = {
            "logGroups": {
                "gateway": "/aws/apigateway/reference-store",
                "checkout": "/aws/lambda/ReferenceCheckout",
                "inventory": "/aws/lambda/ReferenceInventoryRead",
            },
            "functions": {"checkout": "ReferenceCheckout", "inventory": "ReferenceInventoryRead"},
            "gatewayName": "reference-store",
            "apiStage": "test",
            "inventoryTable": "ReferenceStock",
            "inventoryRoles": ["ReferenceInventoryHealthy", "ReferenceInventoryDenied"],
            "inventoryDenyPolicy": "ReferenceInventoryReadDeny",
        }
        function = scope["functions"]["inventory"]
        role = scope["inventoryRoles"][1]
        boundary.responses[("lambda", "get_function_configuration")] = {
            "FunctionName": function, "MemorySize": 256,
            "Role": f"arn:aws:iam::123456789012:role/{role}", "Version": "12",
        }
        policy_arn = f"arn:aws:iam::123456789012:policy/{scope['inventoryDenyPolicy']}"
        boundary.responses[("iam", "list_attached_role_policies")] = {
            "AttachedPolicies": [
                {"PolicyName": scope["inventoryDenyPolicy"], "PolicyArn": policy_arn},
                {"PolicyName": "UnrelatedInventoryPolicy", "PolicyArn": "arn:aws:iam::123456789012:policy/UnrelatedInventoryPolicy"},
            ],
        }
        tools, _, _ = self.make_tools(boundary, resource_scope=scope)

        tools.search_logs(resource="inventory")
        tools.read_metrics(resource="gateway")
        tools.read_metrics(resource="inventory")
        tools.read_configuration(resource="inventory")
        tools.read_change_history(resource="gateway")
        tools.read_change_history(resource="inventory")

        log_groups = {request["logGroupName"] for service, operation, request in boundary.calls
                      if service == "logs" and operation == "filter_log_events"}
        self.assertEqual({scope["logGroups"]["inventory"]}, log_groups)
        dimensions = {(item["Name"], item["Value"])
                      for service, operation, request in boundary.calls
                      if service == "cloudwatch" and operation == "get_metric_data"
                      for query in request["MetricDataQueries"]
                      for item in query["MetricStat"]["Metric"]["Dimensions"]}
        self.assertEqual({("ApiId", "api-123456"), ("Stage", "test"), ("FunctionName", function)}, dimensions)
        self.assertEqual({function}, {request["FunctionName"] for service, _, request in boundary.calls
                                     if service == "lambda" and "FunctionName" in request})
        self.assertEqual(set(scope["inventoryRoles"]),
                         {request["RoleName"] for service, _, request in boundary.calls
                          if service == "iam" and "RoleName" in request})
        self.assertEqual([{"ResourceArn": "arn:aws:dynamodb:us-east-1:123456789012:table/ReferenceStock"}],
                         boundary.dynamodb_policy_calls)
        history = {item["AttributeValue"] for service, operation, request in boundary.calls
                   if service == "cloudtrail" and operation == "lookup_events" for item in request["LookupAttributes"]}
        self.assertEqual({scope["gatewayName"], function, scope["inventoryTable"]}, history)
        self.assertEqual({policy_arn}, {request["PolicyArn"] for service, operation, request in boundary.calls
                                       if service == "iam" and operation == "get_policy"})
        before = len(boundary.calls)
        with self.assertRaises(ValueError):
            tools.search_logs(resource="unrelated-function")
        self.assertEqual(before, len(boundary.calls))

    def test_gateway_metrics_use_api_id_stage_and_preserve_status_code(self):
        boundary = FakeAWSBoundary()
        boundary.responses[("cloudwatch", "get_metric_data")] = {
            "MetricDataResults": [{"Id": "gw0", "StatusCode": "Complete", "Values": [1]}]
        }
        tools, boundary, _ = self.make_tools(boundary)
        result = tools.read_metrics(resource="gateway")
        metric_request = next(request for service, operation, request in boundary.calls if service == "cloudwatch" and operation == "get_metric_data")
        gateway_dimensions = metric_request["MetricDataQueries"][0]["MetricStat"]["Metric"]["Dimensions"]
        self.assertEqual(
            [{"Name": "ApiId", "Value": "api-123456"}, {"Name": "Stage", "Value": "$default"}],
            gateway_dimensions,
        )
        self.assertNotIn("ApiName", json.dumps(metric_request, default=str))
        self.assertEqual("Complete", result["observations"][0]["StatusCode"])

    def test_inventory_policy_uses_exact_resource_arn_and_projects_policy_shapes(self):
        boundary = _DynamoPolicyBoundary()
        tools, boundary, _ = self.make_tools(boundary)
        result = tools.read_configuration(resource="inventory")
        self.assertEqual(
            [{"ResourceArn": "arn:aws:dynamodb:us-east-1:123456789012:table/IncidentTriageDemoInventory"}],
            boundary.dynamodb_policy_calls,
        )
        table_policy = next(item for item in result["observations"] if item["kind"] == "dynamodb-resource-policy")
        self.assertEqual("Deny", table_policy["policy"]["Statement"][0]["Effect"])
        document = tools._project_policy({"PolicyDocument": {"Version": "2012-10-17", "Statement": [{"Effect": "Deny"}]}})
        self.assertEqual("Deny", document["Statement"][0]["Effect"])

    def test_inventory_configuration_exposes_ordinary_role_backed_numeric_versions(self):
        boundary = FakeAWSBoundary()
        prefix = "arn:aws:iam::123456789012:role/"
        healthy = "IncidentTriageDemoAppInventoryRole"
        denied = "IncidentTriageDemoAppInventoryDeniedRole"
        function = "IncidentTriageDemoInventory"
        def version(number, role, revision="c"):
            return {"FunctionName": function, "Version": number, "MemorySize": 256, "Description": revision * 40,
                    "Role": prefix + role, "CodeSha256": "A" * 43 + "=",
                    "Environment": {"Variables": {"PRESENTER_TOKEN": SECRET_SENTINELS[0]}}}

        boundary.responses[("lambda", "list_versions_by_function")] = lambda request, page: (
            {"Versions": [version("$LATEST", healthy), *[version(str(number), denied, "d") for number in range(13, 50)],
                          version("11", healthy)], "NextMarker": "next"}
            if not page else {"Versions": [version("12", denied)]}
        )
        boundary.responses[("lambda", "get_alias")] = {"Name": "live", "FunctionVersion": "12"}
        boundary.responses[("lambda", "get_function_configuration")] = version("12", denied)
        boundary.responses[("iam", "get_role")] = lambda request, page: {
            "Role": {"RoleName": request["RoleName"], "Arn": prefix + request["RoleName"]}
        }
        boundary.responses[("iam", "list_role_policies")] = lambda request, page: {
            "PolicyNames": ["InventoryReadPolicy"] if request["RoleName"] == healthy else []
        }
        boundary.responses[("iam", "get_role_policy")] = {"PolicyDocument": {"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": "dynamodb:GetItem", "Resource": "arn:aws:dynamodb:us-east-1:123456789012:table/IncidentTriageDemoInventory"}
        ]}}
        tools, _, charges = self.make_tools(boundary)
        result = tools.read_configuration(resource="inventory")
        version_calls = [request for service, operation, request in boundary.calls
                         if service == "lambda" and operation == "list_versions_by_function"]
        self.assertEqual([function, function], [request.get("FunctionName") for request in version_calls])
        self.assertEqual("next", version_calls[1].get("Marker"))
        requested_roles = [request["RoleName"] for service, operation, request in boundary.calls
                           if service == "iam" and operation == "get_role"]
        self.assertCountEqual([healthy, denied], requested_roles, "each fixed role is observed once per snapshot")
        by_number = {entry["configuration"]["Version"]: entry["configuration"] for entry in result["observations"]
                     if entry.get("kind") == "lambda-version"}
        self.assertEqual(["12", "11"], list(by_number)[:2])
        for number, role in (("11", healthy), ("12", denied)):
            self.assertEqual(prefix + role, by_number[number]["Role"])
            self.assertEqual(256, by_number[number]["MemorySize"])
            self.assertEqual("c" * 40, by_number[number]["sourceRevision"])
            self.assertEqual("0" * 64, by_number[number]["artifactSha256"])
        allow = next(item for item in result["observations"]
                     if item.get("kind") == "iam-inline-policy" and item.get("roleName") == healthy)
        statement = allow["document"]["Statement"][0]
        self.assertEqual("Allow", statement["Effect"])
        self.assertEqual("dynamodb:GetItem", statement["Action"])
        self.assertEqual("arn:aws:dynamodb:us-east-1:123456789012:table/IncidentTriageDemoInventory",
                         statement["Resource"])
        rendered = json.dumps(result)
        self.assertNotIn(SECRET_SENTINELS[0], rendered)
        self.assertNotIn("Environment", rendered)
        self.assertNotIn("expectedAnswer", rendered)
        self.assertEqual([1], charges)

    def test_logs_filter_safe_fields_after_projecting_native_prefixed_json(self):
        boundary = FakeAWSBoundary()
        denied = {"operation": "GetItem", "errorName": "AccessDeniedException", "requestId": "visible-denial",
                  "authorization": SECRET_SENTINELS[0]}
        unrelated = {"operation": "DescribeTable", "errorName": "AccessDeniedException", "requestId": "other-operation"}
        boundary.responses[("logs", "filter_log_events")] = {"events": [
            {"eventId": "denied", "timestamp": 1794265710000, "ingestionTime": 1794265712000,
             "message": "2026-11-09T23:08:30.000Z abc ERROR " + json.dumps(denied)},
            {"eventId": "other", "timestamp": 1794265710001, "ingestionTime": 1794265712001,
             "message": json.dumps(unrelated)},
        ]}
        tools, _, charges = self.make_tools(boundary)
        response = tools.search_logs(resource="inventory", operation="GetItem", error="AccessDeniedException")
        self.assertEqual(["denied"], [item["eventId"] for item in response["observations"]])
        self.assertEqual("visible-denial", response["observations"][0]["fields"]["requestId"])
        self.assertNotIn(SECRET_SENTINELS[0], json.dumps(response))
        self.assertEqual([1], charges)

    def test_missing_inventory_resource_policy_is_explicit_and_complete(self):
        boundary = _DynamoPolicyErrorBoundary("PolicyNotFoundException")
        tools, _, _ = self.make_tools(boundary)
        result = tools.read_configuration(resource="inventory")
        policy = next(item for item in result["observations"] if item["kind"] == "dynamodb-resource-policy")
        self.assertEqual("absent", policy["policyStatus"])
        self.assertEqual("arn:aws:dynamodb:us-east-1:123456789012:table/IncidentTriageDemoInventory", policy["tableArn"])
        self.assertNotIn("error", policy)
        self.assertEqual("complete", result["completeness"])
        self.assertEqual([], result["errors"])

    def test_other_inventory_policy_errors_remain_partial(self):
        boundary = _DynamoPolicyErrorBoundary("AccessDeniedException")
        tools, _, _ = self.make_tools(boundary)
        result = tools.read_configuration(resource="inventory")
        policy = next(item for item in result["observations"] if item["kind"] == "dynamodb-resource-policy")
        self.assertIn("AccessDeniedException", policy["error"])
        self.assertEqual("partial", result["completeness"])
        self.assertTrue(any("AccessDeniedException" in error for error in result["errors"]))

    def test_unreserved_concurrency_is_explicit_without_inventing_zero(self):
        boundary = FakeAWSBoundary()
        boundary.responses[("lambda", "get_function_concurrency")] = {}
        tools, _, _ = self.make_tools(boundary)
        result = tools.read_configuration(resource="checkout")
        configuration = result["observations"][0]
        self.assertEqual({"state": "unreserved"}, configuration["concurrency"])
        self.assertEqual("complete", result["completeness"])
        self.assertNotIn("ReservedConcurrentExecutions", configuration["concurrency"])

    def test_concurrency_read_error_is_nested_and_marks_configuration_partial(self):
        class LambdaErrorBoundary(FakeAWSBoundary):
            def client(self, service_name: str, **kwargs):
                if service_name == "lambda":
                    return _LambdaConcurrencyErrorClient(self, super().client(service_name, **kwargs))
                return super().client(service_name, **kwargs)

        tools, _, _ = self.make_tools(LambdaErrorBoundary())
        result = tools.read_configuration(resource="checkout")
        configuration = result["observations"][0]
        self.assertIn("AccessDeniedException", configuration["concurrency"]["unavailable"])
        self.assertEqual("partial", result["completeness"])
        self.assertTrue(any("concurrency" in error and "AccessDeniedException" in error for error in result["errors"]))

    def test_scope_and_window_rejections_happen_before_source_calls(self):
        tools, boundary, charges = self.make_tools()
        with self.assertRaises(ValueError):
            tools.search_logs(resource="controller")
        with self.assertRaises(ValueError):
            tools.read_metrics(resource="inventory", start="2026-11-09T22:00:00Z", end="2026-11-09T23:00:00Z")
        self.assertEqual(2, len(charges))
        self.assertEqual([], boundary.calls)

    def test_large_paged_logs_are_finite_bounded_and_marked_partial(self):
        boundary = FakeAWSBoundary()
        boundary.large_log_count = 300
        boundary.more_pages = True
        tools, boundary, _ = self.make_tools(boundary)
        result = tools.search_logs(resource="inventory")
        self.assertLessEqual(len(json.dumps(result).encode("utf-8")), 12 * 1024)
        self.assertTrue(result["truncated"])
        self.assertEqual("partial", result["completeness"])
        self.assertLessEqual(max(boundary.pages.values()), 8)

    def test_json_log_messages_project_allowed_fields_and_drop_nested_secrets(self):
        boundary = FakeAWSBoundary()
        boundary.responses[("logs", "filter_log_events")] = {
            "events": [{
                "timestamp": 1_800_000_000_000,
                "message": json.dumps({
                    "requestId": "safe-request-id",
                    "operation": "checkout",
                    "statusCode": 502,
                    "outcome": "server_error",
                    "Environment": {"Variables": {"CHECKOUT_SECRET": SECRET_SENTINELS[0]}},
                    "authorization": SECRET_SENTINELS[1],
                    "controllerTruth": SECRET_SENTINELS[2],
                    "checkoutId": "private-business-id",
                }),
            }]
        }
        tools, boundary, _ = self.make_tools(boundary)
        result = tools.search_logs(resource="checkout")
        projected = result["observations"][0]
        self.assertEqual("safe-request-id", projected["fields"]["requestId"])
        self.assertEqual(502, projected["fields"]["statusCode"])
        rendered = json.dumps(projected)
        for value in (*SECRET_SENTINELS, "private-business-id", "Environment", "controllerTruth"):
            self.assertNotIn(value, rendered)
        tools.capture_baseline()
        for _, _, body in boundary.s3_writes:
            captured = body.decode("utf-8") if isinstance(body, bytes) else str(body)
            for value in (*SECRET_SENTINELS, "private-business-id", "controllerTruth"):
                self.assertNotIn(value, captured)

    def test_capture_reference_preserves_coverage_gaps_and_current_configuration_time(self):
        boundary = FakeAWSBoundary()

        def fail_metrics(_request, _page):
            raise RuntimeError("source unavailable")

        boundary.responses[("cloudwatch", "get_metric_data")] = fail_metrics
        tools, boundary, _ = self.make_tools(boundary)
        baseline = tools.capture_baseline()
        reference = baseline["captureRef"]
        self.assertEqual("partial", reference["completeness"])
        self.assertTrue(any("metrics" in gap for gap in reference["gaps"]))
        self.assertEqual({"logs", "metrics", "configuration", "changeHistory"}, set(reference["coverage"]))
        self.assertTrue(reference["configurationObservedAt"])
        query_result = tools.read_configuration(resource="inventory")
        self.assertEqual("current", query_result["query"]["view"])
        self.assertEqual("2026-11-09T23:10:00.000Z", query_result["query"]["referenceTransitionAt"])
        self.assertEqual(query_result["observedAt"], query_result["window"]["start"])
        combined = tools.persist_query_results([])["captureRef"]
        self.assertEqual("partial", combined["completeness"])
        self.assertIn("metrics", " ".join(combined["gaps"]))
        self.assertIn("queryResultsKey", combined)

    def test_cloudtrail_model_projection_uses_iso_event_times(self):
        boundary = FakeAWSBoundary()
        boundary.responses[("cloudtrail", "lookup_events")] = {
            "Events": [
                {
                    "EventId": "incident-literal",
                    "EventName": "UpdateFunctionConfiguration",
                    "EventSource": "lambda.amazonaws.com",
                    "EventTime": datetime(2026, 11, 21, 22, 51, 10, tzinfo=timezone.utc),
                    "Resources": [{"ResourceName": "IncidentTriageDemoInventory"}],
                },
                {
                    "EventId": "incident-precise",
                    "EventName": "UpdateFunctionConfiguration",
                    "EventSource": "lambda.amazonaws.com",
                    "EventTime": datetime(2026, 11, 21, 22, 51, 10, 123456, tzinfo=timezone.utc),
                    "Resources": [{"ResourceName": "IncidentTriageDemoInventory"}],
                },
            ]
        }
        tools, _, _ = self.make_tools(boundary)

        result = tools.read_change_history(
            resource="inventory",
            start="2026-11-21T22:51:00Z",
            end="2026-11-21T22:52:00Z",
        )
        exact, precise = result["observations"]
        self.assertEqual("2026-11-21T22:51:10+00:00", exact["EventTime"])
        self.assertEqual("2026-11-21T22:51:10.123456+00:00", precise["EventTime"])
        EvidenceCitation.model_validate({
            "source": "cloudtrail",
            "resource": "inventory",
            "windowStart": "2026-11-21T22:51:00Z",
            "windowEnd": "2026-11-21T22:52:00Z",
            "observedAt": exact["EventTime"],
            "finding": "CloudTrail event timestamp is a valid citation instant.",
        })

    def test_cloudtrail_continuation_after_page_cap_is_marked_partial(self):
        boundary = FakeAWSBoundary()
        boundary.more_pages = True
        tools, boundary, _ = self.make_tools(boundary)
        result = tools.read_change_history(resource="inventory")
        self.assertTrue(result["truncated"])
        self.assertEqual("partial", result["completeness"])
        self.assertLessEqual(max(boundary.pages.values()), 8 * 3)

    def test_single_oversized_observation_is_omitted_without_hanging(self):
        tools, _, _ = self.make_tools()
        result = tools._bound_result({
            "source": "configuration",
            "scope": ["inventory"],
            "query": {},
            "window": {"start": "2026-11-09T23:10:00Z", "end": "2026-11-09T23:10:00Z"},
            "observedAt": "2026-11-09T23:10:00Z",
            "completeness": "complete",
            "truncated": False,
            "errors": [],
            "observations": [{"policy": "x" * 20_000}],
        })
        self.assertLessEqual(len(json.dumps(result).encode("utf-8")), 12 * 1024)
        self.assertTrue(result["truncated"])
        self.assertEqual("partial", result["completeness"])
        self.assertTrue(result["gaps"])

    def test_capture_and_query_persistence_are_private_and_sanitized(self):
        tools, boundary, _ = self.make_tools()
        baseline = tools.capture_baseline()
        query_capture = tools.persist_query_results(
            [{"source": "logs", "message": f"authorization: {SECRET_SENTINELS[0]}"}]
        )
        self.assertIn("captureRef", baseline)
        self.assertIn("gaps", baseline["captureRef"])
        self.assertIn("coverage", baseline["captureRef"])
        self.assertIn("configurationObservedAt", baseline["captureRef"])
        self.assertTrue(query_capture["persisted"])
        self.assertEqual(2, len(boundary.s3_writes))
        for bucket, key, body in boundary.s3_writes:
            self.assertEqual(SOURCE_BUCKET, bucket)
            self.assertTrue(key.startswith(SOURCE_PREFIX + "evidence-test-run/"))
            rendered = body.decode("utf-8") if isinstance(body, bytes) else str(body)
            for sentinel in SECRET_SENTINELS:
                self.assertNotIn(sentinel, rendered)
            self.assertNotIn("Environment", rendered)


if __name__ == "__main__":
    unittest.main()
