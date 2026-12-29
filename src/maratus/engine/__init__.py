"""The Engine: a model bound to its tables and a database. Its methods are mixins by topic over core.py (state, one statement run) and
notes.py: answers.py, differences.py, fits.py, tables.py, checks.py,
about.py."""
from __future__ import annotations

from .about import About
from .checks import Checks
from .differences import Differences
from .fits import Fits
from .tables import Tables


class Engine(Differences, Fits, Tables, Checks, About):
    """A model bound to physical tables and, optionally, to a database.

    `con` is a DuckDB connection or a path to a DuckDB file (opened read-only). Without it every query runs in a fresh
    in-memory DuckDB, which is enough when `tables` point at files: {"orders": "read_parquet('orders.parquet')"}.
    The engine keeps no state between calls; every query runs on its own cursor, so one engine can serve many threads.

    For PostgreSQL, ClickHouse, SQL Server, Trino or Oracle pass `dialect="postgres"` / `"clickhouse"` / `"mssql"` /
    `"trino"` / `"oracle"` and, to run queries, a psycopg connection, a clickhouse-connect client, a pymssql connection
    (autocommit), a Trino DB-API connection or a python-oracledb connection as `con`. Columnar answers (df, pl, arrow, numpy) come straight from DuckDB only;
    elsewhere take `run(...)` and its `Result.df()` / `Result.pl()`.

    The model's rollups are read where they answer a measure with the same numbers as its rows. Which ones are built,
    and as of which day, is read from the database at every call (`SELECT __as_of FROM rollup LIMIT 1`, a table that
    is not there is not built); `rollups={"orders_daily": "2026-03-20"}` says it instead, `rollups={}` reads none.

    `cache`: a Cache of the caller's (cache.py), off when absent: `run` (and what runs through it) answers a statement
    already answered on the same version of the data from it, without the database. The cache is the caller's object,
    as the connection is; the engine itself keeps nothing between calls.

    `profile`: what was read of the data in one explicit step, as dbt's tests (data_profile.py): an engine made with a
    connection reads it when it is made, unless `check_keys=False` or a profile is given (`engine.read_profile()` of
    another engine, a server's read once at its start): the database's catalog (table sizes, column types, keys a
    constraint enforces), then the exact checks that fit in `profile_seconds` (1 by default; 0: the catalog only),
    the most useful per row read first: whether a table's key repeats, each fact's last day with rows and its rows
    without a date or an entity, the values of dimensions that have few. It is part of the engine as the model is,
    never read again behind the caller's back: data loaded again, a new engine or a new profile. An answer that joins
    a table whose key repeats reads it one row per key (KEY_READ_ONCE, one_row.py); one whose key was not checked (no profile, or its budget
    spent) KEYS_NOT_CHECKED (repeated.py); DATA_ENDS, ROWS_WITHOUT_DATE, ROWS_WITHOUT_ENTITY and PROFILE_NOT_CHECKED
    come from the facts it reads (profile_notes.py), ENTITY_NOT_DECLARED from its catalog (undeclared.py), FILTER_MATCHED_NOTHING from a dimension's values where the
    profile has them (no probe in the statement for those).
    """
