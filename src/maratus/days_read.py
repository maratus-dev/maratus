"""The days a statement reads each fact in, for the notes on where its data ends (profile_notes.py): a measure of the request reads its fact in the
request's `period`; a value per entity (a dimension from a measure, a first or last value) every day up to as_of, or the days of its own `period`."""
from __future__ import annotations

import datetime as dt

from .compared import Walked, dims_read
from .formula import parse_reference
from .model import Dimension, Measure, Model, each_of
from .model.checks import refs_under
from .request_answer import Apart, Window
from .request_periods import counted_days
from .request_query import Query


def own_rows(model: Model, m: Measure) -> str:
    """The fact a base measure counts, by the name of the one with the same rows on the same days when it is read by another relationship."""
    f = model.facts[str(m.fact)]
    return f.of if f.of is not None and model.redated(f) is None else f.name


def _facts(model: Model, x: Dimension) -> list[str]:
    """The facts whose rows a value per entity (per a value of `per`) is made of."""
    if x.take:
        return [x.take_fact]
    ref = parse_reference(str(x.measure), frozenset(model.measures))
    under = [model.measures[n] for n, _ in refs_under(model, ref.name, tuple(ref.mods))] if ref else []
    return list(dict.fromkeys(own_rows(model, m) for m in under if m.fact))


def days_read(model: Model, q: Query, walked: list[Walked], as_of: dt.date) -> tuple[tuple[Window, ...], tuple[Apart, ...]]:
    """(the values per entity counted in days of their own, each with the last day of them that as_of knows and its facts; the facts read for values
    per entity alone, none of them in the request's period, each with whether some value counts every day of it up to as_of)."""
    asked = {own_rows(model, model.measures[w.inst.measure]) for w in walked if w.asked and model.measures[w.inst.measure].fact}
    asked |= {own_rows(model, model.measures[events]) for w in walked if w.inst.anchor and (events := each_of(w.inst.anchor))}
    windows: list[Window] = []
    apart: dict[str, bool] = {}
    for x in (model.dimensions[d] for d in dims_read(model, q, walked)):
        if x.state:
            asked.add(x.state)
        if not x.measure and not x.take:
            continue
        facts = _facts(model, x)
        days = counted_days(x.period, q.period, model.calendar)
        if x.period == "request" and days is not None:
            asked.update(facts)
            continue
        if days is not None:
            windows.append((x.name, min(days[1], as_of), tuple(facts)))
        for f in facts:
            apart[f] = apart.get(f, False) or days is None
    return tuple(windows), tuple((f, whole) for f, whole in apart.items() if f not in asked)
