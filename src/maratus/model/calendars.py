"""The model's calendar (`calendar:`): the first day of the week, the first month of a fiscal year, a retail calendar of
whole weeks (4-5-4, the NRF's). It names the calendar periods a request may use besides day … year: fiscal_quarter and
fiscal_year, retail_week … retail_year (keys of `by`, units of `period`, a shift and a window). The arithmetic is in
dates.py (Python) and dialect.py (SQL); keys.py reads `calendar:`."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .refs import FISCAL_GRAINS, GRAINS, RETAIL_GRAINS, UNIT_OF, Unit

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
YearEnd = Literal["last", "nearest"]        # a retail year ends on the last day of a week: the last one in its month, or the one nearest the month's end
YearNamed = Literal["end", "start"]         # which calendar year names a year of the model's: the one it ends in, or starts in
PATTERNS = {"4-4-5": (4, 4, 5), "4-5-4": (4, 5, 4), "5-4-4": (5, 4, 4)}     # weeks of the three months of a retail quarter


@dataclass(frozen=True, slots=True)
class Retail:
    """A retail calendar (the NRF's 4-5-4; SQLBI's week-based calendar): years of 52 or 53 whole weeks, each ending on
    the last day of a week in (`last`) or nearest the end of (`nearest`) the month `year_end`; four quarters of 13 weeks,
    each of three months of `weeks` weeks; the 53rd week, when a year has one, is in its last month."""
    weeks: tuple[int, int, int] = (4, 5, 4)
    year_end: int = 1                     # the month the year ends in (1: January, as the NRF's: the year starts in February)
    week_start: int = 6                   # the first day of its weeks, 0 Monday … 6 Sunday (the NRF's weeks start on Sunday)
    year_ends: YearEnd = "nearest"

    @property
    def starts(self) -> tuple[int, ...]:
        """The first week (from 0) of each of the twelve months of a year."""
        a, b, _ = self.weeks
        return tuple(13 * q + w for q in range(4) for w in (0, a, a + b))


@dataclass(frozen=True, slots=True)
class Calendar:
    """How a model's dates fall into periods. The default: weeks from Monday, no fiscal year, no retail calendar."""
    week_start: int = 0                   # the first day of `week`, 0 Monday … 6 Sunday (Looker's week_start_day)
    fiscal_start: int | None = None       # the first month of the fiscal year, 1 … 12 (Looker's fiscal_month_offset + 1); None: no fiscal keys
    retail: Retail | None = None
    named: YearNamed | None = None        # the year that names a fiscal and a retail year (their labels); None: the end's for a fiscal year, the start's for a retail one (the NRF's)

    @property
    def units(self) -> tuple[Unit, ...]:
        """Every calendar period of the model: day … year, and those of its fiscal year and retail calendar."""
        return (*GRAINS, *(FISCAL_GRAINS if self.fiscal_start is not None else ()), *(RETAIL_GRAINS if self.retail else ()))

    @property
    def keys(self) -> tuple[str, ...]:
        """The keys of `by` its fiscal and retail periods add: fiscal_quarter, cohort_fiscal_quarter, stage_fiscal_quarter ..."""
        return tuple(f"{p}{u}" for u in self.units[len(GRAINS):] for p in ("", "cohort_", "stage_"))

    def unit(self, name: Any) -> Unit | None:
        """The calendar period of this name, None when the model has none (fiscal_quarter without a fiscal year)."""
        u = UNIT_OF.get(name) if isinstance(name, str) else None
        return u if u in self.units else None


PLAIN = Calendar()


def no_unit(unit: str) -> str:
    """Why a unit of a calendar the model has not is refused."""
    if unit in FISCAL_GRAINS:
        return f"{unit}: the model has no fiscal year (calendar: {{fiscal_year_start: april}})"
    return f"{unit}: the model has no retail calendar (calendar: {{retail: {{weeks: 4-5-4}}}})"
