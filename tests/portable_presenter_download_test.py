import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError


ROOT = Path(__file__).resolve().parents[1]
download_case = runpy.run_path(str(ROOT / "talk/scripts/download-case.py"))
download = download_case["download"]
publish_reviewed = download_case["publish_reviewed"]


REVIEW = {
    "expected_response": "The order should be denied.",
    "expected_recommendation": {"action": "deny", "target": "the order"},
}


def reviewed_case(trace="opening"):
    return {
        "input": {"prompt": "Can this order be fulfilled?"},
        "turns": [{"role": "assistant", "expected_response": "old response"}],
        "metadata": {
            "source": {"trace_id": trace},
            "expected_recommendation": {"action": "old", "target": "old target"},
        },
    }


class LostPublishResponse(RuntimeError):
    pass


class DatasetClient:
    def __init__(self, draft, published=None, mutate_extra=False, lose_publish=False):
        self.draft = json.loads(json.dumps(draft))
        self.published = json.loads(json.dumps(published)) if published else None
        self.mutate_extra = mutate_extra
        self.lose_publish = lose_publish
        self.calls = []

    def get_dataset(self, **kwargs):
        self.calls.append(("get_dataset", kwargs))
        return {"status": "ACTIVE"}

    def list_dataset_examples(self, **kwargs):
        self.calls.append(("list_dataset_examples", kwargs))
        version = kwargs["datasetVersion"]
        case = self.draft if version == "DRAFT" else self.published
        if case is None:
            raise AssertionError(f"unexpected read of {version}")
        return {"datasetVersion": version, "examples": [json.loads(json.dumps(case))]}

    def list_dataset_versions(self, **kwargs):
        self.calls.append(("list_dataset_versions", kwargs))
        versions = [] if self.published is None else [{"datasetVersion": "1"}]
        return {"versions": versions}

    def update_dataset_examples(self, **kwargs):
        self.calls.append(("update_dataset_examples", kwargs))
        self.draft = json.loads(json.dumps(kwargs["examples"][0]))
        if self.mutate_extra:
            self.draft["input"]["unexpected"] = True

    def create_dataset_version(self, **kwargs):
        self.calls.append(("create_dataset_version", kwargs))
        self.published = json.loads(json.dumps(self.draft))
        if self.lose_publish:
            self.lose_publish = False
            raise LostPublishResponse("publish response was lost")
        return {"datasetVersion": "1"}

    def calls_named(self, name):
        return [kwargs for called, kwargs in self.calls if called == name]


