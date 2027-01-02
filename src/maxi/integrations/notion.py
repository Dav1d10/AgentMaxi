"""Read-only access to the owner's transaction ledger in Notion."""

import asyncio
import json
import random
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, NoReturn, Self
from zoneinfo import ZoneInfo

import httpx
from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)

from maxi.config import NotionSettings
from maxi.domain.transactions import LEDGER_TIMEZONE, Ledger, Transaction

API_URL = "https://api.notion.com/v1/"
API_VERSION = "2026-12-01"
PAGE_SIZE = 100

CONNECT_SECONDS = 2
READ_SECONDS = 5
TOTAL_SECONDS = 8  # Per request, including its retries.
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 0.5

# Every request here is a read, so repeating it is safe.
RETRYABLE_STATUSES = {429, 500, 502, 503, 504, 529}

LEDGER_PROPERTIES = {
    "Transaction": "title",
    "Amount": "number",
    "Date": "date",
    "Category": "multi_select",
    "Card": "multi_select",
    "Monthly Services": "relation",
}
AMOUNT_FORMAT = "colombian_peso"


class NotionError(Exception):
    """The ledger could not be read. Messages never contain ledger content."""


class NotionUnavailableError(NotionError):
    """A temporary failure. The same read can succeed later."""


class NotionRejectedError(NotionError):
    """Notion refused the request, for example because access is missing."""


class NotionSchemaError(NotionError):
    """The database or a response does not have the expected structure."""


class NotionIncompleteReadError(NotionError):
    """Notion did not return every record, so no result is available."""


def _local_date(value: str, time_zone: str | None) -> date:
    if "T" not in value:
        return date.fromisoformat(value)
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        if time_zone is None:
            raise ValueError("timestamp without a time zone")
        moment = moment.replace(tzinfo=ZoneInfo(time_zone))
    return moment.astimezone(LEDGER_TIMEZONE).date()


class _Date(BaseModel):
    start: date
    end: date | None

    @model_validator(mode="before")
    @classmethod
    def use_ledger_dates(cls, value: dict[str, Any]) -> dict[str, Any]:
        zone = value.get("time_zone")
        end = value["end"]
        return {
            "start": _local_date(value["start"], zone),
            "end": None if end is None else _local_date(end, zone),
        }

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.end is not None and self.end < self.start:
            raise ValueError("date range ends before it starts")
        return self


type _NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]


class _Option(BaseModel):
    name: _NonBlank


class _Reference(BaseModel):
    id: _NonBlank


class _Fragment(BaseModel):
    plain_text: str


class _TitleValue(BaseModel):
    type: Literal["title"]
    title: list[_Fragment]


class _NumberValue(BaseModel):
    type: Literal["number"]
    number: Annotated[Decimal, Field(strict=True)] | None


class _DateValue(BaseModel):
    type: Literal["date"]
    date: _Date | None


class _OptionsValue(BaseModel):
    type: Literal["multi_select"]
    multi_select: list[_Option]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(option.name for option in self.multi_select)


class _RelationValue(BaseModel):
    type: Literal["relation"]
    relation: list[_Reference]
    has_more: StrictBool


class _Properties(BaseModel):
    merchant: _TitleValue = Field(alias="Transaction")
    amount: _NumberValue = Field(alias="Amount")
    date: _DateValue = Field(alias="Date")
    categories: _OptionsValue = Field(alias="Category")
    cards: _OptionsValue = Field(alias="Card")
    services: _RelationValue = Field(alias="Monthly Services")


class _Page(_Reference):
    url: _NonBlank
    created_time: Annotated[AwareDatetime, BeforeValidator(datetime.fromisoformat)]
    properties: _Properties

    def to_transaction(self) -> Transaction:
        values = self.properties
        merchant = "".join(fragment.plain_text for fragment in values.merchant.title)
        dates = values.date.date
        return Transaction(
            page_id=self.id,
            url=self.url,
            created_at=self.created_time,
            merchant=merchant if merchant.strip() else None,
            amount=values.amount.number,
            date=dates.start if dates else None,
            end_date=dates.end if dates else None,
            categories=values.categories.names,
            cards=values.cards.names,
            service_ids=tuple(page.id for page in values.services.relation),
            services_complete=not values.services.has_more,
        )


class _RequestStatus(BaseModel):
    type: str


class _QueryResponse(BaseModel):
    results: list[_Page]
    has_more: StrictBool
    next_cursor: str | None
    request_status: _RequestStatus | None = None


class _NumberFormat(BaseModel):
    format: str


class _PropertySchema(BaseModel):
    type: str
    number: _NumberFormat | None = None


class _DataSource(BaseModel):
    properties: dict[str, _PropertySchema]


def create_client(settings: NotionSettings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=API_URL,
        headers={
            "Authorization": f"Bearer {settings.token}",
            "Notion-Version": API_VERSION,
        },
        timeout=httpx.Timeout(READ_SECONDS, connect=CONNECT_SECONDS),
    )


