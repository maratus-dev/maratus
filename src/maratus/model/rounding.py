"""`round` of a measure (docs/design/rounding.md): the decimal places its value is given with in an answer, checked at load."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from ..formula import parse_formula, parse_reference
from .keys import MODEL_KEYS, _mapping
from .measures import Measure
from .objects import Model, ModelError
from .units import Units, Value, units_of

MOST = 6                                 # decimal places at most: those the engine tells two sums of floats apart by (STEADY_PLACES)
COUNTED = ("count", "count_distinct")    # aggregates whose value is a whole number
TO_DATE = re.compile(r"CAST\([^()]* AS (DATE|TIMESTAMP)\)|[^()]*::(DATE|TIMESTAMP)", re.IGNORECASE)


def _places(v: dict[str, Any], what: str) -> int | None:
    n = v.get("round")
    if n is None:
        return None
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MOST:
        raise ModelError(f"{what}: round: the decimal places of its value, a whole number from 0 to {MOST} (round: 2 for money)")
    return n


def places_of(name: str, v: dict[str, Any], agg: str | None) -> int | None:
    """`round: n`: the value rounded to n decimal places once the measure is computed."""
    n = _places(v, f"measure {name}")
    if n is None:
        return None
    if agg in COUNTED:
        raise ModelError(f"measure {name}: round: a {agg} is a whole number already: leave it out")
    return n


def _unsaid(measures: dict[str, Measure], name: str, known: dict[str, bool]) -> bool:
    """Does the measure read a value (no count) whose unit nobody declared? `took + bare` is in EUR only if bare is."""
    if name not in known:
        known[name] = False                 # a cycle ends here: check_formulas has refused it
        x, names = measures[name], frozenset(measures)
        if x.base:
            known[name] = x.unit is None and x.agg not in COUNTED
        else:
            refs = [parse_reference(str(x.of), names)] if x.nested else [*parse_formula(str(x.expr), names).refs] if x.expr else []
            known[name] = any(r is not None and _unsaid(measures, r.name, known) for r in refs)
    return known[name]


def with_units(raw: Any, measures: dict[str, Measure], whole: bool) -> dict[str, Measure]:
    """`units: {EUR: {round: 2}}`: every measure whose value is in that unit (units.py: a base measure that declares it, a nested one over it, a formula
    that adds, scales or picks such measures) and has no `round` of its own is given with these places. `whole`: the model of every entity, where a unit no
    measure has is refused (the model of another entity may have left its measures out)."""
    given: dict[str, int] = {}
    for unit, v in _mapping(raw, "units").items():
        n = _places(_mapping(v, f"unit {unit}", MODEL_KEYS["unit"]), f"unit {unit}")
        if n is None:
            raise ModelError(f"unit {unit}: say what holds for its measures: {{round: 2}}, the decimal places they are given with")
        given[str(unit)] = n
    if not given:
        return measures
    declared = {x.unit for x in measures.values() if x.unit is not None and x.agg not in COUNTED}
    if whole and (lost := next((u for u in given if u not in declared), None)) is not None:
        raise ModelError(f"unit {lost}: no measure has values in it" + (f": the units declared are {', '.join(sorted(declared))}" if declared else
                                                                       f"; a measure says its own: unit: {lost}") + " (a count is a whole number already)")
    out, memo, known = dict(measures), dict[str, Value](), dict[str, bool]()
    for name, x in measures.items():
        match units_of(measures, name, memo=memo):
            case Units(powers=(((unit, "value"), 1),), sure=True) if x.places is None and unit in given and not _unsaid(measures, name, known):
                out[name] = replace(x, places=given[unit])
    return out


def _of_a_date(model: Model, x: Measure) -> bool:
    """Is the measure the smallest, largest, first or last of a date the model names, or of a value cast to one? (A column's own type only the database knows.)"""
    if x.fact is None or not x.expr:
        return False
    f, read = model.facts[x.fact], x.expr.strip()
    return read in {f.date, f.time, *(sql for _, sql in f.dates)} or bool(TO_DATE.fullmatch(read))


def check_rounds(model: Model) -> None:
    """`round` stands on a measure whose value is a number: not a flag, a text, nor a step or a date a payback gives."""
    from ..labels import is_label  # they read formulas as a request does: imported when used, after this package
    from ..request_formulas import is_flag, is_payback
    for x in model.measures.values():
        if x.places is None or x.nested:
            continue
        if x.base:
            if _of_a_date(model, x):
                raise ModelError(f"measure {x.name}: round: its value is a date, no number to round: leave `round` out")
            continue
        what = ("true or false" if is_flag(model, x.name) else "text" if is_label(model, x.name) else
                "a step of life or a date (payback)" if is_payback(model, x.name) else None)
        if what is not None:
            raise ModelError(f"measure {x.name}: round: its value is {what}, no number to round: leave `round` out")
