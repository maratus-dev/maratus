"""What the data profile reads of the database itself, not of the model's tables (data_profile.py): the properties that
change what an answer means (a collation that ignores case, the session's time zone, today by its clock), and a version
of each table, by which `profile` reads again only what changed. Each database says these its own way, so each has its
own statements here, as profile_catalog.py has for the catalog; a statement that fails leaves its part unknown.

A version is a text that differs once the table's rows do, or None where the database gives none that can be trusted
(the table's checks are then run again):

- DuckDB (and DuckLake tables): the rows and the sum of a hash of each row, a scan of the table, far cheaper than the
  checks it spares (distinct rows, overlaps, joins);
- PostgreSQL and pg_duckdb: the counters of rows inserted, updated and deleted (`pg_stat_user_tables`) and the file
  node, which TRUNCATE changes; the counters are sent after a transaction ends, so a change may show a moment later;
- ClickHouse: the rows, and what a write changes and a merge does not: the table's uuid, the largest block of each partition, the last mutation (table_stamps.py);
- SQL Server: the rows and the last user update (`sys.dm_db_index_usage_stats`, emptied when the server restarts: no
  update known, no version);
- Oracle (`user_tab_modifications` is written minutes late) and Trino: none.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .dialect import _texts
from .table_stamps import clickhouse_written

Rows = Callable[[str], Sequence[Any]]


@dataclass(frozen=True, slots=True)
class Server:
    """What the database said of itself. None or empty: not read, or nothing to say."""
    zone: str | None = None                     # the session's time zone
    days_ahead: int = 0                         # the database's current date less the engine's, when the profile was read
    ignores_case: str | None = None             # the collation of the whole database that compares text without its case
    columns_ignoring_case: tuple[tuple[str, str], ...] = ()    # (table, column) of a collation of its own that does (lower-case names)


_ZONE_DAY: dict[str, str] = {
    "duckdb": "SELECT current_setting('TimeZone'), CURRENT_DATE",
    "postgres": "SELECT current_setting('TimeZone'), CURRENT_DATE",
    "pg_duckdb": "SELECT current_setting('TimeZone'), CURRENT_DATE",
    "clickhouse": "SELECT timezone(), today()",
    "mssql": "SELECT CURRENT_TIMEZONE_ID(), CAST(GETDATE() AS DATE)",
    "oracle": "SELECT SESSIONTIMEZONE, CAST(CURRENT_DATE AS DATE) FROM dual",
    "trino": "SELECT current_timezone(), CURRENT_DATE",
}

_COLLATION: dict[str, str] = {      # the database's, one value: ClickHouse and Trino compare by bytes; PostgreSQL's default collation is deterministic
    "duckdb": "SELECT current_setting('default_collation')",
    "mssql": "SELECT CAST(DATABASEPROPERTYEX(DB_NAME(), 'Collation') AS NVARCHAR(128))",
    "oracle": ("SELECT CASE WHEN (SELECT value FROM nls_session_parameters WHERE parameter = 'NLS_COMP') = 'LINGUISTIC' THEN "
               "(SELECT value FROM nls_session_parameters WHERE parameter = 'NLS_SORT') END FROM dual"),
}


def _column_collations(dialect: str, names: list[str]) -> str | None:
    """The statement of the columns (table, column) whose own collation ignores case, over these tables."""
    if dialect == "mssql":
        return (f"SELECT lower(TABLE_NAME), lower(COLUMN_NAME) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = SCHEMA_NAME() "
                f"AND COLLATION_NAME LIKE '%[_]CI[_]%' AND lower(TABLE_NAME) IN ({_texts(names)})")
    if dialect in ("postgres", "pg_duckdb"):
        return (f"SELECT lower(c.relname), lower(a.attname) FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
                f"JOIN pg_catalog.pg_collation k ON k.oid = a.attcollation WHERE NOT k.collisdeterministic AND pg_catalog.pg_table_is_visible(c.oid) "
                f"AND lower(c.relname) IN ({_texts(names)})")
    return None


def _ignores_case(dialect: str, collation: str) -> bool:
    name = collation.upper()
    match dialect:
        case "duckdb":
            return "NOCASE" in name
        case "mssql":
            return "_CI" in name
        case _:
            return name.endswith(("_CI", "_AI"))


def read_server(dialect: str, names: list[str], rows: Rows, today: dt.date | None = None) -> Server:
    """The properties of the database behind the connection; a part whose statement fails is left unknown."""
    def ask(sql: str | None) -> list[Any]:
        if sql is None:
            return []
        try:
            return list(rows(sql))
        except Exception:  # noqa: BLE001 — a property this database or connection does not say: nothing is noted of it
            return []
    zone: str | None = None
    ahead = 0
    if got := ask(_ZONE_DAY.get(dialect)):
        z, day = got[0][0], got[0][1]
        zone = None if z is None else str(z)
        if day is not None:
            day = day.date() if isinstance(day, dt.datetime) else day if isinstance(day, dt.date) else dt.date.fromisoformat(str(day)[:10])
            ahead = (day - (today or dt.date.today())).days
    whole = ask(_COLLATION.get(dialect))
    collation = str(whole[0][0]) if whole and whole[0][0] else None
    columns = ask(_column_collations(dialect, names)) if names else []
    return Server(zone, ahead, collation if collation and _ignores_case(dialect, collation) else None,
                  tuple(sorted((str(t), str(c)) for t, c in columns)))


def _version_sql(dialect: str, name: str, rel: str) -> str | None:
    match dialect:
        case "duckdb":
            return f"SELECT count(*), CAST(sum(hash(__v)) AS VARCHAR) FROM {rel} AS __v"
        case "postgres" | "pg_duckdb":
            return (f"SELECT n_tup_ins, n_tup_upd, n_tup_del, pg_catalog.pg_relation_filenode(relid) FROM pg_catalog.pg_stat_user_tables "
                    f"WHERE relid = to_regclass({_texts([name])})")
        case "clickhouse":
            return (f"SELECT w.*, (SELECT sum(rows) FROM system.parts WHERE active AND database = currentDatabase() AND lower(table) = {_texts([name])}) "
                    f"FROM ({clickhouse_written([name])}) AS w")          # a merge may drop rows that others replace: not another key, other rows to count
        case "mssql":
            return (f"SELECT (SELECT SUM(rows) FROM sys.partitions WHERE object_id = OBJECT_ID({_texts([name])}) AND index_id IN (0, 1)), "
                    f"MAX(last_user_update) FROM sys.dm_db_index_usage_stats WHERE database_id = DB_ID() AND object_id = OBJECT_ID({_texts([name])}) "
                    "HAVING MAX(last_user_update) IS NOT NULL")
        case _:
            return None


def table_version(dialect: str, name: str, rel: str, rows: Rows) -> str | None:
    """The version of the table (`name`: its plain name; `rel`: what stands in FROM), or None (the module's docstring)."""
    if (sql := _version_sql(dialect, name, rel)) is None:
        return None
    try:
        got = list(rows(sql))
    except Exception:  # noqa: BLE001 — not said: the table's checks run again
        return None
    return "|".join(map(str, got[0])) if got else None
