"""Check that the evaluation files agree with themselves and the harness is strict."""

import copy
import json
import os
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from harness import (
    FOLDER,
    Case,
    Dataset,
    Json,
    evaluate,
    load_cases,
    load_dataset,
)

from maxi.domain.transactions import TransactionIssue

DATASET = load_dataset()
RECORDS = {record.page_id: record for record in DATASET.ledger.transactions}
CASES = load_cases()
HOLDOUT = (
    load_cases(FOLDER / "holdout.json")
    if os.getenv("MAXI_CHECK_HOLDOUT") == "1"
    else ()
)
BY_ID = {case.id: case for case in CASES}


def each(cases: Iterable[Case]) -> pytest.MarkDecorator:
    return pytest.mark.parametrize("case", list(cases), ids=lambda case: case.id)


every_case = each(CASES + HOLDOUT)
grouped_cases = each(c for c in CASES + HOLDOUT if "group_by" in c.query)
transaction_cases = each(
    c for c in CASES + HOLDOUT if c.query["kind"] == "transactions"
)


def blocks(value: object) -> Iterator[Json]:
    """Yield each part of an expected result that lists the records it uses."""
    if isinstance(value, dict):
        if "record_ids" in value:
            yield value
        for child in value.values():
            yield from blocks(child)
    elif isinstance(value, list):
        for child in value:
            yield from blocks(child)


