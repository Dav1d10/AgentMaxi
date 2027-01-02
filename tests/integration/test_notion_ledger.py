import asyncio
import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from maxi.config import NotionSettings
from maxi.domain.transactions import Ledger, TransactionIssue
from maxi.integrations import notion
from maxi.integrations.notion import (
    LEDGER_PROPERTIES,
    NotionIncompleteReadError,
    NotionLedger,
    NotionRejectedError,
    NotionSchemaError,
    NotionUnavailableError,
)

SETTINGS = NotionSettings(
    token="synthetic-token",  # noqa: S106
    data_source_id="00000000-0000-4000-8000-000000000001",
)
SCHEMA_PATH = f"/v1/data_sources/{SETTINGS.data_source_id}"

type Reply = httpx.Response | Exception
type Json = dict[str, Any]


def schema(**changes: Json | None) -> Json:
    properties: Json = {
        name: {"id": name[:2], "type": kind, kind: {}}
        for name, kind in LEDGER_PROPERTIES.items()
    }
    properties["Amount"]["number"] = {"format": "colombian_peso"}
    properties["Month"] = {"id": "mo", "type": "formula", "formula": {}}
    properties |= changes
    return {"properties": {k: v for k, v in properties.items() if v is not None}}


def options(*names: str) -> Json:
    return {
        "type": "multi_select",
        "multi_select": [{"id": name, "name": name, "color": "red"} for name in names],
    }


def record(number: int, **changes: Json) -> Json:
    properties = {
        "Transaction": {
            "type": "title",
            "title": [{"plain_text": "Synthetic "}, {"plain_text": "Café"}],
        },
        "Amount": {"type": "number", "number": 12500},
        "Date": {
            "type": "date",
            "date": {"start": "2026-02-28", "end": None, "time_zone": None},
        },
        "Category": options("Food and Drinks"),
        "Card": options("Nequi"),
        "Monthly Services": {"type": "relation", "relation": [], "has_more": False},
    }
    return {
        "object": "page",
        "id": f"page-{number}",
        "url": f"https://notion.example/page-{number}",
        "created_time": "2026-03-01T03:00:00.000Z",
        "properties": properties | changes,
    }


def page(*records: Json, cursor: str | None = None, status: str = "complete") -> Json:
    return {
        "object": "list",
        "results": list(records),
        "has_more": cursor is not None,
        "next_cursor": cursor,
        "request_status": {"type": status},
    }


def ok(body: Json) -> httpx.Response:
    return httpx.Response(200, json=body)


def failure(
    status: int, code: str = "synthetic_error", retry_after: str | None = None
) -> httpx.Response:
    return httpx.Response(
        status,
        headers={} if retry_after is None else {"Retry-After": retry_after},
        json={"code": code, "message": "private detail"},
    )


class FakeNotion:
    """Answer requests in order and keep them for inspection."""

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def read(self) -> Ledger:
        return read_ledger(self)


def read_ledger(handler: Callable) -> Ledger:
    async def read() -> Ledger:
        async with notion.create_client(SETTINGS) as real_client:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler),
                base_url=real_client.base_url,
                headers=real_client.headers,
                timeout=real_client.timeout,
            ) as client:
                return await NotionLedger(client, SETTINGS.data_source_id).read()

    return asyncio.run(read())


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notion, "BACKOFF_SECONDS", 0)


def test_reads_every_page_in_a_stable_order() -> None:
    fake = FakeNotion(
        ok(schema()),
        ok(page(record(1), record(2), cursor="next-1")),
        ok(page(record(3), cursor="next-2")),
        ok(page(record(4))),
    )

    ledger = fake.read()

    assert [t.page_id for t in ledger.transactions] == [
        "page-1",
        "page-2",
        "page-3",
        "page-4",
    ]
    assert datetime.now(UTC) >= ledger.read_at

    schema_request, *queries = fake.requests
    assert (schema_request.method, schema_request.url.path) == ("GET", SCHEMA_PATH)
    assert {(q.method, q.url.path) for q in queries} == {
        ("POST", f"{SCHEMA_PATH}/query")
    }
    for request in fake.requests:
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        assert request.headers["Notion-Version"] == "2026-12-01"

    bodies = [json.loads(q.content) for q in queries]
    assert [b.get("start_cursor") for b in bodies] == [None, "next-1", "next-2"]
    for query, body in zip(queries, bodies, strict=True):
        assert query.url.params.get_list("filter_properties") == list(LEDGER_PROPERTIES)
        assert body["page_size"] == 100
        assert body["sorts"] == [
            {"timestamp": "created_time", "direction": "ascending"}
        ]


