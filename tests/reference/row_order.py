"""The rows of a key in their order, and what a row reads of the ones beside it (SEMANTICS section 1): the place of a row by its
date, its `time` and the fact's `ties`, the values of the previous and the next row, its number among the rows of a key. Picked here row by row; the values
themselves are the model's SQL on the row picked, run by DuckDB."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from maratus.formula import columns_in, qualify
from maratus.model import Fact
from maratus.model.facts import Counter

from .calculator import calc, lit
from .calendars import as_date, stands
from .instants import Clock, apart, moment, ordering, session
from .moments import own_columns
from .nodes import binned
from .vocabulary import PLACEHOLDER

if TYPE_CHECKING:
    from .data import Data


def tied(data: Data, f: Fact) -> dict[int, tuple[int, ...]]:
    """rowid -> its place among the rows of one moment, by the fact's `ties`: per tie the rank of the row's value (from the
    greatest down with `desc`), the empty ones after all the others whatever the direction; moments by their instants."""
    ranks = []
    for text, desc in f.ties:
        values = {rid: ordering(v) for rid, v in data.plain_column(data.m.source(f.table), f.table, qualify(text, f.table)).items()}
        distinct = sorted({v for v in values.values() if v is not None}, reverse=desc)
        place = {v: n for n, v in enumerate(distinct)}
        ranks.append({rid: len(distinct) if v is None else place[v] for rid, v in values.items()})
    return {rid: tuple(r[rid] for r in ranks) for rid in ranks[0]} if ranks else {}


def placed(data: Data, f: Fact, rows: list[dict]) -> dict[int, tuple]:
    """rowid -> where a row stands among the fact's rows: its date, its time (an empty one first in its day), then its ties. By
    the fact's own date for a fact read by another one."""
    date, *times = f.order_by or (f.date, *([f.time] if f.time else []))
    beside = tied(data, f)
    physical = data.m.source(f.table)
    at = lambda r, c: data.instant_of(physical, r["__rid"], c) if data.is_instant(f.table, c) else r[c]        # instants in their own order, not in that of the clocks
    return {r["__rid"]: (*stands(at(r, date), at(r, times[0]) if times else None), *beside.get(r["__rid"], ())) for r in rows}


def along(f: Fact, row: dict) -> tuple | None:
    """The values that tell the rows a row stands among: of `previous_per`, else its entity; None when one of them is empty."""
    key = tuple(row[k] for k in f.previous_per or (f.entity,))
    return None if None in key else key


def fitting(data: Data, f: Fact, rows: list[dict]) -> dict[str, set[int]]:
    """Per value with a `where`: the rows of the table it is true on, each with the values of its own dimensions."""
    physical, own = data.m.source(f.table), f
    while own.of is not None:           # read by another date or relationship: the same rows, joined the fact's own way
        own = data.m.facts[own.of]
    out = {}
    for n, where in f.fits:
        dims = list(dict.fromkeys(PLACEHOLDER.findall(where)))
        values = []
        for d in dims:
            x = data.m.dimensions[d]
            if x.table == f.table:
                got = {rid: v if not x.bins else binned(x.bins, v) for rid, v in data.plain_column(physical, f.table, qualify(x.expr, f.table)).items()}
            else:
                there = data.own_values(x)
                got = {r["__rid"]: None if (to := data.walk(r, data.m.route(own, x.table))) is None else there[to["__rid"]] for r in rows}
            values.append(got)
        text = PLACEHOLDER.sub(lambda mm, at=dims.index: f"__p{at(mm[1])}", where)
        columns = [c for c in own_columns(rows[0]) if c in columns_in(text)] if rows else []
        true = calc(data.con, f"CASE WHEN {text} THEN 1 ELSE 0 END", [*columns, *(f"__p{k}" for k in range(len(dims)))],
                    [(*(r[c] for c in columns), *(v[r["__rid"]] for v in values)) for r in rows], f.table)
        out[n] = {r["__rid"] for r, t in zip(rows, true, strict=True) if t}
    return out


