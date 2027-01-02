"""Filters, groups, and exact summaries over the records of a ledger."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Context, Decimal, Inexact
from enum import StrEnum
from fractions import Fraction

from maxi.domain.merchants import MerchantEquivalences
from maxi.domain.periods import DateRange, InvalidQueryError, Period, PeriodKind
from maxi.domain.transactions import Ledger, Transaction, TransactionIssue

CURRENCY = "COP"

# Enough digits for any sum of stored amounts. Rounding raises an error.
_EXACT = Context(prec=1000, traps=[Inexact])


class Dimension(StrEnum):
    CATEGORY = "category"
    CARD = "card"
    MERCHANT = "merchant"
    TITLE = "title"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


PERIOD_DIMENSIONS = {Dimension(kind.value): kind for kind in PeriodKind}

# One value per grouped dimension. None means that the record lacks it.
type GroupKey = tuple[str | Period | None, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Filters:
    """Different fields combine with AND, and the values of one field with OR.

    An empty tuple or None does not filter. Names match exactly as recorded.
    """

    dates: tuple[DateRange, ...] = ()
    categories: tuple[str, ...] = ()
    cards: tuple[str, ...] = ()
    merchants: tuple[str, ...] = ()
    titles: tuple[str, ...] = ()
    excluded_categories: tuple[str, ...] = ()
    excluded_cards: tuple[str, ...] = ()
    excluded_merchants: tuple[str, ...] = ()
    excluded_titles: tuple[str, ...] = ()
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    linked_to_service: bool | None = None

    def __post_init__(self) -> None:
        check_members(self.dates, DateRange, "dates")
        for name in (
            "categories",
            "cards",
            "merchants",
            "titles",
            "excluded_categories",
            "excluded_cards",
            "excluded_merchants",
            "excluded_titles",
        ):
            values = getattr(self, name)
            check_members(values, str, name)
            if not all(value.strip() for value in values):
                raise InvalidQueryError(f"{name} cannot contain a blank name")
        for name in ("min_amount", "max_amount"):
            amount = getattr(self, name)
            if amount is not None and not (
                isinstance(amount, Decimal) and amount.is_finite()
            ):
                raise InvalidQueryError(f"{name} must be a finite Decimal")
        if (
            self.min_amount is not None
            and self.max_amount is not None
            and self.min_amount > self.max_amount
        ):
            raise InvalidQueryError("min_amount cannot be greater than max_amount")
        if self.linked_to_service is not None and not isinstance(
            self.linked_to_service, bool
        ):
            raise InvalidQueryError("linked_to_service must be true, false, or None")


def check_members(values: object, kind: type, name: str) -> None:
    if not isinstance(values, tuple) or not all(isinstance(v, kind) for v in values):
        raise InvalidQueryError(f"{name} must be a tuple of {kind.__name__} values")


@dataclass(frozen=True, slots=True)
class Summary:
    """Exact measures of a set of records.

    first_date and last_date use only the records with a single date.
    """

    matched: int
    total: Decimal
    average: Decimal | None
    missing_amount: int
    refund_count: int
    refund_total: Decimal
    minimum: Decimal | None
    maximum: Decimal | None
    first_date: date | None
    last_date: date | None
    page_ids: tuple[str, ...]

    @property
    def count(self) -> int:
        return self.matched

    @property
    def unrounded_average(self) -> Fraction | None:
        amounts = self.matched - self.missing_amount
        return Fraction(self.total) / amounts if amounts else None


@dataclass(frozen=True, slots=True)
class Exclusions:
    """Records that a filter or a group could not decide.

    A record appears once in page_ids and under every reason that applies.
    """

    page_ids: tuple[str, ...]
    by_reason: Mapping[TransactionIssue, tuple[str, ...]]

    @property
    def count(self) -> int:
        return len(self.page_ids)


@dataclass(frozen=True, slots=True)
class UnknownName:
    """A requested name that no record in the ledger has."""

    filter: str
    name: str


@dataclass(frozen=True, slots=True)
class Evidence:
    """What a result was calculated from, and what it leaves out."""

    currency: str
    read_at: datetime
    ledger_start: date | None
    blank_records: int
    excluded: Exclusions
    unknown_names: tuple[UnknownName, ...]


@dataclass(frozen=True, slots=True)
class Selection:
    records: tuple[Transaction, ...]
    evidence: Evidence


def exact_sum(amounts: Iterable[Decimal]) -> Decimal:
    total = Decimal(0)
    for amount in amounts:
        total = _EXACT.add(total, amount)
    return total


def rounded(value: Fraction) -> Decimal:
    """Round to two decimals, with halves away from zero."""
    cents = int(abs(value) * 100 + Fraction(1, 2))
    return Decimal(f"{'-' if value < 0 and cents else ''}{cents}E-2")


def single_date(record: Transaction) -> date | None:
    return record.date if record.end_date is None else None


def summarize(records: Iterable[Transaction]) -> Summary:
    records = tuple(records)
    amounts = [r.amount for r in records if r.amount is not None]
    refunds = [amount for amount in amounts if amount < 0]
    dates = [day for r in records if (day := single_date(r)) is not None]
    total = exact_sum(amounts)
    return Summary(
        matched=len(records),
        total=total,
        average=rounded(Fraction(total) / len(amounts)) if amounts else None,
        missing_amount=len(records) - len(amounts),
        refund_count=len(refunds),
        refund_total=exact_sum(refunds),
        minimum=min(amounts, default=None),
        maximum=max(amounts, default=None),
        first_date=min(dates, default=None),
        last_date=max(dates, default=None),
        page_ids=tuple(r.page_id for r in records),
    )


def exclusions(
    reasons: Iterable[tuple[Transaction, Iterable[TransactionIssue]]],
) -> Exclusions:
    page_ids = []
    by_reason: defaultdict[TransactionIssue, list[str]] = defaultdict(list)
    for record, issues in reasons:
        page_ids.append(record.page_id)
        for issue in issues:
            by_reason[issue].append(record.page_id)
    return Exclusions(
        tuple(page_ids), {issue: tuple(by_reason[issue]) for issue in sorted(by_reason)}
    )


class LedgerView:
    """The records of a ledger that can count, read with approved equivalences."""

    def __init__(self, ledger: Ledger, equivalences: MerchantEquivalences) -> None:
        self.records = tuple(r for r in ledger.transactions if not _is_blank(r))
        self.read_at = ledger.read_at
        self.blank_records = len(ledger.transactions) - len(self.records)
        self.start = min((r.date for r in self.records if r.date), default=None)
        self._equivalences = equivalences

    def merchant(self, record: Transaction) -> str | None:
        title = record.merchant
        return None if title is None else self._equivalences.canonical(title)

    def select(
        self,
        filters: Filters,
        group_by: tuple[Dimension, ...] = (),
        records: Iterable[Transaction] | None = None,
    ) -> Selection:
        """Keep the records that satisfy the filters and fit the groups."""
        selected = []
        undecided = []
        for record in self.records if records is None else records:
            checks = tuple(self._checks(record, filters))
            if any(issue is None and not accepted for issue, accepted in checks):
                continue
            issues = {issue for issue, _ in checks if issue is not None}
            issues |= self._unsupported(record, group_by)
            if issues:
                undecided.append((record, issues))
            else:
                selected.append(record)
        evidence = Evidence(
            currency=CURRENCY,
            read_at=self.read_at,
            ledger_start=self.start,
            blank_records=self.blank_records,
            excluded=exclusions(undecided),
            unknown_names=tuple(self._unknown_names(filters)),
        )
        return Selection(tuple(selected), evidence)

    def group(
        self, records: Iterable[Transaction], group_by: tuple[Dimension, ...]
    ) -> dict[GroupKey, tuple[Transaction, ...]]:
        groups: defaultdict[GroupKey, list[Transaction]] = defaultdict(list)
        for record in records:
            key = tuple(self._group_value(record, name) for name in group_by)
            groups[key].append(record)
        return {key: tuple(members) for key, members in groups.items()}

    def _field(
        self, record: Transaction, dimension: Dimension
    ) -> tuple[str | date | None, TransactionIssue | None]:
        """Return the only value of a field, or the reason there is none."""
        match dimension:
            case Dimension.CATEGORY:
                values = record.categories
                missing = TransactionIssue.MISSING_CATEGORY
                several = TransactionIssue.MULTIPLE_CATEGORIES
            case Dimension.CARD:
                values = record.cards
                missing = TransactionIssue.MISSING_CARD
                several = TransactionIssue.MULTIPLE_CARDS
            case Dimension.MERCHANT | Dimension.TITLE:
                if record.merchant is None:
                    return None, TransactionIssue.MISSING_MERCHANT
                if dimension is Dimension.TITLE:
                    return record.merchant, None
                return self.merchant(record), None
            case _:
                if record.date is None:
                    return None, TransactionIssue.MISSING_DATE
                if record.end_date is not None:
                    return None, TransactionIssue.DATE_RANGE
                return record.date, None
        if len(values) == 1:
            return values[0], None
        return None, several if values else missing

    def _checks(
        self, record: Transaction, filters: Filters
    ) -> Iterator[tuple[TransactionIssue | None, bool]]:
        """Yield, for each active filter, why it is undecidable or its result."""
        if filters.dates:
            day, issue = self._field(record, Dimension.DAY)
            yield issue, issue is None and any(day in dates for dates in filters.dates)

        canonical = self._equivalences.canonical
        for dimension, wanted, unwanted in (
            (Dimension.CATEGORY, filters.categories, filters.excluded_categories),
            (Dimension.CARD, filters.cards, filters.excluded_cards),
            (Dimension.TITLE, filters.titles, filters.excluded_titles),
            (
                Dimension.MERCHANT,
                tuple(map(canonical, filters.merchants)),
                tuple(map(canonical, filters.excluded_merchants)),
            ),
        ):
            if wanted or unwanted:
                value, issue = self._field(record, dimension)
                accepted = (not wanted or value in wanted) and value not in unwanted
                yield issue, accepted

        low, high = filters.min_amount, filters.max_amount
        if low is not None or high is not None:
            amount = record.amount
            if amount is None:
                yield TransactionIssue.MISSING_AMOUNT, False
            else:
                yield (
                    None,
                    (low is None or low <= amount) and (high is None or amount <= high),
                )

        if filters.linked_to_service is not None:
            linked = bool(record.service_ids)
            if not linked and not record.services_complete:
                yield TransactionIssue.INCOMPLETE_SERVICES, False
            else:
                yield None, linked == filters.linked_to_service

    def _unsupported(
        self, record: Transaction, group_by: tuple[Dimension, ...]
    ) -> set[TransactionIssue]:
        several = {
            TransactionIssue.MULTIPLE_CATEGORIES,
            TransactionIssue.MULTIPLE_CARDS,
            TransactionIssue.DATE_RANGE,
        }
        return {
            issue
            for dimension in group_by
            if (issue := self._field(record, dimension)[1]) in several
        }

    def _group_value(
        self, record: Transaction, dimension: Dimension
    ) -> str | Period | None:
        value, _ = self._field(record, dimension)
        if isinstance(value, date):
            return Period.containing(PERIOD_DIMENSIONS[dimension], value)
        return value

    def _unknown_names(self, filters: Filters) -> Iterator[UnknownName]:
        titles = {r.merchant for r in self.records}
        known = {
            "categories": {name for r in self.records for name in r.categories},
            "cards": {name for r in self.records for name in r.cards},
            "merchants": titles | {self.merchant(r) for r in self.records},
            "titles": titles,
        }
        for field, names in known.items():
            for name in (field, f"excluded_{field}"):
                for value in dict.fromkeys(getattr(filters, name)):
                    if value not in names:
                        yield UnknownName(name, value)


def _is_blank(record: Transaction) -> bool:
    return (
        record.merchant is None
        and record.amount is None
        and record.date is None
        and not record.categories
        and not record.cards
    )
