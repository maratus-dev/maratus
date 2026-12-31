"""Rows of a fact with a `grain` that nothing in the model tells apart: a second statement of one account and month (loaded twice, or a correction kept
beside what it corrects) doubles every sum of it, and no answer can show it. The model does not say what a row of the period is one of, so
`check` counts the rows that agree on all the model names of them: the entity, the keys of the joins, the dimensions on the fact's own table and
the columns its measures' conditions read."""
from __future__ import annotations

from collections.abc import Callable

from .dialect import DuckDB
from .formula import columns_in, qualify
from .model import Fact, Model
from .sqltree import duckdb_text


def told_apart(model: Model, f: Fact) -> list[tuple[str, str]]:
    """(name, SQL over the fact's table) of what the model tells the rows of one period of the fact apart by."""
    of = [m for m in model.measures.values() if m.base and m.fact and (m.fact == f.name or model.facts[m.fact].of == f.name)]
    names = [*([f.entity] if f.entity else []), *(g.entity for m in model.entities.values() if (g := m.facts.get(f.name)) is not None and g.entity), *f.joins.values(), *(x.column for x in f.stored_totals)]
    names += [c for m in of if m.where and "{" not in m.where for c in columns_in(m.where)]
    own = [(x.name, x.sql) for x in model.dimensions.values() if x.table == f.table and not (x.measure or x.state or x.take or x.over or x.of_facts)]
    found = {c: qualify(c, f.table) for c in names}
    return [*found.items(), *((n, s) for n, s in own if s not in found.values())]


def same_rows_sql(model: Model, f: Fact, rel: str, told: list[tuple[str, str]]) -> str:
    """The number of (period, values of `told`) with several rows, and of the rows in them."""
    assert f.grain is not None
    d = DuckDB().with_calendar(model.calendar)
    day = f.start(f.table)
    columns = [f"{duckdb_text(d.trunc_t(f.grain, f'CAST({day} AS DATE)'))} AS __p", *(f"({x}) AS __v{n}" for n, (_, x) in enumerate(told))]
    keys = ", ".join(["__p", *(f"__v{n}" for n in range(len(told)))])
    return (f"SELECT count(*), sum(__n) FROM (SELECT count(*) AS __n FROM (SELECT {', '.join(columns)} FROM {rel} AS {f.table} WHERE {day} IS NOT NULL) AS __r "
            f"GROUP BY {keys} HAVING count(*) > 1) AS __g")


def same_rows_said(model: Model, f: Fact, rel: str, first: Callable[[str], tuple[int, int]], fine: Callable[[str], bool]) -> list[str]:
    """The note of `check` on such rows of the fact; none where there is none, its `versions` say which row to read, or nothing says that a row is one of
    anything (no column of the model on it, and no level among its measures)."""
    level = any(m.base and m.fact == f.name and m.kind == "stock" for m in model.measures.values())
    if f.grain is None or f.versions is not None:
        return []
    told = [(n, x) for n, x in told_apart(model, f) if fine(x)]
    if not told and not level:
        return []
    groups, rows = first(same_rows_sql(model, f, rel, told))
    if not groups:
        return []
    same = f"the same {', '.join(n for n, _ in told)}, and nothing else the model names tells them apart" if told else "nothing the model names tells them apart"
    return [(f"fact {f.name}: {rows:,} rows are several of one {f.grain} ({groups:,} {'case' if groups == 1 else 'cases'}): {same}; a sum or a count adds each of them. "
            f"If a {f.grain} was loaded twice or corrected, keep one row of it (`versions` says which); if they are parts of one, make the column that tells them "
            "apart a dimension")]
