"""`round` of a measure (docs/design/rounding.md): the decimal places its value is given with in an answer, checked at load."""
from __future__ import annotations

import re
from typing import Any

from .measures import Measure
from .objects import Model, ModelError

MOST = 6                                 # decimal places at most: those the engine tells two sums of floats apart by (STEADY_PLACES)
COUNTED = ("count", "count_distinct")    # aggregates whose value is a whole number
TO_DATE = re.compile(r"CAST\([^()]* AS (DATE|TIMESTAMP)\)|[^()]*::(DATE|TIMESTAMP)", re.IGNORECASE)


def places_of(name: str, v: dict[str, Any], agg: str | None) -> int | None:
    """`round: n`: the value rounded to n decimal places once the measure is computed."""
    n = v.get("round")
    if n is None:
        return None
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MOST:
        raise ModelError(f"measure {name}: round: the decimal places of its value, a whole number from 0 to {MOST} (round: 2 for money)")
    if agg in COUNTED:
        raise ModelError(f"measure {name}: round: a {agg} is a whole number already: leave it out")
    return n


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
