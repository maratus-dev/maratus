"""One row per key of a table whose key repeats in the data (docs/design/safe-join.md).

A join trusts the model's word that a key is unique. Where the data profile found that it repeats, the engine marks the table in its
model (`Model.repeats`), and every statement reads it by its key through a subquery with one row per value: a row joined to it is counted
once, and each column has the value all the rows of the key have, none where they differ (DAX's SELECTEDVALUE: a value when there is
one, else blank). A table whose key is unique, or was not checked, is joined as it stands: its statement does not change.

The entity's table is read so everywhere, as a fact too: an entity is one, however many rows it has. The rows of any other fact are its own:
a key that repeats there may be lines the model does not name, and none is left out of a sum."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import replace

from sqlglot import exp

from .data_types import family
from .formula import columns_in, fill
from .join_types import Compared, Converted, entity_columns
from .model import Hop, Model, Repeats, Rewritten
from .model.reads import columns_read
from .recorded import record, recording_but
from .repeated import ONCE, ROWS, keyed
from .sqltree import duckdb_text

NOT_ORDERED = ("clob", "nclob", "text", "ntext", "long")        # text that Oracle and SQL Server take no maximum of
ROW = "__r"


def with_repeats(model: Model, repeats: Mapping[str, int] | None, types: Iterable[tuple[str, str, str]], dialect: str, compared: Iterable[Compared] = (),
                 unsure: Collection[str] = ()) -> Model:
    """The model with the tables whose key repeats marked, so that they are read one row per key: `repeats`, table -> the rows too many, and `compared`,
    the columns a join converts, with how many of their values become another's (join_types.py); the model itself where none does. `unsure`: the tables whose key nobody
    counted (the budget, a load since): read one row per key too, so that a number never hangs on how long the check was allowed to take. `types`: (table,
    column, type) by the catalog. A table with a column that has no maximum on this database, or whose type is not known there, is left as it is: its
    answers say that its rows are multiplied."""
    own = {t for t in {t for t, n in (repeats or {}).items() if n > 0} | {*unsure} if t not in model.hierarchies and t not in model.bridges}
    found = [(Converted.read(x), x[-1]) for x in compared]
    if not own and not any(n for _, n in found):
        return model
    known = {(t, c): x for t, c, x in types}
    joined: dict[str, dict[tuple[str, str] | None, str]] = {}
    for c, n in found:
        if c.side is not None and n:
            joined.setdefault(c.table, {})[c.side] = c.sql
    entities = {m.entity.table for m in (model, *model.entities.values()) if m.entity is not None}

    def marked(m: Model) -> Model:
        read, keys = columns_read(m), dict(keyed(m))
        named = set(entity_columns(m))
        group = [(c, n) for c, n in found if c.side is None and (c.table, c.column) in named]
        one = {c.table: c for c, _ in group if any(n for _, n in group)}           # two values of one: every column is read in one writing
        out: dict[str, Repeats] = {}
        for t in {**keys, **joined, **one}:
            by: dict[tuple[str, str] | None, str] = {**joined.get(t, {}), **({None: one[t].sql} if t in one and one[t].column == key_of(m, t) else {})}
            if (t in own or by) and t not in m.bridges and key_of(m, t) and (booleans := _booleans(t, read.get(t, {}), known, dialect)) is not None:
                out[t] = Repeats(booleans, t in own, by, t in entities)
        facts = {f.table for f in m.facts.values()} | m.bridges
        rewritten = {t: Rewritten(c.column, c.sql, () if dialect == "duckdb" else tuple(x for (table, x) in known if table == t and x != c.column.lower()))
                     for t, c in one.items() if t in facts and t not in entities}
        return replace(m, repeats=out, rewritten=rewritten, entities={n: marked(x) for n, x in m.entities.items()}, trials={n: marked(x) for n, x in m.trials.items()},
                       unzoned=None if m.unzoned is None else replace(m.unzoned, repeats=out, rewritten=rewritten),
                       unbound=None if m.unbound is None else replace(m.unbound, repeats=out, rewritten=rewritten))
    return marked(model)


def _booleans(table: str, columns: Iterable[str], known: Mapping[tuple[str, str], str], dialect: str) -> frozenset[str] | None:
    """The columns of true and false among those read, which not every database takes a maximum of; None: a column none can be taken of."""
    if dialect == "duckdb":
        return frozenset()
    types = {c: known.get((table, c.lower())) for c in columns}
    if any(x is None or family(x) == "other" or x.strip().lower().startswith(NOT_ORDERED) and dialect in ("oracle", "mssql") for x in types.values()):
        return None
    return frozenset(c for c, x in types.items() if x is not None and family(x) == "boolean")


def one_of_each(model: Model, hop: Hop, rel: Callable[[str], str]) -> str:
    """What stands in FROM (`rel`) for the table a join inside the rows of another reads by its key, one row per value of the key, and noted so."""
    x, side = model.repeats.get(hop.to), (hop.frm, hop.column)
    if x is None or not (x.own or side in x.compared or None in x.compared):
        return written_sql(model, hop.to, rel(hop.to))
    with recording_but(ROWS + hop.to):
        rows = rel(hop.to)
    record(ONCE + hop.to)
    return one_row_sql(model, hop.to, rows, side)


def by_key(model: Model, table: str, rows: str) -> str:
    """`rows` (what stands in FROM for the table) as a statement reads them by the table's key, or an entity's by itself: one row per value of
    it where it is known to repeat, else as they are."""
    x = model.repeats.get(table)
    return one_row_sql(model, table, rows) if x is not None and (x.own or None in x.compared) else written_sql(model, table, rows)


def key_of(model: Model, table: str) -> str | None:
    """The column a table is joined by."""
    ent = model.entity
    return ent.key if ent is not None and ent.table == table else model.tables.get(table)


def one_row_sql(model: Model, table: str, rows: str, side: tuple[str, str] | None = None) -> str:
    """`rows` (what stands in FROM for the table) as one row per value of the key, with the columns the model reads; `side`: the join it is read
    for, which may compare the key converted. The entity's rows without a key stay, each its own row: they repeat nothing."""
    x, key = model.repeats[table], str(key_of(model, table))
    k = _named(key)
    value = x.compared.get(side) or x.compared.get(None) or f"{ROW}.{k}"
    names = [c for c in _read(model, table) if c != key]
    own = [f"{value} AS {k}", *(f"{_agreed(_named(c), c in x.booleans)} AS {_named(c)}" for c in names)]
    one = f"SELECT {', '.join(own)} FROM {rows} AS {ROW}"
    if not x.entity:
        return f"({one} GROUP BY {value})"
    alone = f"SELECT {', '.join([f'{value} AS {k}', *(f'{ROW}.{c} AS {c}' for c in map(_named, names))])} FROM {rows} AS {ROW} WHERE {ROW}.{k} IS NULL"
    return f"({one} WHERE {ROW}.{k} IS NOT NULL GROUP BY {value} UNION ALL {alone})"


