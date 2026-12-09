"""Save the published AgentCore example for the investigation on screen."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from time import sleep

import boto3
from botocore.exceptions import BotoCoreError, ClientError


def download(client, dataset, version, trace, output):
    if not re.fullmatch(r"[1-9][0-9]*", version):
        raise ValueError("Choose a numbered published dataset version.")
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
        raise ValueError("The published version must contain exactly one example.")
    case = examples[0]
    if case.get("metadata", {}).get("source", {}).get("trace_id") != trace:
        raise ValueError("This case belongs to a different investigation trace.")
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
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--trace", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        client = boto3.client("bedrock-agentcore-control", region_name="us-east-1")
        download(client, args.dataset, args.version, args.trace, args.output)
    except (ValueError, OSError, BotoCoreError, ClientError) as error:
        print(error, file=sys.stderr)
        return 2
    print(f"Dataset {args.dataset} v{args.version}, trace {args.trace}\n{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
