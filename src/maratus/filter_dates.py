"""PERIOD_CUTS_TOO: the same days given twice, by a filter on a date of the rows' own (`filters: {opened_on: April}`, the day an incident was opened) and by `period`,
which cuts a fact by the fact's date. The changes logged in May of the incidents opened in April are then left out: "opened in April and ever on hold" was 1,366
for 1,529, with no word (the exam of 25 Dec 2026). The answer is as asked, so it is a note and no refusal; days that differ (opened in April, logged in May) are a
question of their own and have none."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from .allowed import Allowed
from .builder import _Builder
from .formula import columns_in
from .notes import Note
from .resolve import Inst, _show


def _days(a: Allowed) -> tuple[dt.date | None, dt.date | None]:
    """The first and the last day a filter on a date keeps (None: open, or not a day)."""
    def day(v: object) -> dt.date | None:
        if isinstance(v, dt.date):
            return v if not isinstance(v, dt.datetime) else None
        try:
            return dt.date.fromisoformat(v) if isinstance(v, str) else None
        except ValueError:
            return None
    return (day(a.between[0]), day(a.between[1])) if a.between is not None else (None, None)


def twice_cut_notes(b: _Builder, insts: Sequence[Inst]) -> None:
    """The notes of the measures whose rows `period` cuts by another date than the one the request filters to the same days."""
    if b.q.period is None:
        return
    found: dict[tuple[str, str], list[Inst]] = {}
    for i in insts:
        if b.nest(i) or b.missing(i)[1] or i.life or i.windowed or i.shift is not None or b.state(i) or b.span(i) != b.q.period:
            continue
        f = b.fact(i)
        if not f.date or b.q.period[1] >= b.as_of:         # nothing is known after the period: it cuts nothing more
            continue
        for d, a in b.filters(i):
            x = b.m.dimensions.get(d)
            if x is None or x.value_type != "date" or _days(a) != b.q.period or (x.table == f.table and f.date in (x.expr, *columns_in(x.expr))):
                continue
            found.setdefault((d, f.name), []).append(i)
    for (d, fact), of in found.items():
        first, last = b.q.period
        b.notes.append(Note("PERIOD_CUTS_TOO", f"{', '.join(dict.fromkeys(_show(i) for i in of))}: `period` keeps the rows of {fact} dated {first} to {last} by their own date "
                            f"({b.m.facts[fact].date}), beside the filter on {d}, which asks for the same days: what happened after {last} to those the filter keeps is not "
                            f"counted; leave `period` out to count it up to as_of ({b.as_of})"))
