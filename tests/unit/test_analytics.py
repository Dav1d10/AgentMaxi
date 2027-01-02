from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from maxi.domain.analytics import (
    AggregateQuery,
    BaselineQuery,
    ComparedValue,
    ComparisonQuery,
    FinancialAnalytics,
    ListingField,
    ListQuery,
    Measure,
    NullReason,
    Order,
)
from maxi.domain.merchants import MerchantEquivalences
from maxi.domain.periods import DateRange, InvalidQueryError, Period, PeriodKind
from maxi.domain.recurring import Cadence, RecurringQuery
from maxi.domain.selection import Dimension, Filters, UnknownName
from maxi.domain.transactions import Ledger, Transaction, TransactionIssue

EQUIVALENCES = MerchantEquivalences({"Cafe Sol Norte": "Cafe Sol"})


def tx(
    page_id: str,
    amount: str | None,
    day: str | None,
    **changes: Any,  # noqa: ANN401
) -> Transaction:
    values = {
        "page_id": page_id,
        "url": f"https://notion.example/{page_id}",
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "merchant": "Luna",
        "amount": None if amount is None else Decimal(amount),
        "date": None if day is None else date.fromisoformat(day),
        "end_date": None,
        "categories": ("Food",),
        "cards": ("Visa",),
        "service_ids": (),
    }
    return Transaction(**(values | changes))


def engine(*records: Transaction) -> FinancialAnalytics:
    return FinancialAnalytics(
        Ledger(records, datetime(2027, 1, 1, tzinfo=UTC)), EQUIVALENCES
    )


def month(day: str) -> Period:
    return Period.containing(PeriodKind.MONTH, date.fromisoformat(day))


def keys(groups: tuple[Any, ...]) -> list[Any]:
    return [group.key[0] for group in groups]


BLANK = tx("blank", None, None, merchant=None, categories=(), cards=())


def test_totals_use_exact_amounts_and_report_refunds_and_gaps() -> None:
    result = engine(
        tx("a", "0.10", "2026-12-01"),
        tx("b", "0.20", "2026-12-31"),
        tx("c", "-0.05", "2026-12-15"),
        tx("d", "0", "2026-12-15"),
        tx("e", None, "2026-12-15"),
        BLANK,
    ).aggregate(AggregateQuery())

    summary = result.summary
    assert (summary.matched, summary.count, summary.missing_amount) == (5, 5, 1)
    assert summary.total == Decimal("0.25")
    assert summary.average == Decimal("0.06")  # 0.0625
    assert (summary.refund_count, summary.refund_total) == (1, Decimal("-0.05"))
    assert (summary.first_date, summary.last_date) == (
        date(2026, 12, 1),
        date(2026, 12, 31),
    )
    assert summary.page_ids == ("a", "b", "c", "d", "e")
    assert result.evidence.currency == "COP"
    assert result.evidence.blank_records == 1


@pytest.mark.parametrize(
    ("amounts", "average"),
    [
        (("0.01", "0"), "0.01"),  # 0.005
        (("-0.01", "0"), "-0.01"),
        (("0.01", "0", "0"), "0.00"),
        (("1", "1", "0"), "0.67"),
    ],
)
def test_averages_round_halves_away_from_zero(
    amounts: tuple[str, ...], average: str
) -> None:
    records = [tx(str(i), a, "2026-12-01") for i, a in enumerate(amounts)]

    assert str(engine(*records).aggregate(AggregateQuery()).summary.average) == average


def test_totals_keep_more_digits_than_the_default_precision() -> None:
    result = engine(
        tx("a", "1e30", "2026-12-01"), tx("b", "0.01", "2026-12-01")
    ).aggregate(AggregateQuery())

    assert result.summary.total == Decimal("1000000000000000000000000000000.01")


