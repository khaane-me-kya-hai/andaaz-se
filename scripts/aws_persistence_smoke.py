"""Optional, manually approved AWS storage smoke check. Never calls AI services."""

from __future__ import annotations

import argparse
import hashlib
import os
from typing import Any

from botocore.config import Config


def run_storage_smoke(
    s3_client: Any, dynamodb_client: Any, *, bucket: str, table: str, run_id: str,
) -> str:
    """Perform one S3 and one DynamoDB round trip, then clean up both sentinels."""
    if not bucket or not table or not run_id or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for char in run_id):
        raise ValueError("Bucket, table, and a safe isolated run ID are required")
    key = f"artifacts/smoke/{run_id}.txt"
    pk, sk = f"SMOKE#{run_id}", "PERSISTENCE"
    payload = f"andaaz-se persistence smoke {run_id}".encode("utf-8")
    failure: BaseException | None = None
    try:
        s3_client.put_object(Bucket=bucket, Key=key, Body=payload, ContentType="text/plain")
        response = s3_client.get_object(Bucket=bucket, Key=key)
        if response["Body"].read() != payload:
            raise RuntimeError("S3 smoke object did not round-trip exactly")
        item = {"PK": {"S": pk}, "SK": {"S": sk}, "run_id": {"S": run_id},
                "payload_sha256": {"S": hashlib.sha256(payload).hexdigest()}}
        dynamodb_client.put_item(TableName=table, Item=item)
        restored = dynamodb_client.get_item(
            TableName=table, Key={"PK": {"S": pk}, "SK": {"S": sk}}, ConsistentRead=True,
        ).get("Item")
        if restored != item:
            raise RuntimeError("DynamoDB smoke item did not round-trip exactly")
        return "S3 and DynamoDB smoke round trips succeeded"
    except BaseException as exc:
        failure = exc
        raise
    finally:
        cleanup_errors: list[Exception] = []
        for operation in (
            lambda: dynamodb_client.delete_item(TableName=table, Key={"PK": {"S": pk}, "SK": {"S": sk}}),
            lambda: s3_client.delete_object(Bucket=bucket, Key=key),
        ):
            try:
                operation()
            except Exception as exc:  # Cleanup is best-effort but visible to the workflow logs.
                cleanup_errors.append(exc)
        if cleanup_errors and failure is None:
            raise RuntimeError("AWS smoke check succeeded but sentinel cleanup failed") from cleanup_errors[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--table", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--region", default=os.getenv("AWS_REGION", "ap-southeast-2"))
    args = parser.parse_args()
    import boto3

    config = Config(retries={"total_max_attempts": 1, "mode": "standard"})
    session = boto3.Session(region_name=args.region)
    message = run_storage_smoke(
        session.client("s3", config=config),
        session.client("dynamodb", config=config),
        bucket=args.bucket, table=args.table, run_id=args.run_id,
    )
    print(message)


if __name__ == "__main__":
    main()
