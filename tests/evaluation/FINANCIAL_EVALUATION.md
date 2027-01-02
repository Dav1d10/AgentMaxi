# Financial evaluation cases

A fixed synthetic ledger, questions about it, and expected results that were calculated without an analytics engine. Every merchant, service, and amount is invented.

| File | Contents |
| --- | --- |
| `ledger.csv` | 88 records from April 2025 to June 2026. Several values in one cell are separated by `\|`. |
| `merchants.csv` | Approved equivalences: recorded title to canonical merchant. Similar titles that are missing here are different merchants on purpose. |
| `cases.json` | 32 development cases. |
| `holdout.json` | 12 cases reserved for testing generalization. |
| `harness.py` | Loads and validates the files, runs an answer function, and reports differences. |
| `test_engine.py` | Connects the analytics engine and runs the development cases. |
| `test_evaluation.py` | Checks that the files agree with themselves and that the harness detects wrong answers. |

## Holdout rule

Do not read, run, or tune against `holdout.json` while developing the engine, tools, or prompts. `load_cases()` returns only the development cases; the holdout set must be requested by path. Use it only for a final evaluation. If a holdout case influences a change, move it to `cases.json` and write a new one.

The default tests skip the holdout file. To check both sets for consistency during an independent review, run `MAXI_CHECK_HOLDOUT=1 .venv/bin/python -m pytest tests/evaluation`.

## Connect an engine

`evaluate(answer, dataset, cases)` calls `answer(dataset, query, as_of)` for each case and returns the differences by case ID. An empty dictionary means that every case passed. Empty runs and duplicate case IDs raise `ValueError`. An exception counts as a failure of that case, so a failed query never looks like an empty result.

The adapter is that `answer` function. `test_engine.py` has the one for the analytics engine. An adapter must:

1. Translate the query below into the engine's own request, using `dataset.ledger` and `dataset.equivalences`.
2. Return the engine's result as a dictionary with the keys described below. Convert names and types only; do not calculate, fill in, or sort results, other than sorting `record_ids` and `titles`, which are in ascending order.

```python
from harness import evaluate, load_cases, load_dataset

assert evaluate(answer, load_dataset(), load_cases()) == {}
```

Put the test that connects the engine in this folder so that it can import `harness`.

The expected results list exclusions for each compared period, and the analytics engine lists them for all the periods together. Its adapter asks the engine for each period, and a separate test checks the combined list.

The comparison is exact. Numbers must be `int` or `Decimal`, and `float` always fails. Dates are ISO strings. Missing keys, unexpected keys, and a different order are all differences.

## Case format

Each case has an `id`, a `question` in Spanish, the current date `as_of`, a `query`, the complete `expected` result, and `evidence`. The evidence lists the excluded records with their reasons, by location in the expected result, and the records dated after `as_of`. It supports the consistency tests and is not compared with the engine.

### Query

| Key | Meaning |
| --- | --- |
| `kind` | `aggregate`, `transactions`, `comparison`, `baseline`, or `recurring`. |
| `period` | `{"unit": "month", "containing": date}` for a day, week, month, quarter, or year, or `{"unit": "custom", "start": date, "end": date}`. Without it, all dates are included. |
| `filters` | `categories`, `cards`, `merchants`, `titles`, their `exclude_` versions, `min_amount`, `max_amount`, and `service_linked`. |
| `group_by` | One or more of `category`, `card`, `merchant`, `title`, `day`, `week`, `month`, `quarter`, and `year`. |
| `order_by`, `limit` | The `measure` and `direction` of the ranking (`amount` for transactions, `difference` for grouped comparisons), and the number of items to return. Every grouped query states its order. Use `matched` for the number of records in the result and `count` as the query measure. |
| `compare_to` | `previous`, or an earlier period. |
| `full_earlier_period` | Compare an incomplete period with the whole earlier one. |
| `measure` | The compared value: `total`, `count`, or `average`. |
| `baseline_periods` | The number of previous periods to average. |
| `evidence` | The kinds of recurring evidence: `service_relation` and `detected_pattern`. |

### Expected result

Every set of records is described by these keys:

| Key | Meaning |
| --- | --- |
| `matched` | Records that satisfy the filters, including those without an amount. |
| `total`, `average` | Net sum and average of the records that have an amount. The average is null when there are none. |
| `missing_amount` | Matched records without an amount. |
| `refunds` | Count and sum of the negative amounts. |
| `excluded` | Records that a filter or grouping could not decide: each record once in `count`, and under every reason that applies in `reasons`. |
| `record_ids` | The matched records. |

The other keys depend on the query:

- **All:** `blank_records` in the whole ledger. All except `recurring` have `unknown_names`, the requested merchants or titles that the ledger does not contain.
- **Aggregate and transactions:** `start` and `end`, null without a period. Groups have a `key`, a `share`, and a `share_reason` (`zero_total` or `negative_total`) when the share is null. Time keys are the first day of the period. `omitted_groups` and `omitted_transactions` count what the limit left out.
- **Comparison:** `current` and `earlier` with the exact dates compared, `before_ledger_start`, `after_as_of` (records left out because they are later than `as_of`), `difference`, `percentage_change`, and `percentage_reason`. Groups contain the same figures without `excluded`.
- **Baseline:** inside `baseline`, the `value` and its `periods` in chronological order, and in `left_out` the first day of each period that starts before the ledger. `reason` is `no_history` when none remain.
- **Baseline, outside `baseline`:** the same keys as a comparison: `current`, `after_as_of`, `difference`, `percentage_change`, and `percentage_reason`.
- **Recurring:** `service_relation` has totals that count each record once and `services` by ID. `detected_pattern` has `excluded` and `patterns` by canonical merchant. Records dated after `as_of` are ignored and counted in `after_as_of`. `limitations` states that yearly charges are not detected and that other purchases from the same merchant may hide a pattern.

Averages, baselines, and percentages are rounded at the end to two decimals, with halves away from zero. So are differences between averages or from a baseline. Other amounts are not rounded.

## How the expected results were obtained

The original 42 results were derived twice from the financial definitions before an engine was available:

1. The records, exclusions, and group order were selected by reading the ledger. A small script only added and divided the amounts of those records.
2. Separate SQL queries in SQLite, written for each case, selected the records again and calculated every figure with integer cents.

The two disagreed once. The manual selection of `travel-from-zero` had overlooked the exclusion of a record with two categories, and the definitions supported the SQL result.

The two additional development cases were checked with exact decimal calculations and independent SQLite sums in cents. One tests several categories in a weekly grouping. The other uses a refund and averages whose rounded difference would be off by one cent if rounded too early.

## Add a case

1. Prefer existing records. A new record can change other cases, so check all of them again.
2. Write the question as the owner would type it, and the query. Remove an ambiguity only when the definitions do not settle it. Leave defaults unstated, such as comparing the same days of an incomplete period, so that the case tests them. Then select the records by hand and calculate the result.
3. Repeat the calculation another way, such as SQL with integer cents. Resolve any disagreement from the definitions. Never copy an engine's output.
4. Add the case to `cases.json` with its evidence, update the case count here and in `test_holdout_cases_are_separate`, and run the tests:

```bash
.venv/bin/python -m pytest tests/evaluation
```
