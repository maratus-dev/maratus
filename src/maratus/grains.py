"""A fact whose row stands for a whole calendar period (`grain: month`, model/coverage.py): a monthly statement dated on the
1st, a weekly budget. It is read by whole periods only (SEMANTICS section 1, docs/design/no-data.md).

Nothing says how a month's value lies over its days. So the row's date is good for naming its month, and every bound that
would cut a month is not asked of it: a finer key and a `period` that cuts one leave the measure empty with a note
(builder/grains.py), a modifier that moves or cuts days is refused here, and the last day known is the end of a period."""
from __future__ import annotations

import datetime as dt

from .dates import _end, _start, _whole
from .errors import Conflict
from .model import Calendar, Fact, Model, ModelError, Unit, life_name, refs_under, shift_name, window_name
from .resolve_inst import _Ctx

ONE = dt.timedelta(days=1)


def whole_until(grain: Unit, day: dt.date, cal: Calendar) -> dt.date:
    """The last day of the last period of the grain that ends on or before `day`."""
    return _start(grain, day + ONE, cal) - ONE


def cuts(f: Fact, span: tuple[dt.date | None, dt.date | None], as_of: dt.date, cal: Calendar) -> bool:
    """Whether the days a..b hold a part of a period of the fact's grain. An end on or after as_of cuts none ("this year"
    ends on as_of): the fact is read up to the last whole period known by then. A fact dated ahead (a plan) is not, so
    there it does."""
    assert f.grain is not None
    first, last = span
    return (first is not None and _start(f.grain, first, cal) != first) or (last is not None and (last < as_of or f.ahead) and _end(f.grain, last, cal) != last)


def _meant(grain: Unit, unit: Unit) -> str:
    """What to write when a row stands for a period of the model's own calendar, and the fact says the plain one of that name."""
    return f", or, if a row of the fact stands for a {unit} of the model's calendar, say `grain: {unit}` on it" if unit in (f"fiscal_{grain}", f"retail_{grain}") else ""


def refuse_context(model: Model, name: str, f: Fact, ctx: _Ctx) -> None:
    """The modifiers that read days a row of the fact does not tell: refused with what to write."""
    if (g := f.grain) is None:
        return
    cal = model.calendar

    def no(what: str, why: str) -> Conflict:
        return Conflict(f"{name}@{what}: a row of {f.name} stands for a whole {g} (grain: {g}), and {why}")
    if ctx.life is not None:
        raise no(life_name(ctx.life), "a life window counts days of an entity's life; nothing says on which days of it the row's value falls")
    if ctx.shift is not None and not _whole(g, ctx.shift.unit, cal):
        raise no(shift_name(ctx.shift), f"a {ctx.shift.unit} is not made of whole {g}s; shift by {g} or a longer period made of them{_meant(g, ctx.shift.unit)}")
    if ctx.window is not None and ctx.window.unit is not None and not _whole(g, ctx.window.unit, cal):
        raise no(window_name(ctx.window), f"a {ctx.window.unit} is not made of whole {g}s; give the window in {g}s or a longer period made of them{_meant(g, ctx.window.unit)}")
    if ctx.cut is not None:
        first, last = ctx.cut.first, ctx.cut.last
        if first is not None and _start(g, first, cal) != first:
            raise no(f"after({first})", f"{first} is inside one; give the first day of a {g}")
        if last is not None and _end(g, last, cal) != last:
            raise no(f"before({last + ONE})", f"{last + ONE} is inside one; give the first day of a {g}")
    like = ctx.like
    if like is not None and (unit := getattr(like, "unit", None)) is not None and not _whole(g, unit, cal):
        raise no("same_entities", f"a {unit} is not made of whole {g}s")


def check_grains(model: Model) -> None:
    """What reads the days of a fact's rows is refused on one with a `grain` when the model is loaded: a funnel's steps, a
    rollup by days, a nested measure per a period its rows are not made of whole ones."""
    for fn in model.funnels.values():
        if (f := model.facts[fn.fact]).grain is not None:
            raise ModelError(f"funnel {fn.name}: a row of {f.name} stands for a whole {f.grain} (grain: {f.grain}), and a funnel's steps follow each other in time")
    for r in model.rollups.values():
        if (f := model.facts[r.fact]).grain is not None:
            raise ModelError(f"rollup {r.name}: a row of {f.name} stands for a whole {f.grain} already (grain: {f.grain}); read it from its rows (drop the rollup)")
    grained = {f.name for f in model.facts.values() if f.grain is not None}
    for x in model.measures.values() if grained else ():
        units = [u for p in x.pers if (u := model.calendar.unit(p)) is not None] if x.nested else []
        for n, _ in refs_under(model, x.name) if units else ():
            f_ = model.facts.get(str(model.measures[n].fact))
            if f_ is not None and f_.grain is not None and (fine := [u for u in units if not _whole(f_.grain, u, model.calendar)]):
                raise ModelError(f"measure {x.name}: per {fine[0]}: a row of {f_.name} stands for a whole {f_.grain} (grain: {f_.grain}), and a {fine[0]} is not made of "
                                 f"whole {f_.grain}s")
