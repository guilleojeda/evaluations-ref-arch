import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError


ROOT = Path(__file__).resolve().parents[1]
download = runpy.run_path(str(ROOT / "talk/scripts/download-case.py"))["download"]


class DownloadCaseTest(unittest.TestCase):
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