def test_no_match_is_a_valid_result_and_unknown_names_are_reported() -> None:
    result = engine(tx("a", "5", "2026-12-01")).aggregate(
        AggregateQuery(filters=Filters(merchants=("Nadie",)))
    )

    assert (result.summary.count, result.summary.total) == (0, 0)
    assert result.summary.average is None
    assert result.evidence.unknown_names == (UnknownName("merchants", "Nadie"),)


def test_filters_combine_fields_with_and_and_values_with_or() -> None:
    analytics = engine(
        tx("a", "10", "2026-12-01", categories=("Food",)),
        tx("b", "20", "2026-12-02", categories=("Fun",)),
        tx("c", "30", "2026-12-03", categories=("Home",)),
        tx("d", "20", "2026-12-04", categories=("Fun",), cards=("Nova",)),
        tx("e", "20", "2027-01-04", categories=("Fun",)),
    )

    def matched(**filters: Any) -> tuple[str, ...]:  # noqa: ANN401
        query = AggregateQuery(filters=Filters(**filters))
        return analytics.aggregate(query).summary.page_ids

    december = (DateRange(date(2026, 12, 1), date(2026, 12, 31)),)
    assert matched(categories=("Food", "Fun"), cards=("Visa",), dates=december) == (
        "a",
        "b",
    )
    assert matched(excluded_categories=("Fun",)) == ("a", "c")
    assert matched(min_amount=Decimal(20), max_amount=Decimal(20)) == ("b", "d", "e")


def test_undecidable_records_are_reported_unless_another_filter_rejects_them() -> None:
    result = engine(
        tx("ok", "1", "2026-12-01"),
        tx("two", "1", None, categories=()),
        tx("range", "1", "2026-12-01", end_date=date(2026, 12, 3)),
        tx("several", "1", "2026-12-01", categories=("Food", "Fun")),
        tx("rejected", "1", "2026-11-01", categories=()),
        tx("amount", None, "2026-12-01"),
    ).aggregate(
        AggregateQuery(
            filters=Filters(
                dates=(month("2026-12-01").dates,),
                categories=("Food",),
                min_amount=Decimal(1),
            )
        )
    )

    excluded = result.evidence.excluded
    assert result.summary.page_ids == ("ok",)
    assert result.summary.missing_amount == 0
    assert (excluded.count, excluded.page_ids) == (
        4,
        ("two", "range", "several", "amount"),
    )
    assert excluded.by_reason == {
        TransactionIssue.DATE_RANGE: ("range",),
        TransactionIssue.MISSING_AMOUNT: ("amount",),
        TransactionIssue.MISSING_CATEGORY: ("two",),
        TransactionIssue.MISSING_DATE: ("two",),
        TransactionIssue.MULTIPLE_CATEGORIES: ("several",),
    }


def test_service_filter_needs_a_link_or_a_complete_relation() -> None:
    analytics = engine(
        tx("linked", "1", "2026-12-01", service_ids=("s",), services_complete=False),
        tx("free", "1", "2026-12-01"),
        tx("unsure", "1", "2026-12-01", services_complete=False),
    )

    for linked, page_id in ((True, "linked"), (False, "free")):
        result = analytics.aggregate(
            AggregateQuery(filters=Filters(linked_to_service=linked))
        )
        assert result.summary.page_ids == (page_id,)
        assert result.evidence.excluded.by_reason == {
            TransactionIssue.INCOMPLETE_SERVICES: ("unsure",)
        }


