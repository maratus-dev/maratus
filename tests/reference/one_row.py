"""A table whose key repeats, read one row per key (SEMANTICS section 1), made row by row."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .data import Data


def merged(data: Data, physical: str, name: str) -> str:
    """The table as `name`: per value of the key one row, each column the value all the rows of the key have, empty where two differ; the
    rows without a key as they are."""
    m = data.m
    if any(m.source(f.table) == physical for f in m.facts.values() if m.entity is None or f.table != m.entity.table):
        raise NotImplementedError("a fact's own rows, which are each counted, beside the same table joined by its key")
    if m.rewritten or any(x.compared for x in m.repeats.values()):
        raise NotImplementedError("a key compared in another type than its own")
    key = m.entity.key if m.entity is not None and m.source(m.entity.table) == physical else next(k for t, k in m.tables.items() if k and m.source(t) == physical)
    cur = data.con.execute(f"SELECT * FROM {physical} ORDER BY rowid")
    names = [c[0] for c in cur.description]
    at = names.index(key)
    alone, by_key = [], {}
    for row in cur.fetchall():
        if row[at] is None:
            alone.append(row)
        else:
            by_key.setdefault(row[at], []).append(row)
    rows = alone + [tuple(values[0] if all(v == values[0] for v in values) else None for values in zip(*same, strict=True)) for same in by_key.values()]
    data.con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT * FROM {physical} LIMIT 0")
    data.con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' for _ in names)})", rows)
    return name
