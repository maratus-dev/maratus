"""Each query read as a control of the draft (docs/design/drafts.md, "Controls"): the request that asks the drafted model
for the query's numbers (its measures, grouping, period, slices, having, sort, limit and calculations over the rows),
next to the query itself, its columns put in the request's order."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from ..calcs_along import dated, series
from ..model import Calendar
from ..model.calendars import PLAIN
from ..request_keys import Key
from . import lives
from .answer import OUT, WIN, Calc, Window
from .exprs import Agg
from .names import ident
from .parse import PLACE, Out, Query, filters_of

if TYPE_CHECKING:
    from .mine import _Miner


FLOATS = (exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL, exp.DataType.Type.BIGDECIMAL)


@dataclass(frozen=True, slots=True)
class Control:
    name: str
    query: Query
    request: dict[str, Any]
    sql: str
    notes: tuple[str, ...]
    measures: tuple[str, ...]        # the model's measures it checks


class NoControl(ValueError):
    pass


def controls(m: _Miner) -> None:
    width = len(str(max((q.entry.n for q in m.qs), default=1)))
    for q in sorted(m.qs, key=lambda q: q.entry.n):
        try:
            m.plan.controls.append(_control(m, q, width))
        except NoControl as e:
            m.plan.notes.append(f"query {q.entry.n}: no control: {e}")


def by_names(m: _Miner, q: Query) -> list[str]:
    """The request's `by` of a query: a calendar grain of its fact's date, or the dimension of each grouping item."""
    out = []
    for k in sorted(q.keys, key=lambda k: k.position):
        if (g := lives.cohort(m, q, k)) is not None:
            out.append(f"cohort_{g}")
        else:
            out.append(k.grain if m._calendar(q, k.grain, k.table, k.column) and k.grain else m.plan.dims[(k.table, k.expr)].name)
    return out


def _keys(by: list[str], cal: Calendar) -> list[Key]:
    """The keys of a request's `by` by name: a calendar period, a cohort's, or a dimension."""
    return [Key(b, "date", g) if (g := cal.unit(b)) is not None else Key(b, "cohort", c) if b.startswith("cohort_") and (c := cal.unit(b[7:])) is not None
            else Key(b, "dimension") for b in by]


def along(by: list[str], cal: Calendar = PLAIN) -> int | None:
    """The index in `by` of the key the request's calculations go along (calcs_along.py): the finest calendar grain, else cohort key; None without one,
    and with two that cut each other."""
    at = dated(_keys(by, cal), cal)
    return at[0] if len(at) == 1 else None


def restart(by: list[str], at: int, within: set[int], cal: Calendar = PLAIN) -> str | None:
    """The keys a request's calculation along `at` names to restart as a window partitioned by `within` does: none (an empty text) where it restarts
    on every key but the labels of `at`, all of them (`, year, channel`) where it restarts on a label too; None where no request's does."""
    lines = set(series(_keys(by, cal), at, cal))
    if within == lines:
        return ""
    return "".join(f", {by[i]}" for i in sorted(within)) if lines < within and at not in within else None


def fits(m: _Miner, q: Query) -> str | None:
    """Why a window function of the query has no calculation of the request that computes the same, None when each has."""
    if not q.calcs:
        return None
    by = [f"cohort_{g}" if (g := lives.cohort(m, q, k)) else k.grain if m._calendar(q, k.grain, k.table, k.column) and k.grain else (k.alias or k.expr)
          for k in sorted(q.keys, key=lambda k: k.position)]
    positions = [k.position for k in sorted(q.keys, key=lambda k: k.position)]
    at = along(by)
    for c in q.calcs:
        for w in c.windows:
            within = {positions.index(p) for p in w.within}
            if w.kind in ("running", "previous", "next", "first"):
                if at is None:
                    return f"{w.kind}: the query's window goes along {by[positions.index(w.along)] if w.along is not None else 'nothing'}, not a date"
                if w.along is None or positions.index(w.along) != at or restart(by, at, within) is None:
                    return (f"a {w.kind} window ordered by other than the date of the query ({by[at]}) or not restarting on each of its other "
                            f"grouping columns: the request's {w.kind} goes along {by[at]}, restarting on every other key")
            elif w.kind == "moving" and (why := _moving(m, q, w, by, positions)) is not None:
                return why
    return None


STEP = {"day": "1 DAY", "week": "7 DAY", "month": "1 MONTH", "quarter": "3 MONTH", "year": "1 YEAR"}


