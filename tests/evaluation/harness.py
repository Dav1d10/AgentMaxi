"""Load the synthetic evaluation dataset and compare answers with expected results.

FINANCIAL_EVALUATION.md describes the file formats and the adapter that an engine needs.
"""

import csv
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from maxi.domain.transactions import Ledger, Transaction

FOLDER = Path(__file__).parent
READ_AT = datetime(2026, 6, 18, 23, 0, tzinfo=UTC)
QUERY_KEYS = {
    "aggregate": {"period", "filters", "group_by", "order_by", "limit"},
    "transactions": {"period", "filters", "order_by", "limit"},
    "comparison": {
        *("period", "filters", "group_by", "order_by", "limit"),
        *("compare_to", "full_earlier_period", "measure"),
    },
    "baseline": {"period", "filters", "baseline_periods", "measure"},
    "recurring": {"evidence"},
}
FILTERS = {
    *("categories", "cards", "merchants", "titles"),
    *("exclude_categories", "exclude_cards", "exclude_merchants", "exclude_titles"),
    *("min_amount", "max_amount", "service_linked"),
}

type Json = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Dataset:
    ledger: Ledger
    equivalences: Mapping[str, str]
    """Canonical merchant by recorded title, for approved equivalences only."""


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    question: str
    as_of: date
    query: Json
    expected: Json
    evidence: Json


type Answer = Callable[[Dataset, Json, date], Json]


def load_dataset(folder: Path = FOLDER) -> Dataset:
    with (folder / "ledger.csv").open(encoding="utf-8", newline="") as file:
        transactions = tuple(_transaction(row) for row in csv.DictReader(file))
    ids = [transaction.page_id for transaction in transactions]
    if len(ids) != len(set(ids)):
        raise ValueError("ledger.csv repeats a page_id")

    with (folder / "merchants.csv").open(encoding="utf-8", newline="") as file:
        rows = [(r["title"], r["canonical_merchant"]) for r in csv.DictReader(file)]
    equivalences = dict(rows)
    if len(equivalences) != len(rows):
        raise ValueError("merchants.csv maps a title more than once")
    if equivalences.keys() & set(equivalences.values()):
        raise ValueError("merchants.csv maps a canonical merchant")
    return Dataset(Ledger(transactions, READ_AT), equivalences)


def load_cases(path: Path = FOLDER / "cases.json") -> tuple[Case, ...]:
    """Load the development cases, or the holdout set when given its path."""
    document = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    cases = tuple(
        Case(**{**case, "as_of": date.fromisoformat(case["as_of"])})
        for case in document["cases"]
    )
    if len({case.id for case in cases}) != len(cases):
        raise ValueError(f"{path.name} repeats a case id")
    for case in cases:
        _validate_query(case)
    return cases


def evaluate(
    answer: Answer, dataset: Dataset, cases: Iterable[Case]
) -> dict[str, list[str]]:
    """Return the differences of each failed case. An empty result means all passed."""
    failures = {}
    seen: set[str] = set()
    for case in cases:
        if case.id in seen:
            raise ValueError(f"Repeated case id: {case.id}")
        seen.add(case.id)
        try:
            actual = answer(dataset, case.query, case.as_of)
        except Exception as error:  # One failed query must not hide the other cases.
            failures[case.id] = [f"raised {type(error).__name__}: {error}"]
            continue
        if found := differences(case.expected, actual):
            failures[case.id] = found
    if not seen:
        raise ValueError("No evaluation cases supplied")
    return failures


def differences(expected: object, actual: object, path: str = "result") -> list[str]:
    """Describe every exact difference, including missing and unexpected keys."""
    if isinstance(expected, dict) and isinstance(actual, Mapping):
        found = [f"{path}.{key}: missing" for key in expected if key not in actual]
        found += [f"{path}.{key}: unexpected" for key in actual if key not in expected]
        for key in expected:
            if key in actual:
                found += differences(expected[key], actual[key], f"{path}.{key}")
        return found
    if isinstance(expected, list) and isinstance(actual, list | tuple):
        found = []
        if len(expected) != len(actual):
            found.append(f"{path}: expected {len(expected)} items, got {len(actual)}")
        for index, (left, right) in enumerate(zip(expected, actual, strict=False)):
            found += differences(left, right, f"{path}[{index}]")
        return found
    if _is_number(expected) and _is_number(actual):
        equal = expected == actual
    else:
        # Floats are never numbers here, so an inexact calculation cannot pass.
        equal = type(expected) is type(actual) and expected == actual
    return [] if equal else [f"{path}: expected {expected!r}, got {actual!r}"]


def _is_number(value: object) -> bool:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _transaction(row: dict[str, str]) -> Transaction:
    day = date.fromisoformat(row["date"]) if row["date"] else None
    return Transaction(
        page_id=row["page_id"],
        url=f"https://notion.example/{row['page_id']}",
        created_at=READ_AT,
        merchant=row["merchant"] or None,
        amount=Decimal(row["amount"]) if row["amount"] else None,
        date=day,
        end_date=date.fromisoformat(row["end_date"]) if row["end_date"] else None,
        categories=_values(row["categories"]),
        cards=_values(row["cards"]),
        service_ids=_values(row["service_ids"]),
        services_complete={"yes": True, "no": False}[row["services_complete"]],
    )


def _values(text: str) -> tuple[str, ...]:
    return tuple(text.split("|")) if text else ()


def _validate_query(case: Case) -> None:
    kind = case.query.get("kind")
    if kind not in QUERY_KEYS:
        raise ValueError(f"{case.id}: unknown query kind {kind!r}")
    unknown = case.query.keys() - QUERY_KEYS[kind] - {"kind"}
    unknown |= case.query.get("filters", {}).keys() - FILTERS
    if unknown:
        raise ValueError(f"{case.id}: unknown query keys {sorted(unknown)}")
    if "group_by" in case.query and "order_by" not in case.query:
        raise ValueError(f"{case.id}: a grouped query must state its order")