class NotionLedger:
    def __init__(self, client: httpx.AsyncClient, data_source_id: str) -> None:
        self._client = client
        self._path = f"data_sources/{data_source_id}"

    async def read(self) -> Ledger:
        """Read every record, or raise a NotionError instead of a partial result."""
        read_at = datetime.now(UTC)
        await self._check_schema()

        transactions: dict[str, Transaction] = {}
        cursors: set[str] = set()
        cursor: str | None = None
        while True:
            page = await self._query(cursor)
            if page.request_status and page.request_status.type != "complete":
                raise NotionIncompleteReadError("Notion limited the query results")

            for record in page.results:
                # A repeated record would be counted twice in every total.
                if record.id in transactions:
                    raise NotionIncompleteReadError("Notion repeated a record")
                transactions[record.id] = record.to_transaction()

            if not page.has_more:
                if page.next_cursor is not None:
                    raise NotionIncompleteReadError(
                        "Notion returned a conflicting cursor"
                    )
                return Ledger(tuple(transactions.values()), read_at)

            cursor = page.next_cursor
            if cursor is None or not cursor.strip() or cursor in cursors:
                raise NotionIncompleteReadError("Notion returned no usable next page")
            cursors.add(cursor)

    async def _check_schema(self) -> None:
        """Detect changes that would otherwise look like missing values."""
        data = await self._request("GET", self._path)
        properties = _validate(_DataSource, data).properties
        for name, expected in LEDGER_PROPERTIES.items():
            if name not in properties:
                hint = (
                    "; share its related database with the integration"
                    if expected == "relation"
                    else ""
                )
                raise NotionSchemaError(f"Property {name!r} is not available{hint}")
            if properties[name].type != expected:
                raise NotionSchemaError(f"Property {name!r} must be of type {expected}")

        amount = properties["Amount"].number
        if amount is None or amount.format != AMOUNT_FORMAT:
            raise NotionSchemaError(f"Property 'Amount' must use {AMOUNT_FORMAT}")

    async def _query(self, cursor: str | None) -> _QueryResponse:
        body: dict[str, Any] = {
            "page_size": PAGE_SIZE,
            # Records created during the read are added at the end.
            "sorts": [{"timestamp": "created_time", "direction": "ascending"}],
        }
        if cursor is not None:
            body["start_cursor"] = cursor
        data = await self._request(
            "POST",
            f"{self._path}/query",
            params={"filter_properties": list(LEDGER_PROPERTIES)},
            json=body,
        )
        return _validate(_QueryResponse, data)

    async def _request(self, method: str, path: str, **options: Any) -> Any:  # noqa: ANN401
        deadline = asyncio.get_running_loop().time() + TOTAL_SECONDS
        try:
            async with asyncio.timeout_at(deadline):
                return await self._request_with_retries(
                    method, path, deadline, **options
                )
        except TimeoutError:
            raise NotionUnavailableError("Notion did not respond in time") from None

    async def _request_with_retries(
        self,
        method: str,
        path: str,
        deadline: float,
        **options: Any,  # noqa: ANN401
    ) -> Any:  # noqa: ANN401
        attempt = 1
        while True:
            delay = BACKOFF_SECONDS * 2 ** (attempt - 1) * random.uniform(1, 2)  # noqa: S311
            try:
                response = await self._client.request(method, path, **options)
            except httpx.RequestError as exc:
                failure = f"Notion request failed ({type(exc).__name__})"
            else:
                if response.is_success:
                    return _decode(response)
                failure, retryable = _describe_failure(response)
                if not retryable:
                    raise NotionRejectedError(failure)
                delay = _retry_after(response) or delay

            now = asyncio.get_running_loop().time()
            if attempt == MAX_ATTEMPTS or now + delay >= deadline:
                raise NotionUnavailableError(failure) from None
            await asyncio.sleep(delay)
            attempt += 1


def _describe_failure(response: httpx.Response) -> tuple[str, bool]:
    try:
        body = response.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    details = body.get("additional_data")
    reason = details.get("rate_limit_reason") if isinstance(details, dict) else None

    # Omit Notion's message, which can quote request or ledger content.
    code = str(body.get("code"))
    suffix = f" ({code})" if re.fullmatch(r"[a-z_]{1,50}", code) else ""
    retryable = (
        response.status_code in RETRYABLE_STATUSES
        and reason != "public_api_request_blocked"
    )
    return f"Notion returned HTTP {response.status_code}{suffix}", retryable


def _retry_after(response: httpx.Response) -> int | None:
    value = response.headers.get("Retry-After", "")
    return int(value) if re.fullmatch(r"[0-9]{1,6}", value) else None


def _decode(response: httpx.Response) -> Any:  # noqa: ANN401
    def reject_constant(name: str) -> NoReturn:
        raise ValueError(f"{name} is not a number")

    try:
        # Decimal keeps amounts exactly as Notion wrote them.
        return json.loads(
            response.content,
            parse_int=Decimal,
            parse_float=Decimal,
            parse_constant=reject_constant,
        )
    except ValueError:
        raise NotionSchemaError("Notion returned invalid JSON") from None


def _validate[Model: BaseModel](model: type[Model], data: object) -> Model:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        # Report locations only, because the values are financial data.
        locations = {
            ".".join("*" if isinstance(part, int) else part for part in error["loc"])
            for error in exc.errors(include_input=False, include_context=False)
        }
    except KeyError, TypeError, AttributeError:
        locations = {"a nested value"}
    raise NotionSchemaError(
        f"Unexpected Notion response at {', '.join(sorted(locations))}"
    )
