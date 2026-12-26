"""What to ask instead of an answer without rows, said with the note that says why it has none: the measures that go by a dimension the asked ones have
no link to, and the cohorts to follow by steps of life."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from .model import IDENT, Model
from .notes import Note
from .resolve_inst import Inst

SHOWN = 5                   # the measures a note names
FOLLOWED = 90               # the days of life the example of `cohort` leaves to be seen


def nothing_by(model: Model, by: Sequence[str], asked: Sequence[Inst]) -> Note | None:
    """NO_ROWS for an answer no measure of which (`asked`) has a link to its breakdown; None where the reason is no dimension."""
    facts = [model.facts[x.fact] for i in asked if (x := model.measures[i.measure]).fact]
    cut = [d for d in by if (dim := model.dimensions.get(d)) is not None and facts and not any(model.reachable(f, dim) for f in facts)]
    if not cut:
        return None
    there = [f for f in model.facts.values() if not f.of and all(model.reachable(f, model.dimensions[d]) for d in cut)]
    names = [m.name for m in model.measures.values() if m.base and m.fact in {f.name for f in there}]
    said = f"no rows: no measure asked for has a link to {', '.join(cut)}"
    if not names:
        return Note("NO_ROWS", f"{said}, nor has any other measure of the model: join its table to a fact")
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    said += f"; {', '.join(names[:SHOWN])}{more} {'has' if len(names) == 1 else 'have'}"
    for i in asked:                 # orders by the category of their lines: the orders the lines name, each once
        x = model.measures[i.measure]
        if x.fact and x.agg == "count" and not x.where and (counted := next(((f.name, way[0].column) for f in there if len(way := model.route(f, model.facts[x.fact].table) or ()) == 1), None)):
            return Note("NO_ROWS", f"{said}. To have {i.measure} by {', '.join(cut)}, add a measure to the model that counts once each of those the rows of {counted[0]} name: "
                                   f"`{{fact: {counted[0]}, agg: count_distinct, expr: {counted[1]}}}`")
    return Note("NO_ROWS", said)


def unbounded(step: str, as_of: dt.date) -> Note:
    """LIFE_UNBOUNDED, with a request that shows steps."""
    last = as_of - dt.timedelta(days=FOLLOWED)
    return Note("LIFE_UNBOUNDED", f"{step}: a step is shown once every cohort up to as_of has lived it, and without a cohort key, `cohort` or `period` the youngest cohort is as_of "
                f"itself. Add `cohort_month` to `by`, for the steps each cohort has lived, or give `cohort`, the anchor dates to follow: with `\"cohort\": [\"{last - dt.timedelta(days=364)}\", "
                f"\"{last}\"]` every one of them has lived {FOLLOWED} days")


def unmoved(model: Model, facts: Sequence[str], by_entity: bool) -> Note | None:
    """TIMEZONE_UNUSED for a request in a zone of its own whose rows hold no instant: their days are read as written."""
    if model.unzoned is None or model.unzoned.timezone == model.timezone or (by_entity and model.entity is not None and model.entity.zoned):
        return None
    read = [model.facts[n] for n in facts if n in model.facts]
    if not read or any(f.instants or f.own or f.end_instant for f in read):
        return None
    dated = ", ".join(dict.fromkeys(f"{f.table}.{f.date}" for f in read if IDENT.fullmatch(f.date))) or ", ".join(f"the date of {f.name}" for f in read)
    one = next((f for f in read if IDENT.fullmatch(f.date)), None)
    return Note("TIMEZONE_UNUSED", f"timezone: {model.timezone} moves no row of the answer: {dated} {'is' if ',' not in dated else 'are'} read as written, a day or a time without a zone; the zone says "
                "only which day is today" + (f". A column that holds instants (a time with a zone) is declared on its table: `{one.table}: {{zoned: [{one.date}]}}`" if one is not None else ""))