def test_merchants_follow_equivalences_and_titles_stay_exact() -> None:
    analytics = engine(
        tx("a", "1", "2026-12-01", merchant="Cafe Sol"),
        tx("b", "2", "2026-12-01", merchant="Cafe Sol Norte"),
        tx("c", "4", "2026-12-01", merchant="Cafe Sol Sur"),
    )

    def matched(**filters: Any) -> tuple[str, ...]:  # noqa: ANN401
        query = AggregateQuery(filters=Filters(**filters))
        return analytics.aggregate(query).summary.page_ids

    assert matched(merchants=("Cafe Sol",)) == ("a", "b")
    assert matched(merchants=("Cafe Sol Norte",)) == ("a", "b")
    assert matched(excluded_merchants=("Cafe Sol Norte",)) == ("c",)
    assert matched(titles=("Cafe Sol",)) == ("a",)
    assert matched(merchants=("Cafe Sol",), excluded_titles=("Cafe Sol",)) == ("b",)

    groups = analytics.aggregate(AggregateQuery(group_by=(Dimension.MERCHANT,))).groups
    assert [(g.key, g.titles) for g in groups] == [
        (("Cafe Sol Sur",), ("Cafe Sol Sur",)),
        (("Cafe Sol",), ("Cafe Sol", "Cafe Sol Norte")),
    ]


def test_groups_keep_missing_values_and_leave_out_unsupported_ones() -> None:
    result = engine(
        tx("a", "10", "2026-12-01"),
        tx("b", "30", "2026-12-01", categories=()),
        tx("c", "20", "2026-12-01", categories=("Fun",)),
        tx("d", "99", "2026-12-01", categories=("Food", "Fun")),
    ).aggregate(AggregateQuery(group_by=(Dimension.CATEGORY,), limit=2))

    assert [(g.key[0], g.summary.total, g.share) for g in result.groups] == [
        (None, 30, Decimal("50.00")),
        ("Fun", 20, Decimal("33.33")),
    ]
    assert result.omitted == 1
    assert (result.summary.matched, result.summary.total) == (3, 60)
    assert result.evidence.excluded.by_reason == {
        TransactionIssue.MULTIPLE_CATEGORIES: ("d",)
    }


def test_ties_ignore_case_first_and_put_null_last() -> None:
    names = ((), ("b",), ("A",), ("a",), ("B",))
    analytics = engine(
        *(tx(str(i), "1", "2026-12-01", categories=n) for i, n in enumerate(names))
    )

    for order in Order:
        result = analytics.aggregate(
            AggregateQuery(group_by=(Dimension.CATEGORY,), order=order)
        )
        assert keys(result.groups) == ["A", "a", "B", "b", None]


def test_ranking_uses_unrounded_averages_and_puts_null_last() -> None:
    analytics = engine(
        tx("a", "1.001", "2026-12-01", categories=("A",)),
        tx("b", "1.002", "2026-12-01", categories=("B",)),
        tx("c", None, "2026-12-01", categories=("C",)),
    )

    def ranked(order: Order) -> list[Any]:
        return keys(
            analytics.aggregate(
                AggregateQuery(
                    group_by=(Dimension.CATEGORY,),
                    rank_by=Measure.AVERAGE,
                    order=order,
                )
            ).groups
        )

    assert ranked(Order.HIGHEST_FIRST) == ["B", "A", "C"]
    assert ranked(Order.LOWEST_FIRST) == ["A", "B", "C"]


@pytest.mark.parametrize(
    ("refund", "reason"),
    [("-10", NullReason.ZERO_TOTAL), ("-11", NullReason.NEGATIVE_TOTAL)],
)
def test_share_needs_a_positive_total(refund: str, reason: NullReason) -> None:
    result = engine(
        tx("a", "10", "2026-12-01"),
        tx("b", refund, "2026-12-01", categories=("Fun",)),
    ).aggregate(AggregateQuery(group_by=(Dimension.CATEGORY,)))

    assert {(g.share, g.share_reason) for g in result.groups} == {(None, reason)}


def test_groups_by_calendar_period_and_category() -> None:
    result = engine(
        tx("a", "1", "2026-12-31"),
        tx("b", "2", "2027-01-01"),
        tx("c", "4", None),
        tx("d", "8", "2026-12-01", end_date=date(2026, 12, 2)),
    ).aggregate(
        AggregateQuery(
            group_by=(Dimension.MONTH, Dimension.CATEGORY), order=Order.BY_KEY
        )
    )

    assert [g.key for g in result.groups] == [
        (month("2026-12-01"), "Food"),
        (month("2027-01-01"), "Food"),
        (None, "Food"),
    ]
    assert result.evidence.excluded.by_reason == {TransactionIssue.DATE_RANGE: ("d",)}


