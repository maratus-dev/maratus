"""The raw rows of a model's tables, read once into Python."""
from __future__ import annotations

from typing import Any

from maratus.model import Model

from .values import NotCovered, _plain


class Data:
    """The raw rows of a model's tables, read once from a DuckDB connection into Python dictionaries."""

    def __init__(self, model: Model, con: Any):
        self.model, self.con = model, con
        self._rows: dict[str, list[dict[str, Any]]] = {}
        self._index: dict[tuple[str, str], dict[Any, list[dict[str, Any]]]] = {}

    def rows(self, table: str) -> list[dict[str, Any]]:
        phys = self.model.source(table)
        if self.model.grouped(phys) is not None:
            raise NotCovered(f"table of groups {phys!r}")
        if self.model.united(phys) is not None:
            raise NotCovered(f"union {phys!r}")
        if self.model.queried(phys) is not None:
            raise NotCovered(f"table given by SQL {phys!r}")
        if phys in self.model.joined or phys in self.model.columns:
            raise NotCovered(f"values of {phys!r} through its joins, or by SQL over its rows")
        if phys not in self._rows:
            cur = self.con.execute(f'SELECT * FROM "{phys}"')
            cols = [d[0] for d in cur.description]
            codes = {c: set(vs) for t, cs in self.model.missing.items() if self.model.source(t) == phys for c, vs in cs.items()}   # values that mean no answer
            self._rows[phys] = [{c: None if v in codes.get(c, ()) else _plain(v) for c, v in zip(cols, r)} for r in cur.fetchall()]
        return self._rows[phys]

    def lookup(self, table: str, key: str, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        phys = self.model.source(table)
        if (phys, key) not in self._index:
            idx: dict[Any, list[dict[str, Any]]] = {}
            for r in self.rows(phys):
                v = r.get(key)
                if v is not None:
                    idx.setdefault(v, []).append(r)
            self._index[(phys, key)] = idx
        return self._index[(phys, key)].get(value, [])
