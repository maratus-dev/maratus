"""Sessions of a fact's rows (SEMANTICS section 1), made row by row: each user's rows in the order of their moments."""
from __future__ import annotations

import datetime as dt
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .calculator import lit
from .calendars import as_date, instant, utc_of
from .row_zones import own_zone

if TYPE_CHECKING:
    from maratus.model import Fact

    from .data import Data

UNIT = {"minute": dt.timedelta(minutes=1), "hour": dt.timedelta(hours=1), "day": dt.timedelta(days=1)}


def with_sessions(data: Data, table: str, name: str) -> str:
    """The table with a column more per sessions of the facts on it, written into the connection as `name`, its rows in their order."""
    facts = [f for f in data.m.facts.values() if f.of is None and data.m.source(f.table) == table]
    plain = type(data)(replace(data.m, facts={f.name: replace(f, sessions=(), previous=(), next=(), row_number=(), counters=()) for f in facts}, groups={}), data.con)     # the table as the database has it
    rows = plain.table(table)
    zone = data.m.timezone or "UTC"
    keys: dict[str, dict[int, str]] = {}
    for f, s in ((x, y) for x in facts for y in x.sessions):
        text = plain.column(table, table, f"CAST({table}.{s.per} AS VARCHAR)")
        made = plain.column(table, f.table, s.where) if s.where else None
        if f.interval:
            mine = keys.setdefault(s.name, {})
            stays: dict[Any, list[tuple[dt.datetime, dt.datetime | None, int]]] = {}
            for r in rows:
                if r[s.per] is not None and r[f.date] is not None and (made is None or made[r["__rid"]]):
                    stays.setdefault(r[s.per], []).append((*_held(plain, table, f, r, zone), r["__rid"]))
            for of_one in stays.values():
                for n, episode in enumerate(_episodes(of_one, s.pause[0] * UNIT[s.pause[1]]), 1):
                    mine |= {rid: f"{text[rid]}#{n}" for rid in episode}
            continue
        of: dict[Any, list[tuple[dt.datetime, dt.date, int]]] = {}
        for r in rows:
            local = plain.time_of(f, r)
            if r[s.per] is None or local is None or (made is not None and not made[r["__rid"]]):
                continue
            column = f.time or f.date
            at = instant(local)
            if plain.is_instant(f.table, column):         # elapsed time: the instant, or that of the midnight the row is at
                known = plain.instant_of(table, r["__rid"], column)
                if known is None and (zone := own_zone(plain, f, r["__rid"])) is None:       # a clock of no known place: at no moment
                    continue
                at = known if known is not None else utc_of(at, zone)
            of.setdefault(r[s.per], []).append((at, as_date(local), r["__rid"]))
        mine = keys.setdefault(s.name, {})
        for mark in of.values():
            n, before = 0, None
            for at, day, rid in sorted(mark):
                if before is None or at - before[0] > s.pause[0] * UNIT[s.pause[1]] or (s.cut == "day" and day != before[1]):
                    n += 1
                before = (at, day)
                mine[rid] = f"{text[rid]}#{n}"
    data.con.execute(f"CREATE TEMP TABLE {name}_k (rid BIGINT, {', '.join(f'{k} VARCHAR' for k in keys)})")
    for part in (rows[i:i + 1000] for i in range(0, len(rows), 1000)):
        lines = (", ".join([str(r["__rid"]), *(lit(k.get(r["__rid"])) for k in keys.values())]) for r in part)
        data.con.execute(f"INSERT INTO {name}_k VALUES {', '.join(f'({x})' for x in lines)}")
    data.con.execute(f"CREATE TEMP TABLE {name} AS SELECT k.* EXCLUDE (rid), t.* FROM {plain.named(table)} AS t JOIN {name}_k AS k ON k.rid = t.rowid ORDER BY t.rowid")
    data.con.execute(f"DROP TABLE {name}_k")
    return name


def _held(data: Data, table: str, f: Fact, r: dict, zone: str) -> tuple[dt.datetime, dt.datetime | None]:
    """The moments the row of a fact of intervals holds from and until (none: open), read to the second: on UTC's clock where one of them is an
    instant, else on the wall's."""
    end = (data.m.unzoned or data.m).facts[f.name].end
    a, b = instant(r[f.date]), data.column(table, f.table, f.end)[r["__rid"]] if f.end else None
    if b is not None and f.open and as_date(b) == f.open:
        b = None
    if b is not None:
        b = instant(as_date(b) + dt.timedelta(days=1)) if f.until == "last_day" else instant(b)
    if data.is_instant(f.table, f.date) or f.until == "to" and data.is_instant(f.table, end):
        known = data.instant_of(table, r["__rid"], f.date), data.instant_of(table, r["__rid"], end) if f.until == "to" else None
        a, b = known[0] or utc_of(a, zone), None if b is None else known[1] or utc_of(b, zone)
    a = a.replace(microsecond=0)
    return a, None if b is None else max(a, b.replace(microsecond=0))


def _episodes(stays: list[tuple[dt.datetime, dt.datetime | None, int]], pause: dt.timedelta) -> list[list[int]]:
    """The rows put together while one of the earlier rows still holds, or ended no longer than the pause ago; in the order of their starts."""
    out: list[tuple[list[int], list[dt.datetime | None]]] = []
    for a, b, rid in sorted(stays, key=lambda x: x[0]):
        if not out or all(end is not None and a - end > pause for end in out[-1][1]):
            out.append(([], []))
        out[-1][0].append(rid)
        out[-1][1].append(b)
    return [rids for rids, _ in out]
