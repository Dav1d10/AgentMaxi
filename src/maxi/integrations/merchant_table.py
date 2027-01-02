"""Storage of the approved merchant equivalences in DynamoDB."""

from typing import TYPE_CHECKING, Annotated

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, Field, ValidationError

from maxi.domain.merchants import MerchantEquivalenceError, MerchantEquivalences

if TYPE_CHECKING:
    from botocore.client import BaseClient

# One item holds the whole table, so every read and write is all or nothing.
# DynamoDB allows 400 KB per item, including names and map overhead.
ITEM_KEY = {"id": {"S": "merchant-equivalences"}}

CONFIG = Config(
    connect_timeout=2,
    read_timeout=5,
    retries={"mode": "standard", "total_max_attempts": 3},
)


class MerchantTableError(Exception):
    """The table could not be used. Messages never contain merchants."""


class MerchantTableMissingError(MerchantTableError):
    """No approved equivalences have been stored yet."""


class MerchantTableConflictError(MerchantTableError):
    """Different equivalences are already stored."""


class _Text(BaseModel, extra="forbid"):
    S: str


class _Titles(BaseModel, extra="forbid"):
    M: dict[str, _Text]


class _Item(BaseModel):
    id: _Text
    titles: _Titles


class _GetItemResponse(BaseModel):
    item: Annotated[_Item | None, Field(alias="Item")] = None


def create_client() -> BaseClient:
    return boto3.client("dynamodb", config=CONFIG)


class MerchantTable:
    """Blocking calls. Run them in a thread from asynchronous code."""

    def __init__(self, client: BaseClient, table_name: str) -> None:
        self._client = client
        self._table_name = table_name

    def read(self) -> MerchantEquivalences:
        """Read every equivalence, or raise a MerchantTableError."""
        try:
            response = self._client.get_item(
                TableName=self._table_name, Key=ITEM_KEY, ConsistentRead=True
            )
        except (ClientError, BotoCoreError) as exc:
            raise MerchantTableError(_describe(exc)) from None
        try:
            item = _GetItemResponse.model_validate(response).item
            if item is None:
                raise MerchantTableMissingError("No merchant equivalences are stored")
            if item.id.S != ITEM_KEY["id"]["S"]:
                raise MerchantTableError("The stored merchant key is not valid")
            return MerchantEquivalences({t: c.S for t, c in item.titles.M.items()})
        except ValidationError, MerchantEquivalenceError:
            raise MerchantTableError(
                "The stored merchant equivalences are not valid"
            ) from None

    def save(
        self, equivalences: MerchantEquivalences, *, replace: bool = False
    ) -> None:
        """Store the whole table. Without replace, never change a stored one."""

        def encoded(
            value: MerchantEquivalences,
        ) -> dict[str, dict[str, dict[str, str]]]:
            return {"M": {t: {"S": c} for t, c in value.canonical_by_title.items()}}

        condition = {"ConditionExpression": "attribute_not_exists(id)"}
        if replace:
            previous = self.read()
            condition = {
                "ConditionExpression": "titles = :previous",
                "ExpressionAttributeValues": {":previous": encoded(previous)},
            }
        try:
            self._client.put_item(
                TableName=self._table_name,
                Item=ITEM_KEY | {"titles": encoded(equivalences)},
                **condition,
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            # A retry also lands here when the first attempt did store the item.
            if self.read() != equivalences:
                raise MerchantTableConflictError(
                    "Different merchant equivalences are already stored"
                ) from None
        except (ClientError, BotoCoreError) as exc:
            raise MerchantTableError(_describe(exc)) from None


def _describe(exc: ClientError | BotoCoreError) -> str:
    code = type(exc).__name__
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", code)
    return f"The DynamoDB request failed ({code})"