def test_maps_a_complete_record() -> None:
    services = {
        "type": "relation",
        "relation": [{"id": "service-1"}],
        "has_more": False,
    }
    fake = FakeNotion(
        ok(schema()), ok(page(record(1, **{"Monthly Services": services})))
    )

    (transaction,) = fake.read().transactions

    assert transaction.page_id == "page-1"
    assert transaction.url == "https://notion.example/page-1"
    assert transaction.created_at == datetime(2026, 3, 1, 3, tzinfo=UTC)
    assert transaction.merchant == "Synthetic Café"
    assert transaction.amount == Decimal(12500)
    assert transaction.currency == "COP"
    assert transaction.date == date(2026, 2, 28)
    assert transaction.end_date is None
    assert transaction.categories == ("Food and Drinks",)
    assert transaction.cards == ("Nequi",)
    assert transaction.service_ids == ("service-1",)
    assert transaction.issues == frozenset()


def test_empty_ledger_is_a_valid_result() -> None:
    assert FakeNotion(ok(schema()), ok(page())).read().transactions == ()


def test_blank_record_is_kept_with_its_issues() -> None:
    blank = record(
        1,
        Transaction={"type": "title", "title": []},
        Amount={"type": "number", "number": None},
        Date={"type": "date", "date": None},
        Category=options(),
        Card=options(),
    )

    (transaction,) = FakeNotion(ok(schema()), ok(page(blank))).read().transactions

    assert transaction.merchant is None
    assert transaction.amount is None
    assert transaction.date is None
    assert transaction.issues == {
        TransactionIssue.MISSING_MERCHANT,
        TransactionIssue.MISSING_AMOUNT,
        TransactionIssue.MISSING_DATE,
        TransactionIssue.MISSING_CATEGORY,
        TransactionIssue.MISSING_CARD,
    }


def test_ambiguous_values_are_reported() -> None:
    ambiguous = record(
        1,
        Date={
            "type": "date",
            "date": {"start": "2026-02-27", "end": "2026-02-28", "time_zone": None},
        },
        Category=options("Travel", "Other"),
        Card=options("Nequi", "Synthetic card"),
        **{
            "Monthly Services": {
                "type": "relation",
                "relation": [{"id": "service-1"}],
                "has_more": True,
            }
        },
    )

    (transaction,) = FakeNotion(ok(schema()), ok(page(ambiguous))).read().transactions

    assert transaction.end_date == date(2026, 2, 28)
    assert transaction.categories == ("Travel", "Other")
    assert transaction.issues == {
        TransactionIssue.DATE_RANGE,
        TransactionIssue.MULTIPLE_CATEGORIES,
        TransactionIssue.MULTIPLE_CARDS,
        TransactionIssue.INCOMPLETE_SERVICES,
    }


@pytest.mark.parametrize(
    "amount", ["0", "-4500", "0.1", "12500.50", "90071992547409.93"]
)
def test_amounts_are_exact(amount: str) -> None:
    body = json.dumps(
        page(record(1, Amount={"type": "number", "number": "AMOUNT"}))
    ).replace('"AMOUNT"', amount)
    fake = FakeNotion(ok(schema()), httpx.Response(200, text=body))

    assert fake.read().transactions[0].amount == Decimal(amount)


@pytest.mark.parametrize(
    ("start", "time_zone", "expected"),
    [
        ("2026-03-01", None, date(2026, 3, 1)),
        ("2026-03-01T03:00:00.000Z", None, date(2026, 2, 28)),
        ("2026-02-28T23:30:00.000-05:00", None, date(2026, 2, 28)),
        ("2026-03-01T01:00:00", "Europe/Madrid", date(2026, 2, 28)),
    ],
)
def test_dates_are_calendar_dates_in_bogota(
    start: str, time_zone: str | None, expected: date
) -> None:
    value = {
        "type": "date",
        "date": {"start": start, "end": None, "time_zone": time_zone},
    }

    fake = FakeNotion(ok(schema()), ok(page(record(1, Date=value))))

    assert fake.read().transactions[0].date == expected


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"Amount": None}, "'Amount' is not available"),
        ({"Monthly Services": None}, "share its related database"),
        ({"Date": {"type": "rich_text"}}, "'Date' must be of type date"),
        (
            {"Amount": {"type": "number", "number": {"format": "dollar"}}},
            "'Amount' must use colombian_peso",
        ),
    ],
)
def test_changed_schema_stops_the_read(changes: Json, message: str) -> None:
    fake = FakeNotion(ok(schema(**changes)))

    with pytest.raises(NotionSchemaError, match=message):
        fake.read()


@pytest.mark.parametrize(
    "changes",
    [
        {"Amount": {"type": "number", "number": "private"}},
        {"Amount": {"type": "number", "number": "1_000"}},
        {"Monthly Services": {"type": "relation", "relation": []}},
        {
            "Monthly Services": {
                "type": "relation",
                "relation": [{"id": ""}],
                "has_more": False,
            }
        },
        {"Amount": {"type": "rich_text", "rich_text": []}},
        {"Transaction": {"type": "title", "title": [{"text": "private"}]}},
        {"Transaction": {"type": "title", "title": {}}},
        {"Date": {"type": "date", "date": {"start": "private", "end": None}}},
        {
            "Date": {
                "type": "date",
                "date": {"start": "2026-02-28T10:00:00", "end": None},
            }
        },
        {
            "Date": {
                "type": "date",
                "date": {
                    "start": "2026-02-28T10:00:00",
                    "end": None,
                    "time_zone": "private/zone",
                },
            }
        },
        {
            "Date": {
                "type": "date",
                "date": {"start": "2026-02-28", "end": "2026-02-27"},
            }
        },
    ],
)
def test_malformed_record_fails_without_exposing_it(changes: Json) -> None:
    fake = FakeNotion(ok(schema()), ok(page(record(1, **changes))))

    with pytest.raises(NotionSchemaError) as raised:
        fake.read()

    assert "private" not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ or raised.value.__context__ is None


