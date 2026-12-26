"""A union (SEMANTICS section 1), made row by row from the rows of its parts."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from maratus.formula import qualify
from maratus.model import TableUnion

from .calculator import lit
from .instants import wall

if TYPE_CHECKING:
    from .data import Data


def stack(data: Data, u: TableUnion, name: str) -> str:
    """The union's table, written into the connection as `name`: every row of each part that passes its condition, the parts in
    the order they are written; a column the part does not have is empty."""
    instants = data.m.zoned.get(u.table, frozenset())
    types: dict[str, str] = {u.column: "VARCHAR"}
    lines: list[list[Any]] = []
    for p in u.parts:
        if any(data.m.grouped(x) is not None for x in data.m.behind(p.table)):
            raise NotImplementedError("a union of tables of groups")
        t = p.table
        rows, table = data.table(data.m.source(t)), data.m.source(t)
        kept = data.column(table, t, qualify(p.where, t)) if p.where is not None else None
        values = [None if sql is None else data.column(table, t, qualify(sql, t)) for _, sql in p.columns]
        lines += [[p.name, *(None if v is None else v[r["__rid"]] for v in values)] for r in rows if kept is None or kept[r["__rid"]]]
        for c, sql in p.columns:
            if sql is not None and c not in types:
                types[c] = data.con.execute(f"DESCRIBE SELECT ({qualify(sql, t)}) AS x FROM {data.named(table)} AS {t}").fetchone()[1]
                types[c] = types[c] if c in instants else types[c].replace(" WITH TIME ZONE", "")
    def written(c: str, v: Any) -> str:
        return lit(v if c in instants else wall(v))
    names = [u.column, *u.columns]
    data.con.execute(f"CREATE TEMP TABLE {name} ({', '.join(f'{c} {types[c]}' for c in names)})")
    for a in range(0, len(lines), 1000):
        data.con.execute(f"INSERT INTO {name} VALUES " + ", ".join("(" + ", ".join(written(c, v) for c, v in zip(names, line, strict=True)) + ")" for line in lines[a:a + 1000]))
    return name
