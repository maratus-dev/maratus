"""The SQL of a table whose rows have columns through their joins (model/joined.py): its rows with each value beside them, `joined__order_date`. It stands in
FROM wherever the table is read (derived.py), as the sessions of a fact's rows do.

A row whose key finds no row of the joined table keeps an empty value, and a table whose key repeats is read one row per key (one_row.py), so that no row
is lost or written twice. A statement reads some of the columns: the others, with the joins only they need, are left out when it is there
(`only_read`, called by groups_read.py)."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass

from .model import Hop
from .model.joined import JOINED, Joined
from .model.own_columns import rows_alias
from .recorded import record, recording_apart

NAME = re.compile(rf"(?<! AS )(?:\b(\w+)\.)?\b({JOINED}\w+)")            # a place that reads such a column (of which table), not the one that makes it


@dataclass(frozen=True, slots=True)
class JoinedRows:
    """One text of a table with its columns through joins, and what it is written from."""
    text: str
    table: str
    rows: str
    columns: tuple[Joined, ...]
    rel: Mapping[str, str]          # a table on the way -> what stands in FROM for it, one row per key ...
    reads: Mapping[str, frozenset[str]]     # ... and what is recorded as read there (recorded.py)


MADE: ContextVar[list[JoinedRows] | None] = ContextVar("joined_rows_made", default=None)


def joined_rows_sql(table: str, rows: str, columns: Sequence[Joined], rel: Callable[[Hop], str]) -> str:
    """`rows`, what stands in FROM for `table`, with the columns; `rel`: what stands there for the table of a join, one row per key."""
    there, reads = dict[str, str](), dict[str, frozenset[str]]()
    for h in dict.fromkeys(h for x in columns for h in x.hops):
        with recording_apart() as read:
            there[h.to] = rel(h)
        reads[h.to] = frozenset(read)
    out = _written(table, rows, tuple(columns), there, reads)
    if (made := MADE.get()) is None:
        _record(out)
    elif all(x.text != out.text for x in made):          # recorded with what is left of it (only_read)
        made.append(out)
    return out.text


def _record(x: JoinedRows) -> None:
    for t in {h.to for c in x.columns for h in c.hops}:
        for name in x.reads[t]:
            record(name)


def has_joined(source: str, table: str, columns: Sequence[Joined]) -> bool:
    """Whether what stands in FROM has the columns already (some rows of the table cut out of it, a contract's)."""
    return all(f"({_head(table, way.values)}" in source for way in _ways(columns))


def only_read(text: str, made: Sequence[JoinedRows], read: set[tuple[str, str]]) -> str:
    """The text with each table written with the columns among `read` alone, (what qualifies a column, its name): the name of a table written so, or an alias
    that may be any of them. One that contains another first."""
    tables = {x.table for x in made}
    anywhere = {name for of, name in read if of not in tables}
    for x in sorted(made, key=lambda x: -len(x.text)):
        if x.text in text:
            left = _written(x.table, x.rows, tuple(c for c in x.columns if c.name in anywhere or (x.table, c.name) in read), x.rel, x.reads)
            _record(left)
            text = text.replace(x.text, left.text if left.columns else x.rows)
    return text


def _head(table: str, values: Sequence[tuple[str, str]]) -> str:
    return f"SELECT {', '.join(f'({sql}) AS {name}' for name, sql in values)}, {rows_alias(table)}.* FROM "


@dataclass(frozen=True, slots=True)
class _Way:
    """The columns read by one join of the row, and what lies behind it."""
    first: Hop
    columns: tuple[Joined, ...]

    @property
    def hops(self) -> tuple[Hop, ...]:
        return tuple(dict.fromkeys(h for x in self.columns for h in x.hops))

    @property
    def alias(self) -> str:
        """Of the joined table; of its rows with the values from beyond it."""
        return self.first.to if len(self.hops) == 1 else f"__to_{self.first.to}"

    @property
    def values(self) -> list[tuple[str, str]]:
        """(the column, its SQL over the joined relation)."""
        return [(x.name, x.sql if len(self.hops) == 1 else f"{self.alias}.__v{n}") for n, x in enumerate(self.columns)]

    def joined(self, own: str, rel: Mapping[str, str]) -> str:
        """The JOIN: of the table alone, or of its key with the values, made of it and the tables beyond."""
        h, *beyond = self.hops
        if not beyond:
            return f" LEFT JOIN {rel[h.to]} AS {self.alias} ON {self.alias}.{h.key} = {own}.{h.column}"
        inner = "".join(f" LEFT JOIN {rel[b.to]} AS {b.to} ON {b.to}.{b.key} = {b.frm}.{b.column}" for b in beyond)
        given = ", ".join([f"{h.to}.{h.key} AS __k", *(f"({x.sql}) AS __v{n}" for n, x in enumerate(self.columns))])
        return f" LEFT JOIN (SELECT {given} FROM {rel[h.to]} AS {h.to}{inner}) AS {self.alias} ON {self.alias}.__k = {own}.{h.column}"


def _ways(columns: Sequence[Joined]) -> list[_Way]:
    return [_Way(first, tuple(x for x in columns if x.hops[0] == first)) for first in dict.fromkeys(x.hops[0] for x in columns)]


def _written(table: str, rows: str, columns: tuple[Joined, ...], rel: Mapping[str, str], reads: Mapping[str, frozenset[str]]) -> JoinedRows:
    """One join a SELECT: beside two, ClickHouse calls a column of the row that a joined table has too `__of_items.order_id`, and nothing around finds it."""
    text = rows
    for way in _ways(columns):
        text = f"({_head(table, way.values)}{text} AS {rows_alias(table)}{way.joined(rows_alias(table), rel)})"
    return JoinedRows(text, table, rows, columns, rel, reads)
