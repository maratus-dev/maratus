"""The columnar answers of DuckDB (engine.df, pl, arrow, numpy) with their notes: the statement `run` would send, its
probe's columns taken off the frame, and the notes put on it where the library has a place for them. pandas has
`DataFrame.attrs` and Arrow has the schema's metadata; polars and numpy have no place for them, so their notes are
given as one `NotesWarning` (Python's warnings) with the frame left as it is."""
from __future__ import annotations

import json
import warnings
from collections.abc import Sequence
from typing import Any, Literal, assert_never

from .filter_values import PROBE_ROW
from .result import META

Kind = Literal["df", "pl", "arrow", "numpy"]


class NotesWarning(UserWarning):
    """The notes of a polars or numpy answer, which has no place for them."""


def fetch(relation: Any, kind: Kind) -> Any:
    """The relation's rows in the library of `kind`."""
    match kind:
        case "df":
            return relation.df()
        case "pl":
            return relation.pl()
        case "arrow":
            return relation.to_arrow_table()
        case "numpy":
            return relation.fetchnumpy()
        case _:
            assert_never(kind)


def split(data: Any, kind: Kind, width: int) -> tuple[Any, tuple[Any, ...]]:
    """(the answer's columns and rows, the first row of the probe statement as Python values): the probe's columns
    follow the answer's `width`, the last is PROBE_ROW, empty in the one row of an answer without rows."""
    match kind:
        case "df":
            import pandas as pd
            first = tuple(None if pd.api.types.is_scalar(v) and pd.isna(v) else v for v in (data.iat[0, j] for j in range(len(data.columns))))
            return data.loc[data[PROBE_ROW].notna(), list(data.columns[:width])].reset_index(drop=True), first
        case "arrow":
            import pyarrow.compute as pc
            first = tuple(data.column(j)[0].as_py() for j in range(data.num_columns))
            return data.filter(pc.is_valid(data[PROBE_ROW])).select(list(range(width))), first
        case "pl":
            import polars as pl
            first = data.row(0)
            return data.filter(pl.col(PROBE_ROW).is_not_null()).select(data.columns[:width]), first
        case "numpy":
            import numpy as np
            names = list(data)
            first = tuple(None if np.ma.is_masked(data[n][0]) else data[n][0] for n in names)
            keep = ~np.ma.getmaskarray(data[PROBE_ROW])
            return {n: data[n][keep] for n in names[:width]}, first
        case _:
            assert_never(kind)


def rows_of(data: Any, kind: Kind) -> tuple[tuple[Any, ...], ...]:
    """The rows as Python values, for the notes that read them (intervals that hold 0, a forecast's factors)."""
    match kind:
        case "df":
            return tuple(data.astype(object).where(data.notna(), None).itertuples(index=False, name=None))
        case "arrow":
            return tuple(zip(*(c.to_pylist() for c in data.columns))) if data.num_columns else ()
        case "pl":
            return tuple(data.rows())
        case "numpy":
            return tuple(zip(*(a.tolist() for a in data.values())))
        case _:
            assert_never(kind)


def attach(data: Any, kind: Kind, notes: Sequence[dict[str, str]], keys: Sequence[str], sql: str) -> Any:
    """The answer with its notes, keys and statement, as `Result.arrow` writes them; a warning where there is no place."""
    meta = {"notes": list(notes), "keys": list(keys), "sql": sql}
    match kind:
        case "df":
            data.attrs[META] = meta
        case "arrow":
            data = data.replace_schema_metadata({META: json.dumps(meta, ensure_ascii=False)})
        case "pl" | "numpy":
            if notes:
                warnings.warn("notes of the answer: " + " | ".join(f"{n['code']}: {n['text']}" for n in notes), NotesWarning, stacklevel=4)
        case _:
            assert_never(kind)
    return data
