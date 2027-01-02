from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

LEDGER_TIMEZONE = ZoneInfo("America/Bogota")


class TransactionIssue(StrEnum):
    """A reason a recorded transaction may not fit a calculation."""

    MISSING_MERCHANT = "missing_merchant"
    MISSING_AMOUNT = "missing_amount"
    MISSING_DATE = "missing_date"
    DATE_RANGE = "date_range"
    MISSING_CATEGORY = "missing_category"
    MULTIPLE_CATEGORIES = "multiple_categories"
    MISSING_CARD = "missing_card"
    MULTIPLE_CARDS = "multiple_cards"
    INCOMPLETE_SERVICES = "incomplete_services"


@dataclass(frozen=True, slots=True, kw_only=True)
class Transaction:
    """A ledger record as stored, with None or an empty tuple for missing values.

    Dates are calendar dates in LEDGER_TIMEZONE.
    """

    page_id: str
    url: str
    created_at: datetime
    merchant: str | None
    amount: Decimal | None
    date: date | None
    end_date: date | None
    categories: tuple[str, ...]
    cards: tuple[str, ...]
    service_ids: tuple[str, ...]
    services_complete: bool = True
    currency: Literal["COP"] = "COP"

    @property
    def issues(self) -> frozenset[TransactionIssue]:
        checks = {
            TransactionIssue.MISSING_MERCHANT: self.merchant is None,
            TransactionIssue.MISSING_AMOUNT: self.amount is None,
            TransactionIssue.MISSING_DATE: self.date is None,
            TransactionIssue.DATE_RANGE: self.end_date is not None,
            TransactionIssue.MISSING_CATEGORY: not self.categories,
            TransactionIssue.MULTIPLE_CATEGORIES: len(self.categories) > 1,
            TransactionIssue.MISSING_CARD: not self.cards,
            TransactionIssue.MULTIPLE_CARDS: len(self.cards) > 1,
            TransactionIssue.INCOMPLETE_SERVICES: not self.services_complete,
        }
        return frozenset(issue for issue, found in checks.items() if found)


@dataclass(frozen=True, slots=True)
class Ledger:
    """Every transaction returned by one complete read."""

    transactions: tuple[Transaction, ...]
    read_at: datetime
