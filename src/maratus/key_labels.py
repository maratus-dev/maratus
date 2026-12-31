"""How people read the keys of an answer: a bracket of days of life 1 "1-6", a bin 0 "0-499", a fiscal quarter 2026-02-01
"FY2027-Q1", a retail week 2026-05-10 "2026 P04 W2". A row keeps the key, which sorts, joins and filters; the label travels beside
it (`Result.labels`). Those a model lists are in the compiled statement (`Compiled.labels`); a rule (bins of one width and
periods have no list) names the keys an answer holds, once its rows are read."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, assert_never

from .dates import _first_week, _nominal, _periods, _start, _week, _year_from
from .model import COHORT, FISCAL_GRAINS, RETAIL_GRAINS, Calendar, Model, Unit
from .model.bin_labels import WidthLabels

Named = dict[str, tuple[tuple[Any, str], ...]]          # a key column -> (key, its label), the keys in order


@dataclass(frozen=True, slots=True)
class PeriodLabels:
    """The names of the periods of a fiscal year or a retail calendar, each from its first day."""
    unit: Unit
    calendar: Calendar

    def label(self, first: dt.date) -> str:
        """FY2027-Q1 and FY2027 (as Looker and Power BI write them); 2026, 2026 Q2, 2026 P04 and 2026 P04 W2: the year of the retail
        calendar, its quarter, its month (the period, from 1) and the week of that month."""
        first = first.date() if isinstance(first, dt.datetime) else first          # some databases have no date without a time
        cal = self.calendar
        match self.unit:
            case "fiscal_quarter" | "fiscal_year":
                start = cal.fiscal_start or 1
                year = _start("fiscal_year", first, cal).year + (1 if start > 1 and cal.named != "start" else 0)
                return f"FY{year}" if self.unit == "fiscal_year" else f"FY{year}-Q{(first.month - start) % 12 // 3 + 1}"
            case "retail_week" | "retail_month" | "retail_quarter" | "retail_year":
                assert cal.retail is not None, f"a retail period ({self.unit}) of a model without a retail calendar"
                r = cal.retail
                nominal = _nominal(first, r)          # the first day of the month the year starts near, and so of the year it is named by
                year = nominal.year + (1 if nominal.month > 1 and cal.named == "end" else 0)
                week = (_week(first, r.week_start) - _year_from(nominal, r)).days // 7           # from 0
                month = _first_week("retail_month", week, r)
                name = f"{year} P{r.starts.index(month) + 1:02d}"
                return (str(year) if self.unit == "retail_year" else f"{year} Q{min(week // 13, 3) + 1}" if self.unit == "retail_quarter"
                        else name if self.unit == "retail_month" else f"{name} W{week - month + 1}")
            case "day" | "week" | "month" | "quarter" | "year":
                raise AssertionError(f"{self.unit} reads as its first day")
            case _:
                assert_never(self.unit)

    def first_day(self, text: str) -> dt.date | None:
        """The first day of the period this text is the label of, None when it is none's."""
        found = re.match(r"(?:FY)?([1-9]\d{3})", text, re.IGNORECASE)
        if found is None or not dt.MINYEAR + 2 <= (year := int(found[1])) <= dt.MAXYEAR - 2:
            return None
        span = (dt.date(year - 1, 1, 1), dt.date(year + 2, 1, 31))
        return next((d for d in _periods(self.unit, span, self.calendar) if self.label(d) == text.upper()), None)


LabelRule = WidthLabels | PeriodLabels             # what names any key of a column


def period_labels(name: str, calendar: Calendar) -> PeriodLabels | None:
    """How the periods of a calendar key read; None for one people read as its first day (month, quarter)."""
    unit = calendar.unit(name.removeprefix(COHORT))
    return PeriodLabels(unit, calendar) if unit in FISCAL_GRAINS or unit in RETAIL_GRAINS else None


def label_rules(model: Model, keys: Sequence[str]) -> dict[str, LabelRule]:
    """The rule of each key of `by` whose labels are made from the values themselves."""
    rules = {k: model.dimensions[k].width_labels if k in model.dimensions else period_labels(k, model.calendar) for k in keys}
    return {k: rule for k, rule in rules.items() if rule is not None}


def labels_of(listed: Named, rules: Mapping[str, LabelRule], columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> Named:
    """The labels of an answer: the listed ones, and those the rules give the values of its rows."""
    made: Named = {}
    for key, rule in rules.items():
        if key in columns:
            at = columns.index(key)
            made[key] = tuple((v, rule.label(v)) for v in sorted({r[at] for r in rows if r[at] is not None}))
    return {**listed, **{k: v for k, v in made.items() if v}}
