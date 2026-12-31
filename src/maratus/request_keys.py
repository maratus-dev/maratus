"""The keys of a request's breakdown (`by`): what each name is (Key, key_of)."""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .dates import _whole
from .errors import QueryError, UnknownDimension, _dimension_words, _suggest
from .life_steps import step_tells
from .misread import measure_as_dimension
from .model import CLOCK_MINUTES, CLOCK_OF, GRAIN_OF, LIFECYCLE, PART_OF, UNIT_OF, AxisUnit, Calendar, Model, Unit, life_grain, no_unit
from .model.refs import Step
from .request_query import PER_ENTITY, PER_GRAIN, PER_OWN

KeyKind = Literal["dimension", "date", "cohort", "life", "stage", "axis", "part", "clock", "entity", "own"]


@dataclass(frozen=True, slots=True)
class Key:
    """A key of the breakdown (`by`): a dimension of the model, a calendar key of the row's date (month) or of the cohort
    date (cohort_month), a step of life (life_week, a step of the model's own), a stage (stage_month: new or returning),
    a key of a second time axis (course_week: whole weeks since a date of the entity), a part of the row's date
    (day_of_week: a whole number of a date's cycle, docs/design/date-parts.md), a calendar key finer than a day (hour: the start of the hour of the
    row's time, docs/design/hours.md), or, in an inner statement, the entity
    (PER_ENTITY) or the period of the row's date before a shift moved it (own: PER_OWN)."""
    name: str
    kind: KeyKind
    grain: Unit = "day"             # date, cohort, stage: the calendar period; unused by the other kinds
    step: Step | None = None        # life: the days in a step, its brackets, or its period of the calendar
    axis: tuple[str, AxisUnit] | None = None      # axis: its name (its keys count from one date) and the unit of the key

    @property
    def calendar(self) -> bool:
        """A date truncated to a period: of the row (date) or of its cohort (cohort)."""
        return self.kind in ("date", "cohort")

    @property
    def of_date(self) -> Literal["date", "cohort"] | None:
        """The date the key is read from, whose keys `fill` adds together or not at all: the row's own (its periods, its
        parts, the hours of its day) or its cohort's; None for a key of no date."""
        return "cohort" if self.kind == "cohort" else "date" if self.kind in ("date", "part", "clock") else None


def tells(a: Key, k: Key, cal: Calendar, cohorts: Sequence[Unit] = ()) -> bool:
    """Whether the period a row has in the key `a` says its value of `k`: a month its quarter and its number in the year, a day every part of
    a date but the hour, an hour its day; a month of life (30 days) its quarter (90), a day of an axis its week; not a month its week, nor a quarter its
    month, nor an hour of an axis its day (it counts from a moment, a day from a date). `cohorts`: the periods of the cohort keys beside them, which say
    where a step by the calendar starts."""
    if a.step is not None and k.step is not None:
        return step_tells(a.step, k.step, isinstance(a.step, str) and any(_whole(g, a.step, cal) for g in cohorts))
    if a.axis is not None and k.axis is not None:
        return a.axis == k.axis or (a.axis[0] == k.axis[0] and (a.axis[1], k.axis[1]) == ("day", "week"))
    if a.kind == "clock":
        return k.kind in ("date", "part") or (k.kind == "clock" and CLOCK_MINUTES[CLOCK_OF[k.name]] >= CLOCK_MINUTES[CLOCK_OF[a.name]])
    if k.kind == "part":
        return a.kind == "date" and ((a.grain == "day" and k.name != "hour_of_day") or (a.grain == "month" and k.name == "month_of_year"))
    return a.calendar and k.kind == a.kind and _whole(a.grain, k.grain, cal)


def key_of(model: Model, name: Any) -> Key:
    """The key `by` names: a calendar key, a step of life, a stage or a dimension of the model."""
    if isinstance(name, str):
        cal = model.calendar
        if (grain := cal.unit(name)) is not None:
            return Key(name, "date", grain)
        if name.startswith("cohort_") and (grain := cal.unit(name[7:])) is not None:
            return Key(name, "cohort", grain)
        if life_grain(name) or name in model.steps:
            if not model.entity:
                raise UnknownDimension(f"{name}: the model has no entity, so its rows have no day of life")
            return Key(name, "life", step=model.steps[name])
        if (name.startswith("stage_") and (grain := cal.unit(name[6:])) is not None
                or name.startswith(LIFECYCLE) and (grain := GRAIN_OF.get(name[len(LIFECYCLE):])) is not None):   # lifecycle: plain periods
            if not model.entity:
                raise UnknownDimension(f"{name}: the model has no entity, so its rows are neither new nor returning")
            return Key(name, "stage", grain)
        if name in model.axes:
            return Key(name, "axis", axis=(model.axes[name][0].name, model.axes[name][1]))
        if name in PART_OF:
            return Key(name, "part")
        if name in model.dimensions:
            return Key(name, "dimension")
        if name in CLOCK_OF:              # after the model's own dimensions: one named `hour` is that dimension
            return Key(name, "clock")
        if (unit := next((u for u in (name, name[7:], name[6:]) if u in UNIT_OF), None)) and name in (unit, f"cohort_{unit}", f"stage_{unit}"):
            raise UnknownDimension(no_unit(unit))
    no_parameter(model, name, "by")
    if isinstance(name, str) and re.search(r"[<>=+*/(]", name) and len(name) <= 80:       # SQL
        raise UnknownDimension(f"unknown dimension {name!r}: a request takes no SQL; a breakdown by an expression is a dimension of the model, "
                               f"`dimensions: {{chosen: {{table: ..., expr: {json.dumps(name, ensure_ascii=False)}}}}}`")
    hint = measure_as_dimension(model, name, "by") if isinstance(name, str) else ""
    raise UnknownDimension(f"unknown dimension {name!r}{hint}", None if hint else _suggest(name, _dimension_words(model)))


def answer_key(model: Model, name: str) -> Key:
    """The key of an answer already compiled, by the model it was asked of: a name that model does not have is one the request's `define` made, a
    dimension (a value per entity in a window)."""
    try:
        return key_of(model, name)
    except UnknownDimension:
        return Key(name, "dimension")


def inner_key(model: Model, name: str) -> Key:
    """A key of a statement's `by`: one a request may name, or of an inner statement only (PER_ENTITY, PER_GRAIN, PER_OWN)."""
    if name == PER_ENTITY:
        return Key(name, "entity")
    if name.startswith(PER_GRAIN) and (grain := model.calendar.unit(name[len(PER_GRAIN):])) is not None:
        return Key(name, "date", grain)
    if name.startswith(PER_OWN) and (grain := model.calendar.unit(name[len(PER_OWN):])) is not None:
        return Key(name, "own", grain)
    return key_of(model, name)


def no_parameter(model: Model, name: Any, at: str) -> None:
    """A parameter named where a dimension is expected is refused with what it is."""
    if isinstance(name, str) and name in model.parameters:
        x = model.parameters[name]
        raise QueryError(f"{at}: {name} is a parameter of the model, a value the request chooses: give it in filters "
                         f"(filters: {{{name}: {x.default}}}), it is no column"
                         + ("" if at != "by" else "; a row per value is a key of `by` of an answer (run, sql, compile), not of this way of asking" if x.values
                            else f"; a row per value needs the parameter's `values` in the model ({name}: {{default: {x.default}, values: [...]}})"))
