"""Focused offline tests for the reviewed Fixed-case publisher."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import talk_dataset  # noqa: E402


TRACE_ID = "trace-live"
SOURCE_SESSION = "session-live"


def draft_example(trace_id: str = TRACE_ID) -> dict:
    return {
        "exampleId": "example-1",
        "scenario_id": "example-1",
        "metadata": {
            "generation_id": "generation-1",
            "source": {
                "trace_id": trace_id,
                "session_id": SOURCE_SESSION,
                "cloudwatch_logs": {"log_group_names": ["/aws/agent/live"]},
            },
            "operator_note": "preserve this field",
        },
        "turns": [{"input": "alarm input", "tool_history": ["read_configuration"]}],
    }


class FakeControlPlane:
    def __init__(self, *, lose_update: bool = False, lose_publish: bool = False) -> None:
        self.example = draft_example()
        self.versions: dict[str, dict] = {}
        self.update_calls = 0
        self.publish_calls = 0
        self.lose_update = lose_update
        self.lose_publish = lose_publish

    def get_dataset(self, *, datasetId: str, datasetVersion: str | None = None) -> dict:
        return {
            "datasetId": datasetId,
            "datasetVersion": datasetVersion or "DRAFT",
            "status": "ACTIVE",
            "draftStatus": "MODIFIED",
            "exampleCount": 1,
        }

    def list_dataset_examples(self, *, datasetId: str, datasetVersion: str | None = None) -> dict:
        if datasetVersion is None or datasetVersion == "DRAFT":
            return {"datasetId": datasetId, "datasetVersion": "DRAFT", "examples": [copy.deepcopy(self.example)]}
        return {
            "datasetId": datasetId,
            "datasetVersion": datasetVersion,
            "examples": [copy.deepcopy(self.versions[datasetVersion])],
        }

    def update_dataset_examples(self, *, datasetId: str, clientToken: str, examples: list[dict]) -> dict:
        self.update_calls += 1
        self.example = copy.deepcopy(examples[0])
        if self.lose_update:
            raise TimeoutError("response lost after update")
        return {"datasetId": datasetId, "updatedCount": 1, "ResponseMetadata": {"RequestId": "update-1"}}

    def list_dataset_versions(self, *, datasetId: str) -> dict:
        return {"datasetId": datasetId, "versions": [{"datasetVersion": version} for version in self.versions]}

    def create_dataset_version(self, *, datasetId: str, clientToken: str) -> dict:
        self.publish_calls += 1
        version = str(len(self.versions) + 1)
        self.versions[version] = copy.deepcopy(self.example)
        response = {"datasetId": datasetId, "datasetVersion": version, "ResponseMetadata": {"RequestId": "publish-1"}}
        if self.lose_publish:
            raise TimeoutError("response lost after publish")
        return response


def update_args(receipt: Path, state: Path | None = None) -> argparse.Namespace:
    return argparse.Namespace(
        dataset_id="dataset-live",
        trace_id=TRACE_ID,
        expected_response="Recommend restoring Inventory access.",
        action="Restore inventory access",
        target="inventory",
        value="187",
        unit="version",
        receipt=receipt,
        state=state,
    )


class TalkDatasetTests(unittest.TestCase):
    def test_source_trace_is_checked_before_update(self) -> None:
        client = FakeControlPlane()
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "update.json"
            args = update_args(receipt)
            args.trace_id = "different-trace"
            with self.assertRaisesRegex(talk_dataset.DatasetError, "differs from requested trace"):
                talk_dataset.update_draft(client, args)
        self.assertEqual(client.update_calls, 0)

    def test_update_preserves_nonlabel_fields_and_reconciles_lost_response(self) -> None:
        client = FakeControlPlane(lose_update=True)
        original = copy.deepcopy(client.example)
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "update.json"
            args = update_args(receipt)
            with self.assertRaisesRegex(talk_dataset.DatasetError, "response was lost"):
                talk_dataset.update_draft(client, args)
            client.lose_update = False
            result = talk_dataset.update_draft(client, args)
            self.assertEqual(result["write"], "none")
            self.assertEqual(client.update_calls, 1)
            self.assertEqual(client.example["exampleId"], original["exampleId"])
            self.assertEqual(client.example["metadata"]["source"], original["metadata"]["source"])
            self.assertEqual(client.example["metadata"]["operator_note"], original["metadata"]["operator_note"])
            self.assertEqual(client.example["turns"][0]["input"], original["turns"][0]["input"])
            self.assertEqual(client.example["metadata"]["expected_recommendation"], {"action": "Restore inventory access", "target": "inventory", "value": "187", "unit": "version"})

    def test_update_can_replace_only_an_existing_reviewed_expectation(self) -> None:
        client = FakeControlPlane()
        client.example["metadata"]["expected_recommendation"] = {"action": "Restore inventory access", "target": "inventory", "value": "186", "unit": "version"}
        client.example["turns"][0]["expected_response"] = "old reviewed response"
        with tempfile.TemporaryDirectory() as directory:
            result = talk_dataset.update_draft(client, update_args(Path(directory) / "update.json"))
        self.assertEqual(result["write"], "updated")
        self.assertEqual(client.update_calls, 1)
        self.assertEqual(client.example["metadata"]["expected_recommendation"]["value"], "187")

    def test_publish_reconciles_lost_response_without_second_version(self) -> None:
        client = FakeControlPlane(lose_publish=True)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            update_receipt = root / "update.json"
            talk_dataset.update_draft(client, update_args(update_receipt))
            publish_receipt = root / "publish.json"
            publish_args = argparse.Namespace(update_receipt=update_receipt, receipt=publish_receipt)
            with self.assertRaisesRegex(talk_dataset.DatasetError, "publish response was lost"):
                talk_dataset.publish(client, publish_args)
            client.lose_publish = False
            result = talk_dataset.publish(client, publish_args)
            self.assertEqual(result["datasetVersion"], "1")
            self.assertEqual(result["write"], "none")
            self.assertEqual(client.publish_calls, 1)
            self.assertEqual(len(client.versions), 1)

    def test_publish_rechecks_source_trace_before_create(self) -> None:
        client = FakeControlPlane()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            update_receipt = root / "update.json"
            talk_dataset.update_draft(client, update_args(update_receipt))
            client.example["metadata"]["source"]["trace_id"] = "another-trace"
            with self.assertRaisesRegex(talk_dataset.DatasetError, "differs from requested trace"):
                talk_dataset.publish(client, argparse.Namespace(update_receipt=update_receipt, receipt=root / "publish.json"))
        self.assertEqual(client.publish_calls, 0)


if __name__ == "__main__":
    unittest.main()
