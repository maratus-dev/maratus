"""What the database's own catalog says of the tables a model reads, for the data profile (data_profile.py): the size of
each table, the type of each column, the keys a declared constraint makes unique, and an estimate of the distinct
values of a column where the database keeps one. Metadata only, never a pass over the rows: the first step of the
profile, before any exact check.

Each database writes its catalog differently, so each has its own statements here (the dialect's other methods write
the answers' SQL; these are read once, when the profile is read):

- DuckDB: `duckdb_tables()` (its estimated size), `duckdb_columns()`, `duckdb_constraints()`;
- PostgreSQL and pg_duckdb (which reads PostgreSQL's tables): `pg_class.reltuples`, `information_schema.columns`,
  `information_schema.table_constraints` with `key_column_usage`, `pg_stats.n_distinct`;
- ClickHouse: `system.parts` (rows of the active parts), `system.columns`; it enforces no key;
- SQL Server: `sys.partitions`, `INFORMATION_SCHEMA.COLUMNS`, `INFORMATION_SCHEMA.TABLE_CONSTRAINTS` with `KEY_COLUMN_USAGE`;
- Oracle: `user_tables.num_rows` (as of the last statistics), `user_tab_columns`, `user_constraints` that are enabled and
  validated, with `user_cons_columns`;
- Trino: `information_schema.columns`; no size without a statistics call per table, and no key it enforces.

A part a database's catalog does not give is None: "not read on this database", and the profile says so. Only tables
read by a plain name (`orders`, not `read_parquet(...)` or `lake.orders`) are looked up, in the schema a plain name is
read from; a table is matched by its name, case aside.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .dialect import _texts

Sql = Callable[[list[str]], str]


@dataclass(frozen=True, slots=True)
class Reads:
    """The statements one database's catalog is read with, each over the lower-case names of tables; None: the catalog
    does not say it. Each statement's rows: sizes (name, rows), columns (name, column, type), keys (name, constraint,
    column), distinct (name, column, estimate: a count, or minus a fraction of the rows as PostgreSQL writes it)."""
    sizes: Sql | None
    columns: Sql | None
    keys: Sql | None
    distinct: Sql | None = None
    enforces: bool = False          # a PRIMARY KEY or UNIQUE constraint is enforced: no row repeats its key


def _duckdb_sizes(names: list[str]) -> str:
    return (f"SELECT lower(table_name), estimated_size FROM duckdb_tables() WHERE database_name = current_database() "
            f"AND schema_name = current_schema() AND lower(table_name) IN ({_texts(names)})")


def _duckdb_columns(names: list[str]) -> str:
    return (f"SELECT lower(table_name), lower(column_name), data_type FROM duckdb_columns() WHERE database_name = current_database() "
            f"AND schema_name = current_schema() AND lower(table_name) IN ({_texts(names)})")


def _duckdb_keys(names: list[str]) -> str:
    return (f"SELECT lower(table_name), constraint_name, lower(unnest(constraint_column_names)) FROM duckdb_constraints() "
            f"WHERE database_name = current_database() AND schema_name = current_schema() "
            f"AND constraint_type IN ('PRIMARY KEY', 'UNIQUE') AND lower(table_name) IN ({_texts(names)})")


def _pg_sizes(names: list[str]) -> str:
    return (f"SELECT lower(c.relname), c.reltuples FROM pg_catalog.pg_class c WHERE lower(c.relname) IN ({_texts(names)}) "
            f"AND c.relkind IN ('r', 'p', 'm') AND pg_catalog.pg_table_is_visible(c.oid) AND c.reltuples >= 0")


def _info_columns(schema: str) -> Sql:
    def sql(names: list[str]) -> str:
        return (f"SELECT lower(table_name), lower(column_name), data_type FROM information_schema.columns "
                f"WHERE table_schema = {schema} AND lower(table_name) IN ({_texts(names)})")
    return sql


def _info_keys(schema: str) -> Sql:
    def sql(names: list[str]) -> str:
        return (f"SELECT lower(tc.table_name), tc.constraint_name, lower(k.column_name) FROM information_schema.table_constraints tc "
                f"JOIN information_schema.key_column_usage k ON k.constraint_name = tc.constraint_name "
                f"AND k.table_schema = tc.table_schema AND k.table_name = tc.table_name "
                f"WHERE tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE') AND tc.table_schema = {schema} AND lower(tc.table_name) IN ({_texts(names)})")
    return sql


def _pg_distinct(names: list[str]) -> str:
    return (f"SELECT lower(tablename), lower(attname), n_distinct FROM pg_catalog.pg_stats WHERE schemaname = current_schema() "
            f"AND lower(tablename) IN ({_texts(names)})")


def _ch_sizes(names: list[str]) -> str:
    return (f"SELECT lower(table), sum(rows) FROM system.parts WHERE active AND database = currentDatabase() "
            f"AND lower(table) IN ({_texts(names)}) GROUP BY table")


def _ch_columns(names: list[str]) -> str:
    return (f"SELECT lower(table), lower(name), type FROM system.columns WHERE database = currentDatabase() "
            f"AND lower(table) IN ({_texts(names)})")


def _mssql_sizes(names: list[str]) -> str:
    return (f"SELECT lower(t.name), SUM(p.rows) FROM sys.tables t JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0, 1) "
            f"WHERE t.schema_id = SCHEMA_ID() AND lower(t.name) IN ({_texts(names)}) GROUP BY t.name")


def _mssql_keys(names: list[str]) -> str:
    return _info_keys("SCHEMA_NAME()")(names).replace("information_schema", "INFORMATION_SCHEMA")


def _oracle_sizes(names: list[str]) -> str:
    return f"SELECT lower(table_name), num_rows FROM user_tables WHERE num_rows IS NOT NULL AND lower(table_name) IN ({_texts(names)})"


def _oracle_columns(names: list[str]) -> str:
    return f"SELECT lower(table_name), lower(column_name), data_type FROM user_tab_columns WHERE lower(table_name) IN ({_texts(names)})"


def _oracle_keys(names: list[str]) -> str:
    return (f"SELECT lower(c.table_name), c.constraint_name, lower(cc.column_name) FROM user_constraints c "
            f"JOIN user_cons_columns cc ON cc.constraint_name = c.constraint_name AND cc.table_name = c.table_name "
            f"WHERE c.constraint_type IN ('P', 'U') AND c.status = 'ENABLED' AND c.validated = 'VALIDATED' "
            f"AND lower(c.table_name) IN ({_texts(names)})")


READS: dict[str, Reads] = {
    "duckdb": Reads(_duckdb_sizes, _duckdb_columns, _duckdb_keys, enforces=True),
    "postgres": Reads(_pg_sizes, _info_columns("current_schema()"), _info_keys("current_schema()"), _pg_distinct, enforces=True),
    "pg_duckdb": Reads(_pg_sizes, _info_columns("current_schema()"), _info_keys("current_schema()"), _pg_distinct, enforces=True),
    "clickhouse": Reads(_ch_sizes, _ch_columns, None),
    "mssql": Reads(_mssql_sizes, lambda n: _info_columns("SCHEMA_NAME()")(n).replace("information_schema", "INFORMATION_SCHEMA"), _mssql_keys, enforces=True),
    "oracle": Reads(_oracle_sizes, _oracle_columns, _oracle_keys, enforces=True),
    "trino": Reads(None, _info_columns("current_schema"), None),
}


@dataclass(frozen=True, slots=True)
class Catalog:
    """What the catalog said, by the lower-case name of a table; a part None was not read (the reason in `unread`)."""
    sizes: dict[str, int] | None
    columns: dict[str, dict[str, str]] | None             # table -> column -> type
    keys: dict[str, list[frozenset[str]]] | None          # table -> the column sets a constraint it enforces makes unique
    distinct: dict[str, dict[str, float]] | None          # table -> column -> distinct values (a negative: a fraction of the rows)
    unread: tuple[str, ...] = ()                          # the parts not read, and why

    def unique(self, name: str, key: str) -> bool:
        """Whether a constraint the database enforces makes the column unique (a constraint on more columns does not)."""
        return self.keys is not None and frozenset([key.lower()]) in self.keys.get(name.lower(), [])

    def size(self, name: str) -> int | None:
        return None if self.sizes is None else self.sizes.get(name.lower())

    def text(self, name: str, column: str) -> bool:
        """Whether the column holds text by the catalog; true where it does not say."""
        kind = (self.columns or {}).get(name.lower(), {}).get(column.lower())
        return kind is None or any(x in kind.lower() for x in ("char", "text", "string", "enum", "clob"))

    def few(self, name: str, column: str, most: int) -> bool | None:
        """Whether the column has at most `most` distinct values by the database's statistics; None: they do not say."""
        if self.distinct is None or (n := self.distinct.get(name.lower(), {}).get(column.lower())) is None:
            return None
        rows = self.size(name)
        estimate = -n * rows if n < 0 and rows is not None else n if n >= 0 else None
        return None if estimate is None else estimate <= most