def paired(data: Data, f: Fact, rows: list[dict], at: dict[int, tuple], later: set[int]) -> dict[str, dict[int, list[int]]]:
    """Per value of `pairs`: rowid -> the others its condition is true with, each pair of rows tried, in the order of the rows (`later`: not known yet, no pair)."""
    physical, out = data.m.source(f.table), {}
    for p in f.pairs:
        table = data.answered(physical)
        met: dict[int, list[int]] = {r["__rid"]: [] for r in rows}
        where = qualify(p.where, "other")
        if data.timed(physical, p.where):          # the moments as the rows hold them (none of a clock of no known place), in a session of each zone among them: all must say the same
            columns = [c for c in own_columns(rows[0]) if c in columns_in(p.where)]
            held = [[str(r["__rid"]), *("CAST(NULL AS TIMESTAMPTZ)" if isinstance(r[c], Clock) and not moment(r[c]) else lit(r[c]) for c in columns)] for r in rows]
            table = f"(SELECT * FROM (VALUES {', '.join('(' + ', '.join(x) + ')' for x in held)}) v(__rid, {', '.join(columns)}))"
        said = []
        for zone in sorted({v.zone for r in rows for v in r.values() if moment(v)}) if data.timed(physical, p.where) else [None]:
            with session(data.con, zone):
                text = where if zone is None else apart(data.con, where, f"{table} this, {table} other")
                said.append(set(data.con.execute(f"SELECT this.__rid, other.__rid FROM {table} this, {table} other WHERE this.__rid <> other.__rid AND ({text})").fetchall()))
        if any(x != said[0] for x in said):
            raise NotImplementedError(f"{p.where}: reads the clocks of two zones")
        for own, other in said[0]:
            if other not in later:
                met[own].append(other)
        out[p.name] = {rid: sorted(others, key=lambda x: at[x]) for rid, others in met.items()}
    return out


def readings(data: Data, f: Fact, of: str, rows: list[dict], at: dict[int, tuple]) -> tuple[dict[int, int | None], set[int]]:
    """For a counter: rowid -> the row of the same key with the last reading before it, among the dated rows that have one (of one
    moment the smaller first); and the rows whose reading is below that one."""
    values = data.plain_column(data.m.source(f.table), f.table, qualify(of, f.table))
    date = f.order_by[0] if f.order_by else f.date
    earlier: dict[int, int | None] = {}
    below: set[int] = set()
    last: dict[Any, int] = {}
    read = [r for r in rows if along(f, r) is not None and r[date] is not None and values[r["__rid"]] is not None]
    for r in sorted(read, key=lambda r: (at[r["__rid"]], values[r["__rid"]])):
        rid, before = r["__rid"], last.get(along(f, r))
        earlier[rid] = before
        if before is not None and values[rid] < values[before]:
            below.add(rid)
        last[along(f, r)] = rid
    return earlier, below


def _numbered(data: Data, physical: str, facts: list[Fact], rows: list[dict], numbers: dict[str, dict[int, int]]) -> str:
    """The table the values beside a row are read from: with the rows' numbers as columns, which such a value may read too."""
    names = [n for f in facts for n, _ in f.row_number]
    if not names or not rows:
        return data.answered(physical) if not names else f"(SELECT *, {', '.join(f'CAST(NULL AS BIGINT) AS {n}' for n in names)} FROM {data.answered(physical)})"
    made = ", ".join(f"({r['__rid']}, {', '.join(str(numbers[n].get(r['__rid'], 'NULL')) for n in names)})" for r in rows)
    name = f"numbered_{physical}_{id(data)}"
    data.con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT t.*, {', '.join(f'CAST(a.{n} AS BIGINT) AS {n}' for n in names)} FROM {data.answered(physical)} t "
                     f"LEFT JOIN (VALUES {made}) a(rid, {', '.join(names)}) ON a.rid = t.__rid")
    return name


