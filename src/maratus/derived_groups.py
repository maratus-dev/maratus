"""The SQL of a table of groups (model/groups.py): one row per value of a key of a fact's rows, as of the request's day.

Standard SQL that each of the seven databases takes. A first or last value is a window over the group's rows, FIRST_VALUE
in the order of the rows, the same in every row of the group: the outer GROUP BY names it as a key, so a value of any type
is taken (PostgreSQL has no max of a boolean, SQL Server none of a bit) in one read of the source. On DuckDB it is the aggregate
first(value ORDER BY ...) in the same order, which keeps one row a group instead of sorting them all (`ordered_first`)."""
from __future__ import annotations

import contextvars
import datetime as dt
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import assert_never

from .derived_ends import ended_by, opened, raw_end
from .dialect import DuckDB
from .formula import columns_in, qualify
from .joined_sql import MADE, JoinedRows
from .last_day_sql import mark_row_t
from .model import TAKEN, Fact, GroupColumn, Groups, Model
from .model.refs import IDENT
from .row_order import linked, order_t, valued_t
from .sqltree import cast, duckdb_text, relation

ROUND = 6                # a sum of floats is a key and a condition: rounded, as a dimension from a measure is


@dataclass(frozen=True, slots=True)
class Grouping:
    """One text of a table of groups in a statement, and how it is written with some of its columns."""
    text: str
    groups: Groups
    write: Callable[[Groups], str]


@dataclass(slots=True)
class Groupings:
    """The groupings a statement writes, the tables it reads whole: by the places of their columns, in a table given by SQL; and the tables written with
    columns through joins."""
    made: list[Grouping] = field(default_factory=list)
    whole: set[str] = field(default_factory=set)
    joined: list[JoinedRows] = field(default_factory=list)


_MADE: ContextVar[Groupings | None] = ContextVar("groupings_made", default=None)


@contextmanager
def grouping() -> Iterator[Groupings]:
    """The groupings written by the statements compiled inside the block."""
    made = Groupings()
    token, of_joins = _MADE.set(made), MADE.set(made.joined)
    try:
        yield made
    finally:
        _MADE.reset(token)
        MADE.reset(of_joins)


def made_groups(groups: Groups, write: Callable[[Groups], str]) -> str:
    """The SQL of a table of groups, `write` giving it, recorded when a statement is being compiled."""
    text = write(groups)
    if (found := _MADE.get()) is not None and all(x.text != text for x in found.made):
        here = contextvars.copy_context()           # which tables are read as they are, where this one is written
        found.made.append(Grouping(text, groups, lambda g: here.copy().run(write, g)))
    return text


def read_whole(tables: Iterable[str]) -> None:
    """Tables the statement may read by the places of their columns: a table of groups among them is written with all of its own."""
    if (found := _MADE.get()) is not None:
        found.whole.update(tables)


def groups_sql(model: Model, g: Groups, rel: Callable[[str], str], d: DuckDB) -> str:
    """The rows of the table of groups: those of the fact `g.of` up to `model.read_to` (all of them without it) that pass
    `where` and have a key, grouped. Its columns: the key's, then the values."""
    src = model.facts[g.of]
    t = src.table
    taken = [c for c in g.columns if c.agg in TAKEN]
    order = [(f"({qualify(x, t)})", down) for x, down in g.order] or [(duckdb_text(x.this), bool(x.args.get("desc"))) for x in order_t(src, t) if src.date]
    order = order if taken else []
    ended = _ended(model, src, rel, d) if any(c.agg == "end" for c in g.columns) else ""
    cols = [*(f"{t}.{c} AS {k}" for k, c in zip(g.per, g.read, strict=True)),
            *(f"{f'CASE WHEN {_that(c, src)} AND {ended} THEN {src.instant(t, src.end_instant) if src.end_instant is not None else raw_end(src, t)} END' if c.agg == 'end' else _value(c, t)} AS __v{n}" for n, c in enumerate(g.columns)),
            *(f"CASE WHEN {f'{_that(c, src)} AND NOT ({ended})' if c.agg == 'end' else f'({qualify(str(c.where), t)})'} THEN 1 END AS __k{n}"
              for n, c in enumerate(g.columns) if _marked(c)),
            *(f"{x} AS __o{n}" for n, (x, _) in enumerate(order))]
    conds = [*(f"{t}.{c} IS NOT NULL" for c in g.read), *([f"({qualify(g.where, t)})"] if g.where else []), *known_rows(model, src, rel, d)]
    source = f"{rel(t)} AS {t}"
    if read_beside(src, g):          # the rows with their numbers and the values of the rows before them, made over all of them
        source = duckdb_text(valued_t(model, src, lambda alias: relation(f"{rel(t)} AS {alias}"), t, linked(model, rel)))
    rows = f"SELECT {', '.join(cols)} FROM {source} WHERE {' AND '.join(conds)}"
    down = [x for _, x in order]
    if taken and not d.ordered_first:
        whole = ", ".join(f"__a.{k}" for k in g.per)
        kept = [*(f"__a.{k}" for k in g.per), *(f"__a.__k{n}" for n, c in enumerate(g.columns) if c.agg == "end" or c.agg == "sum" and c.where),
                *(_first(n, c, whole, down) if c.agg in TAKEN else f"__a.__v{n}" for n, c in enumerate(g.columns))]
        rows = f"SELECT {', '.join(kept)} FROM ({rows}) __a"
    keys = [*(f"__b.{k}" for k in g.per), *(f"__b.__v{n}" for n, c in enumerate(g.columns) if c.agg in TAKEN and not d.ordered_first)]
    totals = [f"first(__b.__v{n} ORDER BY {', '.join(_order(n, c, '__b', down))})" if c.agg in TAKEN and d.ordered_first else _total(n, c) for n, c in enumerate(g.columns)]
    values = [*(f"__b.{k} AS {k}" for k in g.per), *(f"{x} AS {c.name}" for x, c in zip(totals, g.columns, strict=True))]
    return f"SELECT {', '.join(values)} FROM ({rows}) __b GROUP BY {', '.join(keys)}"


