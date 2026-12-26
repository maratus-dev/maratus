"""Columns of time on clocks of their own (a table's `zone`, SEMANTICS section 15): the zone of each row."""
from __future__ import annotations

from typing import TYPE_CHECKING

from maratus.model import Fact

if TYPE_CHECKING:
    from .data import Data


def zone_of_rows(data: Data, physical: str, source: str) -> dict[int, dict[str, str | None]]:
    """rowid -> column -> the name of the zone of its clock: the model's SQL on the row and the rows it joins, none where one is not found."""
    zones = data.m.row_zones[physical]
    hops = dict.fromkeys(h for z in zones for h in z.hops)
    joins = " ".join(f"LEFT JOIN {data.named(data.m.source(h.to))} AS {h.to} ON {h.to}.{h.key} = {h.frm}.{h.column}" for h in hops)
    found = data.con.execute(f"SELECT {physical}.__rid, {', '.join(z.zone for z in zones)} FROM {source} AS {physical} {joins}").fetchall()
    return {rid: dict(zip((z.column for z in zones), vs, strict=True)) for rid, *vs in found}


def own_zone(data: Data, f: Fact, rid: int, by_clock: bool = False) -> str | None:
    """The zone a day of the fact's row begins in: that of its date, else of its time (`by_clock`: of the column that orders its rows); the zone of
    the days where none has one of its own."""
    physical = data.m.source(f.table)
    own = {z.column for z in data.m.row_zones.get(physical, ())}
    column = next((c for c in ((f.clock,) if by_clock else (f.date, f.time)) if c in own), None)
    if column is None:
        return data.m.timezone or "UTC"
    k = ("row zones", physical)
    if k not in data.cache:
        data.cache[k] = zone_of_rows(data, physical, data.answered(physical))
    return data.cache[k][rid][column]