def _moving(m: _Miner, q: Query, w: Window, by: list[str], positions: list[int]) -> str | None:
    """Why a moving frame is not the model's window over the last n periods (`@last(n, unit)`), None when it is: it goes
    along the date key of the query restarting on its other keys, reads no period before the query's (the model's
    window does), and a frame of rows holds n periods only where no period is missing between the rows (counted in
    the data)."""
    at = along(by)
    if at is None or by[at] not in STEP or w.along is None or positions.index(w.along) != at:
        return "a moving frame ordered by other than a calendar key of the fact's date (the model's window over dates, @last, goes along one)"
    if restart(by, at, {positions.index(p) for p in w.within}) != "":
        return "a moving frame not restarting on each of the query's other grouping columns: the model's window is read in each row's own group"
    if w.frame == "range" and by[at] != "day":
        return f"a frame of days over the rows of {by[at]}s: the model's window counts the key's own periods"
    if any(c.bound is not None and c.bound.col.table == q.fact and c.bound.col.name == m._date(q) and c.bound.lo is not None for c in q.conds):
        return (f"a moving frame in a query that starts its period on a day: the frame reads no row before it, the model's window over the "
                f"last {w.steps} {by[at]}s reads the days before the period")
    if w.frame == "rows" and (missing := _gaps(m, q, w, by[at])):
        return (f"a moving frame of {w.steps} rows over {by[at]}s, and {missing} row{'s' if missing > 1 else ''} of the query come{'' if missing > 1 else 's'} "
                f"after a {by[at]} without rows: rows are not {by[at]}s there (the model's window counts {by[at]}s; RANGE BETWEEN INTERVAL n DAY "
                f"PRECEDING says days)")
    if _counted(q) is None:
        return (f"a moving frame in a query without count(*): the model's window has a row for every {by[at]} whose window holds rows, the query only for "
                f"those with rows of their own, which count(*) would tell apart")
    return None


def _counted(q: Query) -> Out | None:
    """The query's count of its rows: above 0 in the rows a moving frame gives, and in no other row the model's window has."""
    return next((o for o in q.outs if o.formula == f"{PLACE}0" and not any(o.lives) and o.aggs == (Agg(q.fact, "count", None, None),)), None)


def _gaps(m: _Miner, q: Query, w: Window, grain: str) -> int:
    """The rows of the query whose period does not follow the period of the row before (in its group)."""
    import sqlglot
    text = sqlglot.transpile(q.entry.text.strip().rstrip(";").strip(), read=m.dialect, write="duckdb")[0]
    names = [f"c{i + 1}" for i in range(q.width)]
    d = f"CAST(q.c{w.along + 1 if w.along is not None else 1} AS DATE)"
    part = f"PARTITION BY {', '.join(f'q.c{p + 1}' for p in w.within)} " if w.within else ""
    sql = (f"SELECT count(*) FROM (SELECT {d} AS d, lag({d}) OVER ({part}ORDER BY {d}) AS p FROM ({text}) AS q({', '.join(names)})) AS g "
           f"WHERE p IS NOT NULL AND d <> CAST(p + INTERVAL {STEP[grain]} AS DATE)")
    return int(m.db.con.execute(sql).fetchone()[0])


