"""The SELECT of a fact's `watermark` (SEMANTICS section 2): one row, wherever a statement reads the last day of the data."""
from __future__ import annotations

from collections.abc import Sequence

from sqlglot import exp

from . import sqltree as t
from .model.last_day import made_of
from .sqltree import Piece


def mark_row_t(columns: Sequence[Piece], watermark: str | None, rows: str) -> exp.Select:
    """SELECT `columns`, made of the watermark, one row whatever `rows` (the fact's table, in FROM) holds: an aggregate reads them, a constant has no FROM (nor has
    None, the last day of a grain alone), and a function not known for an aggregate reads them as one group, which a database refuses to one that is none."""
    made = "nothing" if watermark is None else made_of(watermark)
    return t.select(columns, None if made == "nothing" else t.relation(rows), having=t.compare(t.agg("count"), ">=", t.lit(0)) if made == "unknown" else None)


__all__ = ["mark_row_t"]
