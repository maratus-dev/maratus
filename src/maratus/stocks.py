"""A stock (`kind: stock`, model/kinds.py) is a level on one day: its sum or count in a row of the answer that holds several
days adds up the level of each day (a snapshot's balances summed over a month: a retailer's inventory, a bank's balances, the
first class of errors of the models of real data in the Cube benchmark of 2026). Refused with the reason and what to do
instead; a stock read through a fact of intervals (`read: closing`) is read on one day by the engine itself."""
from __future__ import annotations

from .builder import _Builder
from .dates import _end
from .model import ADDITIVE, kind_of, over_time, refs_under, stock_said
from .resolve import Inst


def stock_summed(b: _Builder, i: Inst, whole: str) -> str | None:
    """Why the instance, a sum or a count of a stock on a fact of events, adds a level up over days in a row of the answer;
    None when each row (each entity's part of it) holds one day: a `day` key (an hour of one), a step of life or an axis key of one day, a
    life window of one day, or a `period` of one day."""
    x = b.m.measures[i.measure]
    if not x.base or x.kind != "stock" or x.on is not None or x.agg not in ADDITIVE or not b.fact(i).date or i.per and i.per[1] == "count":
        return None
    f = b.fact(i)
    for j in b.kept(i):
        k = b.by[j]
        if (k.kind in ("date", "own") and k.grain == (f.grain or "day")) or k.kind == "clock" or (k.kind in ("life", "axis") and not over_time(b.m, k.name)):
            return None
    if i.life is not None and i.life[0] == i.life[1]:
        return None
    span = b.span(i)
    if span is not None and (span[0] == span[1] if f.grain is None else _end(f.grain, span[0], b.m.calendar) >= span[1]) and not (i.shift and i.shift.whole) and not i.window:
        return None
    where = whole or "a row of the answer"
    dated = "" if f.grain is not None else f"; if {f.name} has one date per week, month or year, say so (`grain: year`, or a period of the calendar: `fiscal_year`), and break it down by that"
    return (f"{x.name} is a stock (kind: stock: a level on each day, as a balance or an inventory), and {where} holds several {f.grain or 'day'}s: its {x.agg} "
            f"would add up the level of each {f.grain or 'day'}. Break it down by {f.grain or 'day'}, take avg, min or max of it (the level over the days), or make {f.name} "
            f"a fact of intervals (from: its date, until_next: the column that says whose level a row is) with read: closing, the level on the row's "
            f"last day{dated}; `until_next` takes one column, so a level told apart by several needs a column of the table that joins them")


def stock_added(b: _Builder, insts: list[Inst], along: str) -> str | None:
    """Why a running sum (payback's too) along a date, a step of life or an axis (`along`, a key of `by`) adds up a stock:
    the first instance its formula reads whose measure is one; None when none is."""
    for i in insts:
        name = i.per[0] if i.per else i.measure
        if kind_of(b.m, name) == "stock":
            under = next((n for n, _ in refs_under(b.m, name) if b.m.measures[n].base and b.m.measures[n].kind == "stock"), name)
            return (f"adds up {name} along {along}, and {name} is a stock ({stock_said(b.m.measures[under])}: a level on a day), whose levels do "
                    f"not add up over time; show it as it is in each row, or take its average over the days (avg, read: average)")
    return None
