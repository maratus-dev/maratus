"""The contracts of the data a model assumes: a key is unique (a fact's rows are not repeated, a join does not fan out),
a reference finds its row (or the row is in the empty group), no row is dated in the future. Each one counts what
breaks it in plain SQL over the tables; when it is broken, the engine counts the part of each measure's cells due to
it over just the rows it touches (the fact's table read as a subquery of those rows)."""
from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

from ..allowed import _lit
from ..model import Fact, Hop, Model
from ..model.private import is_private
from .report import Cell, Contract, Planned
from .source import ROWS, Run, adds, unaffected_note


def joined(model: Model) -> set[str]:
    """The tables something joins to by their key (the entity's table, a table on a fact's way to a dimension)."""
    out = {model.source(h.to) for routes in model.routes.values() for hops in routes.values() for h in hops}
    return out | ({model.entity.table} if model.entity else set())


def keyed(model: Model) -> dict[tuple[str, str], str]:
    """(physical table, key) -> the model table its contract is named by: the first with that key (a role shares its
    table's contract), bridges left out (several rows per key by design)."""
    out: dict[tuple[str, str], str] = {}
    for t, key in [*model.tables.items(), *([(model.entity.table, model.entity.key)] if model.entity else [])]:
        if key and t not in model.bridges:
            out.setdefault((model.source(t), key), t)
    return out


def key_name(model: Model, table: str) -> str | None:
    """The name of the contract of the model table's key (a role's: its table's)."""
    key = model.tables.get(table) or (model.entity.key if model.entity and table == model.entity.table else None)
    t = keyed(model).get((model.source(table), key)) if key else None
    return f"key of {t} is unique" if t else None


def repeats(run: Run, table: str) -> bool:
    """Whether some key of the model table has several rows (the whole table; a role's: its table's)."""
    m = run.src.model
    key = m.tables.get(table) or (m.entity.key if m.entity and table == m.entity.table else None)
    if not key or table in m.bridges:
        return False
    return bool(run.src.sql(f"SELECT count(*) FROM (SELECT __r.{key} FROM {run.src.rel(table)} AS __r WHERE __r.{key} IS NOT NULL "
                            f"GROUP BY __r.{key} HAVING count(*) > 1) AS x")[0][0])


def key_checks(run: Run) -> list[Planned]:
    return [Planned((f"key of {t} is unique",), "key", partial(_key, run, t, key, f"key of {t} is unique")) for (_, key), t in keyed(run.src.model).items()]


