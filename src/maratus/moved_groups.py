"""A nested measure per day over a state, or over a window that ends at each of its days, under a shift that cuts or merges days (SEMANTICS section 5,
docs/design/nested-contexts.md, decision 8). Both are read on the days of an answer's calendar, so the inner statement counts them on their own days, without the
shift; each day is then moved to the row of the answer that shows it, as DAX evaluates a measure on the dates DATEADD gives."""
from __future__ import annotations

import datetime as dt
from dataclasses import replace

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .dates import _end, _move, _start
from .errors import Conflict
from .model import FIXED, Calendar, Shift
from .request import Query
from .resolve import Inst, _show

ONE = dt.timedelta(days=1)


def own_span(shift: Shift, first: dt.date, last: dt.date, cal: Calendar) -> tuple[dt.date, dt.date]:
    """The days the shift moves to the days first..last (the first after the last: none): 1 to 31 January for February, a month back."""
    if shift.whole:
        return _start(shift.unit, _move(first, shift.n, shift.unit, cal), cal), _end(shift.unit, _move(last, shift.n, shift.unit, cal), cal)
    a, b = _move(first, shift.n, shift.unit, cal), _move(last, shift.n, shift.unit, cal)
    if shift.unit in FIXED:
        return a, b
    return max(a, _move(first - ONE, shift.n, shift.unit, cal) + ONE), max(b, _move(last + ONE, shift.n, shift.unit, cal) - ONE)


def unmoved(b: _Builder, i: Inst, q: Query) -> Query:
    """The request of the inner statement on the days before the shift: its `period` moved back."""
    assert i.shift is not None
    cal = b.m.calendar
    if fine := [b.by[j].name for j in b.kept(i) if b.by[j].kind in ("part", "clock", "stage", "life", "own")]:
        raise Conflict(f"{_show(i)}: goes over days of a state, or of windows, moved by its shift; by {', '.join(fine)} it is not built: leave it out of `by`, "
                       f"or use a shift by whole weeks")
    if b.on_parts(i):
        raise Conflict(f"{_show(i)}: goes over days of a state, or of windows, moved by its shift; under a filter on a part of the date it is not built")
    if q.period:
        q = replace(q, period=own_span(i.shift, q.period[0], max(q.period[0], min(q.period[1], b.as_of)), cal))
    return q


def moved_t(b: _Builder, i: Inst, day: exp.Expr) -> exp.Expr:
    """The day of the answer that shows `day` (the first day of its unit for whole periods)."""
    assert i.shift is not None
    shown = b.d.shift_t(day, -i.shift.n, i.shift.unit)
    return b.d.trunc_t(i.shift.unit, shown) if i.shift.whole else shown


def row_keys_t(b: _Builder, i: Inst, js: list[int], day: exp.Expr) -> tuple[dict[int, exp.Expr], exp.Expr]:
    """(the calendar keys of the answer's row that shows `day`, by position; the condition that the row's day is known by as_of)."""
    keys = {j: b.d.trunc_t(b.by[j].grain, moved_t(b, i, t.fresh(day))) for j in js if b.by[j].kind == "date"}
    return keys, t.compare(moved_t(b, i, t.fresh(day)), "<=", b.d.date_t(b.as_of))
