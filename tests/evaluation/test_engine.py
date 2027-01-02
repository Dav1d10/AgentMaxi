"""Check the analytics engine against the development cases.

The adapter only translates names and types. Every figure comes from the engine.
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from harness import Case, Dataset, Json, evaluate, load_cases, load_dataset

from maxi.domain.analytics import (
    AggregateQuery,
    AggregateResult,
    BaselineQuery,
    BaselineResult,
    Change,
    ComparedValue,
    ComparisonQuery,
    ComparisonResult,
    FinancialAnalytics,
    ListingField,
    ListQuery,
    ListResult,
    Measure,
    Order,
)
from maxi.domain.merchants import MerchantEquivalences
from maxi.domain.periods import DateRange, Period, PeriodKind
from maxi.domain.recurring import (
    DetectedPattern,
    DetectionLimit,
    RecurringQuery,
    ServiceExpenses,
)
from maxi.domain.selection import Dimension, Exclusions, Filters, GroupKey, Summary

FILTER_NAMES = {
    "categories": "categories",
    "cards": "cards",
    "merchants": "merchants",
    "titles": "titles",
    "exclude_categories": "excluded_categories",
    "exclude_cards": "excluded_cards",
    "exclude_merchants": "excluded_merchants",
    "exclude_titles": "excluded_titles",
    "min_amount": "min_amount",
    "max_amount": "max_amount",
    "service_linked": "linked_to_service",
}
BY_PERIOD = {"comparison", "baseline"}
LIMITATIONS = {
    DetectionLimit.YEARLY_NOT_DETECTED: "yearly_charges_not_detected",
    DetectionLimit.MIXED_MAY_BE_MISSED: "mixed_purchases_may_hide_pattern",
}


def test_engine_matches_every_development_case() -> None:
    assert evaluate(answer, load_dataset(), load_cases()) == {}


def test_engine_discloses_the_exclusions_of_every_compared_period() -> None:
    """The cases list exclusions by period, and the engine lists them together."""
    dataset = load_dataset()
    engine = connect(dataset)
    compared = [c for c in load_cases() if c.query["kind"] in BY_PERIOD]
    assert compared
    for case in compared:
        result = compare(engine, case.query, case.as_of)
        assert set(result.evidence.excluded.page_ids) == excluded_ids(case), case.id


def excluded_ids(case: Case) -> set[str]:
    return {
        page_id
        for place, records in case.evidence["excluded"].items()
        for page_id in records
    }


def connect(dataset: Dataset) -> FinancialAnalytics:
    return FinancialAnalytics(
        dataset.ledger, MerchantEquivalences(dataset.equivalences)
    )


def answer(dataset: Dataset, query: Json, as_of: date) -> Json:
    engine = connect(dataset)
    match query["kind"]:
        case "aggregate":
            return aggregate(engine, query)
        case "transactions":
            return transactions(engine, query)
        case "comparison" | "baseline":
            return comparison(engine, query, as_of)
        case "recurring":
            return recurring(engine, as_of)
    raise ValueError("Unknown query kind")


def aggregate(engine: FinancialAnalytics, query: Json) -> Json:
    rank_by, order = ranking(query)
    result = engine.aggregate(
        AggregateQuery(
            filters=filters(query, dates(query)),
            group_by=dimensions(query),
            rank_by=Measure(rank_by or "total"),
            order=order,
            limit=query.get("limit"),
        )
    )
    found = {
        **bounds(dates(query)),
        **summary(result.summary),
        "excluded": excluded(result.evidence.excluded),
        **ledger_evidence(result),
    }
    if "group_by" in query:
        found["groups"] = [
            {
                "key": group_key(query, group.key),
                **summary(group.summary),
                "share": group.share,
                "share_reason": text(group.share_reason),
            }
            for group in result.groups
        ]
        found["omitted_groups"] = result.omitted
    return found


def transactions(engine: FinancialAnalytics, query: Json) -> Json:
    order_by, order = ranking(query)
    result = engine.list_transactions(
        ListQuery(
            filters=filters(query, dates(query)),
            order_by=ListingField(order_by or "date"),
            order=order,
            limit=query.get("limit"),
        )
    )
    return {
        **bounds(dates(query)),
        **summary(result.summary),
        "excluded": excluded(result.evidence.excluded),
        **ledger_evidence(result),
        "transactions": [record.transaction.page_id for record in result.records],
        "omitted_transactions": result.omitted,
    }


def compare(
    engine: FinancialAnalytics, query: Json, as_of: date
) -> ComparisonResult | BaselineResult:
    rank_by, order = ranking(query)
    shared = {
        "period": period(query["period"]),
        "as_of": as_of,
        "filters": filters(query),
        "group_by": dimensions(query),
        "rank_by": ComparedValue(rank_by or "current"),
        "order": order,
        "limit": query.get("limit"),
    }
    if query["kind"] == "baseline":
        assert query["measure"] == "total"  # The only measure a baseline has.
        return engine.compare_with_baseline(
            BaselineQuery(previous_periods=query["baseline_periods"], **shared)
        )
    earlier = query["compare_to"]
    return engine.compare_periods(
        ComparisonQuery(
            earlier=None if earlier == "previous" else period(earlier),
            full_earlier_period=query.get("full_earlier_period", False),
            measure=Measure(query["measure"]),
            **shared,
        )
    )


def comparison(engine: FinancialAnalytics, query: Json, as_of: date) -> Json:
    result = compare(engine, query, as_of)

    def side(compared: DateRange, values: Summary) -> Json:
        # The engine lists the exclusions of all the periods together, so ask it
        # for those of one period.
        alone = engine.aggregate(
            AggregateQuery(filters=filters(query, compared), group_by=dimensions(query))
        )
        return {
            **bounds(compared),
            **summary(values),
            "excluded": excluded(alone.evidence.excluded),
        }

    found = {
        **ledger_evidence(result),
        "after_as_of": result.after_as_of,
        "current": side(result.current_dates, result.overall.current_summary),
        **change(result.overall),
    }
    if isinstance(result, BaselineResult):
        found["baseline"] = {
            "value": result.overall.earlier,
            "reason": None if result.periods else text(result.overall.reason),
            "periods": [
                side(used.dates, used.summary)
                for used in sorted(result.periods, key=lambda used: used.dates.start)
            ],
            "left_out": sorted(
                left_out.start.isoformat() for left_out in result.before_ledger_start
            ),
        }
        return found

    found["earlier"] = {
        **side(result.earlier_dates, result.overall.earlier_summary),
        "before_ledger_start": result.before_ledger_start,
    }
    if "group_by" in query:
        found["groups"] = [
            {
                "key": group_key(query, group.key),
                "current": summary(group.current_summary),
                "earlier": summary(group.earlier_summary),
                **change(group),
            }
            for group in result.groups
        ]
        found["omitted_groups"] = result.omitted
    return found


def recurring(engine: FinancialAnalytics, as_of: date) -> Json:
    result = engine.recurring_expenses(RecurringQuery(as_of=as_of))

    def shared(item: ServiceExpenses | DetectedPattern) -> Json:
        values = item.summary
        return {
            "first_date": text(values.first_date),
            "last_date": text(values.last_date),
            "last_amount": item.last_amount,
            "total": values.total,
            "record_ids": sorted(values.page_ids),
        }

    linked = result.service_total
    return {
        "blank_records": result.evidence.blank_records,
        "after_as_of": result.after_as_of,
        "service_relation": {
            "matched": linked.matched,
            "missing_amount": linked.missing_amount,
            "total": linked.total,
            "record_ids": sorted(linked.page_ids),
            "services": {
                service.service_id: {
                    **shared(service),
                    "titles": sorted(service.titles),
                    "matched": service.summary.matched,
                    "missing_amount": service.summary.missing_amount,
                }
                for service in result.service_relation
            },
        },
        "detected_pattern": {
            "excluded": excluded(result.excluded_from_patterns),
            "patterns": {
                pattern.merchant: {
                    **shared(pattern),
                    "cadence": pattern.cadence.value,
                    "charges": pattern.summary.matched,
                    "linked_charges": pattern.linked_to_service,
                    "minimum": pattern.summary.minimum,
                    "maximum": pattern.summary.maximum,
                    "lapsed": pattern.lapsed,
                }
                for pattern in result.detected_pattern
            },
        },
        "limitations": [LIMITATIONS[limit] for limit in result.limits],
    }


def period(value: Json) -> Period:
    if value["unit"] == "custom":
        return Period.custom(
            date.fromisoformat(value["start"]), date.fromisoformat(value["end"])
        )
    return Period.containing(
        PeriodKind(value["unit"]), date.fromisoformat(value["containing"])
    )


def dates(query: Json) -> DateRange | None:
    return period(query["period"]).dates if "period" in query else None


def filters(query: Json, limits: DateRange | None = None) -> Filters:
    def typed(value: object) -> object:
        if isinstance(value, list):
            return tuple(value)
        return value if isinstance(value, bool) else Decimal(str(value))

    chosen = query.get("filters", {})
    return Filters(
        dates=() if limits is None else (limits,),
        **{FILTER_NAMES[name]: typed(value) for name, value in chosen.items()},
    )


def dimensions(query: Json) -> tuple[Dimension, ...]:
    return tuple(map(Dimension, query.get("group_by", ())))


def ranking(query: Json) -> tuple[str | None, Order]:
    order_by = query.get("order_by", {"measure": None, "direction": "desc"})
    directions = {"desc": Order.HIGHEST_FIRST, "asc": Order.LOWEST_FIRST}
    return order_by["measure"], directions[order_by["direction"]]


def summary(values: Summary) -> Json:
    return {
        "matched": values.matched,
        "total": values.total,
        "average": values.average,
        "missing_amount": values.missing_amount,
        "refunds": {"count": values.refund_count, "total": values.refund_total},
        "record_ids": sorted(values.page_ids),
    }


def change(values: Change) -> Json:
    return {
        "difference": values.difference,
        "percentage_change": values.percentage,
        "percentage_reason": text(values.reason),
    }


def excluded(values: Exclusions) -> Json:
    reasons = {str(reason): len(ids) for reason, ids in values.by_reason.items()}
    return {"count": values.count, "reasons": reasons}


def ledger_evidence(
    result: AggregateResult | ListResult | ComparisonResult | BaselineResult,
) -> Json:
    return {
        "blank_records": result.evidence.blank_records,
        "unknown_names": [unknown.name for unknown in result.evidence.unknown_names],
    }


def bounds(limits: DateRange | None) -> Json:
    if limits is None:
        return {"start": None, "end": None}
    return {"start": limits.start.isoformat(), "end": limits.end.isoformat()}


def group_key(query: Json, key: GroupKey) -> Json:
    return {
        name: part.dates.start.isoformat() if isinstance(part, Period) else part
        for name, part in zip(query["group_by"], key, strict=True)
    }


def text(value: date | StrEnum | None) -> str | None:
    return None if value is None else str(value)