def _key(run: Run, t: str, key: str, name: str) -> list[Contract]:
    src, m = run.src, run.src.model
    start = time.perf_counter()
    on = [f for f in m.facts.values() if f.table == m.source(t) and not f.of]
    facts = [f for f in on if not f.interval]                # rows dated by a day: their cells are days
    dated = facts[0] if facts and len(facts) == len(on) and m.source(t) not in joined(m) else None    # read in the days checked
    bound = f" AND {run.bound.where(dated)}" if dated else ""
    rel = src.rel(t)
    total = int(src.sql(f"SELECT count(*) FROM {rel} AS {ROWS} WHERE 1 = 1{bound}")[0][0] or 0)
    groups = f"FROM {rel} AS {ROWS} WHERE {ROWS}.{key} IS NOT NULL{bound} GROUP BY {ROWS}.{key} HAVING count(*) > 1"
    keys, held = src.sql(f"SELECT count(*), sum(x.n) FROM (SELECT count(*) AS n {groups}) AS x")[0]
    keys, extra = int(keys or 0), int(held or 0) - int(keys or 0)
    numbers = {"rows": total, "keys repeated": keys, "extra rows": extra}
    if not keys:
        return [Contract(name, "key", "pass", time.perf_counter() - start, numbers)]
    day = f", min(CAST({facts[0].start(ROWS)} AS DATE)) AS d" if facts else ""
    top = src.sql(f"SELECT {ROWS}.{key} AS k, count(*) AS n{day} {groups} ORDER BY n DESC, k LIMIT {run.shown}")
    rows = tuple({**({} if is_private(m, t, key) else {key: r[0]}), "copies": int(r[1]), **({"first day": r[2]} if facts else {})} for r in top)
    cells: list[Cell] = []
    diagnosis = []
    notes = []
    once = m.repeats.get(t)                 # the engine reads the table one row per key (one_row.py): nothing is counted twice
    if facts and once is not None and once.entity:
        diagnosis.append(f"{keys:,} {'key' if keys == 1 else 'keys'} of {t} {'repeats' if keys == 1 else 'repeat'} ({extra:,} {'row' if extra == 1 else 'rows'} too many): "
                         f"the measures of {', '.join(f.name for f in on)} count each {key} once, a value on which its rows differ is empty")
    elif facts:
        diagnosis.append(f"{keys:,} {'key' if keys == 1 else 'keys'} of {t} {'repeats' if keys == 1 else 'repeat'} ({extra:,} {'row' if extra == 1 else 'rows'} too many): "
                         f"every measure of {', '.join(f.name for f in on)} counts such a row once per copy")
        for f in [f for f in m.facts.values() if f.table == m.source(t) and not f.interval]:
            cells += by_day(run, f, src.copies(facts[0], key), "counted again", lambda value, part: None if value is None or part is None else value - part)
        if note := unaffected_note(m, facts[0], set(run.measures) if run.measures is not None else None):
            notes.append(note)
    if m.source(t) in joined(m) and once is not None:
        diagnosis.append(f"{keys:,} {'key' if keys == 1 else 'keys'} of {t} {'has' if keys == 1 else 'have'} several rows: a row of a fact that joins one is counted "
                         f"once, with the values every row of the key has; a value on which they differ is empty")
    elif m.source(t) in joined(m):
        diagnosis.append(f"{keys:,} {'key' if keys == 1 else 'keys'} of {t} {'has' if keys == 1 else 'have'} several rows: a row of a fact that joins one is counted "
                         f"once per copy in an answer by a dimension on {t} or on a table reached through it")
        for f, hops, dim in _fanouts(m, t):
            found = fanout(run, f, hops, dim)
            cells += found.cells
            diagnosis += [f"{name} by {dim}: the rows of {f.name} through a repeated key of {hops[-1].to} count {_fmt(n)} more than once"
                          for name, n in found.extra.items() if n]
    return [Contract(name, "key", "fail", time.perf_counter() - start, numbers, tuple(cells), rows, tuple(diagnosis), notes=tuple(notes))]


def _fanouts(m: Model, t: str) -> list[tuple[Fact, tuple[Hop, ...], str]]:
    """(fact, its way to a role of the table, a dimension on that role) for every fact that reaches the table by its key,
    not through a bridge (a bridge has several rows per value by design)."""
    out = []
    for f in m.facts.values():
        for role, hops in m.routes.get(f.name, {}).items():
            if hops and m.source(role) == m.source(t) and not any(h.to in m.bridges for h in hops):
                out += [(f, hops, d.name) for d in m.dimensions.values() if d.table == role and not d.measure and not d.state and not d.of_facts]
    return out


@dataclass(frozen=True, slots=True)
class Fanout:
    """What a repeated key does to a breakdown by a dimension: the cells it changes, how much more than once each
    measure counts the rows through it in all, and each measure's groups added up."""
    cells: tuple[Cell, ...]
    extra: dict[str, float]
    groups: dict[str, float]


def fanout(run: Run, f: Fact, hops: Sequence[Hop], dim: str, measures: Sequence[str] | None = None) -> Fanout:
    """The part of each measure's cells by the dimension read through a repeated key of the last hop's table: the fact's
    rows that reach one, counted by the dimension (once per copy) and without it (once)."""
    m = run.src.model
    ms = [x for x in (measures or [x.name for x in m.measures.values() if x.fact == f.name and run.chosen(x.name)]) if adds(m, m.measures[x], f, states=True)]
    key = (f.name, tuple(hops), dim, tuple(ms))
    if key not in run.memo:
        run.memo[key] = _fanout(run, f, hops, dim, ms) if ms else Fanout((), {}, {})
    found: Fanout = run.memo[key]
    return found