def test_listing_breaks_ties_by_recent_date_and_then_page() -> None:
    analytics = engine(
        tx("d", "5", None),
        tx("c", "5", "2026-12-01"),
        tx("b", "5", "2026-12-02"),
        tx("a", "5", "2026-12-01"),
        tx("e", None, "2026-12-31"),
        tx("f", "9", "2026-11-01"),
    )

    def listed(**options: Any) -> list[str]:  # noqa: ANN401
        result = analytics.list_transactions(ListQuery(**options))
        return [r.transaction.page_id for r in result.records]

    by_amount = {"order_by": ListingField.AMOUNT}
    assert listed(**by_amount) == ["f", "b", "a", "c", "d", "e"]
    assert listed(**by_amount, order=Order.LOWEST_FIRST) == [
        "b",
        "a",
        "c",
        "d",
        "f",
        "e",
    ]
    assert listed() == ["e", "b", "a", "c", "f", "d"]

    limited = analytics.list_transactions(ListQuery(limit=2))
    assert (limited.omitted, limited.summary.matched, limited.summary.total) == (
        4,
        6,
        29,
    )


def test_details_return_the_source_records() -> None:
    analytics = engine(tx("a", "1", "2026-12-01", merchant="Cafe Sol Norte"))

    (record,) = analytics.details(("a",))

    assert (record.transaction.merchant, record.merchant) == (
        "Cafe Sol Norte",
        "Cafe Sol",
    )
    with pytest.raises(InvalidQueryError):
        analytics.details(("other",))


COMPARED = (
    tx("start", "0", "2026-01-01"),
    tx("nov-early", "100", "2026-11-10"),
    tx("nov-late", "50", "2026-11-11"),
    tx("dec-early", "130", "2026-12-10"),
    tx("dec-future", "1000", "2026-12-11"),
    tx("undated", "7", None),
)


def test_incomplete_period_compares_the_same_days() -> None:
    query = ComparisonQuery(period=month("2026-12-01"), as_of=date(2026, 12, 10))
    result = engine(*COMPARED).compare_periods(query)

    assert result.incomplete
    assert result.current_dates == DateRange(date(2026, 12, 1), date(2026, 12, 10))
    assert result.earlier_dates == DateRange(date(2026, 11, 1), date(2026, 11, 10))
    assert (result.overall.current, result.overall.earlier) == (130, 100)
    assert (result.overall.difference, result.overall.percentage) == (30, 30)
    assert result.after_as_of == 1
    assert result.evidence.excluded.page_ids == ("undated",)
    assert not result.before_ledger_start


def test_full_earlier_period_is_used_on_request() -> None:
    result = engine(*COMPARED).compare_periods(
        ComparisonQuery(
            period=month("2026-12-01"),
            as_of=date(2026, 12, 10),
            full_earlier_period=True,
        )
    )

    assert result.earlier_dates == month("2026-11-01").dates
    assert result.overall.earlier == 150
    assert result.overall.percentage == Decimal("-13.33")


def test_complete_period_can_use_any_earlier_one() -> None:
    result = engine(*COMPARED).compare_periods(
        ComparisonQuery(
            period=month("2026-12-01"),
            as_of=date(2026, 12, 31),
            earlier=month("2025-12-01"),
        )
    )

    assert (result.incomplete, result.after_as_of) == (False, 0)
    assert result.before_ledger_start
    assert result.overall.difference == 1130
    assert (result.overall.percentage, result.overall.reason) == (
        None,
        NullReason.ZERO_BASELINE,
    )