def at(value: Json, path: str) -> Json:
    for part in path.split(".") if path else ():
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def rounded(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def test_dataset_contains_the_situations_the_cases_need() -> None:
    issues = {issue for record in RECORDS.values() for issue in record.issues}
    dates = [record.date for record in RECORDS.values() if record.date]

    assert issues == set(TransactionIssue)
    assert min(dates).year < max(dates).year
    assert any(r.amount is not None and r.amount < 0 for r in RECORDS.values())
    assert DATASET.equivalences.keys() <= {r.merchant for r in RECORDS.values()}


def test_holdout_cases_are_separate() -> None:
    assert len(CASES) == 32
    if os.getenv("MAXI_CHECK_HOLDOUT") == "1":
        assert len(HOLDOUT) == 12
    assert not {case.id for case in CASES} & {case.id for case in HOLDOUT}
    assert not {case.question for case in CASES} & {case.question for case in HOLDOUT}


@every_case
def test_figures_match_the_listed_records(case: Case) -> None:
    for block in blocks(case.expected):
        ids = block["record_ids"]
        records = [RECORDS[page_id] for page_id in ids]
        amounts = [r.amount for r in records if r.amount is not None]
        refunds = [amount for amount in amounts if amount < 0]
        figures = {
            "matched": len(ids),
            "charges": len(ids),
            "total": sum(amounts),
            "average": rounded(sum(amounts) / len(amounts)) if amounts else None,
            "missing_amount": len(ids) - len(amounts),
            "refunds": {"count": len(refunds), "total": sum(refunds)},
            "minimum": min(amounts, default=None),
            "maximum": max(amounts, default=None),
            "linked_charges": sum(bool(r.service_ids) for r in records),
        }

        assert ids == sorted(set(ids))
        assert {"total", "record_ids"} <= block.keys()
        if "charges" not in block:
            assert {"matched", "missing_amount"} <= block.keys()
        else:
            assert {"linked_charges", "minimum", "maximum"} <= block.keys()
        if case.query["kind"] != "recurring":
            assert {"average", "refunds"} <= block.keys()
        for name in figures.keys() & block.keys():
            assert block[name] == figures[name], name
        if block.get("start"):
            start, end = map(date.fromisoformat, (block["start"], block["end"]))
            assert all(r.date and start <= r.date <= end for r in records)
            assert not any(r.end_date for r in records)


@grouped_cases
def test_groups_partition_the_whole_result(case: Case) -> None:
    groups = case.expected["groups"]
    complete = case.expected["omitted_groups"] == 0
    for name in ("current", "earlier") if "current" in case.expected else ("",):
        whole = at(case.expected, name)
        parts = [at(group, name) for group in groups]
        ids = Counter(page_id for part in parts for page_id in part["record_ids"])

        assert set(ids.values()) <= {1}
        assert ids.keys() <= set(whole["record_ids"])
        if complete:
            assert ids.keys() == set(whole["record_ids"])
            assert sum(part["total"] for part in parts) == whole["total"]
    for group in groups:
        if group.get("share") is not None:
            share = Decimal(group["total"]) / case.expected["total"] * 100
            assert group["share"] == rounded(share)


@every_case
def test_changes_follow_from_the_compared_values(case: Case) -> None:
    expected = case.expected
    pairs = [(expected, expected.get("earlier"), case.query.get("measure"))]
    pairs += [(g, g.get("earlier"), "total") for g in expected.get("groups", ())]
    if expected.get("baseline", {}).get("periods"):
        periods = expected["baseline"]["periods"]
        value = Decimal(sum(period["total"] for period in periods)) / len(periods)
        assert expected["baseline"]["value"] == rounded(value)
        pairs = [(expected, {"total": value}, "total")]

    for result, earlier, measure in pairs:
        if earlier is None:
            continue
        before, now = (
            Decimal(side["matched"])
            if measure == "count"
            else Decimal(side["total"])
            / (side["matched"] - side["missing_amount"] if measure == "average" else 1)
            for side in (earlier, result["current"])
        )
        assert result["difference"] == rounded(now - before)
        if before > 0:
            change = (now - before) / before * 100
            assert result["percentage_change"] == rounded(change)
            assert result["percentage_reason"] is None
        else:
            reason = "negative_baseline" if before else "zero_baseline"
            assert result["percentage_change"] is None
            assert result["percentage_reason"] == reason


@every_case
def test_disclosures_match_the_evidence(case: Case) -> None:
    blank = [
        record
        for record in RECORDS.values()
        if record.merchant is record.amount is record.date is None
        and not record.categories
        and not record.cards
    ]
    assert case.expected["blank_records"] == len(blank)

    for path, records in case.evidence["excluded"].items():
        block = at(case.expected, path)
        reasons = Counter(reason for found in records.values() for reason in found)
        assert block["excluded"] == {"count": len(records), "reasons": reasons}
        assert not records.keys() & set(block.get("record_ids", ()))
        for page_id, found in records.items():
            assert found
            assert set(found) <= RECORDS[page_id].issues

    later = case.evidence["after_as_of"]
    assert case.expected.get("after_as_of", 0) == len(later)
    assert all(RECORDS[page_id].date > case.as_of for page_id in later)


@transaction_cases
def test_listed_transactions_are_the_matched_records(case: Case) -> None:
    listed = case.expected["transactions"]

    assert set(listed) <= set(case.expected["record_ids"])
    assert (
        len(listed) + case.expected["omitted_transactions"]
        == (case.expected["matched"])
    )


def test_harness_rejects_empty_or_repeated_cases() -> None:
    with pytest.raises(ValueError, match="No evaluation cases"):
        evaluate(lambda *_: {}, DATASET, iter(()))
    with pytest.raises(ValueError, match="Repeated case id"):
        evaluate(lambda *_: {}, DATASET, [CASES[0], CASES[0]])


def test_harness_accepts_the_expected_results() -> None:
    expected = {json.dumps(case.query) + str(case.as_of): case for case in CASES}

    def answer(dataset: Dataset, query: Json, as_of: date) -> Json:
        return expected[json.dumps(query) + str(as_of)].expected

    assert evaluate(answer, DATASET, CASES) == {}


def wrong_total(result: Json) -> None:
    result["total"] += Decimal("0.01")


def float_total(result: Json) -> None:
    result["total"] = float(result["total"])


def missing_group(result: Json) -> None:
    result["groups"].pop()


def wrong_order(result: Json) -> None:
    result["groups"].reverse()


def missing_disclosure(result: Json) -> None:
    del result["excluded"]


def missing_reason(result: Json) -> None:
    del result["excluded"]["reasons"]["date_range"]


def invented_field(result: Json) -> None:
    result["forecast"] = 1


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (wrong_total, "result.total: expected"),
        (float_total, "result.total: expected"),
        (missing_group, "result.groups: expected 8 items, got 7"),
        (wrong_order, "result.groups[0].key.category: expected"),
        (missing_disclosure, "result.excluded: missing"),
        (missing_reason, "result.excluded.reasons.date_range: missing"),
        (invented_field, "result.forecast: unexpected"),
    ],
)
def test_harness_reports_a_wrong_answer(
    damage: Callable[[Json], None], message: str
) -> None:
    case = BY_ID["march-by-category"]
    wrong = copy.deepcopy(case.expected)
    damage(wrong)

    failures = evaluate(lambda *_: wrong, DATASET, [case])

    assert any(found.startswith(message) for found in failures[case.id])


def test_harness_distinguishes_a_failed_query_from_an_empty_result() -> None:
    def answer(dataset: Dataset, query: Json, as_of: date) -> Json:
        raise ValueError("unsupported")

    failures = evaluate(answer, DATASET, [BY_ID["empty-month"], BY_ID["food-in-may"]])

    assert failures == {
        "empty-month": ["raised ValueError: unsupported"],
        "food-in-may": ["raised ValueError: unsupported"],
    }


@pytest.mark.parametrize(
    "query",
    [
        {"kind": "forecast"},
        {"kind": "aggregate", "filters": {"category": ["Travel"]}},
        {"kind": "aggregate", "group_by": ["category"]},
    ],
)
def test_malformed_cases_are_rejected(tmp_path: Path, query: Json) -> None:
    case = {"id": "x", "question": "?", "as_of": "2026-06-18", "query": query}
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"cases": [{**case, "expected": {}, "evidence": {}}]}))

    with pytest.raises(ValueError, match="x: "):
        load_cases(path)