class DownloadCaseTest(unittest.TestCase):
    def test_publish_reviewed_creates_then_reuses_matching_version_without_writes(self):
        client = DatasetClient(reviewed_case())

        self.assertEqual(publish_reviewed(client, "dataset", "opening", REVIEW), "1")
        expected = reviewed_case()
        expected["turns"][0]["expected_response"] = REVIEW["expected_response"]
        expected["metadata"]["expected_recommendation"] = REVIEW["expected_recommendation"]
        self.assertEqual(client.published, expected)
        self.assertEqual(len(client.calls_named("update_dataset_examples")), 1)
        self.assertEqual(len(client.calls_named("create_dataset_version")), 1)
        update = client.calls_named("update_dataset_examples")[0]
        self.assertEqual(update["examples"], [expected])

        client.calls.clear()
        self.assertEqual(publish_reviewed(client, "dataset", "opening", REVIEW), "1")
        self.assertFalse(client.calls_named("update_dataset_examples"))
        self.assertFalse(client.calls_named("create_dataset_version"))

    def test_publish_reviewed_rejects_wrong_trace_before_any_write(self):
        client = DatasetClient(reviewed_case(trace="different"))

        with self.assertRaisesRegex(ValueError, "different investigation trace"):
            publish_reviewed(client, "dataset", "opening", REVIEW)

        self.assertFalse(client.calls_named("update_dataset_examples"))
        self.assertFalse(client.calls_named("create_dataset_version"))

    def test_publish_reviewed_stops_when_update_changes_an_unreviewed_field(self):
        client = DatasetClient(reviewed_case(), mutate_extra=True)

        with self.assertRaisesRegex(ValueError, "saved draft differs"):
            publish_reviewed(client, "dataset", "opening", REVIEW)

        self.assertEqual(len(client.calls_named("update_dataset_examples")), 1)
        self.assertFalse(client.calls_named("create_dataset_version"))

    def test_publish_reviewed_rejects_different_existing_version_without_overwriting(self):
        existing = reviewed_case()
        existing["turns"][0]["expected_response"] = "a different reviewed response"
        client = DatasetClient(reviewed_case(), published=existing)

        with self.assertRaisesRegex(ValueError, "Published version 1 differs"):
            publish_reviewed(client, "dataset", "opening", REVIEW)

        self.assertFalse(client.calls_named("update_dataset_examples"))
        self.assertFalse(client.calls_named("create_dataset_version"))
        self.assertEqual(client.published, existing)

    def test_publish_reviewed_rerun_after_lost_publish_response_does_not_create_twice(self):
        client = DatasetClient(reviewed_case(), lose_publish=True)

        with self.assertRaises(LostPublishResponse):
            publish_reviewed(client, "dataset", "opening", REVIEW)
        first_create = client.calls_named("create_dataset_version")[0]
        first_update = client.calls_named("update_dataset_examples")[0]

        self.assertEqual(publish_reviewed(client, "dataset", "opening", REVIEW), "1")
        self.assertEqual(len(client.calls_named("create_dataset_version")), 1)
        self.assertEqual(len(client.calls_named("update_dataset_examples")), 1)
        other = DatasetClient(reviewed_case())
        publish_reviewed(other, "dataset", "opening", REVIEW)
        self.assertEqual(
            first_create["clientToken"],
            other.calls_named("create_dataset_version")[0]["clientToken"],
        )
        self.assertEqual(
            first_update["clientToken"],
            other.calls_named("update_dataset_examples")[0]["clientToken"],
        )

    def test_newly_published_version_becomes_visible(self):
        missing = ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "ListDatasetExamples")
        case = {"metadata": {"source": {"trace_id": "opening"}}}
        client = Mock()
        with TemporaryDirectory() as directory, patch.dict(download.__globals__, sleep=Mock()):
            output = Path(directory) / "denial-case.json"
            client.list_dataset_examples.side_effect = [missing, {"datasetVersion": "1", "examples": [case]}]
            download(client, "dataset", "1", "opening", output)
            self.assertEqual(json.loads(output.read_bytes()), case)
            output.unlink()
            client.list_dataset_examples.reset_mock(side_effect=True)
            client.list_dataset_examples.side_effect = missing
            with self.assertRaises(ClientError):
                download(client, "dataset", "2", "opening", output)
            self.assertEqual(client.list_dataset_examples.call_count, 6)
            self.assertFalse(output.exists())

    def test_only_saves_the_numbered_single_example_for_the_selected_trace(self):
        case = {"metadata": {"source": {"trace_id": "opening"}}}
        page = {"datasetVersion": "1", "examples": [case]}
        with TemporaryDirectory() as directory:
            output = Path(directory) / "denial-case.json"
            client = Mock()
            for candidate in (
                {**page, "datasetVersion": "DRAFT"},
                {**page, "examples": []},
                {**page, "examples": [case, case]},
                {**page, "nextToken": "another-page"},
                {**page, "examples": [{"metadata": {"source": {"trace_id": "other"}}}]},
            ):
                with self.subTest(candidate=candidate):
                    client.list_dataset_examples.return_value = candidate
                    with self.assertRaises(ValueError):
                        download(client, "dataset", "1", "opening", output)
                    self.assertFalse(output.exists())
            client.list_dataset_examples.return_value = page
            download(client, "dataset", "1", "opening", output)
            download(client, "dataset", "1", "opening", output)
            client.list_dataset_examples.assert_called_with(datasetId="dataset", datasetVersion="1")
            self.assertEqual(json.loads(output.read_bytes()), case)
            output.write_bytes(b"previous evidence")
            with self.assertRaisesRegex(ValueError, "different case"):
                download(client, "dataset", "1", "opening", output)
            self.assertEqual(output.read_bytes(), b"previous evidence")