def test_percentage_needs_a_positive_earlier_value() -> None:
    result = engine(
        tx("a", "-5", "2026-11-01"), tx("b", "5", "2026-12-01")
    ).compare_periods(
        ComparisonQuery(period=month("2026-12-01"), as_of=date(2026, 12, 31))
    )

    assert (result.overall.difference, result.overall.percentage) == (10, None)
    assert result.overall.reason is NullReason.NEGATIVE_BASELINE


def test_compared_groups_cover_both_periods() -> None:
    result = engine(
        tx("a", "10", "2026-11-01"),
        tx("b", "40", "2026-11-01", categories=("Gone",)),
        tx("c", "15", "2026-12-01"),
        tx("d", "20", "2026-12-01", categories=("New",)),
    ).compare_periods(
        ComparisonQuery(
            period=month("2026-12-01"),
            as_of=date(2026, 12, 31),
            group_by=(Dimension.CATEGORY,),
            rank_by=ComparedValue.DIFFERENCE,
            limit=2,
        )
    )

    assert [(g.key[0], g.difference, g.percentage) for g in result.groups] == [
        ("New", 20, None),
        ("Food", 5, 50),
    ]
    assert (result.omitted, result.overall.difference) == (1, -15)


def test_compared_averages_subtract_before_rounding() -> None:
    result = engine(
        *(tx(f"n{i}", a, "2026-11-01") for i, a in enumerate(("1", "0", "0"))),
        *(tx(f"d{i}", a, "2026-12-01") for i, a in enumerate(("1", "1", "0"))),
    ).compare_periods(
        ComparisonQuery(
            period=month("2026-12-01"),
            as_of=date(2026, 12, 31),
            measure=Measure.AVERAGE,
        )
    )

    overall = result.overall
    assert (overall.current, overall.earlier) == (Decimal("0.67"), Decimal("0.33"))
    assert (overall.difference, overall.percentage) == (Decimal("0.33"), 100)


def test_baseline_averages_periods_since_the_ledger_start() -> None:
    result = engine(
        tx("start", "1", "2026-08-15"),
        tx("sep", "100", "2026-09-05", categories=("Fun",)),
        tx("nov", "100", "2026-11-05"),
        tx("nov-late", "500", "2026-11-20"),
        tx("dec", "100", "2026-12-05"),
    ).compare_with_baseline(
        BaselineQuery(
            period=month("2026-12-01"),
            as_of=date(2026, 12, 10),
            previous_periods=5,
            group_by=(Dimension.CATEGORY,),
        )
    )

    # October has no expenses and counts as zero. August starts before the ledger.
    assert [p.summary.total for p in result.periods] == [100, 0, 100]
    assert [d.start for d in result.before_ledger_start] == [
        date(2026, 8, 1),
        date(2026, 7, 1),
    ]
    assert result.overall.earlier == Decimal("66.67")
    assert result.overall.difference == Decimal("33.33")
    assert result.overall.percentage == Decimal("50.00")
    assert [(g.key[0], g.earlier) for g in result.groups] == [
        ("Food", Decimal("33.33")),
        ("Fun", Decimal("33.33")),
    ]


def test_baseline_without_history_has_no_value() -> None:
    result = engine(tx("a", "1", "2026-12-05")).compare_with_baseline(
        BaselineQuery(
            period=month("2026-12-01"), as_of=date(2026, 12, 31), previous_periods=2
        )
    )

    assert (result.periods, len(result.before_ledger_start)) == ((), 2)
    assert (result.overall.earlier, result.overall.reason) == (
        None,
        NullReason.NO_HISTORY,
    )