def _fanout(run: Run, f: Fact, hops: Sequence[Hop], dim: str, ms: list[str]) -> Fanout:
    tables = run.src.subset(f, run.src.reaching(hops, run.src.repeated(hops[-1])))
    q = {"measures": ms, **run.bound.request(), "min_group": False}
    parts = {r[0]: r[1:] for r in run.src.ask({**q, "by": [dim], "fill": False}, tables=tables)}
    once = run.src.ask(q, tables=tables)
    values = {r[0]: r[1:] for r in run.src.ask({**q, "by": [dim], "fill": False})}
    cells = tuple(Cell(name, {dim: g}, values.get(g, [None] * len(ms))[j], p[j], f"read through a repeated key of {hops[-1].to}")
                  for j, name in enumerate(ms) for g, p in parts.items() if p[j] not in (None, 0))
    extra = {name: sum(_num(p[j]) for p in parts.values()) - _num(once[0][j] if once else 0) for j, name in enumerate(ms)}
    return Fanout(cells, extra, {name: sum(_num(v[j]) for v in values.values()) for j, name in enumerate(ms)})


def by_day(run: Run, f: Fact, tables: dict[str, str], cause: str, expected: Callable[[Any, Any], Any]) -> list[Cell]:
    """The cells by day of the fact's measures that add up, read over the rows in `tables`: the part of each, the value
    over all rows, and `expected(value, part)`."""
    m = run.src.model
    ms = [x.name for x in m.measures.values() if x.fact == f.name and run.chosen(x.name) and adds(m, x, f)]
    if not ms:
        return []
    q = {"measures": ms, "by": ["day"], **run.bound.request(), "fill": False, "min_group": False}
    parts = [r for r in run.src.ask(q, tables=tables) if run.bound.holds(r[0])]
    if not parts:
        return []
    values = {r[0]: r[1:] for r in run.src.ask(q)}
    return [Cell(name, {"day": r[0]}, (v := values.get(r[0], [None] * len(ms))[j]), r[1 + j], cause, expected(v, r[1 + j]))
            for r in parts for j, name in enumerate(ms) if r[1 + j] not in (None, 0)]


def reference_checks(run: Run) -> list[Planned]:
    m = run.src.model
    out = []
    for f in [f for f in m.facts.values() if not f.of]:
        targets = [(r, hops) for r, hops in m.routes.get(f.name, {}).items()
                   if hops and m.tables.get(r) and r not in m.bridges and not any(h.to in m.bridges for h in hops)]
        if targets:
            out.append(Planned(tuple(f"rows of {f.name} find {r}" for r, _ in targets), "references", partial(_references, run, f, targets)))
    return out


def _references(run: Run, f: Fact, targets: list[tuple[str, tuple[Hop, ...]]]) -> list[Contract]:
    src = run.src
    start = time.perf_counter()
    flags = ", ".join(f"CASE WHEN {src.missing(hops)} THEN 1 ELSE 0 END AS o{i}" for i, (_, hops) in enumerate(targets))
    sums = ", ".join(f"sum(x.o{i})" for i in range(len(targets)))
    total, *missing = src.sql(f"SELECT count(*), {sums} FROM (SELECT {flags} FROM {src.rel(f.table)} AS {ROWS} WHERE {run.bound.where(f)}) AS x")[0]
    shared = (time.perf_counter() - start) / len(targets)
    out = []
    for (r, hops), n in zip(targets, missing):
        n, total = int(n or 0), int(total or 0)
        name = f"rows of {f.name} find {r}"
        numbers: dict[str, Any] = {"rows": total, "without a row": n}
        if not n:
            out.append(Contract(name, "references", "pass", shared, numbers))
            continue
        t = time.perf_counter()
        numbers["share"] = round(n / total, 6) if total else None
        rows = _missing_rows(run, f, hops)
        cells = by_day(run, f, src.subset(f, src.missing(hops)), f"in the empty group of {r}", lambda value, part: None) if not f.interval else []
        dims = [d.name for d in src.model.dimensions.values() if d.table == r and not d.measure and not d.state and not d.of_facts]
        said = (f"{n:,} {'row' if n == 1 else 'rows'} of {f.name} ({_share(n, total)}) {'has' if n == 1 else 'have'} a {hops[-1].column} with no row in {r}"
                + (" (through " + " -> ".join(h.to for h in hops[:-1]) + ")" if len(hops) > 1 else "")
                + f": they form the empty group of {', '.join(dims) if dims else 'the dimensions on ' + r}")
        match src.model.orphans.get(r, "warn"):      # what the model says of rows pointing to no row of the table
            case "fail":
                said += f" (the model says they must not happen: {r}'s orphans: fail)"
                out.append(Contract(name, "references", "fail", shared + time.perf_counter() - t, numbers, tuple(cells), rows, (said,)))
            case "accept":
                out.append(Contract(name, "references", "pass", shared + time.perf_counter() - t, numbers, tuple(cells), rows, (said,),
                                    notes=(f"the model accepts them ({r}'s orphans: accept)",)))
            case "warn":
                out.append(Contract(name, "references", "warn", shared + time.perf_counter() - t, numbers, tuple(cells), rows, (said,)))
    return out