def planned_rows(rel: str, rows: Callable[[str], Sequence[Any]]) -> int | None:
    """How many rows DuckDB's plan expects of a relation its catalog does not list (a file's own metadata, most often): nothing is read."""
    try:
        plan = str(rows(f"EXPLAIN (FORMAT json) SELECT * FROM {rel} AS __r")[0][1])
    except Exception:  # noqa: BLE001 — a relation that cannot be read: its size is not known
        return None
    found = [int(n) for n in re.findall(r'"Estimated Cardinality": "(\d+)"', plan)]
    return max(found, default=None)


DATABASE: dict[str, str] = {     # the name of the database a connection reads: what a profile was read from
    "duckdb": "SELECT current_database()", "postgres": "SELECT current_database()", "pg_duckdb": "SELECT current_database()",
    "clickhouse": "SELECT currentDatabase()", "mssql": "SELECT DB_NAME()", "oracle": "SELECT SYS_CONTEXT('USERENV', 'DB_NAME') FROM dual",
    "trino": "SELECT current_catalog"}


def database(dialect: str, rows: Callable[[str], Sequence[Any]]) -> str | None:
    """The name of the database the connection reads (None: it does not say, or the statement fails)."""
    sql = DATABASE.get(dialect)
    try:
        got = rows(sql) if sql is not None else []
    except Exception:  # noqa: BLE001 — not said: the profile is matched by its relations only
        return None
    return str(got[0][0]) if got and got[0][0] is not None else None


