"""What the draft asks of the tables, on a DuckDB connection: the columns of a table and their types, whether a column
is unique, how many rows of one table find no row of another, the first and last day of a date column. Each answer is
asked once. Names reach SQL quoted by sqlglot, from the parsed log, never as the log's text. A table is asked for by
its name, by a role the draft gives it (`acq_campaigns`, after `play`), or as the reader names its second occurrence in
one query (`campaigns~a`)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from sqlglot import exp

DATE_TYPES = ("DATE", "TIMESTAMP")       # a DuckDB type starting with one of these is a date of a row (TIMESTAMP WITH TIME ZONE too)


def table_sql(name: str) -> str:
    """A table's name as DuckDB reads it, each part quoted: `main.orders` -> "main"."orders"."""
    return ".".join(exp.to_identifier(p, quoted=True).sql("duckdb") for p in name.split("."))


def column_sql(name: str) -> str:
    return exp.to_identifier(name, quoted=True).sql("duckdb")


class Tables:
    """The tables of a DuckDB connection, as the draft needs them."""

    def __init__(self, con: Any):
        self.con = con
        self._columns: dict[str, dict[str, str] | None] = {}
        self._unique: dict[tuple[str, str], bool] = {}
        self._orphans: dict[tuple[str, str, str, str], int] = {}
        self._full: dict[tuple[str, str], bool] = {}
        self._days: dict[tuple[str, str], tuple[dt.date | None, dt.date | None]] = {}
        self._names: list[str] | None = None
        self._holds: dict[tuple[str, str, str, str, bool], bool] = {}
        self._before: dict[tuple[str, str, str, str, str, str], int] = {}
        self._roles: dict[str, str] = {}

    def play(self, role: str, table: str) -> None:
        """`role` is another name of `table` from now on."""
        self._roles[role] = table

    def physical(self, name: str) -> str:
        """The table a name stands for: itself, the table of a role, of an occurrence `table~alias`."""
        name = name.split("~")[0]
        return self._roles.get(name, name)

    def columns(self, table: str) -> dict[str, str] | None:
        """Column (lower case) -> its type, upper case; None when there is no such table."""
        table = self.physical(table)
        if table not in self._columns:
            try:
                rows = self.con.execute(f"DESCRIBE {table_sql(table)}").fetchall()
                self._columns[table] = {str(r[0]).lower(): str(r[1]).upper() for r in rows}
            except Exception:  # noqa: BLE001 — no such table, whatever the driver calls it
                self._columns[table] = None
        return self._columns[table]

    def is_date(self, table: str, column: str) -> bool:
        kind = (self.columns(table) or {}).get(column.lower(), "")
        return kind.startswith(DATE_TYPES)

    def dates(self, table: str) -> list[str]:
        return [c for c, t in (self.columns(table) or {}).items() if t.startswith(DATE_TYPES)]

    def unique(self, table: str, column: str) -> bool:
        """No value of the column on two rows (empty values aside: a key that is empty joins nothing)."""
        table = self.physical(table)
        key = (table, column)
        if key not in self._unique:
            c = column_sql(column)
            row = self.con.execute(f"SELECT count({c}) = count(DISTINCT {c}) FROM {table_sql(table)}").fetchone()
            self._unique[key] = bool(row and row[0])
        return self._unique[key]

    def orphans(self, table: str, column: str, other: str, key: str) -> int:
        """Rows of `table` whose `column` finds no row of `other` with that `key` (an empty value finds none): the rows an
        inner join leaves out."""
        table, other = self.physical(table), self.physical(other)
        k = (table, column, other, key)
        if k not in self._orphans:
            c, o = column_sql(column), column_sql(key)
            row = self.con.execute(f"SELECT count(*) FROM {table_sql(table)} AS t WHERE NOT EXISTS "
                                   f"(SELECT 1 FROM {table_sql(other)} AS o WHERE o.{o} = t.{c})").fetchone()
            self._orphans[k] = int(row[0]) if row else 0
        return self._orphans[k]

    def empty_keys(self, table: str, column: str, where: str) -> bool:
        """Has the table a row with an empty `column` where the condition holds (SQL by sqlglot, over its columns)?"""
        cond = f" AND ({where})" if where else ""
        return bool(self.con.execute(f"SELECT count(*) FROM {table_sql(self.physical(table))} WHERE {column_sql(column)} IS NULL{cond}").fetchone()[0])

    def full(self, table: str, column: str) -> bool:
        """No empty value in the column."""
        table = self.physical(table)
        k = (table, column)
        if k not in self._full:
            row = self.con.execute(f"SELECT count(*) = count({column_sql(column)}) FROM {table_sql(table)}").fetchone()
            self._full[k] = bool(row and row[0])
        return self._full[k]

    def days(self, table: str, column: str) -> tuple[dt.date | None, dt.date | None]:
        """The first and the last day of a date column."""
        table = self.physical(table)
        k = (table, column)
        if k not in self._days:
            c = column_sql(column)
            row = self.con.execute(f"SELECT CAST(min({c}) AS DATE), CAST(max({c}) AS DATE) FROM {table_sql(table)}").fetchone()
            self._days[k] = (row[0], row[1]) if row else (None, None)
        return self._days[k]

    def names(self) -> list[str]:
        """The tables of the connection's schema, the smaller first (by DuckDB's estimate), then its views."""
        if self._names is None:
            try:
                sizes = dict(self.con.execute("SELECT table_name, estimated_size FROM duckdb_tables() WHERE schema_name = current_schema() "
                                              "AND database_name = current_database()").fetchall())
                every = [str(r[0]) for r in self.con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = "
                                                             "current_schema() AND table_catalog = current_database()").fetchall()]
            except Exception:  # noqa: BLE001 — a connection without these catalogs: no candidates
                sizes, every = {}, []
            self._names = sorted((t.lower() for t in every), key=lambda t: (t not in sizes, sizes.get(t, 0), t))
        return self._names

    def holds_first(self, view: str, table: str, key: str, column: str, by_day: bool) -> bool:
        """Does `table.column` hold the first day of `view` (SQL written by sqlglot: a SELECT of `__key` and `__first`,
        one row per key) for every key of `table` (its unique `key`), and nothing for the keys the view has not?
        `by_day`: compared as dates (a moment against its day)."""
        table = self.physical(table)
        k = (view, table, key, column, by_day)
        if k not in self._holds:
            kq, cq = column_sql(key), column_sql(column)
            e, f = (f"CAST(e.{cq} AS DATE)", "CAST(f.__first AS DATE)") if by_day else (f"e.{cq}", "f.__first")
            row = self.con.execute(f"SELECT count(*) FROM ({view}) AS f FULL JOIN {table_sql(table)} AS e ON e.{kq} = f.__key "
                                   f"WHERE (f.__key IS NULL AND e.{cq} IS NOT NULL) OR (f.__key IS NOT NULL AND (e.{kq} IS NULL OR {e} IS DISTINCT FROM {f}))"
                                   ).fetchone()
            self._holds[k] = bool(row) and int(row[0]) == 0
        return self._holds[k]

    def before(self, fact: str, date: str, column: str, table: str, key: str, anchor: str) -> int:
        """Rows of `fact` whose day comes before their entity's `anchor` (joined by `column` = `table.key`)."""
        fact, table = self.physical(fact), self.physical(table)
        k = (fact, date, column, table, key, anchor)
        if k not in self._before:
            row = self.con.execute(f"SELECT count(*) FROM {table_sql(fact)} AS t JOIN {table_sql(table)} AS e ON e.{column_sql(key)} = t.{column_sql(column)} "
                                   f"WHERE CAST(t.{column_sql(date)} AS DATE) < CAST(e.{column_sql(anchor)} AS DATE)").fetchone()
            self._before[k] = int(row[0]) if row else 0
        return self._before[k]
