"""A life window counted from each event of the entity: `songs@each(downgrades)@life(-7, -1)`, the songs of the seven days
before every downgrade, not before the first one only (docs/design/windows-before-an-event.md). The events are the rows a
count measure counts, with its own conditions. A row in the windows of two events is counted with each of them, as DAX's
SUMX(events, CALCULATE([songs], DATESINPERIOD(...))) adds up a window per event.

An instance keeps it where it keeps another anchor (Inst.anchor), written as the modifier: `each(downgrades)`. It is
counted as an instance of another anchor is, by an inner statement, under the model started() gives (Entity.each), in
which a fact's rows are joined to the events of their entity and read each event's day as the anchor (builder/around.py)."""
from __future__ import annotations

from dataclasses import replace

from .errors import Conflict, QueryError, _suggest
from .model import STATES, Model, ModelError, each_of
from .model.refs import EACH
from .request import with_anchor
from .resolve import Inst, Resolver


def started(model: Model, anchor: str | None) -> Model:
    """The model whose lives start on an instance's anchor: one of entity.anchors, or each event of a measure."""
    ent = model.entity
    if anchor is None or ent is None:
        return with_anchor(model, anchor)
    if each := each_of(anchor):
        return replace(model, entity=replace(ent, each=each))
    return with_anchor(replace(model, entity=replace(ent, each=None)), anchor)


def event_of(model: Model, name: str) -> Inst:
    """The instance whose rows are the events of @each(name): a count measure of a fact with an entity and a date, or a
    formula that is one with filters (`orders@paid`)."""
    what = f"each({name})"
    if name not in model.measures:
        raise QueryError(f"@{what}: expected a count measure, whose rows are the events; unknown measure {name}", _suggest(name, {m: m for m in model.measures}))
    r = Resolver(model, guards=False)
    e = r.ref(name)
    if len(r.insts) != 1 or e.sql() != f'"{next(iter(r.insts.values()))}"':
        raise Conflict(f"@{what}: {name} is a formula; the events are the rows one count measure counts (its conditions and filters choose them)")
    (i,) = r.insts
    x = model.measures[i.measure]
    if x.nested or x.agg != "count" or x.funnel or x.on in (*STATES, "ended"):
        raise Conflict(f"@{what}: {name} is " + ("a nested measure" if x.nested else "a funnel's step" if x.funnel else
                       f"a state (read: {x.on})" if x.on in STATES else "read at the end of a row" if x.on == "ended" else f"a {x.agg}")
                       + "; the events are the rows a count measure counts (agg: count), each on its own date")
    if i != Inst(i.measure, filters=i.filters):
        raise Conflict(f"@{what}: {name} moves or cuts its rows (a life window, a trim, a shift, a window or an anchor); the events are a count's rows with filters only")
    fact = model.facts[str(x.fact)]
    if not fact.entity or not fact.date:
        raise Conflict(f"@{what}: {fact.name} has no {'date' if fact.entity else 'entity'}, so its rows are no events of an entity")
    return i


def check_events(model: Model) -> None:
    """Every @each(name) a model writes names a measure whose rows are events (when the model is loaded)."""
    texts = [(f"measure {n}", text) for n, x in model.measures.items() for text in (x.expr if not x.base else None, x.of, x.guard) if text]
    texts += [(f"dimension {n}", str(x.measure)) for n, x in model.dimensions.items() if x.measure]
    for what, text in texts:
        for name in EACH.findall(str(text)):
            try:
                event_of(model, name)
            except QueryError as e:
                raise ModelError(f"{what}: {e}") from e
