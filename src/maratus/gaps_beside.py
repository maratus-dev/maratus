"""The days an answer reads outside its `period`, by a shift, a window over dates or a life window, and what is said of a gap there: April's growth over
a March nobody loaded is all of April, and no row of the answer shows a March (DATA_GAP; the gaps inside `period` are data_gaps.py's)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from .compared import Walked
from .data_gaps import FactDays, missing_there, periods_said
from .dates import _end, _move, _start
from .days_read import own_rows
from .model import PERIOD, Model
from .notes import Note
from .request_answer import Beside, Compiled
from .request_query import Query
from .resolve import Inst, _show

ONE = dt.timedelta(days=1)


def read_beside(model: Model, q: Query, walked: Sequence[Walked], as_of: dt.date) -> tuple[Beside, ...]:
    """The days each instance of the request reads that starts before its `period` or ends after it: (fact, the instance as a request names it, the first
    day, the last)."""
    out: dict[Beside, None] = {}
    for w in walked:
        i, x = w.inst, model.measures[w.inst.measure]
        if not w.asked or not x.fact or PERIOD in i.ignore or i.anchor or q.period is None or not (i.shift or i.window or i.life):
            continue
        first, last = _days(model, q, i, q.period, as_of)
        if (first < q.period[0] or last > q.period[1]) and first <= last:
            out[own_rows(model, x), _show(i), first, last] = None
    return tuple(out)


def _days(model: Model, q: Query, i: Inst, period: tuple[dt.date, dt.date], as_of: dt.date) -> tuple[dt.date, dt.date]:
    """The first and the last day the instance reads over the rows of the answer: its first window, shifted, with the days of life of its cohorts."""
    cal, (first, last) = model.calendar, period
    if i.window and i.window.unit is not None:
        ends = [_end(u, first, cal) for k in q.by if (u := cal.unit(k)) is not None and (i.keep is None or k in i.keep) and k not in i.whole and "*" not in i.whole]
        end = min([*ends, last, as_of])
        n, unit = -(i.window.n or 0), i.window.unit
        first = max(_move(end, n, unit, cal) + ONE, _move(end + ONE, n, unit, cal)) if i.window.kind == "last" else _start(unit, end, cal)
        first = min(first, period[0]) if ends else first
    if i.shift:
        first, last = _move(first, i.shift.n, i.shift.unit, cal), _move(last, i.shift.n, i.shift.unit, cal)
        if i.shift.whole or period[1] == _end(i.shift.unit, period[1], cal):           # February moved back: the whole of January
            last = _end(i.shift.unit, last, cal)
        if i.shift.whole:
            first = _start(i.shift.unit, first, cal)
    if i.life:
        first, last = first + dt.timedelta(days=i.life.first), as_of if i.life.last is None else last + dt.timedelta(days=i.life.last)
    return first, min(last, as_of)


def beside_notes(model: Model, c: Compiled, d: FactDays) -> list[Note]:
    """DATA_GAP of the periods without a row of the fact among the days its measures read outside `period`."""
    if c.period is None:
        return []
    told: dict[str, list[str]] = {}
    for fact, shown, first, last in c.beside:
        if fact == d.fact:
            for a, b in ((first, min(last, c.period[0] - ONE)), (max(first, c.period[1] + ONE), last)):
                if a <= b and (said := periods_said(model, c, d, missing_there(model, c, d, (a, b)), (a, b))):
                    told.setdefault(said, []).append(shown)
    empty = model.facts[d.fact].gaps == "empty"
    return [Note("DATA_GAP", f"{d.fact}: no row at all, for anybody, in {said} (by the data profile), outside the request's `period`, where {', '.join(dict.fromkeys(names))} "
                 f"read{'s' if len(set(names)) == 1 else ''} it too: " + ("empty where every day read is such (gaps: empty), else the other days alone" if empty else
                                                                         "a sum or a count of those days is 0 whether nothing happened or nothing was loaded")) for said, names in told.items()]