def _on(data: Data, table: str, alias: str, expr: str) -> dict[int, Any]:
    """rowid -> the value of the model's SQL on the rows of the table."""
    return dict(data.con.execute(f"SELECT {alias}.__rid, ({expr}) FROM {table} AS {alias}").fetchall())


def row_values(data: Data, physical: str, rows: list[dict]) -> str | None:
    """Adds to the table's rows the values its facts read of the rows beside them, and writes the table with them as columns
    into the connection, for the model's SQL to read: its name, None when no fact of the table has any."""
    facts = [f for f in data.m.facts.values() if f.of is None and data.m.source(f.table) == physical and f.row_values]
    if not facts:
        return None
    picked: dict[str, tuple[str, dict[int, int | None]]] = {}        # name -> (the SQL read there, rowid -> the row it is read on)
    sums: dict[str, str] = {}                                         # name -> SQL of the sum over the rows a row makes pairs with
    numbers: dict[str, dict[int, int]] = {}                          # name -> rowid -> the row's number among those of its key
    grew: dict[str, Counter] = {}
    order = {f.name: placed(data, f, rows) for f in facts}
    fitted = {f.name: fitting(data, f, rows) for f in facts}
    for f in facts:
        at = order[f.name]
        for c in f.counters:                # how much the reading grew since the row picked, and whether it is below that one's
            earlier, below = readings(data, f, c.of, rows, at)
            picked[c.name] = (c.of, earlier)
            numbers[c.fell] = {r["__rid"]: int(r["__rid"] in below) for r in rows}
            grew[c.name] = c
        date = f.order_by[0] if f.order_by else f.date
        fits = fitted[f.name]
        for n, keys in f.row_number:        # the dated rows of a key (that fit), counted from 1
            seen: dict[tuple, int] = {}
            for r in sorted((r for r in rows if r[date] is not None and all(r[k] is not None for k in keys) and (n not in fits or r["__rid"] in fits[n])), key=lambda r: at[r["__rid"]]):
                key = tuple(r[k] for k in keys)
                numbers.setdefault(n, {})[r["__rid"]] = seen[key] = seen.get(key, 0) + 1
            numbers.setdefault(n, {})
    beside = _numbered(data, physical, facts, rows, numbers)
    for f in facts:
        at = order[f.name]
        ends = [d for d in (data.day, data.mark(f.name)) if d is not None]          # the last day known: no row after it is there, nor before a row without a date, which stands last
        later = {r["__rid"] for r in rows if ends and f.date and r[f.date] is not None and as_date(r[f.date]) > min(ends)}
        made_pairs, date = paired(data, f, rows, at, later) if f.pairs else {}, f.order_by[0] if f.order_by else f.date
        for pair in f.pairs:
            met = made_pairs[pair.name]
            values = _on(data, data.answered(physical), f.table, qualify(pair.expr, f.table)) if pair.expr else {}
            dated = {r["__rid"] for r in rows if f.date and r[date] is not None}
            match pair.agg:
                case "count":
                    numbers[pair.name] = {rid: len(others) for rid, others in met.items()}
                case "sum":
                    listed = f"met_{pair.name}_{id(data)}"
                    data.con.execute(f"CREATE OR REPLACE TEMP TABLE {listed}(own BIGINT, other BIGINT)")
                    data.con.executemany(f"INSERT INTO {listed} VALUES (?, ?)", [(own, x) for own, others in met.items() for x in others] or [(-1, -1)])
                    sums[pair.name] = (f"(SELECT sum({qualify(pair.expr, 'o')}) FROM {listed} l JOIN {data.answered(physical)} o ON o.__rid = l.other WHERE l.own = t.__rid)")
                case "first" | "last":          # of the rows with a date
                    known = {rid: [x for x in others if x in dated] for rid, others in met.items()}
                    picked[pair.name] = (pair.expr, {rid: xs[0 if pair.agg == "first" else -1] if xs else None for rid, xs in known.items()})
                case "min" | "max":             # the row that holds it
                    least = min if pair.agg == "min" else max
                    picked[pair.name] = (pair.expr, {rid: least(xs, key=lambda x, values=values: values[x].utc if moment(values[x]) else values[x]) if (xs := [x for x in others if values[x] is not None]) else None for rid, others in met.items()})
        if not f.neighbours:
            continue
        fits = fitted[f.name]
        groups: dict[Any, list[int]] = {}
        for r in sorted(rows, key=lambda r: at[r["__rid"]]):
            if along(f, r) is not None:
                groups.setdefault(along(f, r), []).append(r["__rid"])
        for names, step in ((f.previous, -1), (f.next, 1)):
            for n, sql in names:
                values = _on(data, beside, f.table, qualify(sql, f.table)) if n in f.skips_empty else None     # past the rows without a value
                counts = {x for g in groups.values() for x in g if (values is None or values[x] is not None) and (n not in fits or x in fits[n])
                          and x not in later}
                picked[n] = (sql, {rid: next((x for x in (g[k + 1:] if step > 0 else g[:k][::-1]) if x in counts), None)
                                   for g in groups.values() for k, rid in enumerate(g)})
    name, table = f"near_{physical}_{id(data)}", data.answered(physical)
    columns = [*(on for _, on in picked.values()), *numbers.values()]
    made = ", ".join(f"({r['__rid']}, {', '.join('NULL' if c.get(r['__rid']) is None else str(c[r['__rid']]) for c in columns)})" for r in rows)
    slots = [f"i{k}" for k in range(len(columns))]
    source = (f"(SELECT CAST(a.rid AS BIGINT) AS rid, {', '.join(f'CAST(a.{i} AS BIGINT) AS {i}' for i in slots)} FROM (VALUES {made}) a(rid, {', '.join(slots)}))" if rows
              else f"(SELECT 0 AS rid, {', '.join(f'0 AS {i}' for i in slots)} WHERE FALSE)")
    slot = {n: f"v.i{k}" for k, n in enumerate([*picked, *numbers])}

    def read(n: str, before: str) -> str:
        """The value picked, or for a counter what the row's own reading is above it: by its `reset` where it is below."""
        if (c := grew.get(n)) is None:
            return before
        own = qualify(c.of, "t")
        return f"CASE WHEN {slot[c.fell]} = 1 THEN {f'({own})' if c.reset == 'restart' else 'NULL'} ELSE ({own}) - ({before}) END"
    values = [f"CASE WHEN v.i{k} IS NOT NULL THEN ({read(n, qualify(sql, f'p{k}'))}) END AS {n}" for k, (n, (sql, _)) in enumerate(picked.items())]
    values += [f"v.i{len(picked) + k} AS {n}" for k, n in enumerate(numbers)]
    values += [f"{sql} AS {n}" for n, sql in sums.items()]
    joins = " ".join(f"LEFT JOIN {beside} p{k} ON p{k}.__rid = v.i{k}" for k in range(len(picked)))
    with session(data.con, data.zone_read(physical)):
        data.con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT t.*, {', '.join(values)} FROM {table} t LEFT JOIN {source} v ON v.rid = t.__rid {joins}")
    names = [*picked, *numbers, *sums]
    got = {rid: dict(zip(names, vs, strict=True)) for rid, *vs in data.con.execute(f"SELECT __rid, {', '.join(names)} FROM {name}").fetchall()}
    for n, (sql, on) in picked.items():         # the clock of the row picked, with its instant
        if data.timed(physical, sql):
            there = data.plain_column(physical, facts[0].table, sql)
            for rid, values_of in got.items():
                values_of[n] = None if on.get(rid) is None else there[on[rid]]
    for r in rows:
        r.update(got[r["__rid"]])
    return name
