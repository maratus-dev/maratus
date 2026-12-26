"""A request's `sort`: a column (descending), [column, direction], or a list of such pairs, the first deciding first."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .errors import QueryError

SortKeys = tuple[tuple[str, str], ...]                    # (column, "asc" | "desc"), in the order they decide
_SHAPE = "sort: expected [column, asc | desc], or a list of them ([[revenue, desc], [country, asc]])"


def sort_items(spec: Any) -> list[Any]:
    """The pairs of a `sort` as written (a column alone: descending), not checked."""
    if isinstance(spec, str):
        return [[spec, "desc"]]
    if isinstance(spec, (list, tuple)) and spec and isinstance(spec[0], (list, tuple)):
        return list(spec)
    return [spec]


def parse_sort(spec: Any, measures: Sequence[str], by: Sequence[str]) -> SortKeys | None:
    if spec is None:
        return None
    out: list[tuple[str, str]] = []
    for item in sort_items(spec):
        if not isinstance(item, (list, tuple)) or len(item) != 2 or str(item[1]).lower() not in ("asc", "desc"):
            raise QueryError(_SHAPE)
        if item[0] not in measures and item[0] not in by:
            raise QueryError("sort: the column must be one of the requested measures or dimensions")
        column = str(item[0])
        if column in dict(out):
            raise QueryError(f"sort: {column} is named twice")
        out.append((column, str(item[1]).lower()))
    return tuple(out)