def read_catalog(dialect: str, names: Sequence[str], rows: Callable[[str], Sequence[Any]]) -> Catalog:
    """The catalog of the tables of these plain names (`rows` runs a statement on the connection). A part whose statement
    fails (a catalog this connection may not read) is not read, with the database's words."""
    reads = READS.get(dialect)
    if reads is None:
        return Catalog(None, None, None, None, (f"the catalog is not read on {dialect}",))
    wanted = sorted({n.lower() for n in names})
    unread: list[str] = []

    def run(part: str, sql: Sql | None) -> list[Any] | None:
        if sql is None:
            unread.append(f"{part}: not read on {dialect}")
            return None
        if not wanted:
            return []
        try:
            return list(rows(sql(wanted)))
        except Exception as e:  # noqa: BLE001 — a catalog this connection cannot read: that part is not read
            unread.append(f"{part}: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}")
            return None
    sizes = run("sizes", reads.sizes)
    columns = run("column types", reads.columns)
    keys = run("constraints", reads.keys if reads.enforces else None)
    distinct = run("distinct values", reads.distinct) if reads.distinct is not None else None
    by_constraint: dict[tuple[str, str], set[str]] = {}
    for t, c, col in keys or []:
        by_constraint.setdefault((str(t), str(c)), set()).add(str(col))
    unique: dict[str, list[frozenset[str]]] = {}
    for (t, _), cols in by_constraint.items():
        unique.setdefault(t, []).append(frozenset(cols))
    typed: dict[str, dict[str, str]] = {}
    for t, c, ty in columns or []:
        typed.setdefault(str(t), {})[str(c)] = str(ty)
    counted: dict[str, dict[str, float]] = {}
    for t, c, n in distinct or []:
        if n is not None:
            counted.setdefault(str(t), {})[str(c)] = float(n)
    return Catalog(None if sizes is None else {str(t): int(n) for t, n in sizes if n is not None},
                   None if columns is None else typed, None if keys is None else unique,
                   None if distinct is None else counted, tuple(unread))