@pytest.mark.parametrize(
    "build",
    [
        lambda: Filters(categories="Food"),
        lambda: Filters(categories=(" ",)),
        lambda: Filters(min_amount=1.5),
        lambda: Filters(linked_to_service=1),
        lambda: Period(None),
        lambda: Filters(min_amount=Decimal("NaN")),
        lambda: Filters(min_amount=Decimal(2), max_amount=Decimal(1)),
        lambda: AggregateQuery(group_by=("category",)),
        lambda: AggregateQuery(group_by=(Dimension.CARD, Dimension.CARD)),
        lambda: AggregateQuery(group_by=(Dimension.CARD,), limit=0),
        lambda: AggregateQuery(limit=1),
        lambda: AggregateQuery(rank_by="median"),
        lambda: ListQuery(limit=True),
        lambda: ListQuery(order=Order.BY_KEY),
        lambda: RecurringQuery(as_of=datetime(2026, 12, 1)),
        lambda: compare(as_of=date(2026, 11, 30)),
        lambda: compare(earlier=month("2027-01-01")),
        lambda: compare(earlier=Period.containing(PeriodKind.DAY, date(2026, 1, 1))),
        lambda: compare(group_by=(Dimension.MONTH,)),
        lambda: compare(filters=Filters(dates=(month("2026-12-01").dates,))),
        lambda: BaselineQuery(
            period=month("2026-12-01"), as_of=date(2026, 12, 1), previous_periods=0
        ),
    ],
)
def test_invalid_queries_are_rejected(build: Callable[[], object]) -> None:
    with pytest.raises(InvalidQueryError):
        build()


def compare(**changes: Any) -> ComparisonQuery:  # noqa: ANN401
    values = {"period": month("2026-12-01"), "as_of": date(2026, 12, 31)}
    return ComparisonQuery(**(values | changes))


def charges(
    days: tuple[str, ...],
    amounts: tuple[str, ...] | None = None,
    **changes: Any,  # noqa: ANN401
) -> list[Transaction]:
    amounts = amounts or ("100",) * len(days)
    return [
        tx(f"{day}-{i}", amount, day, **changes)
        for i, (day, amount) in enumerate(zip(days, amounts, strict=True))
    ]


@pytest.mark.parametrize(
    ("days", "cadence"),
    [
        (("2026-12-01", "2026-12-07", "2026-12-15"), Cadence.WEEKLY),  # 6 and 8
        (("2026-12-01", "2026-12-06", "2026-12-13"), None),  # 5
        (("2026-12-01", "2026-12-10", "2026-12-17"), None),  # 9
        (("2026-10-01", "2026-10-27", "2026-12-01"), Cadence.MONTHLY),  # 26 and 35
        (("2026-10-01", "2026-10-26", "2026-11-25"), None),  # 25
        (("2026-10-01", "2026-11-06", "2026-12-06"), None),  # 36
        (("2026-12-01", "2026-12-08", "2027-01-07"), None),  # Mixed.
        (("2026-12-01", "2026-12-01", "2026-12-08"), None),  # Same day.
        (("2026-12-01", "2026-12-08"), None),
    ],
)
def test_pattern_cadence_limits(days: tuple[str, ...], cadence: Cadence | None) -> None:
    result = engine(*charges(days)).recurring_expenses(
        RecurringQuery(as_of=date(2027, 1, 31))
    )

    assert [p.cadence for p in result.detected_pattern] == (
        [cadence] if cadence else []
    )


@pytest.mark.parametrize(
    ("amounts", "found"),
    [
        (("80", "100", "120"), True),
        (("79.99", "100", "120"), False),
        (("80", "100", "120.01"), False),
    ],
)
def test_pattern_amounts_stay_near_their_median(
    amounts: tuple[str, ...], found: bool
) -> None:
    days = ("2026-12-01", "2026-12-08", "2026-12-15")
    result = engine(*charges(days, amounts)).recurring_expenses(
        RecurringQuery(as_of=date(2026, 12, 15))
    )

    assert bool(result.detected_pattern) is found


