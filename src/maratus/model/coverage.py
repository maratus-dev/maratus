"""How a fact's rows cover its days: `gaps`, what a period in which it has no row at all is, and `grain`, the period a row stands
for (docs/design/no-data.md)."""
from __future__ import annotations

from typing import Any, Literal

from .calendars import Calendar
from .entities import Entity
from .error import ModelError
from .refs import Unit

Gaps = Literal["zero", "empty"]
GAPS: tuple[Gaps, ...] = ("zero", "empty")
# keys of a fact whose rows are on no day of their own, or on every day between two
NO_DAY = (("from", "a row of a fact of intervals holds on every day up to its end, so a day without a new row is no gap"),
          ("changes", "a value holds until its next change, so a day without one is no gap"))


def gaps_of(name: str, v: dict[str, Any]) -> Gaps:
    """`gaps: empty`: a period without any row of the fact is one nothing was loaded for, so its measures are empty there;
    `zero` (the default): nothing happened, and a sum or a count is 0."""
    value = v.get("gaps", "zero")
    known = next((g for g in GAPS if g == value), None)
    if known is None:
        raise ModelError(f"fact {name}: gaps is one of {', '.join(GAPS)} (what a sum is in a period the fact has no row in at all), got {value!r}")
    if known == "zero":
        return known
    for key, why in NO_DAY:
        if v.get(key) is not None:
            raise ModelError(f"fact {name}: gaps: empty goes with rows on a day, not with `{key}` ({why}); drop `gaps`")
    if v.get("date") is None:
        raise ModelError(f"fact {name}: gaps: empty reads the days of the fact's rows, and it has no `date`; give it one or drop `gaps`")
    return known


# keys of a fact that a row standing for a whole period has no use for
NO_PERIOD = (("from", "a fact of intervals says itself on which days its rows hold"), ("changes", "a fact of changes says itself on which days its rows hold"),
             ("time", "a time of day is a moment of one day"), ("dates", "a measure that follows another date of a row counts it on that day"))


def grain_of(name: str, v: dict[str, Any], calendar: Calendar, entity: Entity | None) -> Unit | None:
    """`grain: month`: a row stands for the whole calendar period its `date` is in (a statement dated on the 1st); None for
    `day`, the default. MetricFlow's `time_granularity`: read by the period or a longer one made of whole ones, not finer."""
    value = v.get("grain", "day")
    unit = calendar.unit(value)
    if unit is None:
        raise ModelError(f"fact {name}: grain is the calendar period a row stands for, one of {', '.join(calendar.units)}, got {value!r}")
    if unit == "day":
        return None
    for key, why in NO_PERIOD:
        if v.get(key) is not None:
            raise ModelError(f"fact {name}: grain: {unit} says a row stands for a whole {unit}, and `{key}` does not go with it ({why}); drop one of them")
    if v.get("date") is None:
        raise ModelError(f"fact {name}: grain: {unit} is the period the row's `date` is in, and the fact has no `date`; give it one or drop `grain`")
    if entity is not None and v.get("table", name) == entity.table:
        raise ModelError(f"fact {name}: grain: {unit} on the entity's own table: its rows are the entities, each dated by a day of its life; drop `grain`")
    return unit


def watermark_true(v: dict[str, Any], default: bool) -> bool:
    """Whether a fact's `watermark` is `true`: the day of its latest row (with a `grain`, the end of that row's period)."""
    return v.get("watermark", default) is True
