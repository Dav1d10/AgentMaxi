from datetime import date, datetime

import pytest

from maxi.domain.periods import DateRange, InvalidQueryError, Period, PeriodKind


def dates(start: str, end: str) -> DateRange:
    return DateRange(date.fromisoformat(start), date.fromisoformat(end))


def period(kind: PeriodKind, day: str) -> Period:
    return Period.containing(kind, date.fromisoformat(day))


@pytest.mark.parametrize(
    ("kind", "day", "expected", "previous"),
    [
        ("day", "2028-03-01", ("2028-03-01",) * 2, ("2028-02-29",) * 2),
        (
            "week",
            "2027-01-01",
            ("2026-12-28", "2027-01-03"),
            ("2026-12-21", "2026-12-27"),
        ),
        (
            "month",
            "2028-03-31",
            ("2028-03-01", "2028-03-31"),
            ("2028-02-01", "2028-02-29"),
        ),
        (
            "quarter",
            "2027-02-10",
            ("2027-01-01", "2027-03-31"),
            ("2026-10-01", "2026-12-31"),
        ),
        (
            "year",
            "2028-12-31",
            ("2028-01-01", "2028-12-31"),
            ("2027-01-01", "2027-12-31"),
        ),
    ],
)
def test_calendar_periods(
    kind: str, day: str, expected: tuple[str, str], previous: tuple[str, str]
) -> None:
    found = period(PeriodKind(kind), day)

    assert found.dates == dates(*expected)
    assert found.previous().dates == dates(*previous)


def test_custom_range_follows_one_of_equal_length() -> None:
    found = Period.custom(date(2027, 3, 1), date(2027, 3, 10))

    assert found.previous().dates == dates("2027-02-19", "2027-02-28")


@pytest.mark.parametrize(
    ("kind", "later", "as_of", "earlier", "expected"),
    [
        # Thursday of one week and Thursday of the week before.
        (
            "week",
            "2027-01-07",
            "2027-01-07",
            "2026-12-28",
            ("2026-12-28", "2026-12-31"),
        ),
        # February has no day 30, with and without a leap day.
        (
            "month",
            "2027-03-30",
            "2027-03-30",
            "2027-02-01",
            ("2027-02-01", "2027-02-28"),
        ),
        (
            "month",
            "2028-03-30",
            "2028-03-30",
            "2028-02-01",
            ("2028-02-01", "2028-02-29"),
        ),
        # The last day completes the period, so the whole earlier one is used.
        (
            "month",
            "2027-02-28",
            "2027-02-28",
            "2027-01-01",
            ("2027-01-01", "2027-01-31"),
        ),
        # A later as_of does not extend the period.
        (
            "month",
            "2027-02-01",
            "2027-06-15",
            "2027-01-01",
            ("2027-01-01", "2027-01-31"),
        ),
        # Second month of each quarter.
        (
            "quarter",
            "2027-05-31",
            "2027-05-31",
            "2027-01-01",
            ("2027-01-01", "2027-02-28"),
        ),
        (
            "year",
            "2028-02-29",
            "2028-02-29",
            "2027-01-01",
            ("2027-01-01", "2027-02-28"),
        ),
    ],
)
def test_same_days_of_an_earlier_period(
    kind: str, later: str, as_of: str, earlier: str, expected: tuple[str, str]
) -> None:
    found = period(PeriodKind(kind), earlier).same_days(
        period(PeriodKind(kind), later), date.fromisoformat(as_of)
    )

    assert found == dates(*expected)


def test_same_days_of_a_custom_range_count_from_its_start() -> None:
    later = Period.custom(date(2027, 3, 1), date(2027, 3, 10))

    found = later.previous().same_days(later, date(2027, 3, 4))

    assert found == dates("2027-02-19", "2027-02-22")


def test_invalid_periods_are_rejected() -> None:
    with pytest.raises(InvalidQueryError):
        DateRange(date(2027, 1, 2), date(2027, 1, 1))
    with pytest.raises(InvalidQueryError):
        DateRange(datetime(2027, 1, 1), datetime(2027, 1, 2))
    with pytest.raises(InvalidQueryError):
        Period(dates("2027-01-01", "2027-01-30"), PeriodKind.MONTH)
    with pytest.raises(InvalidQueryError):
        Period.containing(PeriodKind.YEAR, date(2027, 1, 1)).elapsed(date(2026, 12, 31))
    with pytest.raises(InvalidQueryError):
        Period.custom(date.min, date(1, 1, 5)).previous()