def read_beside(src: Fact, g: Groups) -> bool:
    """Whether the groups read a value the fact's rows have of the rows around them (its previous row's, its number)."""
    texts = [*(x for c in g.columns for x in (c.expr, c.where)), g.where, *(x for x, _ in g.order)]
    return not {*g.read, *(c for x in texts if x for c in columns_in(x))}.isdisjoint(src.row_values)


def known_rows(model: Model, src: Fact, rel: Callable[[str], str], d: DuckDB) -> list[str]:
    """The conditions of the source's rows known on the day the model is read to: dated on it or before (and by the
    source's last day of data, when it says one); a row without a date is on no day, and as_of never cuts it."""
    if not src.date or src.ahead or not (days := _last_days(model, src, rel, d)):
        return []
    day = duckdb_text(d.as_date_t(src.start(src.table)))
    if len(days) == 1 and model.read_to is not None and not IDENT.fullmatch(src.date):
        return [duckdb_text(d.bound_or_none_t(day, "<", model.read_to + dt.timedelta(days=1)))]
    return [f"({day} IS NULL OR ({' AND '.join(f'{day} <= {x}' for x in days)}))"]


def _last_days(model: Model, src: Fact, rel: Callable[[str], str], d: DuckDB) -> list[str]:
    """The days after which nothing of the fact is known: the one the model is read to, the last of its data; none without the first."""
    if model.read_to is None:
        return []
    last, of = duckdb_text(d.date_t(model.read_to)), model.marked(src)
    if src.watermark is None:
        return [last]
    return [last, f"coalesce(({duckdb_text(mark_row_t([cast(src.watermark, 'DATE')], src.watermark, f'{rel(of)} AS {of}'))}), {last})"]


def _ended(model: Model, src: Fact, rel: Callable[[str], str], d: DuckDB) -> str:
    """SQL, a condition: the row of a fact of intervals has ended, as is known on the day the model is read to; an end after it is not known yet."""
    return " AND ".join([f"NOT ({opened(src, src.table, d)})", *(ended_by(src, src.table, x, d) for x in _last_days(model, src, rel, d))])


def _that(c: GroupColumn, src: Fact) -> str:
    """SQL, a condition: the row has a start and the column reads it."""
    return f"{src.start(src.table)} IS NOT NULL" + (f" AND ({qualify(c.where, src.table)})" if c.where else "")


def _value(c: GroupColumn, table: str) -> str:
    """The value a row of the source brings to the column: none when its `where` does not hold."""
    value = "1" if c.expr is None else f"({qualify(c.expr, table)})"
    return value if c.where is None else f"CASE WHEN ({qualify(c.where, table)}) THEN {value} END"


def _marked(c: GroupColumn) -> bool:
    """Whether the column needs to know which rows its `where` lets in beside the values they bring (an empty value may be either), or which are still open."""
    return c.agg == "end" or c.where is not None and (c.agg == "sum" or not c.skip_empty)


def _order(n: int, c: GroupColumn, rows: str, down: list[bool]) -> list[str]:
    """The order that puts the first (last) row of the group that has a value before the others: in the order of the rows, an empty key of the order
    after the others either way, then the smallest (largest) value, so that a tie has one answer on every database. With `skip_empty: false`
    the first (last) row, empty when it has none; of rows the order leaves together one with a value before one without."""
    last = c.agg == "last"
    empty = _empty(n, rows)
    keys = [empty] if c.skip_empty else [f"CASE WHEN {rows}.__k{n} IS NULL THEN 1 ELSE 0 END"] if c.where else []
    for k, desc in enumerate(down):
        keys += [f"CASE WHEN {rows}.__o{k} IS NULL THEN 1 ELSE 0 END", f"{rows}.__o{k} {'DESC' if desc != last else 'ASC'}"]
    return keys + [*([] if c.skip_empty else [empty]), f"{rows}.__v{n} {'DESC' if last else 'ASC'}"]


def _empty(n: int, rows: str) -> str:
    return f"CASE WHEN {rows}.__v{n} IS NULL THEN 1 ELSE 0 END"


def _first(n: int, c: GroupColumn, whole: str, down: list[bool]) -> str:
    """The value of that row, in every row of the group."""
    over = f"OVER (PARTITION BY {whole} ORDER BY {', '.join(_order(n, c, '__a', down))} ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"
    first = f"first_value(__a.__v{n}) {over}"
    if not c.skip_empty:        # asked apart whether that row is empty: ClickHouse's first_value passes over empty values
        first = f"CASE WHEN first_value({_empty(n, '__a')}) {over} = 0 THEN {first} END"
    return f"{first} AS __v{n}"


def _total(n: int, c: GroupColumn) -> str:
    """The column's value in the group's row. A sum over no rows is 0, over rows none of which has a value empty, as a measure's."""
    v = f"__b.__v{n}"
    match c.agg:
        case "first" | "last":
            return v
        case "min" | "max" | "count":
            return f"{c.agg}({v})"
        case "count_distinct":
            return f"count(DISTINCT {v})"
        case "end":             # empty while a row of the group still holds
            return f"CASE WHEN count(__b.__k{n}) = 0 THEN max({v}) END"
        case "sum":
            total = f"round(sum(CAST({v} AS DOUBLE)), {ROUND})"
            return total if c.where is None else f"CASE WHEN count(__b.__k{n}) = 0 THEN 0 ELSE {total} END"
        case _:
            assert_never(c.agg)
