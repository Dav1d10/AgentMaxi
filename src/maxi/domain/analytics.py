"""Typed queries over the whole ledger, calculated exactly.

Queries combine filters, groups, measures, and order, so a new question does not
need a new function. Every result carries its query, the records it used, and
what it left out. An invalid query raises InvalidQueryError.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction

from maxi.domain.merchants import MerchantEquivalences
from maxi.domain.periods import (
    ONE_DAY,
    DateRange,
    InvalidQueryError,
    Period,
    check_date,
)
from maxi.domain.recurring import RecurringQuery, RecurringResult, find_recurring
from maxi.domain.selection import (
    PERIOD_DIMENSIONS,
    Dimension,
    Evidence,
    Filters,
    GroupKey,
    LedgerView,
    Summary,
    check_members,
    exact_sum,
    rounded,
    summarize,
)
from maxi.domain.transactions import Ledger, Transaction


class Measure(StrEnum):
    TOTAL = "total"
    COUNT = "count"
    AVERAGE = "average"


class Order(StrEnum):
    HIGHEST_FIRST = "highest_first"
    LOWEST_FIRST = "lowest_first"
    BY_KEY = "by_key"  # Ascending, which is chronological for periods.


class ListingField(StrEnum):
    DATE = "date"
    AMOUNT = "amount"


class ComparedValue(StrEnum):
    CURRENT = "current"
    EARLIER = "earlier"
    DIFFERENCE = "difference"
    PERCENTAGE = "percentage"


class NullReason(StrEnum):
    """Why a value cannot be calculated."""

    ZERO_TOTAL = "zero_total"
    NEGATIVE_TOTAL = "negative_total"
    ZERO_BASELINE = "zero_baseline"
    NEGATIVE_BASELINE = "negative_baseline"
    NO_HISTORY = "no_history"
    NO_AMOUNTS = "no_amounts"


@dataclass(frozen=True, slots=True, kw_only=True)
class ListQuery:
    filters: Filters = Filters()
    order_by: ListingField = ListingField.DATE
    order: Order = Order.HIGHEST_FIRST
    limit: int | None = None

    def __post_init__(self) -> None:
        _check_type(self.filters, Filters, "filters")
        _check_type(self.order_by, ListingField, "order_by")
        _check_type(self.order, Order, "order")
        _check_limit(self.limit)
        if self.order is Order.BY_KEY:
            raise InvalidQueryError("A listing has no group key to order by")


@dataclass(frozen=True, slots=True, kw_only=True)
class AggregateQuery:
    filters: Filters = Filters()
    group_by: tuple[Dimension, ...] = ()
    rank_by: Measure = Measure.TOTAL
    order: Order = Order.HIGHEST_FIRST
    limit: int | None = None

    def __post_init__(self) -> None:
        _check_type(self.filters, Filters, "filters")
        _check_type(self.rank_by, Measure, "rank_by")
        _check_groups(self.group_by, self.order, self.limit)


@dataclass(frozen=True, slots=True, kw_only=True)
class ComparisonQuery:
    """Compare a period with the one before it, or with a chosen earlier one."""

    period: Period
    as_of: date
    earlier: Period | None = None
    full_earlier_period: bool = False
    measure: Measure = Measure.TOTAL
    filters: Filters = Filters()
    group_by: tuple[Dimension, ...] = ()
    rank_by: ComparedValue = ComparedValue.CURRENT
    order: Order = Order.HIGHEST_FIRST
    limit: int | None = None

    def __post_init__(self) -> None:
        _check_period_query(self)
        _check_type(self.full_earlier_period, bool, "full_earlier_period")
        _check_type(self.measure, Measure, "measure")
        if self.earlier is not None:
            _check_type(self.earlier, Period, "earlier")
            if self.earlier.kind != self.period.kind:
                raise InvalidQueryError("Both periods must be of the same kind")
            if self.earlier.dates.end >= self.period.dates.start:
                raise InvalidQueryError("The earlier period must end before the other")


@dataclass(frozen=True, slots=True, kw_only=True)
class BaselineQuery:
    """Compare the total of a period with the average of the ones before it."""

    period: Period
    as_of: date
    previous_periods: int
    filters: Filters = Filters()
    group_by: tuple[Dimension, ...] = ()
    rank_by: ComparedValue = ComparedValue.CURRENT
    order: Order = Order.HIGHEST_FIRST
    limit: int | None = None

    def __post_init__(self) -> None:
        _check_period_query(self)
        _check_type(self.previous_periods, int, "previous_periods")
        if not 1 <= self.previous_periods <= 366:
            raise InvalidQueryError("previous_periods must be between 1 and 366")


@dataclass(frozen=True, slots=True)
class LedgerRecord:
    """A record as stored, with its canonical merchant."""

    transaction: Transaction
    merchant: str | None


@dataclass(frozen=True, slots=True)
class ListResult:
    """summary covers every matched record, including the omitted ones."""

    query: ListQuery
    evidence: Evidence
    summary: Summary
    records: tuple[LedgerRecord, ...]
    omitted: int


@dataclass(frozen=True, slots=True)
class Group:
    """titles holds the recorded titles when grouping by merchant."""

    key: GroupKey
    summary: Summary
    share: Decimal | None
    share_reason: NullReason | None
    titles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AggregateResult:
    """summary covers every group, including the omitted ones."""

    query: AggregateQuery
    evidence: Evidence
    summary: Summary
    groups: tuple[Group, ...]
    omitted: int


@dataclass(frozen=True, slots=True)
class Change:
    """The change between two values, with the reason for anything missing.

    In a baseline, earlier_summary covers all the previous periods together, and
    earlier is their average.
    """

    key: GroupKey
    current: Decimal | None
    earlier: Decimal | None
    difference: Decimal | None
    percentage: Decimal | None
    reason: NullReason | None
    current_summary: Summary
    earlier_summary: Summary


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    """The dates are the ones compared, which can be part of each period."""

    query: ComparisonQuery
    evidence: Evidence
    current_dates: DateRange
    earlier_dates: DateRange
    incomplete: bool
    before_ledger_start: bool
    after_as_of: int
    overall: Change
    groups: tuple[Change, ...]
    omitted: int


@dataclass(frozen=True, slots=True)
class PeriodTotal:
    dates: DateRange
    summary: Summary


@dataclass(frozen=True, slots=True)
class BaselineResult:
    """before_ledger_start lists the requested periods that were left out."""

    query: BaselineQuery
    evidence: Evidence
    current_dates: DateRange
    incomplete: bool
    after_as_of: int
    periods: tuple[PeriodTotal, ...]
    before_ledger_start: tuple[DateRange, ...]
    overall: Change
    groups: tuple[Change, ...]
    omitted: int


class FinancialAnalytics:
    """Answers queries about one complete read of the ledger."""

    def __init__(self, ledger: Ledger, equivalences: MerchantEquivalences) -> None:
        self._view = LedgerView(ledger, equivalences)
        self._by_id = {r.page_id: r for r in self._view.records}

    def details(self, page_ids: Iterable[str]) -> tuple[LedgerRecord, ...]:
        """Return the source records that a result refers to."""
        try:
            return tuple(self._record(self._by_id[page_id]) for page_id in page_ids)
        except KeyError:
            raise InvalidQueryError("A record is not in this ledger") from None

    def list_transactions(self, query: ListQuery) -> ListResult:
        selection = self._view.select(query.filters)

        def value(record: Transaction) -> Fraction | None:
            if query.order_by is ListingField.AMOUNT:
                return None if record.amount is None else Fraction(record.amount)
            return None if record.date is None else Fraction(record.date.toordinal())

        latest_first = sorted(
            selection.records,
            key=lambda r: (-(r.date or date.min).toordinal(), r.page_id),
        )
        listed = _ranked(latest_first, value, query.order)[: query.limit]
        return ListResult(
            query=query,
            evidence=selection.evidence,
            summary=summarize(selection.records),
            records=tuple(map(self._record, listed)),
            omitted=len(selection.records) - len(listed),
        )

    def aggregate(self, query: AggregateQuery) -> AggregateResult:
        selection = self._view.select(query.filters, query.group_by)
        summary = summarize(selection.records)
        groups = []
        for key, members in self._groups(selection.records, query.group_by).items():
            group = summarize(members)
            share, reason = None, None
            if summary.total > 0:
                share = rounded(Fraction(group.total) / Fraction(summary.total) * 100)
            elif summary.total == 0:
                reason = NullReason.ZERO_TOTAL
            else:
                reason = NullReason.NEGATIVE_TOTAL
            titles: set[str] = set()
            if Dimension.MERCHANT in query.group_by:
                titles = {r.merchant for r in members if r.merchant is not None}
            groups.append(Group(key, group, share, reason, tuple(sorted(titles))))

        groups.sort(key=lambda group: _key_order(group.key))
        listed = _ranked(
            groups, lambda group: _value(group.summary, query.rank_by), query.order
        )[: query.limit]
        return AggregateResult(
            query=query,
            evidence=selection.evidence,
            summary=summary,
            groups=tuple(listed),
            omitted=len(groups) - len(listed),
        )

    def compare_periods(self, query: ComparisonQuery) -> ComparisonResult:
        current_dates = query.period.elapsed(query.as_of)
        earlier = query.earlier or query.period.previous()
        earlier_dates = (
            earlier.dates
            if query.full_earlier_period
            else earlier.same_days(query.period, query.as_of)
        )
        evidence, overall, groups, omitted = self._compare(
            query, query.measure, current_dates, (earlier_dates,), None
        )
        return ComparisonResult(
            query=query,
            evidence=evidence,
            current_dates=current_dates,
            earlier_dates=earlier_dates,
            incomplete=query.period.is_incomplete(query.as_of),
            before_ledger_start=self._starts_before_ledger(earlier_dates),
            after_as_of=self._count_after(query),
            overall=overall,
            groups=groups,
            omitted=omitted,
        )

    def compare_with_baseline(self, query: BaselineQuery) -> BaselineResult:
        current_dates = query.period.elapsed(query.as_of)
        used, skipped = [], []
        previous = query.period
        for _ in range(query.previous_periods):
            previous = previous.previous()
            dates = previous.same_days(query.period, query.as_of)
            (skipped if self._starts_before_ledger(dates) else used).append(dates)

        evidence, overall, groups, omitted = self._compare(
            query, Measure.TOTAL, current_dates, tuple(used), len(used)
        )
        periods = tuple(
            PeriodTotal(
                dates,
                summarize(
                    self._view.select(
                        replace(query.filters, dates=(dates,)), query.group_by
                    ).records
                ),
            )
            for dates in used
        )
        return BaselineResult(
            query=query,
            evidence=evidence,
            current_dates=current_dates,
            incomplete=query.period.is_incomplete(query.as_of),
            after_as_of=self._count_after(query),
            periods=periods,
            before_ledger_start=tuple(skipped),
            overall=overall,
            groups=groups,
            omitted=omitted,
        )

    def recurring_expenses(self, query: RecurringQuery) -> RecurringResult:
        return find_recurring(self._view, query)

    def _record(self, transaction: Transaction) -> LedgerRecord:
        return LedgerRecord(transaction, self._view.merchant(transaction))

    def _groups(
        self, records: Iterable[Transaction], group_by: tuple[Dimension, ...]
    ) -> dict[GroupKey, tuple[Transaction, ...]]:
        return self._view.group(records, group_by) if group_by else {}

    def _starts_before_ledger(self, dates: DateRange) -> bool:
        return self._view.start is None or dates.start < self._view.start

    def _count_after(self, query: ComparisonQuery | BaselineQuery) -> int:
        if not query.period.is_incomplete(query.as_of):
            return 0
        later = DateRange(query.as_of + ONE_DAY, query.period.dates.end)
        return len(self._view.select(replace(query.filters, dates=(later,))).records)

    def _compare(
        self,
        query: ComparisonQuery | BaselineQuery,
        measure: Measure,
        current_dates: DateRange,
        earlier_dates: tuple[DateRange, ...],
        periods: int | None,
    ) -> tuple[Evidence, Change, tuple[Change, ...], int]:
        """Compare overall and by group. periods is set only for a baseline."""
        filters = replace(query.filters, dates=(current_dates, *earlier_dates))
        selection = self._view.select(filters, query.group_by)
        current, earlier = [], []
        for record in selection.records:
            is_current = record.date is not None and record.date in current_dates
            (current if is_current else earlier).append(record)

        overall, _ = _change((), current, earlier, measure, periods)
        current_groups = self._groups(current, query.group_by)
        earlier_groups = self._groups(earlier, query.group_by)
        changes = [
            _change(
                key,
                current_groups.get(key, ()),
                earlier_groups.get(key, ()),
                measure,
                periods,
            )
            for key in sorted(current_groups | earlier_groups, key=_key_order)
        ]
        listed = _ranked(changes, lambda item: item[1][query.rank_by], query.order)[
            : query.limit
        ]
        return (
            selection.evidence,
            overall,
            tuple(change for change, _ in listed),
            len(changes) - len(listed),
        )


def _change(
    key: GroupKey,
    current_records: Iterable[Transaction],
    earlier_records: Iterable[Transaction],
    measure: Measure,
    periods: int | None,
) -> tuple[Change, dict[ComparedValue, Fraction | None]]:
    """Return a change and its unrounded values, which decide the ranking."""
    current_summary = summarize(current_records)
    earlier_summary = summarize(earlier_records)
    current = _value(current_summary, measure)
    missing = NullReason.NO_AMOUNTS
    if periods is None:
        earlier = _value(earlier_summary, measure)
    elif periods:
        earlier = Fraction(earlier_summary.total) / periods
    else:
        earlier, missing = None, NullReason.NO_HISTORY

    difference = percentage = reason = None
    if current is None or earlier is None:
        reason = missing
    else:
        difference = current - earlier
        if earlier > 0:
            percentage = difference / earlier * 100
        elif earlier == 0:
            reason = NullReason.ZERO_BASELINE
        else:
            reason = NullReason.NEGATIVE_BASELINE

    def shown(value: Fraction | None) -> Decimal | None:
        return None if value is None else rounded(value)

    # Totals and counts stay exact. Averages and baselines are rounded.
    earlier_shown, difference_shown = shown(earlier), shown(difference)
    current_shown = _shown_value(current_summary, measure)
    if periods is None and measure is not Measure.AVERAGE:
        earlier_shown = _shown_value(earlier_summary, measure)
        if current_shown is not None and earlier_shown is not None:
            difference_shown = exact_sum((current_shown, earlier_shown.copy_negate()))

    change = Change(
        key=key,
        current=current_shown,
        earlier=earlier_shown,
        difference=difference_shown,
        percentage=shown(percentage),
        reason=reason,
        current_summary=current_summary,
        earlier_summary=earlier_summary,
    )
    return change, {
        ComparedValue.CURRENT: current,
        ComparedValue.EARLIER: earlier,
        ComparedValue.DIFFERENCE: difference,
        ComparedValue.PERCENTAGE: percentage,
    }


def _value(summary: Summary, measure: Measure) -> Fraction | None:
    match measure:
        case Measure.TOTAL:
            return Fraction(summary.total)
        case Measure.COUNT:
            return Fraction(summary.count)
        case Measure.AVERAGE:
            return summary.unrounded_average


def _shown_value(summary: Summary, measure: Measure) -> Decimal | None:
    match measure:
        case Measure.TOTAL:
            return summary.total
        case Measure.COUNT:
            return Decimal(summary.count)
        case Measure.AVERAGE:
            return summary.average


def _ranked[T](
    items: list[T], value: Callable[[T], Fraction | None], order: Order
) -> list[T]:
    """Order items by value, with missing values last. Ties keep their order."""
    if order is Order.BY_KEY:
        return items
    sign = -1 if order is Order.HIGHEST_FIRST else 1

    def position(item: T) -> tuple[bool, Fraction]:
        number = value(item)
        return number is None, Fraction(0) if number is None else sign * number

    return sorted(items, key=position)


def _key_order(key: GroupKey) -> tuple[tuple[tuple[bool, str], ...], tuple[str, ...]]:
    """Sort by text ignoring case, then by exact text, with null last."""
    texts = [
        part.dates.start.isoformat() if isinstance(part, Period) else part
        for part in key
    ]
    return (
        tuple((text is None, (text or "").casefold()) for text in texts),
        tuple(text or "" for text in texts),
    )


def _check_type(value: object, kind: type, name: str) -> None:
    # bool is a kind of int, but it is not a number here.
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise InvalidQueryError(f"{name} must be of type {kind.__name__}")


def _check_limit(limit: int | None) -> None:
    if limit is not None:
        _check_type(limit, int, "limit")
        if limit < 1:
            raise InvalidQueryError("limit must be at least 1")


def _check_groups(
    group_by: tuple[Dimension, ...], order: Order, limit: int | None
) -> None:
    check_members(group_by, Dimension, "group_by")
    if len(set(group_by)) != len(group_by):
        raise InvalidQueryError("group_by cannot repeat a dimension")
    _check_type(order, Order, "order")
    _check_limit(limit)
    if limit is not None and not group_by:
        raise InvalidQueryError("limit applies only to groups")


def _check_period_query(query: ComparisonQuery | BaselineQuery) -> None:
    _check_type(query.period, Period, "period")
    check_date(query.as_of, "as_of")
    query.period.elapsed(query.as_of)
    _check_type(query.filters, Filters, "filters")
    _check_type(query.rank_by, ComparedValue, "rank_by")
    _check_groups(query.group_by, query.order, query.limit)
    if query.filters.dates:
        raise InvalidQueryError("The periods replace the date filter")
    if PERIOD_DIMENSIONS.keys() & set(query.group_by):
        raise InvalidQueryError("Periods cannot be compared by calendar groups")