@pytest.mark.parametrize(
    ("days", "as_of", "lapsed"),
    [
        (("2026-12-01", "2026-12-08", "2026-12-15"), "2026-12-23", False),
        (("2026-12-01", "2026-12-08", "2026-12-15"), "2026-12-24", True),
        (("2026-09-01", "2026-10-01", "2026-11-01"), "2026-12-06", False),
        (("2026-09-01", "2026-10-01", "2026-11-01"), "2026-12-07", True),
    ],
)
def test_pattern_lapses_after_its_longest_gap(
    days: tuple[str, ...], as_of: str, lapsed: bool
) -> None:
    result = engine(*charges(days)).recurring_expenses(
        RecurringQuery(as_of=date.fromisoformat(as_of))
    )

    assert [p.lapsed for p in result.detected_pattern] == [lapsed]


def test_pattern_uses_only_charges_until_as_of() -> None:
    result = engine(
        tx("a", "100", "2026-12-01", merchant="Cafe Sol"),
        tx("b", "101", "2026-12-08", merchant="Cafe Sol Norte", service_ids=("s",)),
        tx("c", "110", "2026-12-15", merchant="Cafe Sol"),
        tx("refund", "-100", "2026-12-16", merchant="Cafe Sol"),
        tx("zero", "0", "2026-12-16", merchant="Cafe Sol"),
        tx("empty", None, "2026-12-16", merchant="Cafe Sol"),
        tx("undated", "100", None, merchant="Cafe Sol"),
        tx("nameless", "100", "2026-12-16", merchant=None),
        tx("range", "1", "2026-12-16", end_date=date(2026, 12, 17)),
        tx("future", "100", "2026-12-22", merchant="Cafe Sol"),
    ).recurring_expenses(RecurringQuery(as_of=date(2026, 12, 20)))

    (pattern,) = result.detected_pattern
    assert pattern.merchant == "Cafe Sol"
    assert pattern.titles == ("Cafe Sol", "Cafe Sol Norte")
    assert pattern.summary.page_ids == ("a", "b", "c")
    assert (pattern.summary.total, pattern.last_amount, pattern.median) == (
        311,
        110,
        101,
    )
    assert pattern.linked_to_service == 1
    assert result.after_as_of == 1
    assert result.excluded_from_patterns.by_reason == {
        TransactionIssue.DATE_RANGE: ("range",),
        TransactionIssue.MISSING_DATE: ("undated",),
        TransactionIssue.MISSING_MERCHANT: ("nameless",),
    }
    assert len(result.limits) == 2


def test_services_count_shared_records_once_in_the_total() -> None:
    result = engine(
        tx("b", "10", "2026-12-01", service_ids=("s1", "s2")),
        tx("a", "12", "2026-12-01", service_ids=("s1",), merchant="Sol"),
        tx("c", None, "2026-12-09", service_ids=("s1",)),
        tx("d", "5", None, service_ids=("s1",)),
        tx("e", None, None, service_ids=("s3",)),
        tx("future", "1", "2027-01-01", service_ids=("s1",)),
    ).recurring_expenses(RecurringQuery(as_of=date(2026, 12, 31)))

    first, second, third = result.service_relation
    assert (first.service_id, second.service_id, third.service_id) == ("s1", "s2", "s3")
    assert first.titles == ("Luna", "Sol")
    assert (first.summary.count, first.summary.total) == (4, 27)
    assert first.summary.last_date == date(2026, 12, 9)
    assert first.last_amount == 12  # Page "a" comes before "b" on the same date.
    assert third.last_amount is None
    assert (result.service_total.count, result.service_total.total) == (5, 27)
    assert result.detected_pattern == ()


def test_recurring_discloses_partial_service_lists() -> None:
    result = engine(
        tx("a", "3", "2026-12-01", service_ids=("s",), services_complete=False),
        tx("b", "1", None, services_complete=False),
    ).recurring_expenses(RecurringQuery(as_of=date(2026, 12, 31)))
    assert result.service_total.total == 3
    assert result.incomplete_service_page_ids == ("a", "b")
