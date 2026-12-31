"""What a fact's `watermark` is made of (SEMANTICS section 2): the last day of its data is one day for the whole table, so its SQL is an aggregate
over the table or a constant. Read of every row, as written, it was a day for each of them, and the fact crossed with those days: 90 for 30."""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from sqlglot import exp

from ..formula import _parse
from .error import ModelError

MadeOf = Literal["rows", "nothing", "unknown"]       # an aggregate over the table; a constant; a function sqlglot has no name for, given a column


@lru_cache(maxsize=1024)
def made_of(text: str) -> MadeOf:
    """What gives the SQL of a watermark its one value."""
    tree = _parse(text)
    if any(True for x in tree.find_all(exp.AggFunc) if _own(x)):
        return "rows"
    return "unknown" if any(True for x in tree.find_all(exp.Column) if _own(x)) else "nothing"


def check_one_day(text: str, table: str, what: str) -> None:
    """Refuse SQL with a value for each row of the table, and say how to write one for all of them."""
    tree = _parse(text)
    ask = f"the last day of the data is one day for the whole of {table}"
    for x in tree.find_all(exp.Window, exp.Explode, exp.Unnest):
        if _own(x):
            raise ModelError(f"{what}: {x.sql(dialect='duckdb')} has {'a value on every row' if isinstance(x, exp.Window) else 'several values'}, and {ask}: write an aggregate, "
                             + (f"{x.this.sql(dialect='duckdb')} without OVER" if isinstance(x, exp.Window) and isinstance(x.this, exp.Max) else "max(...)"))
    for c in tree.find_all(exp.Column):
        if _own(c) and c.find_ancestor(exp.AggFunc, exp.Filter, exp.WithinGroup, exp.Anonymous) is None:
            way = f"max({text})" if made_of(text) == "unknown" else f"max({c.sql(dialect='duckdb')}) in its place"
            raise ModelError(f"{what}: {c.sql(dialect='duckdb')} is a value of each row, and {ask}: write an aggregate, {way}, or a constant (DATE '2026-02-10', current_date - 1); "
                             "`true` is the day of the latest row")


def _own(x: exp.Expr) -> bool:
    """Whether a part of the SQL is its own, not one of a query inside it."""
    return x.find_ancestor(exp.Query) is None


__all__ = ["MadeOf", "check_one_day", "made_of"]
