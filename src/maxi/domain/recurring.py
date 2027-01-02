"""Evidence of recurring expenses.

A link to a monthly service and a detected pattern are different evidence. A
pattern only describes past charges, and does not prove a subscription.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from statistics import median

from maxi.domain.periods import InvalidQueryError, check_date
from maxi.domain.selection import (
    Dimension,
    Evidence,
    Exclusions,
    Filters,
    LedgerView,
    Summary,
    exclusions,
    rounded,
    single_date,
    summarize,
)
from maxi.domain.transactions import Transaction, TransactionIssue

MIN_CHARGES = 3
AMOUNT_TOLERANCE = Fraction(20, 100)


class Cadence(StrEnum):
    WEEKLY = "weekly"
    MONTHLY = "monthly"


# Shortest and longest number of days between consecutive charges.
GAPS = {Cadence.WEEKLY: (6, 8), Cadence.MONTHLY: (26, 35)}


class DetectionLimit(StrEnum):
    YEARLY_NOT_DETECTED = "yearly_charges_are_not_detected"
    MIXED_MAY_BE_MISSED = "merchants_with_other_purchases_may_be_missed"


@dataclass(frozen=True, slots=True, kw_only=True)
class RecurringQuery:
    as_of: date
    filters: Filters = Filters()

    def __post_init__(self) -> None:
        check_date(self.as_of, "as_of")
        if not isinstance(self.filters, Filters):
            raise InvalidQueryError("filters must be of type Filters")


@dataclass(frozen=True, slots=True)
class ServiceExpenses:
    service_id: str
    titles: tuple[str, ...]
    last_amount: Decimal | None
    summary: Summary


@dataclass(frozen=True, slots=True)
class DetectedPattern:
    merchant: str
    titles: tuple[str, ...]
    cadence: Cadence
    lapsed: bool
    linked_to_service: int
    last_amount: Decimal
    median: Decimal
    summary: Summary


@dataclass(frozen=True, slots=True)
class RecurringResult:
    """The services and the patterns can share records, so never add them up.

    service_total counts a record linked to several services once.
    """

    query: RecurringQuery
    evidence: Evidence
    after_as_of: int
    service_relation: tuple[ServiceExpenses, ...]
    service_total: Summary
    detected_pattern: tuple[DetectedPattern, ...]
    excluded_from_patterns: Exclusions
    incomplete_service_page_ids: tuple[str, ...]
    limits: tuple[DetectionLimit, ...] = tuple(DetectionLimit)


def find_recurring(view: LedgerView, query: RecurringQuery) -> RecurringResult:
    past, future = [], []
    for record in view.records:
        is_future = record.date is not None and record.date > query.as_of
        (future if is_future else past).append(record)
    selection = view.select(query.filters, records=past)

    linked = [r for r in selection.records if r.service_ids]
    services = [
        ServiceExpenses(
            service_id, _titles(members), _last_amount(members), summarize(members)
        )
        for service_id in {name for r in linked for name in r.service_ids}
        if (members := [r for r in linked if service_id in r.service_ids])
    ]

    usable, unusable = [], []
    for record in selection.records:
        if issues := record.issues & {
            TransactionIssue.MISSING_MERCHANT,
            TransactionIssue.MISSING_DATE,
            TransactionIssue.DATE_RANGE,
        }:
            unusable.append((record, issues))
        elif record.amount is not None and record.amount > 0:
            usable.append(record)
    patterns = [
        pattern
        for (merchant,), charges in view.group(usable, (Dimension.MERCHANT,)).items()
        if (pattern := _detect(str(merchant), charges, query.as_of))
    ]

    return RecurringResult(
        query=query,
        evidence=selection.evidence,
        after_as_of=len(view.select(query.filters, records=future).records),
        service_relation=tuple(
            sorted(services, key=lambda s: (-Fraction(s.summary.total), s.service_id))
        ),
        service_total=summarize(linked),
        detected_pattern=tuple(
            sorted(
                patterns,
                key=lambda p: (
                    -Fraction(p.summary.total),
                    p.merchant.casefold(),
                    p.merchant,
                ),
            )
        ),
        excluded_from_patterns=exclusions(unusable),
        incomplete_service_page_ids=tuple(
            r.page_id for r in selection.records if not r.services_complete
        ),
    )


def _detect(
    merchant: str, charges: tuple[Transaction, ...], as_of: date
) -> DetectedPattern | None:
    if len(charges) < MIN_CHARGES:
        return None
    dates = sorted(r.date for r in charges if r.date)
    gaps = [(later - earlier).days for earlier, later in pairwise(dates)]
    cadence = next(
        (c for c, (low, high) in GAPS.items() if all(low <= g <= high for g in gaps)),
        None,
    )
    amounts = [Fraction(r.amount) for r in charges if r.amount is not None]
    middle = median(amounts)
    last_amount = _last_amount(charges)
    if (
        cadence is None
        or last_amount is None
        or any(abs(a - middle) > middle * AMOUNT_TOLERANCE for a in amounts)
    ):
        return None
    return DetectedPattern(
        merchant=merchant,
        titles=_titles(charges),
        cadence=cadence,
        lapsed=(as_of - dates[-1]).days > GAPS[cadence][1],
        linked_to_service=sum(bool(r.service_ids) for r in charges),
        last_amount=last_amount,
        median=rounded(middle),
        summary=summarize(charges),
    )


def _titles(records: Iterable[Transaction]) -> tuple[str, ...]:
    return tuple(sorted({r.merchant for r in records if r.merchant is not None}))


def _last_amount(records: Iterable[Transaction]) -> Decimal | None:
    dated = [
        (day, r)
        for r in records
        if r.amount is not None and (day := single_date(r)) is not None
    ]
    if not dated:
        return None
    last = max(day for day, _ in dated)
    return min((r for day, r in dated if day == last), key=lambda r: r.page_id).amount
