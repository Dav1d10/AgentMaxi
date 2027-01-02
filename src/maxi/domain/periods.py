"""Calendar periods, and the matching days of earlier periods.

Every bound is inclusive.
"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import Self

ONE_DAY = timedelta(days=1)


class InvalidQueryError(ValueError):
    """The query cannot be answered as written."""


class PeriodKind(StrEnum):
    DAY = "day"
    WEEK = "week"  # Monday through Sunday.
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


def check_date(value: object, name: str) -> None:
    # A datetime is also a date, but the two cannot be compared.
    if type(value) is not date:
        raise InvalidQueryError(f"{name} must be a date without a time")


@dataclass(frozen=True, slots=True)
class DateRange:
    start: date
    end: date

    def __post_init__(self) -> None:
        check_date(self.start, "start")
        check_date(self.end, "end")
        if self.end < self.start:
            raise InvalidQueryError("A date range cannot end before it starts")

    def __contains__(self, day: date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True, slots=True)
class Period:
    """A whole calendar period, or a custom range when kind is None."""

    dates: DateRange
    kind: PeriodKind | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.dates, DateRange):
            raise InvalidQueryError("dates must be a DateRange")
        if self.kind is not None and self != self.containing(
            self.kind, self.dates.start
        ):
            raise InvalidQueryError(f"The dates are not one whole {self.kind}")

    @classmethod
    def containing(cls, kind: PeriodKind, day: date) -> Self:
        if not isinstance(kind, PeriodKind):
            raise InvalidQueryError("Unknown kind of period")
        check_date(day, "day")
        try:
            dates = _calendar_dates(kind, day)
        except OverflowError:
            raise InvalidQueryError("The period is outside the calendar") from None
        # Skip __post_init__, which calls this method.
        period = object.__new__(cls)
        object.__setattr__(period, "dates", dates)
        object.__setattr__(period, "kind", kind)
        return period

    @classmethod
    def custom(cls, start: date, end: date) -> Self:
        return cls(DateRange(start, end))

    def previous(self) -> Self:
        """The period immediately before, of equal length for a custom range."""
        try:
            end = self.dates.start - ONE_DAY
            if self.kind is not None:
                return self.containing(self.kind, end)
            return self.custom(end - (self.dates.end - self.dates.start), end)
        except OverflowError:
            raise InvalidQueryError("The period is outside the calendar") from None

    def is_incomplete(self, as_of: date) -> bool:
        return as_of < self.dates.end

    def elapsed(self, as_of: date) -> DateRange:
        if as_of < self.dates.start:
            raise InvalidQueryError("The period has not started")
        return DateRange(self.dates.start, min(as_of, self.dates.end))

    def same_days(self, later: Self, as_of: date) -> DateRange:
        """The days of this period that match those elapsed in a later one."""
        if not later.is_incomplete(as_of):
            return self.dates
        start = self.dates.start
        if self.kind in (PeriodKind.MONTH, PeriodKind.QUARTER, PeriodKind.YEAR):
            month = start.month + as_of.month - later.dates.start.month
            last_day = monthrange(start.year, month)[1]
            end = date(start.year, month, min(as_of.day, last_day))
        else:
            elapsed = as_of - later.dates.start
            end = start + min(elapsed, self.dates.end - start)
        return DateRange(start, end)


def _calendar_dates(kind: PeriodKind, day: date) -> DateRange:
    match kind:
        case PeriodKind.DAY:
            return DateRange(day, day)
        case PeriodKind.WEEK:
            monday = day - timedelta(days=day.weekday())
            return DateRange(monday, monday + timedelta(days=6))
        case PeriodKind.MONTH:
            first = last = day.month
        case PeriodKind.QUARTER:
            first = day.month - (day.month - 1) % 3
            last = first + 2
        case PeriodKind.YEAR:
            first, last = 1, 12
    return DateRange(
        date(day.year, first, 1),
        date(day.year, last, monthrange(day.year, last)[1]),
    )
