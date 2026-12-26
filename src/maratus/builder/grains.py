"""A fact whose row stands for a whole period (`grain: month`) in a statement: what has no value by it (a finer key, a
`period` that cuts a month), the last day it is known on, and what the answer says of both (grains.py has the rule)."""
from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from sqlglot import exp

from .. import sqltree as t
from ..dates import _whole
from ..grains import cuts, whole_until
from ..model import Fact
from ..notes import Note
from ..request_keys import key_of
from ..resolve import Inst, _show

if TYPE_CHECKING:
    from ..dialect import DuckDB
    from ..model import Calendar
    from .core import _Core

WHOLE = " (a row of it is a whole "          # ends what grain_missing names: told apart from a dimension without a link


def grain_missing(b: _Core, i: Inst, f: Fact) -> list[str]:
    """What the instance reads of the days of `f` that a row for a whole period does not tell; empty for a fact of days."""
    if f.grain is None:
        return []
    g, cal, entity = f.grain, b.m.calendar, not b.nest(i) and b.role(i) == "entity"

    def tells(name: str, kind: str, unit: str | None) -> bool:
        if kind in ("dimension", "entity"):
            return True
        if kind == "part":
            return name == "month_of_year" and _whole(g, "month", cal)
        return (kind in ("date", "own") or (kind == "cohort" and not entity)) and unit is not None and _whole(g, cal.unit(unit) or "day", cal)
    out = [k.name for j in b.kept(i) if not tells((k := b.by[j]).name, k.kind, k.grain)]
    out += [k.name for d, _ in b.on_parts(i) if not tells((k := key_of(b.m, d)).name, k.kind, k.grain)] + [d for d, _ in b.on_axes(i)]
    if (span := b.span(i)) and not b.life_keys(i) and cuts(f, span, b.as_of, cal):
        out.append(f"the period {span[0]} to {span[1]}")
    if b.q.cohort and (entity or cuts(f, b.q.cohort, b.as_of, cal)):
        out.append("cohort")
    return [f"{x}{WHOLE}{g})" for x in dict.fromkeys(out)]


def nest_missing(b: _Core, i: Inst) -> tuple[str, list[str]]:
    """The same of a measure counted by an inner statement (a nested one over a formula): empty by its grain when every fact
    under it is, since the inner statement has no groups there and a sum over none would be 0."""
    found = [(f.name, grain_missing(b, i, f)) for f in b.facts_of(i)]
    return found[0] if found and all(miss for _, miss in found) else ("", [])


def grain_note(b: _Core, i: Inst, fact: str, missing: list[str]) -> Note | None:
    """The note of a measure empty for its fact's grain alone; None when it has no link to something else too."""
    if not missing or not all(WHOLE in d for d in missing):
        return None
    names = [d.split(WHOLE)[0] for d in missing]
    unit = missing[0].split(WHOLE)[1].rstrip(")")
    why = f"a row of {fact} stands for a whole {unit} (grain: {unit})"
    keys = {b.by[j].name for j in b.kept(i)}
    if all(n in keys for n in names):
        return Note("NO_LINK", f"{_show(i)}: empty in the rows broken down by {', '.join(names)}: {why}, and nothing says how it lies within one; break it down by {unit} or a longer period")
    cut = [n for n in names if n not in keys]
    hint = f"; give whole {unit}s" if any(n.startswith("the period") for n in cut) else ""
    return Note("NO_LINK", f"{_show(i)}: empty: {why}, and {', '.join(cut)} {'cuts one' if hint else 'reads its days'}{hint}")


def grain_mark_t(d: DuckDB, f: Fact, as_of: dt.date, cal: Calendar) -> exp.Expr:
    """SQL: the last day a fact with a grain is known on: the end of the last whole period by as_of and by its last day of
    data (`watermark: true`: the end of its latest row's period; SQL names a day, and a period it cuts is not whole yet)."""
    assert f.grain is not None
    last = d.date_t(whole_until(f.grain, as_of, cal))
    if f.watermark is None:
        return last
    day = t.cast(f.watermark, "DATE")
    end = (d.period_last_t(d.trunc_t(f.grain, day), f.grain) if f.latest else
           d.shift_t(d.trunc_t(f.grain, d.shift_t(day, 1, "day")), -1, "day"))
    return t.func("least", last, end)


def grain_known_note(b: _Core, facts: list[Fact]) -> list[Note]:
    """That a fact is read up to the last whole period before as_of, where as_of cuts one the request asks for."""
    out = []
    for f in facts:
        if f.grain is None or f.ahead or (last := whole_until(f.grain, b.as_of, b.m.calendar)) == b.as_of or (b.q.period and b.q.period[1] <= last):
            continue
        out.append(Note("WATERMARK", f"{f.name}: read up to {last}, the last whole {f.grain} by as_of, {b.as_of}: its row stands for a whole {f.grain} (grain: "
                        f"{f.grain}), known once the {f.grain} is over, so a row or a `period` after {last} is empty"))
    return out
