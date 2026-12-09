"""Publish a reviewed Fixed case or download its numbered AgentCore version."""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from time import sleep

import boto3
from botocore.exceptions import BotoCoreError, ClientError


def read_case(client, dataset, version, trace):
    for attempt in range(6):
        try:
            page = client.list_dataset_examples(datasetId=dataset, datasetVersion=version)
            break
        except ClientError as error:
            if error.response["Error"]["Code"] != "ResourceNotFoundException" or attempt == 5:
                raise
            if attempt == 0:
                print("Waiting for the published dataset version to become visible.", file=sys.stderr)
            sleep(3)
    examples = page["examples"]
    if page.get("datasetVersion") != version or page.get("nextToken") or len(examples) != 1:
        raise ValueError(f"Dataset version {version} must contain exactly one example.")
    case = examples[0]
    metadata = case.get("metadata") if isinstance(case, dict) else None
    source = metadata.get("source") if isinstance(metadata, dict) else None
    if not isinstance(source, dict) or source.get("trace_id") != trace:
        raise ValueError("This case belongs to a different investigation trace.")
    return case


def wait_active(client, dataset, version):
    for attempt in range(45):
        try:
            state = client.get_dataset(datasetId=dataset, datasetVersion=version)["status"]
        except ClientError as error:
            if error.response["Error"]["Code"] != "ResourceNotFoundException" or version == "DRAFT":
                raise
            state = "CREATING"
        if state == "ACTIVE":
            return
        if state not in {"CREATING", "UPDATING"}:
            raise ValueError(f"Dataset {dataset} v{version} is {state}.")
        if attempt < 44:
            sleep(2)
    raise ValueError(f"Dataset {dataset} v{version} is still pending. Rerun the same command.")


def publish_reviewed(client, dataset, trace, review):
    if not isinstance(review, dict) or set(review) != {"expected_response", "expected_recommendation"}:
        raise ValueError("Supply expected_response and expected_recommendation in the review JSON.")
    recommendation = review["expected_recommendation"]
    if (not isinstance(review["expected_response"], str) or not review["expected_response"].strip()
            or not isinstance(recommendation, dict) or set(recommendation) != {"action", "target"}
            or not all(isinstance(v, str) and v.strip() for v in recommendation.values())):
        raise ValueError("Supply the expected response text and the reviewed action and target.")
    wait_active(client, dataset, "DRAFT")
    original = read_case(client, dataset, "DRAFT", trace)
    turns = original.get("turns")
    if not isinstance(turns, list) or len(turns) != 1 or not isinstance(turns[0], dict):
        raise ValueError("Choose the Fixed draft with one turn for this investigation.")
    wanted = deepcopy(original)
    wanted["turns"][0]["expected_response"] = review["expected_response"]
    wanted["metadata"]["expected_recommendation"] = recommendation

    page = client.list_dataset_versions(datasetId=dataset)
    versions = [row["datasetVersion"] for row in page["versions"]]
    if page.get("nextToken") or versions not in ([], ["1"]):
        raise ValueError("Choose the new single-case dataset created for this performance.")
    if not versions:
        # Repeating the same command after a lost response reuses each operation's token.
        identity = json.dumps([dataset, trace, wanted], sort_keys=True).encode()
        if original != wanted:
            client.update_dataset_examples(datasetId=dataset, examples=[wanted],
                                           clientToken=sha256(b"update:" + identity).hexdigest())
            wait_active(client, dataset, "DRAFT")
        if read_case(client, dataset, "DRAFT", trace) != wanted:
            raise ValueError("The saved draft differs from the reviewed case. Publication stopped.")
        result = client.create_dataset_version(datasetId=dataset,
                                               clientToken=sha256(b"publish:" + identity).hexdigest())
        if result["datasetVersion"] != "1":
            raise ValueError("AgentCore returned an unexpected dataset version.")
    wait_active(client, dataset, "1")
    if read_case(client, dataset, "1", trace) != wanted:
        raise ValueError("Published version 1 differs from the reviewed case.")
    return "1"


def download(client, dataset, version, trace, output):
    if not re.fullmatch(r"[1-9][0-9]*", version):
        raise ValueError("Choose a numbered published dataset version.")
    case = read_case(client, dataset, version, trace)
    data = json.dumps(case, indent=2).encode("utf-8") + b"\n"
    if output.exists():
        if output.read_bytes() != data:
            raise ValueError(f"{output} already contains a different case.")
        return
    staging = NamedTemporaryFile(dir=output.parent, delete=False)
    try:
        with staging:
            staging.write(data)
        os.link(staging.name, output)
    finally:
        Path(staging.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dataset", help="AgentCore dataset ID.")
    source.add_argument("--dataset-name", help="Exact name entered in Add to dataset.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--version", help="Download an existing numbered version (read only).")
    mode.add_argument("--review", type=Path, help="Publish the two reviewed fields from this JSON file.")
    parser.add_argument("--trace", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        client = boto3.client("bedrock-agentcore-control", region_name="us-east-1")
        dataset = args.dataset
        if args.dataset_name is not None:
            pages = client.get_paginator("list_datasets").paginate()
            matches = [row["datasetId"] for page in pages for row in page["datasets"]
                       if row["datasetName"] == args.dataset_name]
            if len(matches) != 1:
                raise ValueError("Expected one dataset with that exact name. Check the name or use --dataset ID.")
            dataset = matches[0]
        version = args.version
        if args.review is not None:
            review = json.loads(args.review.read_text(encoding="utf-8"))
            version = publish_reviewed(client, dataset, args.trace, review)
        download(client, dataset, version, args.trace, args.output)
    except (ValueError, OSError, BotoCoreError, ClientError) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"Dataset {dataset} v{version}, trace {args.trace}\n{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
