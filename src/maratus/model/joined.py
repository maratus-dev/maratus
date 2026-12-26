"""Columns a fact's rows have through their joins: the date of an order on each of its lines (`date: "{order_date}"`), the person of a customer's row
(`entity: "{person}"`). SEMANTICS.md section 1, docs/design/columns-through-joins.md.

A fact names a dimension in braces where it names a column of its table. The engine adds the dimension's value to the rows of the table as a column of
its own, `joined__order_date` (joined_sql.py), as it adds a session: every reader of the table finds a column, and needs no join of its own."""
from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..formula import AS_OF, columns_in, fill, placeholders
from .refs import IDENT

if TYPE_CHECKING:
    from .dimensions import Dimension
    from .facts import Fact, Hop
    from .objects import Model

JOINED = "joined__"             # the start of the name of such a column: no name of the table's own is taken
NAMED = re.compile(rf"\b{JOINED}([A-Za-z_][A-Za-z0-9_]*)")
ALONE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True, slots=True)
class Joined:
    """The value of a dimension of a table the rows reach, a column of theirs."""
    dimension: str
    sql: str                    # over the last table of `hops`, under its own name
    hops: tuple[Hop, ...]       # the joins from a row to that table

    @property
    def name(self) -> str:
        return f"{JOINED}{self.dimension}"


def through(text: str) -> str:
    """SQL of the model over a fact's row with each {dimension} read as the column that holds its value."""
    return fill(text, lambda d: "{" + d + "}" if d == AS_OF else f"{JOINED}{d}") if any(d != AS_OF for _, _, d in placeholders(text)) else text


def as_written(text: str) -> str:
    """Such a text as the model writes it, for a message."""
    return NAMED.sub(r"{\1}", text)


def short(column: str | None, taken: Iterable[str], otherwise: str) -> str:
    """The name of a fact's date or entity in the rows an answer lists: its column's, the dimension's when it is read through a join; `otherwise` for
    SQL and for a dimension the rows list too."""
    if column is None or not IDENT.fullmatch(column):
        return otherwise
    name = column.removeprefix(JOINED)
    return otherwise if name != column and name in taken else name


def joined_instants(dimensions: Any, facts: Mapping[str, Fact], zoned: Mapping[str, frozenset[str]], sources: Mapping[str, str]) -> dict[str, frozenset[str]]:
    """The columns of instants of every table with those its rows have through joins: a dimension that is a column of instants alone (`dimensions`: as the
    model writes them, read before they are loaded; what is wrong with one is said then)."""
    def held(table: str) -> frozenset[str]:
        return zoned.get(table) or zoned.get(sources.get(table, table), frozenset())
    out = dict(zoned)
    for f in facts.values():
        for d in (d for text in (f.date, f.time, f.end, *(x for _, x in f.dates)) if text for d in NAMED.findall(text)):
            x = dimensions.get(d) if isinstance(dimensions, dict) else None
            if isinstance(x, dict) and isinstance(t := x.get("table"), str) and str(x.get("expr", d)) in held(t):
                out[f.table] = (out.get(f.table) or held(f.table)) | {f"{JOINED}{d}"}
    return out


def joined_of(model: Model) -> dict[str, tuple[Joined, ...]]:
    """Table -> the columns its rows have through joins: those something of the model reads, each reached and checked."""
    from .reads import columns_read
    out = {}
    for table, read in columns_read(model).items():
        if found := {c: who for c, who in read.items() if c.startswith(JOINED)}:
            out[table] = tuple(_joined(model, table, c.removeprefix(JOINED), who) for c, who in found.items())
    if out:
        _no_circle(model, out)
    return out


