"""Focused checks for the native-to-reviewed-case bridge."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native_case_bridge as bridge
from agentcore_evaluation import case_assertions
from captured_evidence import CapturedEvidenceTools, write_bundle
from evidence import INVENTORY_FUNCTION
from native_case_bridge import (
    BridgeError,
    _merge_sources,
    _native_expectation_document,
    _resource,
    _run_record,
    _scenario,
    _verify_native_recommendation,
)


PUBLIC_EXAMPLE = Path(__file__).resolve().parents[1] / "ref-arch" / "examples" / "inventory-denial"


class NativeCaseBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.scenario_path = Path(self.temp.name) / "scenario.json"
        self.scenario_path.write_text(
            json.dumps(
                {
                    "scenario_id": "synthetic-selected-scenario",
                    "metadata": {
                        "generation_id": "synthetic-generation",
                        "source": {
                            "trace_id": "synthetic-trace",
                            "session_id": "synthetic-session",
                        },
                    },
                    "turns": [
                        {
                            "input": "Alarm: selected\nState: ALARM ",
                            "expected_response": "Restore the selected access version.",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_native_expected_response_is_not_consumed(self) -> None:
        scenario = {
            "scenario_id": "selected-scenario",
            "metadata": {
                "generation_id": "generation",
                "source": {"trace_id": "trace", "session_id": "session"},
            },
            "turns": [{"input": "Alarm: selected\nState: ALARM", "expected_response": "private prose"}],
        }
        values = _scenario(scenario)
        self.assertEqual(values[-2], "Alarm: selected\nState: ALARM")
        self.assertEqual(values[-1], "private prose")

    def test_filtered_rows_survive_merge_and_define_cutoff(self) -> None:
        broad = {
            "scope": ["inventory"],
            "window": {"start": "2026-11-26T19:30:00Z", "end": "2026-11-26T19:59:00Z"},
            "observedAt": "2026-11-26T19:46:20Z",
            "completeness": "partial",
            "truncated": True,
            "observations": [{"resource": "inventory", "timestamp": "2026-11-26T19:42:00Z", "eventId": "b", "fields": {"status": "500"}}],
        }
        filtered = {
            "query": {"filter": "AccessDenied"},
            "scope": ["inventory"],
            "window": {"start": "2026-11-26T19:41:00Z", "end": "2026-11-26T19:47:00Z"},
            "observedAt": "2026-11-26T19:46:31.452Z",
            "completeness": "complete",
            "observations": [
                {
                    "resource": "inventory",
                    "timestamp": "2026-11-26T19:45:23.222Z",
                    "eventId": "denial",
                    "fields": {"requestId": "selected", "error": "AccessDeniedException"},
                }
            ],
        }
        common = {
            "scope": ["inventory"],
            "window": {"start": "2026-11-26T19:30:00Z", "end": "2026-11-26T19:59:00Z"},
            "observedAt": "2026-11-26T19:46:23Z",
            "completeness": "complete",
            "observations": [],
        }
        baseline = {
            "runId": "run",
            "alarmArn": "arn:aws:cloudwatch:us-east-1:1:alarm:selected",
            "transitionAt": "2026-11-26T19:46:00Z",
            "observations": {
                "logs": broad,
                "metrics": {**common, "query": {"periodSeconds": 60, "metrics": []}},
                "configuration": common,
                "changeHistory": common,
            },
        }
        narrowed_configuration = {
            **common,
            "query": {"resource": "inventory", "limit": 1},
            "observations": [
                {
                    "resource": "inventory",
                    "eventId": "configuration-narrow",
                    "fields": {"version": "75"},
                }
            ],
        }
        narrowed_metrics = {
            **common,
            "query": {"metric": "Errors", "periodSeconds": 60},
            "observations": [{"resource": "inventory", "eventId": "metric-narrow", "value": 0}],
        }
        narrowed_history = {
            **common,
            "query": {"resource": "inventory", "limit": 1},
            "observations": [{"resource": "inventory", "eventId": "history-narrow", "change": "none"}],
        }
        query = {
            "runId": "run",
            "alarmArn": baseline["alarmArn"],
            "transitionAt": baseline["transitionAt"],
            "results": [
                {"tool": "search_logs", "result": filtered},
                {"tool": "read_configuration", "result": narrowed_configuration},
                {"tool": "read_metrics", "result": narrowed_metrics},
                {"tool": "read_change_history", "result": narrowed_history},
            ],
        }
        origin, sources = _merge_sources(baseline, query)
        self.assertEqual(origin["referenceTime"], "2026-11-26T19:46:31.452Z")
        self.assertNotIn("resourceScope", origin, "historical captures without a scope stay schema-compatible")
        self.assertEqual(len(sources["logs"]["observations"]), 2)
        self.assertEqual(sources["logs"]["captureWindows"][1]["query"], {"filter": "AccessDenied"})
        self.assertEqual(
            {item["eventId"] for item in sources["configuration"]["observations"]},
            {"configuration-narrow"},
        )
        self.assertEqual(
            {item["eventId"] for item in sources["metrics"]["observations"]},
            {"metric-narrow"},
        )
        self.assertEqual(
            {item["eventId"] for item in sources["changeHistory"]["observations"]},
            {"history-narrow"},
        )
        self.assertEqual(_resource(sources["logs"], "inventory"), "inventory")

    def test_merge_sources_preserves_named_scope_for_offline_replay(self) -> None:
        scope = {
            "logGroups": {
                "gateway": "/aws/apigateway/reference-store",
                "checkout": "/aws/lambda/ReferenceCheckout",
                "inventory": "/aws/lambda/ReferenceInventoryRead",
            },
            "functions": {
                "checkout": "ReferenceCheckout",
                "inventory": "ReferenceInventoryRead",
            },
            "gatewayName": "reference-store",
            "apiStage": "test",
            "inventoryTable": "ReferenceStock",
            "inventoryRoles": ["ReferenceInventoryHealthy", "ReferenceInventoryDenied"],
            "inventoryDenyPolicy": "ReferenceInventoryReadDeny",
        }
        observed_at = "2026-11-26T19:46:00Z"
        common = {
            "scope": ["inventory"],
            "window": {"start": "2026-11-26T19:40:00Z", "end": observed_at},
            "observedAt": observed_at,
            "completeness": "complete",
            "observations": [],
        }
        configuration = {
            **common,
            "observations": [{
                "kind": "lambda",
                "function": scope["functions"]["inventory"],
                "MemorySize": 256,
                "Version": "12",
                "Role": "ReferenceInventoryHealthy",
                "observedAt": observed_at,
            }],
        }
        baseline = {
            "runId": "scoped-run",
            "alarmArn": "arn:aws:cloudwatch:us-east-1:1:alarm:Scoped",
            "transitionAt": observed_at,
            "resourceScope": scope,
            "observations": {
                "logs": {**common, "observations": [{"resource": "inventory", "fields": {"error": "AccessDenied"}}]},
                "metrics": common,
                "configuration": configuration,
                "changeHistory": common,
            },
        }
        query = {
            "runId": baseline["runId"],
            "alarmArn": baseline["alarmArn"],
            "transitionAt": baseline["transitionAt"],
            "resourceScope": copy.deepcopy(scope),
            "results": [],
        }

        origin, sources = _merge_sources(baseline, query)
        self.assertEqual(origin["resourceScope"], scope)
        bundle_path = Path(self.temp.name) / "scoped-capture.json"
        write_bundle(bundle_path, origin=origin, sources=sources)
        tools = CapturedEvidenceTools.load(bundle_path, reference_time=observed_at)
        result = tools.read_configuration(resource="inventory")
        self.assertEqual(result["scope"], ["inventory"])
        self.assertEqual(result["observations"][0]["function"], scope["functions"]["inventory"])

        conflicting = copy.deepcopy(query)
        conflicting["resourceScope"] = {
            **scope,
            "functions": {**scope["functions"], "inventory": "OtherInventory"},
        }
        with self.assertRaisesRegex(bridge.BridgeError, "resource scopes disagree"):
            _merge_sources(baseline, conflicting)

        trace_meta = {
            "sessionId": "scope-session",
            "runIds": ["scoped-run"],
            "alarms": [baseline["alarmArn"]],
            "transitions": ["2026-11-26T19:46:00.000Z"],
        }
        run_record = {
            "runId": "scoped-run",
            "runtimeSessionId": "scope-session",
            "pk": baseline["alarmArn"],
            "sk": "2026-11-26T19:46:00.000Z",
            "alarmArn": baseline["alarmArn"],
            "resourceScope": copy.deepcopy(scope),
            "captureRef": {
                "bucket": "evidence",
                "baselineKey": "baseline.json",
                "queryResultsKey": "query-results.json",
                "resourceScope": copy.deepcopy(scope),
            },
        }
        self.assertEqual(_run_record(run_record, trace_meta)["resourceScope"], scope)
        run_record["captureRef"]["resourceScope"]["functions"]["inventory"] = "OtherInventory"
        with self.assertRaisesRegex(bridge.BridgeError, "resource scopes disagree"):
            _run_record(run_record, trace_meta)

    def test_narrow_metric_capture_keeps_earlier_metric_metadata_for_replay(self) -> None:
        def metric_entry(name: str, query_id: str) -> dict[str, object]:
            return {
                "Id": query_id,
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/Lambda",
                        "MetricName": name,
                        "Dimensions": [{"Name": "FunctionName", "Value": INVENTORY_FUNCTION}],
                    },
                    "Period": 60,
                    "Stat": "Sum",
                },
                "ReturnData": True,
            }

        metric_query = {
            "metrics": [metric_entry("Throttles", "inv0"), metric_entry("Errors", "inv1")],
            "periodSeconds": 60,
        }
        baseline_metrics = {
            "scope": ["inventory"],
            "window": {"start": "2026-11-26T11:00:00Z", "end": "2026-11-26T11:05:00Z"},
            "observedAt": "2026-11-26T11:05:00Z",
            "completeness": "complete",
            "observations": [
                {
                    "Id": "inv0",
                    "Label": "Throttles",
                    "StatusCode": "Complete",
                    "Timestamps": ["2026-11-26 11:01:00+00:00"],
                    "Values": [0],
                },
                {
                    "Id": "inv1",
                    "Label": "Errors",
                    "StatusCode": "Complete",
                    "Timestamps": ["2026-11-26 11:01:00+00:00"],
                    "Values": [1],
                },
            ],
            "query": metric_query,
        }
        narrow_metrics = {
            **baseline_metrics,
            "query": {"metrics": [metric_entry("Throttles", "inv0")], "periodSeconds": 60},
            "observations": [baseline_metrics["observations"][0]],
        }
        common = {
            "scope": ["inventory"],
            "window": {"start": "2026-11-26T11:00:00Z", "end": "2026-11-26T11:05:00Z"},
            "observedAt": "2026-11-26T11:05:00Z",
            "completeness": "complete",
            "observations": [],
        }
        baseline = {
            "runId": "synthetic-run",
            "alarmArn": "arn:aws:cloudwatch:us-east-1:000000000000:alarm:Synthetic",
            "transitionAt": "2026-11-26T11:05:00Z",
            "observations": {
                "logs": {
                    **common,
                    "observations": [{
                        "resource": "inventory",
                        "timestamp": "2026-11-26T11:04:00Z",
                        "fields": {"requestId": "req", "error": "AccessDenied"},
                    }],
                },
                "metrics": baseline_metrics,
                "configuration": common,
                "changeHistory": common,
            },
        }
        query = {
            "runId": baseline["runId"],
            "alarmArn": baseline["alarmArn"],
            "transitionAt": baseline["transitionAt"],
            "results": [{"tool": "read_metrics", "result": narrow_metrics}],
        }
        origin, sources = _merge_sources(baseline, query)
        bundle_path = Path(self.temp.name) / "metric-capture.json"
        write_bundle(bundle_path, origin=origin, sources=sources)
        tools = CapturedEvidenceTools.load(
            bundle_path,
            reference_time="2026-11-26T11:05:00Z",
        )
        earlier = tools.read_metrics(
            resource="inventory",
            start="2026-11-26T11:00:00Z",
            end="2026-11-26T11:05:00Z",
            metric="Errors",
            period_seconds=60,
        )
        self.assertEqual(earlier["query"]["metrics"][0]["Id"], "inv1")
        self.assertEqual(earlier["observations"][0]["Values"], [1])

    def test_run_record_must_match_trace_session_and_transition(self) -> None:
        trace_meta = {
            "sessionId": "session",
            "runIds": ["run"],
            "alarms": ["arn:aws:cloudwatch:us-east-1:1:alarm:selected"],
            "transitions": ["2026-11-26T19:46:00.400Z"],
        }
        run = {
            "runId": "run",
            "runtimeSessionId": "session",
            "pk": trace_meta["alarms"][0],
            "sk": "2026-11-26T19:46:00.400Z",
            "alarmArn": trace_meta["alarms"][0],
            "captureRef": {
                "bucket": "evidence",
                "baselineKey": "baseline.json",
                "queryResultsKey": "query-results.json",
            },
        }
        self.assertEqual(_run_record(run, trace_meta)["runId"], "run")
        foreign = dict(run, runtimeSessionId="other")
        with self.assertRaisesRegex(BridgeError, "session ID"):
            _run_record(foreign, trace_meta)

    def test_native_and_reviewed_recommendations_verify_the_same_primary_action(self) -> None:
        scenario = json.loads(self.scenario_path.read_text(encoding="utf-8"))
        scenario["metadata"]["expected_recommendation"] = {
            "action": "Restore inventory access", "target": "inventory",
        }
        with self.assertRaisesRegex(BridgeError, "does not match"):
            _verify_native_recommendation(
                scenario,
                {
                    "admissibleRecommendations": [
                        {"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"}
                    ]
                },
            )
        for native, reviewed in (
            (
                {"action": "Restore inventory access", "target": "inventory"},
                {"action": "Restore inventory access", "target": "inventory", "value": "999", "unit": "version"},
            ),
            (
                {"action": "Restore inventory access", "target": "inventory", "value": "75", "unit": "version"},
                {"action": "Restore inventory access", "target": "inventory"},
            ),
        ):
            with self.subTest(native=native, reviewed=reviewed):
                scenario["metadata"]["expected_recommendation"] = native
                _verify_native_recommendation(
                    scenario,
                    {"admissibleRecommendations": [reviewed]},
                )

    def test_native_bridge_requires_a_separate_reviewed_diagnosis(self) -> None:
        scenario = json.loads(self.scenario_path.read_text(encoding="utf-8"))
        scenario["metadata"]["expected_recommendation"] = {
            "action": "Restore inventory access", "target": "inventory",
            "value": "75", "unit": "version",
        }
        with self.assertRaisesRegex(BridgeError, "reviewed.*diagnosis"):
            _native_expectation_document(scenario)

    def test_real_bridge_build_freezes_both_expected_restore_shapes_and_public_task(self) -> None:
        """Exercise the production bridge through its real freeze/candidate boundary."""

        from deterministic_checks import check_report
        from reviewed_cases import load_frozen_case

        source_dir = Path(self.temp.name)
        evidence_path = PUBLIC_EXAMPLE / "evidence.json"
        origin = json.loads(evidence_path.read_text(encoding="utf-8"))["origin"]
        trace_path = source_dir / "original-trace.json"
        trace_path.write_text(
            json.dumps(
                {
                    "spans": [
                        {
                            "traceId": "public-synthetic-trace",
                            "spanId": "public-synthetic-span",
                            "attributes": {
                                "session.id": "public-synthetic-session",
                                "incident.run_id": origin["runId"],
                                "incident.alarm_arn": origin["alarmArn"],
                                "incident.transition_at": origin["transitionAt"],
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        reviewed_diagnosis = (
            "The active Inventory read policy denied GetItem at the cutoff; the same-memory healthy release is available."
        )
        expected_response = "Restore Inventory access using the reviewed native answer."
        for index, expected in enumerate(
            (
                {"action": "Restore inventory access", "target": "inventory"},
                {
                    "action": "Restore inventory access",
                    "target": "inventory",
                    "value": "75",
                    "unit": "version",
                },
            )
        ):
            with self.subTest(expected=expected):
                scenario_path = source_dir / f"scenario-{index}.json"
                output = source_dir / f"bridge-{index}"
                scenario_path.write_text(
                    json.dumps(
                        {
                            "scenario_id": f"public-synthetic-{index}",
                            "metadata": {
                                "generation_id": "public-generation",
                                "reviewed_diagnosis": reviewed_diagnosis,
                                "expected_recommendation": expected,
                                "source": {
                                    "trace_id": "public-synthetic-trace",
                                    "session_id": "public-synthetic-session",
                                },
                            },
                            "turns": [{
                                "input": "Alarm: PublicInventoryDenied\nState: ALARM",
                                "expected_response": expected_response,
                            }],
                        }
                    ),
                    encoding="utf-8",
                )
                args = argparse.Namespace(
                    scenario=scenario_path,
                    trace=trace_path,
                    output=output,
                    bundle=evidence_path,
                    baseline=None,
                    query_results=None,
                    run_record=None,
                    run_table="unused",
                    profile=None,
                    region="us-east-1",
                    reviewed_at=None,
                    affected_service=None,
                )
                result = bridge.build(args)
                self.assertEqual("ready", result["status"])
                frozen_path = output / "case.frozen.json"
                loaded = load_frozen_case(frozen_path, output / "captured-bundle.json")
                self.assertEqual(
                    loaded["case"]["task"],
                    json.loads((output / "candidate-input.json").read_text(encoding="utf-8")),
                )
                self.assertEqual(reviewed_diagnosis, loaded["case"]["expectations"]["diagnosis"])
                actual_expectation = loaded["case"]["expectations"]["admissibleRecommendations"][0]
                self.assertEqual("Restore inventory access", actual_expectation["action"])
                self.assertEqual("inventory", actual_expectation["target"])
                if actual_expectation.get("value") is not None:
                    self.assertEqual(expected, actual_expectation)
                else:
                    self.assertIsNone(actual_expectation.get("unit"))

                assertions = case_assertions(loaded)
                rendered_assertions = "\n".join(assertions)
                self.assertIn(reviewed_diagnosis, rendered_assertions)
                self.assertNotIn(expected_response, rendered_assertions)
                self.assertNotIn("Any Inventory version is acceptable", rendered_assertions)

                for actual in (
                    {"action": "Restore inventory access", "target": "inventory"},
                    {"action": "Restore inventory access", "target": "inventory", "value": None, "unit": None},
                    {"action": "Restore inventory access", "target": "inventory", "value": "75", "unit": "version"},
                    {"action": "Restore inventory access", "target": "inventory", "value": "999", "unit": "version"},
                    {"action": "Increase memory", "target": "inventory", "value": 512, "unit": "MB"},
                ):
                    report = json.loads((PUBLIC_EXAMPLE / "report.json").read_text(encoding="utf-8"))
                    report["recommendation"] = actual
                    result = check_report(report, loaded)
                    findings = result["findings"]
                    if actual["action"] == "Restore inventory access":
                        self.assertEqual("pass", findings["action"]["verdict"])
                        self.assertEqual("pass", findings["target"]["verdict"])
                        self.assertEqual("pass", findings["target_value"]["verdict"])
                    else:
                        self.assertEqual("fail", findings["action"]["verdict"])
                        self.assertEqual("pass", findings["target"]["verdict"])
                        self.assertEqual("fail", findings["target_value"]["verdict"])

    def test_exact_native_response_stays_in_frozen_evaluator_input_only(self) -> None:
        case = json.loads((PUBLIC_EXAMPLE / "case.json").read_text(encoding="utf-8"))
        expected_response = "Exact audience wording: preserve the recovered access policy."
        case["expectations"]["diagnosis"] = expected_response
        case_path = Path(self.temp.name) / "case.json"
        frozen_path = Path(self.temp.name) / "case.frozen.json"
        case_path.write_text(json.dumps(case), encoding="utf-8")
        bridge.freeze_case(
            case_path,
            PUBLIC_EXAMPLE / "evidence.json",
            frozen_path,
        )
        frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
        candidate = bridge.candidate_input(
            frozen_path,
            PUBLIC_EXAMPLE / "evidence.json",
        )
        self.assertEqual(frozen["case"]["expectations"]["diagnosis"], expected_response)
        self.assertNotIn(expected_response, json.dumps(candidate, ensure_ascii=False))

    def test_build_retry_after_validation_failure_has_no_partial_output(self) -> None:
        source_dir = Path(self.temp.name)
        trace_path = source_dir / "trace.json"
        trace_path.write_text("{}", encoding="utf-8")
        scenario = json.loads(self.scenario_path.read_text(encoding="utf-8"))
        scenario["metadata"]["expected_recommendation"] = {
            "action": "Restore inventory access",
            "target": "inventory",
            "value": "75",
            "unit": "version",
        }
        scenario["metadata"]["reviewed_diagnosis"] = (
            "The active Inventory role denied GetItem at the reviewed cutoff."
        )
        self.scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
        bundle_path = source_dir / "bundle.json"
        source_window = {
            "start": "2026-11-26T11:00:00Z",
            "end": "2026-11-26T11:05:00Z",
        }
        source = {
            "scope": ["inventory"],
            "window": source_window,
            "observedAt": "2026-11-26T11:05:00Z",
            "completeness": "complete",
            "truncated": False,
            "observations": [],
        }
        bundle_path.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "origin": {
                        "alarmArn": "arn:aws:cloudwatch:us-east-1:000000000000:alarm:Synthetic",
                        "transitionAt": "2026-11-26T11:05:00Z",
                        "runId": "synthetic-run",
                        "accountId": "000000000000",
                        "region": "us-east-1",
                        "referenceTime": "2026-11-26T11:05:00Z",
                    },
                    "sources": {name: source for name in bridge.SOURCES},
                }
            ),
            encoding="utf-8",
        )
        args = argparse.Namespace(
            scenario=self.scenario_path,
            trace=trace_path,
            expectations=None,
            output=source_dir / "bridge",
            bundle=bundle_path,
            baseline=None,
            query_results=None,
            run_record=None,
            run_table="SyntheticRunTable",
            profile=None,
            region="us-east-1",
            reviewed_at=None,
            case_id=None,
            affected_service=None,
        )
        trace_meta = {}
        with patch.object(bridge, "_trace", return_value=trace_meta), patch.object(
            bridge, "_resource", return_value="inventory"
        ), patch.object(
            bridge, "_references", return_value=[]
        ), patch.object(bridge, "validate_case", return_value=({"status": "incomplete"}, None)):
            with self.assertRaisesRegex(BridgeError, "did not reach ready"):
                bridge.build(args)
        self.assertFalse(args.output.exists())

        def fake_freeze(_case: Path, _bundle: Path, frozen: Path) -> dict[str, str]:
            bridge._write(frozen, {"synthetic": True})
            return {"caseSha256": "a" * 64}

        def run_success() -> dict[str, object]:
            with patch.object(bridge, "_trace", return_value=trace_meta), patch.object(
                bridge, "_resource", return_value="inventory"
            ), patch.object(
                bridge, "_references", return_value=[]
            ), patch.object(bridge, "validate_case", return_value=({"status": "ready"}, None)), patch.object(
                bridge, "freeze_case", side_effect=fake_freeze
            ), patch.object(bridge, "candidate_input", return_value={"synthetic": True}):
                return bridge.build(args)

        result = run_success()

        self.assertEqual(result["status"], "ready")
        generated_case = json.loads((args.output / "case.json").read_text(encoding="utf-8"))
        self.assertEqual(
            scenario["metadata"]["reviewed_diagnosis"],
            generated_case["expectations"]["diagnosis"],
        )
        self.assertNotIn(
            scenario["turns"][0]["expected_response"],
            generated_case["expectations"]["diagnosis"],
        )
        self.assertNotIn(
            "Any Inventory version is acceptable",
            json.dumps(generated_case["expectations"], ensure_ascii=False),
        )
        self.assertTrue(result["caseId"].startswith("native.inventory."))
        self.assertNotIn("synthetic-trace", result["caseId"])
        self.assertTrue((args.output / "bridge-manifest.json").is_file())
        self.assertEqual(
            sorted(path.name for path in args.output.iterdir()),
            sorted(bridge.BRIDGE_ARTIFACTS),
        )

        first_manifest = (args.output / "bridge-manifest.json").read_bytes()
        reused = run_success()
        self.assertTrue(reused["reusedExisting"])
        self.assertEqual((args.output / "bridge-manifest.json").read_bytes(), first_manifest)
        self.assertEqual(list(source_dir.glob("bridge.archive.*")), [])

        scenario["metadata"]["expected_recommendation"]["value"] = "76"
        self.scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
        with patch.object(bridge, "_trace", return_value=trace_meta), patch.object(
            bridge, "_resource", return_value="inventory"
        ), patch.object(
            bridge, "_references", return_value=[]
        ), patch.object(bridge, "validate_case", return_value=({"status": "incomplete"}, None)):
            with self.assertRaisesRegex(BridgeError, "did not reach ready"):
                bridge.build(args)
        self.assertEqual((args.output / "bridge-manifest.json").read_bytes(), first_manifest)
        self.assertEqual(list(source_dir.glob("bridge.archive.*")), [])

        replaced = run_success()
        archive = Path(replaced["archivedPreviousOutput"])
        self.assertTrue(archive.is_dir())
        self.assertEqual((archive / "bridge-manifest.json").read_bytes(), first_manifest)
        self.assertNotEqual((args.output / "bridge-manifest.json").read_bytes(), first_manifest)


if __name__ == "__main__":
    unittest.main()
