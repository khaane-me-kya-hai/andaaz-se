"""Small, lazy DynamoDB adapter for owner-keyed items and atomic writes."""

from collections.abc import Iterator
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings, settings


class PersistenceError(RuntimeError):
    """An AWS persistence operation could not be completed or verified."""


class PersistenceConflict(PersistenceError):
    """A conditional write rejected a stale or conflicting operation."""


_SERIALIZER = TypeSerializer()
_DESERIALIZER = TypeDeserializer()


def _encode(values: dict) -> dict:
    return {key: _SERIALIZER.serialize(value) for key, value in values.items()}


def _decode(values: dict) -> dict:
    return {key: _DESERIALIZER.deserialize(value) for key, value in values.items()}


ABSENT = "attribute_not_exists(PK)"


class DynamoTable:
    def __init__(self, *, client: Any = None, config: Settings | None = None, table_name: str | None = None) -> None:
        self._config = config or settings
        self._instance = client
        self._table_name = table_name if table_name is not None else self._config.aws_dynamodb_table

    @property
    def name(self) -> str:
        if not self._table_name:
            raise PersistenceError("AWS_DYNAMODB_TABLE must identify the configured table")
        return self._table_name

    def _client(self):
        if self._instance is None:
            profile = self._config.aws_profile
            session = boto3.Session(profile_name=profile) if profile else boto3
            self._instance = session.client("dynamodb", region_name=self._config.aws_region)
        return self._instance

    def _call(self, operation: str, **kwargs):
        try:
            return getattr(self._client(), operation)(**kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "Unknown")
            failed_condition = any(
                item.get("Code") == "ConditionalCheckFailed" for item in exc.response.get("CancellationReasons", [])
            )
            if code == "ConditionalCheckFailedException" or (code == "TransactionCanceledException" and failed_condition):
                raise PersistenceConflict("The DynamoDB write condition no longer holds") from exc
            raise PersistenceError(f"DynamoDB {operation} failed with AWS error {code}") from exc
        except BotoCoreError as exc:
            raise PersistenceError(f"DynamoDB {operation} did not complete: {type(exc).__name__}") from exc

    def get(self, pk: str, sk: str) -> dict | None:
        response = self._call("get_item", TableName=self.name, Key=_encode({"PK": pk, "SK": sk}), ConsistentRead=True)
        return _decode(response["Item"]) if "Item" in response else None

    def query(self, pk: str, prefix: str, *, start_after: str | None = None) -> Iterator[dict]:
        request = {
            "TableName": self.name, "ConsistentRead": True,
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "ExpressionAttributeValues": _encode({":pk": pk, ":prefix": prefix}),
        }
        if start_after is not None:
            request["ExclusiveStartKey"] = _encode({"PK": pk, "SK": start_after})
        while True:
            page = self._call("query", **request)
            yield from (_decode(item) for item in page.get("Items", []))
            if not page.get("LastEvaluatedKey"):
                break
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def put(self, item: dict, condition: str | None = ABSENT, values: dict | None = None) -> dict:
        return {"Put": self._condition(condition, values, Item=_encode(item))}

    def check(self, pk: str, sk: str, condition: str, values: dict) -> dict:
        return {"ConditionCheck": self._condition(condition, values, Key=_encode({"PK": pk, "SK": sk}))}

    def _condition(self, condition: str | None, values: dict | None, **parameters) -> dict:
        result = {"TableName": self.name, **parameters}
        if condition is not None:
            result["ConditionExpression"] = condition
        if values:
            result["ExpressionAttributeValues"] = _encode(values)
        return result

    def commit(self, *operations: dict) -> None:
        self._call("transact_write_items", TransactItems=list(operations))
