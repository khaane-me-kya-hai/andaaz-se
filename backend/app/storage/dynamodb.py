"""Lazy, typed DynamoDB access for the single-table persistence layer."""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings, settings


class PersistenceError(RuntimeError):
    """A durable persistence operation failed or could not be confirmed."""


class PersistenceConflict(PersistenceError):
    """A conditional write detected stale or conflicting state."""


_SERIALIZER = TypeSerializer()
_DESERIALIZER = TypeDeserializer()


def _encode(values: dict[str, Any]) -> dict[str, Any]:
    return {key: _SERIALIZER.serialize(value) for key, value in values.items()}


def _decode(values: dict[str, Any]) -> dict[str, Any]:
    return {key: _DESERIALIZER.deserialize(value) for key, value in values.items()}


ABSENT = "attribute_not_exists(PK)"


class DynamoTable:
    """A minimal wrapper over one DynamoDB table with strong point reads."""

    def __init__(
        self, *, client: Any | None = None, config: Settings | None = None,
        table_name: str | None = None,
    ) -> None:
        self.config = config or settings
        self._instance = client
        self._table_name = table_name if table_name is not None else self.config.aws_dynamodb_table

    @property
    def name(self) -> str:
        if not self._table_name:
            raise PersistenceError("AWS_DYNAMODB_TABLE must identify the configured table")
        return self._table_name

    def _client(self) -> Any:
        if self._instance is None:
            profile = self.config.aws_profile
            session = boto3.Session(profile_name=profile) if profile else boto3.Session()
            self._instance = session.client("dynamodb", region_name=self.config.aws_region)
        return self._instance

    def _call(self, operation: str, **kwargs: Any) -> Any:
        try:
            return getattr(self._client(), operation)(**kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "Unknown")
            reasons = exc.response.get("CancellationReasons", [])
            if code == "ConditionalCheckFailedException" or (
                code == "TransactionCanceledException"
                and any(item.get("Code") == "ConditionalCheckFailed" for item in reasons)
            ):
                raise PersistenceConflict("A DynamoDB condition rejected stale or conflicting state") from exc
            raise PersistenceError(f"DynamoDB {operation} failed with AWS error {code}") from exc
        except BotoCoreError as exc:
            raise PersistenceError(f"DynamoDB {operation} did not complete: {type(exc).__name__}") from exc

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        response = self._call(
            "get_item", TableName=self.name, Key=_encode({"PK": pk, "SK": sk}), ConsistentRead=True,
        )
        return _decode(response["Item"]) if response.get("Item") else None

    def query(
        self, pk: str, prefix: str, *, start_after: str | None = None, page_size: int = 100,
    ) -> Iterator[dict[str, Any]]:
        cursor = start_after
        while True:
            page, cursor = self.query_page(pk, prefix, start_after=cursor, limit=page_size)
            yield from page
            if cursor is None:
                return

    def query_page(
        self, pk: str, prefix: str, *, start_after: str | None = None, limit: int = 100,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Read one strongly consistent, owner-partitioned page and return its SK cursor."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        request: dict[str, Any] = {
            "TableName": self.name,
            "ConsistentRead": True,
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "ExpressionAttributeValues": _encode({":pk": pk, ":prefix": prefix}),
            "Limit": limit,
        }
        if start_after is not None:
            request["ExclusiveStartKey"] = _encode({"PK": pk, "SK": start_after})
        page = self._call("query", **request)
        last_key = _decode(page["LastEvaluatedKey"]).get("SK") if page.get("LastEvaluatedKey") else None
        return [_decode(item) for item in page.get("Items", [])], last_key

    def put(
        self, item: dict[str, Any], condition: str | None = ABSENT,
        values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"Put": self._condition(condition, values, Item=_encode(item))}

    def check(self, pk: str, sk: str, condition: str, values: dict[str, Any]) -> dict[str, Any]:
        return {"ConditionCheck": self._condition(
            condition, values, Key=_encode({"PK": pk, "SK": sk}),
        )}

    def delete(
        self, pk: str, sk: str, condition: str | None = None,
        values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"Delete": self._condition(
            condition, values, Key=_encode({"PK": pk, "SK": sk}),
        )}

    def _condition(
        self, condition: str | None, values: dict[str, Any] | None, **parameters: Any,
    ) -> dict[str, Any]:
        result = {"TableName": self.name, **parameters}
        if condition is not None:
            result["ConditionExpression"] = condition
        if values:
            result["ExpressionAttributeValues"] = _encode(values)
        return result

    def commit(self, *operations: dict[str, Any]) -> None:
        if not operations:
            return
        self._call("transact_write_items", TransactItems=list(operations))


@lru_cache(maxsize=1)
def get_dynamo_table() -> DynamoTable:
    """Return a reusable table facade. Its Boto3 client is still initialized lazily."""
    return DynamoTable()
