"""The SQL of a union (model/unions.py): the rows of its parts, UNION ALL, each with the name of its part.

An empty column takes its type from a part that has the column, by a scalar subquery over no row of it: a NULL without a
type is a text to PostgreSQL once two parts have it, and the engine does not know the types of the database's columns."""
from __future__ import annotations

from collections.abc import Callable

from .formula import qualify
from .model import TableUnion


def union_sql(u: TableUnion, rel: Callable[[str], str]) -> str:
    """The rows of the union; `rel` reads the table of a part."""
    def empty(j: int) -> str:
        table, sql = next((p.table, x) for p in u.parts for x in [p.columns[j][1]] if x is not None)
        return f"(SELECT ({qualify(sql, table)}) FROM {rel(table)} AS {table} WHERE 1 = 0)"
    rows = []
    for p in u.parts:
        cols = [f"'{p.name}' AS {u.column}", *(f"{empty(j) if x is None else f'({qualify(x, p.table)})'} AS {c}" for j, (c, x) in enumerate(p.columns))]
        rows.append(f"SELECT {', '.join(cols)} FROM {rel(p.table)} AS {p.table}" + (f" WHERE ({qualify(p.where, p.table)})" if p.where else ""))
    return " UNION ALL ".join(rows)