def _missing_rows(run: Run, f: Fact, hops: tuple[Hop, ...]) -> tuple[dict[str, Any], ...]:
    """The values that find no row, the most frequent first: with the fact's rows (a direct join), or with the rows of
    the table before (a table further on the way)."""
    src, last = run.src, hops[-1]
    if len(hops) == 1:
        found = src.sql(f"SELECT {ROWS}.{last.column} AS v, count(*) AS n FROM {src.rel(f.table)} AS {ROWS} WHERE {src.missing(hops)} "
                        f"AND {run.bound.where(f)} GROUP BY {ROWS}.{last.column} ORDER BY n DESC, v LIMIT {run.shown}")
        hidden = is_private(src.model, f.table, last.column)
        return tuple({**({} if hidden else {last.column: v}), "rows": int(n)} for v, n in found)
    before = hops[-2]
    found = src.sql(f"SELECT __b.{last.column} AS v, count(*) AS n FROM {src.rel(before.to)} AS __b WHERE __b.{last.column} IS NOT NULL "
                    f"AND __b.{last.column} NOT IN (SELECT __k.{last.key} FROM {src.rel(last.to)} AS __k WHERE __k.{last.key} IS NOT NULL) "
                    f"GROUP BY __b.{last.column} ORDER BY n DESC, v LIMIT {run.shown}")
    hidden = is_private(src.model, before.to, last.column)
    return tuple({**({} if hidden else {f"{before.to}.{last.column}": v}), f"rows of {before.to}": int(n)} for v, n in found)


def future_checks(run: Run) -> list[Planned]:
    return [Planned((f"no rows of {f.name} in the future",), "future", partial(_future, run, f))
            for f in run.src.model.facts.values() if not f.of and not f.interval and f.date]     # a fact without a date: no day


def _future(run: Run, f: Fact) -> list[Contract]:
    src = run.src
    start = time.perf_counter()
    days = f"(SELECT CAST({f.start(ROWS)} AS DATE) AS d FROM {src.rel(f.table)} AS {ROWS}) AS x WHERE x.d > {_lit(run.today)}"
    n, last = src.sql(f"SELECT count(*), max(x.d) FROM {days}")[0]
    numbers: dict[str, Any] = {"today": run.today, "rows after it": int(n or 0)}
    name = f"no rows of {f.name} in the future"
    if not n:
        return [Contract(name, "future", "pass", time.perf_counter() - start, numbers)]
    numbers["last day"] = last
    rows = tuple({"day": d, "rows": int(k)} for d, k in src.sql(f"SELECT x.d, count(*) AS n FROM {days} GROUP BY x.d ORDER BY x.d LIMIT {run.shown}"))
    said = (f"{int(n):,} {'row' if n == 1 else 'rows'} of {f.name} {'is' if n == 1 else 'are'} dated after today ({run.today}), the last on {last}: a date written wrong (a year, a "
            f"zone), or rows of a plan; an answer reads them once its days come")
    return [Contract(name, "future", "warn", time.perf_counter() - start, numbers, (), rows, (said,))]


def _share(n: int, total: int) -> str:
    """n of total as a percentage with two significant digits (0.02 %, not 0.0 %)."""
    return f"{100 * n / total:.2g} %" if total else "all"


def _num(v: Any) -> float:
    return 0.0 if v is None else float(v)


def _fmt(v: float) -> str:
    return f"{v:.10g}"
