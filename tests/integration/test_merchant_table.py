from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from botocore.exceptions import ReadTimeoutError
from botocore.stub import Stubber

from maxi.domain.merchants import MerchantEquivalences
from maxi.integrations.merchant_table import (
    MerchantTable,
    MerchantTableConflictError,
    MerchantTableError,
    MerchantTableMissingError,
)

EQUIVALENCES = MerchantEquivalences({"Cafe Sol Norte": "Cafe Sol"})
KEY = {"id": {"S": "merchant-equivalences"}}
ITEM = KEY | {"titles": {"M": {"Cafe Sol Norte": {"S": "Cafe Sol"}}}}
READ = {"TableName": "synthetic", "Key": KEY, "ConsistentRead": True}
WRITE = {"TableName": "synthetic", "Item": ITEM}
CREATE = WRITE | {"ConditionExpression": "attribute_not_exists(id)"}


@pytest.fixture
def stub() -> Iterator[Stubber]:
    client = boto3.client(
        "dynamodb",
        region_name="us-east-2",
        aws_access_key_id="synthetic",
        aws_secret_access_key="synthetic",  # noqa: S106
    )
    with Stubber(client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


@pytest.fixture
def table(stub: Stubber) -> MerchantTable:
    return MerchantTable(stub.client, "synthetic")


def test_read_returns_every_equivalence(stub: Stubber, table: MerchantTable) -> None:
    stub.add_response("get_item", {"Item": ITEM}, READ)

    assert table.read() == EQUIVALENCES


@pytest.mark.parametrize(
    "item",
    [
        KEY,
        {"titles": ITEM["titles"]},
        KEY | {"titles": {"M": {"A": {"S": "B", "N": "1"}}}},
        KEY | {"titles": {"S": "text"}},
        KEY | {"titles": {"M": {"A": {"N": "1"}}}},
        KEY | {"titles": {"M": {"A": {"S": "B"}, "B": {"S": "C"}}}},
    ],
)
def test_damaged_table_is_an_error(
    stub: Stubber, table: MerchantTable, item: dict[str, Any]
) -> None:
    stub.add_response("get_item", {"Item": item}, READ)

    with pytest.raises(MerchantTableError, match="not valid"):
        table.read()


def test_missing_and_failed_reads_are_errors(
    stub: Stubber, table: MerchantTable, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub.add_response("get_item", {}, READ)
    with pytest.raises(MerchantTableMissingError):
        table.read()

    stub.add_client_error("get_item", "AccessDeniedException", "private detail")
    with pytest.raises(MerchantTableError, match=r"\(AccessDeniedException\)$"):
        table.read()

    def time_out(**_: object) -> None:
        raise ReadTimeoutError(endpoint_url="https://aws.example")

    monkeypatch.setattr(stub.client, "get_item", time_out)
    with pytest.raises(MerchantTableError, match="ReadTimeoutError"):
        table.read()


def test_save_writes_one_complete_item(stub: Stubber, table: MerchantTable) -> None:
    stub.add_response("put_item", {}, CREATE)
    table.save(EQUIVALENCES)

    stub.add_response("get_item", {"Item": KEY | {"titles": {"M": {}}}}, READ)
    stub.add_response(
        "put_item",
        {},
        WRITE
        | {
            "ConditionExpression": "titles = :previous",
            "ExpressionAttributeValues": {":previous": {"M": {}}},
        },
    )
    table.save(EQUIVALENCES, replace=True)


def test_save_keeps_different_stored_equivalences(
    stub: Stubber, table: MerchantTable
) -> None:
    conflict = "ConditionalCheckFailedException"
    stub.add_client_error("put_item", conflict, expected_params=CREATE)
    stub.add_response("get_item", {"Item": ITEM}, READ)
    table.save(EQUIVALENCES)  # The same content is already there.

    other = KEY | {"titles": {"M": {}}}
    stub.add_client_error("put_item", conflict, expected_params=CREATE)
    stub.add_response("get_item", {"Item": other}, READ)
    with pytest.raises(MerchantTableConflictError):
        table.save(EQUIVALENCES)


def test_replace_rejects_a_concurrent_correction(
    stub: Stubber, table: MerchantTable
) -> None:
    stub.add_response("get_item", {"Item": ITEM}, READ)
    stub.add_client_error(
        "put_item",
        "ConditionalCheckFailedException",
        expected_params={
            "TableName": "synthetic",
            "Item": KEY | {"titles": {"M": {}}},
            "ConditionExpression": "titles = :previous",
            "ExpressionAttributeValues": {":previous": ITEM["titles"]},
        },
    )
    stub.add_response("get_item", {"Item": ITEM}, READ)
    with pytest.raises(MerchantTableConflictError):
        table.save(MerchantEquivalences(), replace=True)
