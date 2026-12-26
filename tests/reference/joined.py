"""The columns a fact's rows have through their joins (SEMANTICS section 1): the row a row reaches is walked to by hand, one join after another."""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from maratus.formula import qualify

from .calculator import lit

if TYPE_CHECKING:
    from .data import Data


def with_joined(data: Data, table: str, name: str) -> str:
    """The table with a column more per dimension its facts name in the place of a column, written into the connection as `name`, its rows in their order."""
    m = data.m
    if any(m.grouped(h.to) is not None or m.derived(h.to) is not None for x in m.joined[table] for h in x.hops):
        raise NotImplementedError("a column through a join to a table the engine makes from a fact's rows")
    fact = next(f for f in m.facts.values() if f.table == table and f.of is None and f.via is None)
    plain = type(data)(replace(m, joined={}, facts={}, groups={}), data.con)       # the tables as the database has them
    rows = plain.table(table)
    values: dict[str, dict[int, object]] = {}
    types: dict[str, str] = {}
    for d in (x.dimension for x in m.joined[table]):
        dim = m.dimensions[d]
        there, sql = m.source(dim.table), qualify(dim.expr, dim.table)
        own = plain.column(there, dim.table, sql)
        found = ((r["__rid"], plain.walk(r, m.route(fact, dim.table))) for r in rows)
        values[f"joined__{d}"] = {rid: None if to is None else own[to["__rid"]] for rid, to in found}
        types[f"joined__{d}"] = data.con.execute(f"DESCRIBE SELECT ({sql}) AS x FROM {plain.named(there)} AS {dim.table}").fetchone()[1]
    data.con.execute(f"CREATE TEMP TABLE {name}_k (rid BIGINT, {', '.join(f'{c} {k}' for c, k in types.items())})")
    for part in (rows[i:i + 1000] for i in range(0, len(rows), 1000)):
        lines = (", ".join([str(r["__rid"]), *(lit(v[r["__rid"]]) for v in values.values())]) for r in part)
        data.con.execute(f"INSERT INTO {name}_k VALUES {', '.join(f'({x})' for x in lines)}")
    data.con.execute(f"CREATE TEMP TABLE {name} AS SELECT k.* EXCLUDE (rid), t.* FROM {plain.named(table)} AS t JOIN {name}_k AS k ON k.rid = t.rowid ORDER BY t.rowid")
    data.con.execute(f"DROP TABLE {name}_k")
    return name
