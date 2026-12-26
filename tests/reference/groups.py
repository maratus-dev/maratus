"""A table of groups (SEMANTICS section 1), made row by row from the rows of its fact, as of a day."""
from __future__ import annotations

import datetime as dt
import functools
import itertools
from typing import TYPE_CHECKING, Any

from maratus.formula import qualify
from maratus.model import Groups

from .calculator import lit
from .calendars import as_date
from .instants import moment, wall
from .row_order import tied

if TYPE_CHECKING:
    from .data import Data

def stands(v: Any) -> Any:
    """What a value is ordered by: a moment by its instant."""
    return v.utc if moment(v) else v


NUMBER = itertools.count()              # each table made has a name of its own: several days are held at once


def make(data: Data, g: Groups, day: dt.date | None) -> str:
    """The table of groups as known on the day (every row without one), written into the connection; its name there."""
    src = data.m.facts[g.of]
    t = src.table
    def values(sql: str) -> dict[int, Any]:
        return data.column(t, t, qualify(sql, t))
    kept = values(g.where) if g.where else None
    mark = data.mark(src.name) if src.watermark is not None else None
    groups: dict[tuple, list[dict]] = {}
    for r in data.table(t):
        on = as_date(r[src.date]) if src.date else None
        late = day is not None and not src.ahead and on is not None and (on > day or (mark is not None and on > mark))
        if late or any(r[k] is None for k in g.read) or (kept is not None and not kept[r["__rid"]]):
            continue
        groups.setdefault(tuple(r[k] for k in g.read), []).append(r)
    if g.order:
        order = [(values(sql), down) for sql, down in g.order]
    else:                               # by the date, then a row without a time before those with one, then the time
        keys = [lambda r: stands(r[src.date]), *([lambda r: r[src.time] is not None, lambda r: stands(r[src.time])] if src.time and src.time != src.date else [])] if src.date else []
        order = [({r["__rid"]: key(r) for r in data.table(t)}, False) for key in keys]
        order += [(beside, False)] if (beside := tied(data, src)) and src.date else []        # the fact's own `ties`
    exprs = [values(c.expr) if c.expr is not None else None for c in g.columns]
    wheres = [values(c.where) if c.where is not None else None for c in g.columns]
    made = []
    for key, rows in groups.items():
        line = list(key)
        for c, value, where in zip(g.columns, exprs, wheres, strict=True):
            mine = [r["__rid"] for r in rows if where is None or where[r["__rid"]]]
            if c.agg == "end":
                line.append(_end(data, src, [r for r in rows if r["__rid"] in set(mine) and r[src.date] is not None], min(x for x in (day, mark or day)) if day else None))
                continue
            line.append(_value(c.agg, mine, value, order, c.skip_empty))
        made.append(line)
    kinds = {"sum": "DOUBLE", "count": "BIGINT", "count_distinct": "BIGINT"}
    cols = [*(f"{t}.{c} AS {k}" for k, c in zip(g.per, g.read, strict=True)), *(f"({qualify(str(src.end) if c.agg == 'end' else c.expr, t) if c.expr or c.agg == 'end' else 1}) AS {c.name}" for c in g.columns)]
    types = {r[0]: r[1] for r in data.con.execute(f"DESCRIBE SELECT {', '.join(cols)} FROM {data.near.get(data.m.source(t)) or data.named(t)} AS {t}").fetchall()}
    instants = data.m.zoned.get(g.table, frozenset())            # the others hold what a clock shows
    types = {c: k if c in instants else k.replace(' WITH TIME ZONE', '') for c, k in types.items()}
    types |= {c.name: kinds[c.agg] for c in g.columns if c.agg in kinds}
    name = f"__made_{g.table}_{next(NUMBER)}"
    data.con.execute(f"CREATE TEMP TABLE {name} ({', '.join(f'{c} {k}' for c, k in types.items())})")
    if made:
        data.con.execute(f"INSERT INTO {name} VALUES {', '.join('(' + ', '.join(lit(v if c in instants else wall(v)) for c, v in zip(types, line, strict=True)) + ')' for line in made)}")
    return name


def _end(data: Data, src: Any, rows: list[dict], day: dt.date | None) -> Any:
    """When the last of the rows of intervals ends, as known on the day: none while one of them holds at its end."""
    ends = data.column(src.table, src.table, qualify(str(src.end), src.table))
    out = [ends[r["__rid"]] for r in rows]
    gone = [e is not None and not (src.open and as_date(e) == src.open) and (day is None or as_date(e) + dt.timedelta(days=src.until == "last_day") <= day) for e in out]
    return max(out, key=stands) if out and all(gone) else None


def _value(agg: str, rows: list[int], value: dict[int, Any] | None, order: list[tuple[dict[int, Any], bool]], skip_empty: bool = True) -> Any:
    """A column's value over the group's rows that pass its `where`."""
    if value is None:                   # count without an expression: the rows
        return len(rows)
    known = [rid for rid in rows if value[rid] is not None]
    if agg == "count":
        return len(known)
    if agg == "count_distinct":
        return len({value[rid] for rid in known})
    if agg == "sum" and not rows:
        return 0
    if not known:
        return None
    if agg == "sum":
        return round(sum(float(value[rid]) for rid in known), 6)
    if agg in ("min", "max"):
        return (min if agg == "min" else max)((value[rid] for rid in known), key=stands)

    def before(a: int, b: int) -> int:  # whether row a is taken before row b
        for keys, down in order:
            x, y = keys[a], keys[b]
            if x is None or y is None:
                if (x is None) != (y is None):
                    return 1 if x is None else -1       # a row the order does not place comes after those it does, whichever end is asked
                continue
            x, y = stands(x), stands(y)
            if x != y:
                return -1 if (x < y) != (down != (agg == "last")) else 1
        if value[a] is None or value[b] is None:        # rows the order leaves together: one with a value first
            return (value[a] is None) - (value[b] is None)
        x, y = stands(value[a]), stands(value[b])
        return 0 if x == y else -1 if (x < y) != (agg == "last") else 1
    return value[min(known if skip_empty else rows, key=functools.cmp_to_key(before))]