def _read(model: Model, table: str) -> list[str]:
    """The columns the model reads of the table; of a fact on it (the entity's table may be one) those of its end and the order of its rows too."""
    out = dict.fromkeys(columns_read(model).get(table, {}))
    for f in model.facts.values():
        if f.table == table:
            texts = [*(x for x in (f.end, f.latest_end) if x), *(x for x, _ in f.ties), *(x for _, x in f.fits), *f.order_by, *f.previous_per]
            out |= dict.fromkeys(c for x in texts for c in columns_in(fill(x, lambda _: "NULL")) if c not in f.row_values)
    return list(out)


def written_sql(model: Model, table: str, rows: str) -> str:
    """`rows` with every column, the one that names the entity in the writing all of them share (`Model.rewritten`); as they are without one."""
    if (x := model.rewritten.get(table)) is None:
        return rows
    c = _named(x.column)
    given = f"{ROW}.* REPLACE ({x.sql} AS {c})" if not x.others else ", ".join([f"{x.sql} AS {c}", *(f"{ROW}.{o} AS {o}" for o in map(_named, x.others))])
    return f"(SELECT {given} FROM {rows} AS {ROW})"


def differing_t(model: Model, table: str, rows: str) -> Iterator[tuple[list[str], str]]:
    """(columns, SQL: for each, the keys whose rows differ in it) of a table read one row per key, for each way its key is compared. Rows all empty do not differ."""
    x, key = model.repeats[table], key_of(model, table)
    names = [c for c in _read(model, table) if c != key]
    for value in dict.fromkeys([*([f"{ROW}.{_named(str(key))}"] if x.own else []), *x.compared.values()]) if names else ():
        yield names, f"SELECT {', '.join(f'sum(__d{j})' for j in range(len(names)))} FROM {_differing_keys(model, table, rows, value, names)} AS __g"


def differing_rows_sql(model: Model, frm: str, joins: Iterable[Hop], columns: list[str], rel: Callable[[str], str]) -> str:
    """How many rows of the table `frm` meet, by the last of `joins`, a key whose rows differ in each of the columns: once each, whatever repeats on the way."""
    *way, last = joins
    x = model.repeats[last.to]
    value = x.compared.get((last.frm, last.column)) or x.compared.get(None) or f"{ROW}.{_named(last.key)}"
    chain = "".join(f" LEFT JOIN {one_of_each(model, h, rel)} AS {h.to} ON {h.to}.{_named(h.key)} = {h.frm}.{_named(h.column)}" for h in way)
    return (f"SELECT {', '.join(f'sum(__g.__d{j})' for j in range(len(columns)))} FROM {written_sql(model, frm, rel(frm))} AS {frm}{chain} "
            f"JOIN {_differing_keys(model, last.to, rel(last.to), value, columns)} AS __g ON __g.__k = {last.frm}.{_named(last.column)}")


def _differing_keys(model: Model, table: str, rows: str, value: str, columns: Iterable[str]) -> str:
    """The keys there several times (`__k`), each with whether its rows differ in each of the columns (`__d0`, 1 or 0)."""
    booleans = model.repeats[table].booleans
    flags = ", ".join(f"CASE WHEN {_alike(_named(c), c in booleans)} OR count({ROW}.{_named(c)}) = 0 THEN 0 ELSE 1 END AS __d{j}" for j, c in enumerate(columns))
    return f"(SELECT {value} AS __k, {flags} FROM {rows} AS {ROW} WHERE {value} IS NOT NULL GROUP BY {value} HAVING count(*) > 1)"


def _alike(column: str, boolean: bool) -> str:
    """Whether every row of the key has one value of the column."""
    c = f"CAST({ROW}.{column} AS INTEGER)" if boolean else f"{ROW}.{column}"
    return f"count({ROW}.{column}) = count(*) AND min({c}) = max({c})"


def _agreed(column: str, boolean: bool) -> str:
    """The value every row of the key has; none where two differ, or where one has none and another has."""
    value = f"max(CAST({ROW}.{column} AS INTEGER)) = 1" if boolean else f"max({ROW}.{column})"
    return f"CASE WHEN {_alike(column, boolean)} THEN {value} END"


def _named(column: str) -> str:
    return duckdb_text(exp.column(column))