def _control(m: _Miner, q: Query, width: int) -> Control:
    notes: list[str] = list(q.notes)
    by = by_names(m, q)
    if len(set(by)) != len(by):
        raise NoControl("two columns of the same key")
    request: dict[str, Any] = {}
    defs = {o.position: m.definition(q, o.position) for o in q.outs}
    filters: dict[str, Any] = {}
    extra: list[str] = []
    for c in q.conds:
        if m._is_period(q, c):
            continue
        fs = filters_of(c)
        if all(c.sql in d.rules for d in defs.values()):
            continue                          # part of every measure's definition already
        if fs and not any(m.dim_of(f[0]).name in filters for f in fs) and len({f[0] for f in fs}) == len(fs):
            filters.update({m.dim_of(f[0]).name: f[1] for f in fs})
        elif c.sql in m.plan.mods:
            extra.append(m.plan.mods[c.sql].name)
        else:
            raise NoControl(f"the condition {c.sql} has no modifier")

    def ref(position: int) -> str:
        d = defs[position]
        return d.name + "".join(f"@{x}" for x in extra if x not in {m.plan.mods[r].name for r in d.rules})
    positions = [k.position for k in sorted(q.keys, key=lambda k: k.position)]
    items: list[Out | Calc] = sorted([*(o for o in q.outs if o.shown), *q.calcs], key=lambda x: x.position)
    measures: list[str] = []
    formulas: dict[str, str] = {}
    names: dict[int, str] = {}
    for item in items:
        if isinstance(item, Out):
            names[item.position] = ref(item.position)
        else:
            name = _formula_name(m, item, set(formulas))
            formulas[name] = _formula(item, ref, by, positions)
            names[item.position] = name
        measures.append(names[item.position])
    request["measures"] = measures
    if formulas:
        request["formulas"] = formulas
    if by:
        request["by"] = by
    joins = {(j.edge.many, j.edge.one): j for j in m.plan.joins}
    for e in q.edges:
        j = joins.get((e.many, e.one))
        if not e.left and j is not None and j.orphans:
            notes.append(f"its inner join of {e.one.table} leaves out the rows that reach a row of {e.many.table} without one ({j.orphans:,} "
                         f"such row{'s' if j.orphans > 1 else ''} of {e.many.table}, by {e.many.name}); the engine keeps them, in the empty "
                         f"group of the dimensions of {e.one.table}")
    period = _period(m, q, notes)
    if period is not None:
        request["period"] = period
    request.update(_cohort(m, q, notes))
    if filters:
        request["filters"] = filters
    if q.having:
        request["having"] = {ref(h.out): h.cond for h in q.having}
    if any(w.kind == "moving" for c in q.calcs for w in c.windows) and (counted := _counted(q)) is not None:
        request["having"] = {ref(counted.position): {"gt": 0}}
    sort: dict[str, str] = {}
    for pos, way in q.sort:
        sort.setdefault(by[positions.index(pos)] if pos in positions else names[pos], way)      # two columns of one measure: the second decides nothing
    if sort:
        pairs = [[target, way] for target, way in sort.items()]
        request["sort"] = pairs[0] if len(pairs) == 1 else pairs
    if q.limit is not None:
        request["limit"] = q.limit
    request["fill"] = False
    used = [defs[o.position] for o in sorted(q.outs, key=lambda o: o.position)]
    shown = [defs[o.position] for o in sorted(q.outs, key=lambda o: o.position) if o.shown] or used
    name = f"q{q.entry.n:0{width}d}_" + "_".join(dict.fromkeys(d.alias for d in shown))
    return Control(ident(name, "q")[:60].strip("_"), q, request, _sql(m, q), tuple(notes), tuple(dict.fromkeys(d.name for d in used)))


def _formula_name(m: _Miner, c: Calc, taken: set[str]) -> str:
    """A name for a calculation in the request's formulas: its alias, if the model has no such name."""
    base = ident(c.alias, "calc") if c.alias else f"column_{c.position + 1}"
    for wish in (base, f"{base}_calc"):
        if m.names.free(wish) and wish not in taken:
            return wish
    i = 2
    while not m.names.free(f"{base}_calc_{i}") or f"{base}_calc_{i}" in taken:
        i += 1
    return f"{base}_calc_{i}"


def _formula(c: Calc, ref: Any, by: list[str], positions: list[int]) -> str:
    """The calculation as a formula of the request: each window as the request's calculation, each measure item as its
    reference; a cast to a floating type dropped (the request computes in floating point)."""
    def window(w: Window) -> str:
        x = ref(w.out)
        keys = [by[positions.index(p)] for p in w.within]
        match w.kind:
            case "running" | "first" | "previous" | "next":
                at = along(by)
                named = restart(by, at, {by.index(k) for k in keys}) if at is not None else None
                return f"{w.kind}({x}{'' if w.steps == 1 or w.kind in ('running', 'first') else f', {w.steps}'}{named or ''})"
            case "rank":
                places = dated(_keys(by, PLAIN), PLAIN)
                lines = set(range(len(by))) - set(places) - {i for a in places for i in range(len(by)) if i not in series(_keys(by, PLAIN), a, PLAIN)}
                plain = [by[a] for a in places] if lines else []        # what rank(x) ranks within
                return f"rank({x})" if keys == plain else f"rank({x}, {', '.join(keys) or 'all'})"
            case "total":
                return f"{x}@total" if not keys else f"{x}@by({', '.join(keys)})"
            case "moving":
                return f"{x}@last({w.steps}, {by[positions.index(w.along)] if w.along is not None else 'day'})"
    tree: exp.Expr = exp.maybe_parse(c.formula, dialect="duckdb")

    def plain(node: exp.Expr) -> exp.Expr:
        if isinstance(node, (exp.Cast, exp.TryCast)) and node.to.this in FLOATS and isinstance(node.this, exp.Expr):
            return node.this
        return node
    text = tree.transform(plain).sql(dialect="duckdb")
    text = re.sub(rf"{WIN}(\d+)", lambda g: window(c.windows[int(g[1])]), text)
    return re.sub(rf"{OUT}(\d+)", lambda g: str(ref(int(g[1]))), text)