def _joined(model: Model, table: str, name: str, who: str) -> Joined:
    from .objects import ModelError
    what = f"{who}: {{{name}}}"
    dim = model.dimensions.get(name)
    if dim is None:
        close = difflib.get_close_matches(name, list(model.dimensions), n=1)
        raise ModelError(f"{what} is no dimension of the model" + (f", did you mean {{{close[0]}}}?" if close else f": declare one on the table that holds the column "
                         f"(dimensions: {{{name}: {{table: orders, expr: ...}}}})"))
    if why := _not_a_column(dim):
        raise ModelError(f"{what} is {why}; a row takes a column of a table it joins, a dimension with `table` and `expr`")
    if dim.table == table:
        raise ModelError(f"{what} is a dimension of {table}, the fact's own table: write its column or its SQL ({dim.expr})")
    way = way_of(model, table, dim.table, what)
    held = model.zoned_in(dim.table) if dim.table != "" else frozenset()
    if not IDENT.fullmatch(dim.expr) and (instant := next((c for c in columns_in(dim.expr) if c in held), None)):
        raise ModelError(f"{what} is SQL over {instant}, a column of instants (`zoned` of {dim.table}), and in which zone it is read is not said: give the column a dimension of its own "
                         "and write the SQL over it here (coalesce({approved}, {bought}))")
    if own := next((z.column for z in model.zones_in(dim.table) if z.column in columns_in(dim.expr)), None):
        raise ModelError(f"{what} reads {own}, a column on a clock of its own (`zone` of {dim.table}), and a date of that kind through a join is not built")
    return Joined(name, dim.sql, way)


def _not_a_column(dim: Dimension) -> str:
    """What a dimension is when it is no column of a table, "" for one that is."""
    from .params import reads as parameters_in
    for is_, what in ((dim.measure, "counted from a measure"), (dim.state, "a value of a state"), (dim.take, "a first or last value"), (dim.over, "computed from other dimensions"),
                      (dim.of_facts, "a value each fact gives its rows"), (dim.pick, "picked by a parameter"), (dim.bins, "in bins"),
                      (parameters_in(dim.expr), "read with a parameter of the request")):
        if is_:
            return what
    return ""


def way_of(model: Model, table: str, to: str, what: str) -> tuple[Hop, ...]:
    """The joins from a row of the table to `to`: those of the facts on it, which must agree."""
    from .objects import ModelError
    ways = {f.name: w for f in model.facts.values() if f.table == table and not f.of and f.via is None and (w := model.route(f, to)) is not None}
    if not ways:
        raise ModelError(f"{what} is a dimension of {to}, which a row of {table} does not reach: join it (`joins`) on {table}, or on a table {table} joins")
    way = next(iter(ways.values()))
    if any(w != way for w in ways.values()):
        raise ModelError(f"{what}: the facts {' and '.join(ways)} on {table} reach {to} by other joins, and the column has one value: join it on the table, by one")
    if b := next((h.to for h in way if h.to in model.bridges), None):
        raise ModelError(f"{what}: {b} is a bridge, several rows for one of {table}: a row has one date and one entity")
    if by := next((h for h in way if h.column.startswith(JOINED)), None):
        raise ModelError(f"{what}: {by.to} is reached by {as_written(by.column)}, itself read through a join, and a second value beyond it is not built: read it from a table "
                         f"{table} reaches by its own columns")
    return way


def _no_circle(model: Model, joined: Mapping[str, tuple[Joined, ...]]) -> None:
    """Refuse a column whose value is made of the rows it stands on: the first order of a person, a table of groups of the orders, as the date of an order."""
    from .objects import ModelError

    def made_from(table: str) -> Iterable[str]:
        yield from (h.to for x in joined.get(table, ()) for h in x.hops)
        if (g := model.grouped(table)) is not None:
            yield model.facts[g.of].table
        if (f := model.derived(table)) is not None and f.changes is not None:
            yield model.facts[f.changes.of].table
        yield from (t for t in (model.inputs(table) or ()))
        if (h := model.hierarchies.get(table)) is not None:
            yield from h.reads

    def visit(table: str, path: tuple[str, ...]) -> None:
        if table in path:
            circle = [*path[path.index(table):], table]
            at = next(t for t in circle if t in joined)
            raise ModelError(f"table {at}: {', '.join('{' + x.dimension + '}' for x in joined[at])}: a value read through a join is made of the rows it would stand on "
                             f"({' -> '.join(circle)}): read it from a table that is not made of them")
        for t in dict.fromkeys(made_from(table)):
            visit(t, (*path, table))
    for t in joined:
        visit(t, ())
