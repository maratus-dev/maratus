"""Calculations over the answer's rows and dates read in formulas: `having` on a payback, rank over all levels, the notes of life windows
mixed. The window functions are in calcs_windows.py, the emptied rows in calcs_empty.py."""
from __future__ import annotations

import datetime as dt

from sqlglot import exp

from .builder import _Builder
from .calc_words import CalcCall, _calc
from .calcs_along import along as along_of
from .calcs_along import laid_out
from .calcs_empty import _ahead, _first_read, _lived, _moved_first, _moved_keys, _no_day_before, _reach, _read_from, _state_first, _too_young, shown_on
from .calcs_windows import _windows, whole_rows
from .errors import Conflict
from .formula import REF, parse_formula, parse_reference
from .model import Fact, Model, each_of, life_name, lived
from .notes import Note
from .request import Query
from .resolve import Inst, _show


def _numbers(node: exp.Expr) -> exp.Expr:
    """greatest and least of measures as doubles: ClickHouse has no common type for an integer and a float."""
    if isinstance(node, (exp.Greatest, exp.Least)):
        node = node.copy()
        for arg in (node.this, *node.expressions):
            arg.replace(exp.cast(arg.copy(), "DOUBLE"))
    return node


def _payback_having(q: Query, exprs: dict[str, exp.Expr], b: _Builder) -> None:
    """Refuses `having` that compares a payback with values of the other kind: along a date or a cohort its value is the
    first day of a period ("paid back by March": `{"lt": "2026-04-01"}`), which no number is above or below; along a
    step of life or an axis it is a step, a number ("within 6 months of life", the steps 0 to 5: `{"between": [null, 5]}`), not a date."""
    by = laid_out(b.by, b.m.calendar)
    at = along_of(by, b.m.calendar)
    if at is None:
        return
    along = by[at]
    dated = along.kind in ("date", "cohort", "own")
    for m, a in q.having:
        e = exprs[m]
        while isinstance(e, exp.Paren):
            e = e.this
        found = _calc(e)
        if not (found and found.kind == "payback") or not (wrong := [v for v in a.values() if isinstance(v, dt.date) != dated]):
            continue
        if dated:
            raise Conflict(f"having.{m}: payback along {along.name} gives a {along.grain} (the first one where the running sum reaches the "
                           f"target), not a number like {wrong[0]!r}: compare it with a date, YYYY-MM-DD (paid back before April: "
                           f"{{\"lt\": \"2026-04-01\"}}), or ask {{\"empty\": true}} or {{\"empty\": false}}")
        raise Conflict(f"having.{m}: payback along {along.name} gives a step ({along.name} 0, 1, ...: the first one where the running sum "
                       f"reaches the target), not a date like {wrong[0].isoformat()}: compare it with a number (within 6 steps, 0 to 5: "
                       f"{{\"between\": [null, 5]}})")


def level_ranks(model: Model, names: list[str]) -> dict[str, CalcCall]:
    """The measures of a request (as it names them) that are rank(x, ..., all_levels), ranked among the rows of every level."""
    out = {}
    for name in names:
        ref = parse_reference(name, frozenset(model.measures))
        top = _formula_top(model, ref.name) if ref else None
        if top is not None and (c := _calc(top)) is not None and c.levels:
            out[name] = c
    return out


def _formula_top(model: Model, name: str) -> exp.Expr | None:
    """The top node of a derived measure's formula, through formulas that are another measure whole."""
    x = model.measures[name]
    if x.agg is not None or x.expr is None:
        return None
    f = parse_formula(x.expr, frozenset(model.measures))
    top = f.tree
    while isinstance(top, exp.Paren):
        top = top.this
    if isinstance(top, exp.Column) and top.name.startswith(REF) and not top.table:
        return _formula_top(model, f.refs[int(top.name[len(REF):])].name)
    return top


def _projected_facts(b: _Builder, exprs: list[exp.Expr], insts: dict[Inst, str]) -> list[Fact]:
    """The facts under the measures that projected(...) reads in these expressions: a cell is an estimate's once one of
    them has not lived it."""
    alias = {a: i for i, a in insts.items()}
    read = [alias[col.name] for e in exprs for n in e.walk() if (c := _calc(n)) is not None and c.kind == "projected"
            for col in c.x.find_all(exp.Column) if not col.table and col.name in alias]
    return [f for i in dict.fromkeys(read) for f in b.facts_of(i)]


def mixed(b: _Builder, name: str, used: list[Inst]) -> list[Inst]:
    """A note when a measure of the request reads instances with a life window and instances without one (or a shorter
    one), wherever the text that mixes them was written (a formula of the request or of the model, a share, `revenue@share(D7)`):
    in a row with cohorts too young for the longest, one side counts only the old enough cohorts, the other every cohort.
    Returns the instances it says that of."""
    days = {lived(i.life) if i.life else 0 for i in used}
    if len(days) < 2:
        return []
    longest = max(days)
    longs = [i for i in used if i.life and lived(i.life) == longest]
    if _every_one_old_enough(b, used, longs, longest):
        return []
    long, short = [_show(i) for i in longs], [_show(i) for i in used if not i.life or lived(i.life) < longest]
    window = life_name(next(i.life for i in longs if i.life))
    each = any(i.anchor and each_of(i.anchor) for i in longs)         # lives from each event: the young ones are events, not cohorts
    one, many = ("event", "events") if each else ("cohort", "cohorts")
    b.notes.append(Note("LIFE_MIXED", f"{name}: {', '.join(dict.fromkeys(long))} counts only the {many} that have lived {longest} days by as_of, "
                        f"{', '.join(dict.fromkeys(short))} also younger ones: in a row with younger {many} it compares different "
                        f"{many}, and a young {one} reads as a drop; give every measure it reads the same life window ({window}), "
                        f"as a measure of the model with @{window} does"))
    return longs


def _every_one_old_enough(b: _Builder, used: list[Inst], longs: list[Inst], longest: int) -> bool:
    """Whether no row of the answer can hold a cohort too young for the longest window: a window of one day (or wholly
    before its start) is lived by every one that has started, and a `cohort` that ends early enough keeps old ones only.
    Never said of a shifted instance or of a fact with a watermark, whose data may end before as_of."""
    if any(i.shift is not None or b.marked(i) for i in used):
        return False
    if longest <= 1:
        return True
    if b.q.cohort is None or any(i.anchor is not None for i in used):
        return False
    return all((old := b.old_enough(i)) is not None and b.q.cohort[1] <= old for i in longs)


__all__ = [
    "_ahead", "_first_read", "_lived", "_moved_first", "_moved_keys", "_no_day_before", "_numbers", "_payback_having", "_projected_facts", "_reach",
    "_read_from", "_state_first", "_too_young", "_windows", "level_ranks", "mixed", "shown_on", "whole_rows",
]
