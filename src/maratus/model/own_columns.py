"""`columns` of a table: SQL over its row under a name of the model (`clients: {columns: {client_id: '"Client ID"'}}`), for a column whose own name the model
cannot write (a space, a word of SQL) and for a value the table does not keep. Everything that names a column then names it: a key, a join, a date, an entity.
The rules in SEMANTICS.md, section 1, and docs/design/names-from-outside.md."""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from ..formula import FormulaError, _parse, columns_in, dimensions_of, qualify, requalify
from .error import ModelError
from .facts import Columns
from .keys import _ident, _mapping
from .refs import IDENT

if TYPE_CHECKING:
    from .objects import Model

# what has columns of its own to give a name to in another place
NAMED_ELSEWHERE = {"table": "{t} is a role of {v}, whose rows it reads: write them on {v}", "groups": "a table of groups names its own in `groups.columns`",
                   "union": "a union names its own in `union.columns`", "sql": "a table given by SQL names its own in the SELECT", "hierarchy": "write them on the nodes' table"}


def own_columns(t: str, v: Mapping[str, Any]) -> Columns:
    """`columns: {name: SQL}` of the table `t`."""
    what = f"table {t}: columns"
    if why := next((said.format(t=t, v=v[k]) for k, said in NAMED_ELSEWHERE.items() if v.get(k) is not None and v[k] != t), None):
        raise ModelError(f"{what}: {why}")
    written = _mapping(v["columns"], what)
    return tuple((_ident(n, what), _value(f"{what}.{n}", t, n, x, written)) for n, x in written.items())


def _value(what: str, table: str, name: str, value: Any, others: Mapping[str, Any]) -> str:
    quotes = "; a name of the database with a space, or a word of SQL, stands in double quotes inside YAML's own: client_id: '\"Client ID\"'"
    if not isinstance(value, str) or not value.strip():
        raise ModelError(f"{what}: a column of {table}, or SQL over its row, got {value!r}{quotes}")
    text = value.strip()
    if read := dimensions_of(text):
        raise ModelError(f"{what}: reads {{{read[0]}}}; it reads the columns of {table} only: a fact's `date` and `entity` take a {{dimension}} themselves")
    try:
        tree = _parse(text)
        qualify(text, table)
        reads = columns_in(text)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}{quotes}") from e
    if isinstance(tree, exp.Alias) or not reads:
        raise ModelError(f"{what}: {text} is no column and no SQL over one{quotes}")
    if found := next(tree.find_all(exp.AggFunc, exp.Window, exp.Query), None):
        raise ModelError(f"{what}: {found.sql(dialect='duckdb')} reads other rows; it is a value of the row's own columns")
    from .tables import _own_table
    _own_table(text, table, what, "a value of another table is a {dimension}")
    if same := next((c for c in reads if c.lower() in {str(n).lower() for n in others}), None):
        raise ModelError(f"{what}: reads {same}, " + (f"the column it would stand beside under one name: give it another ({name}_read)" if same.lower() == name.lower()
                                                     else "another of `columns`: write its SQL here"))
    return text


def check_own_columns(model: Model) -> None:
    """A value made of a moment whose zone is told: in which zone would its SQL read it. A column alone is that moment itself."""
    for t, columns in model.columns.items():
        held = model.zoned.get(t, frozenset()) | {z.column for z in model.zones_in(t)}
        for n, sql in columns:
            if instant := next((c for c in columns_in(sql) if c in held), None):
                raise ModelError(f"table {t}: columns.{n}: reads {instant}, a moment read in a zone (`zoned`, `zone`), and which zone this SQL reads it in is not said: write it where it is "
                                 f"read, in a dimension or a measure" + (f"; a new name of the column alone stands in `zoned` itself ({n})" if IDENT.fullmatch(sql) else ""))


def bare_name(sql: str) -> str | None:
    """The column that SQL names alone (`"Client ID"`), None for any other."""
    tree = _parse(sql)
    return tree.name if isinstance(tree, exp.Column) and not tree.table else None


def own_columns_sql(table: str, rows: str, columns: Columns) -> str:
    """`rows`, what stands in FROM for `table`, with the columns."""
    return f"({_head(table, columns)}{rows} AS {rows_alias(table)})"


def has_own_columns(source: str, table: str, columns: Columns) -> bool:
    """Whether what stands in FROM has them already (some rows of the table cut out of it, a contract's)."""
    return f"({_head(table, columns)}" in source


def rows_alias(table: str) -> str:
    """The table's own rows where the engine adds columns to them. Not its name: a measure may have that (`items`), and ClickHouse reads `items.*`
    as every part of the column `items` of the answer, which it looks for through the queries around."""
    return f"__of_{table}"


def _head(table: str, columns: Columns) -> str:
    own = rows_alias(table)
    return f"SELECT {', '.join(f'({requalify(sql, table, own)}) AS {n}' for n, sql in columns)}, {own}.* FROM "