def _period(m: _Miner, q: Query, notes: list[str]) -> list[str] | None:
    lo: dt.date | None = None
    hi: dt.date | None = None
    for c in q.conds:
        if c.bound is not None and c.bound.col.table == q.fact and c.bound.col.name == m._date(q):
            lo = c.bound.lo if lo is None or (c.bound.lo is not None and c.bound.lo > lo) else lo
            hi = c.bound.hi if hi is None or (c.bound.hi is not None and c.bound.hi < hi) else hi
    if lo is None and hi is None:
        return None
    first, last = m.db.days(q.fact, m._date(q))
    if lo is None or hi is None:
        notes.append(f"the query's period has no {'start' if lo is None else 'end'}: the control's is the data's "
                     f"{'first' if lo is None else 'last'} day, and differs once rows come {'before' if lo is None else 'after'} it")
    lo, hi = lo or first, hi or last
    if lo is None or hi is None:
        raise NoControl("the fact has no rows to bound its period by")
    return [lo.isoformat(), hi.isoformat()]


def _cohort(m: _Miner, q: Query, notes: list[str]) -> dict[str, Any]:
    """A query with a life window: its bounds of the anchor as the request's `cohort`, its anchor when it is another one
    than the entity's, and `as_of` the day the youngest cohort of the data has lived every window of the query (the query
    counts every cohort, the young ones on what they have lived; the model counts a cohort once it has lived the window)."""
    x = lives.life(q)
    if x is None:
        return {}
    out: dict[str, Any] = {}
    lo: dt.date | None = None
    hi: dt.date | None = None
    for c in q.conds:
        if c.bound is not None and c.bound.col == x.anchor:
            lo = c.bound.lo if lo is None or (c.bound.lo is not None and c.bound.lo > lo) else lo
            hi = c.bound.hi if hi is None or (c.bound.hi is not None and c.bound.hi < hi) else hi
    e = m.plan.entity or {}
    first, last = m.db.days(e.get("table", x.anchor.table), x.anchor.name)
    if lo is not None or hi is not None:
        if lo is None or hi is None:
            notes.append(f"the query's cohorts have no {'first' if lo is None else 'last'} day: the control's is the data's")
        lo, hi = lo or first, hi or last
        if lo is not None and hi is not None:
            out["cohort"] = [lo.isoformat(), hi.isoformat()]
    if (name := lives.anchor_of(m, x.anchor.name)) is not None:
        out["anchor"] = name
    days = max((y.hi for o in q.outs for y in o.lives if y is not None and y.hi is not None), default=0)
    _, data_last = m.db.days(q.fact, m._date(q))
    youngest = hi or last
    ends = [d for d in (youngest + dt.timedelta(days=days) if youngest is not None else None, data_last) if d is not None]
    if ends:
        out["as_of"] = max(ends).isoformat()
        notes.append(f"read as of {out['as_of']}, the day its youngest cohort has lived {days + 1} days: the query counts the young cohorts on "
                     f"the days they have lived, the model counts a cohort once it has lived its window (empty before)")
    return out


def _sql(m: _Miner, q: Query) -> str:
    """The query as sqlglot read it, written back in DuckDB's SQL (a log's text is never run as it stands), its columns
    put in the request's order: the keys, the measures; a calendar key cast to a DATE, as the engine answers it."""
    import sqlglot
    text = sqlglot.transpile(q.entry.text.strip().rstrip(";").strip(), read=m.dialect, write="duckdb", pretty=True)[0]
    names = [f"c{i + 1}" for i in range(q.width)]
    cols = []
    for k in sorted(q.keys, key=lambda k: k.position):
        c = f"q.{names[k.position]}"
        cols.append(f"CAST({c} AS DATE)" if m._calendar(q, k.grain, k.table, k.column) or lives.cohort(m, q, k) else c)
    items: list[Out | Calc] = [*(o for o in q.outs if o.shown), *q.calcs]
    cols += [f"q.{names[x.position]}" for x in sorted(items, key=lambda x: x.position)]
    return f"SELECT {', '.join(cols)}\nFROM (\n{text}\n) AS q({', '.join(names)})"