@pytest.mark.parametrize("changes", [{"id": ""}, {"url": " "}, {"created_time": 123}])
def test_invalid_source_reference_stops_the_read(changes: Json) -> None:
    with pytest.raises(NotionSchemaError):
        FakeNotion(ok(schema()), ok(page(record(1) | changes))).read()


@pytest.mark.parametrize("body", ["<html>", '{"properties": NaN}', "[]"])
def test_unreadable_response_is_a_schema_error(body: str) -> None:
    with pytest.raises(NotionSchemaError):
        FakeNotion(httpx.Response(200, text=body)).read()


@pytest.mark.parametrize(
    "replies",
    [
        [page(record(1), status="incomplete")],
        [page(record(1), cursor="next"), page(record(1))],
        [page(record(1), cursor="next"), page(record(2), cursor="next")],
        [page(record(1)) | {"has_more": True}],
        [page(record(1), cursor="")],
        [page(record(1), cursor="next") | {"has_more": False}],
    ],
    ids=[
        "limited",
        "repeated record",
        "repeated cursor",
        "missing cursor",
        "empty cursor",
        "contradictory cursor",
    ],
)
def test_incomplete_read_returns_no_ledger(replies: list[Json]) -> None:
    fake = FakeNotion(ok(schema()), *map(ok, replies))

    with pytest.raises(NotionIncompleteReadError):
        fake.read()


@pytest.mark.parametrize(
    "error",
    [
        *(failure(status) for status in (429, 500, 502, 503, 504, 529)),
        httpx.ConnectError("private detail"),
        httpx.ReadTimeout("private detail"),
    ],
    ids=repr,
)
def test_temporary_failure_is_retried(error: Reply) -> None:
    fake = FakeNotion(ok(schema()), error, ok(page(record(1))))

    assert len(fake.read().transactions) == 1
    assert fake.requests[1].content == fake.requests[2].content


def test_failure_on_a_later_page_returns_no_ledger() -> None:
    fake = FakeNotion(
        ok(schema()),
        ok(page(record(1), cursor="next")),
        *(failure(503, "service_unavailable") for _ in range(3)),
    )

    with pytest.raises(NotionUnavailableError) as raised:
        fake.read()

    assert str(raised.value) == "Notion returned HTTP 503 (service_unavailable)"
    assert fake.replies == []


@pytest.mark.parametrize("status", [400, 401, 403, 404, 302])
def test_rejected_request_is_not_retried(status: int) -> None:
    fake = FakeNotion(failure(status))

    with pytest.raises(NotionRejectedError) as raised:
        fake.read()

    assert str(raised.value) == f"Notion returned HTTP {status} (synthetic_error)"
    assert len(fake.requests) == 1


def test_blocked_connection_is_not_retried() -> None:
    blocked = httpx.Response(
        429,
        json={
            "code": "rate_limited",
            "additional_data": {"rate_limit_reason": "public_api_request_blocked"},
        },
    )
    fake = FakeNotion(blocked)

    with pytest.raises(NotionRejectedError):
        fake.read()

    assert len(fake.requests) == 1


def test_waits_as_long_as_notion_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    async def record_wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(notion.asyncio, "sleep", record_wait)
    fake = FakeNotion(failure(429, retry_after="3"), ok(schema()), ok(page(record(1))))

    fake.read()

    assert waits == [3]


def test_does_not_wait_beyond_the_time_limit() -> None:
    fake = FakeNotion(failure(429, "rate_limited", retry_after="60"))

    with pytest.raises(NotionUnavailableError, match="rate_limited"):
        fake.read()

    assert len(fake.requests) == 1


def test_total_time_limit_applies_to_each_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notion, "TOTAL_SECONDS", 0.2)
    replies = [
        ok(schema()),
        ok(page(record(1), cursor="next-1")),
        ok(page(record(2), cursor="next-2")),
        ok(page(record(3))),
    ]

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.08)
        return replies.pop(0)

    assert len(read_ledger(slow).transactions) == 3

    async def stuck(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return ok(schema())

    with pytest.raises(NotionUnavailableError, match="in time"):
        read_ledger(stuck)


def test_client_uses_the_agreed_timeouts() -> None:
    async def timeout() -> httpx.Timeout:
        async with notion.create_client(SETTINGS) as client:
            return client.timeout

    assert asyncio.run(timeout()) == httpx.Timeout(5, connect=2)
