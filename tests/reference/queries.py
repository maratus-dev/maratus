"""A table given by SQL (SEMANTICS section 1): the rows its query gives over the tables as they are, written into the connection."""
from __future__ import annotations

from typing import TYPE_CHECKING

from maratus.formula import fill_tables
from maratus.model import TableQuery

if TYPE_CHECKING:
    from .data import Data


def asked(data: Data, q: TableQuery, name: str) -> str:
    """The query's table, as `name`: the SELECT of the model is its definition, so it is run as it is, each {table} the raw table (or a
    union the reference stacked)."""
    if any(data.m.grouped(t) is not None or data.m.derived(t) is not None or t in data.m.hierarchies for t in (*q.reads, *data.m.behind(q.table))):
        raise NotImplementedError("a table given by SQL over one the engine makes from a fact's rows")
    data.con.execute(f"CREATE TEMP TABLE {name} AS {fill_tables(q.sql, lambda t: data.named(data.m.source(t)))}")
    return name
