"""Databases besides DuckDB for the test suite: the same synthetic tables copied into PostgreSQL, ClickHouse, SQL Server, Trino
and Oracle.

Connections come from the environment and default to the local test setup:
    MARATUS_PG  = "host=127.0.0.1 port=5432 dbname=maratus_test user=bench password=bench"
    MARATUS_CH  = "127.0.0.1:8123/maratus_test"
    MARATUS_MSSQL = "sa:Bench_bench1@127.0.0.1:1433/maratus_test"
    MARATUS_TRINO = "127.0.0.1:18080/memory"      (host:port/catalog; a catalog where CREATE TABLE AS works)
    MARATUS_ORACLE = "127.0.0.1:1521/FREEPDB1" (MARATUS_ORACLE_ADMIN, MARATUS_ORACLE_PASSWORD: system, bench_bench1)
A database that cannot be reached is skipped, not failed, unless MARATUS_REQUIRE names it (CI: "postgres,clickhouse"). Parallel workers (pytest -n) each get their own PostgreSQL
schema, ClickHouse and SQL Server database, Trino schema and Oracle user, so that they never drop each other's tables; MARATUS_TEST_PREFIX (letters, digits, _) sets
the same apart for several checkouts run at once.
Every statement is cut after MARATUS_QUERY_TIMEOUT seconds (default 30): the test tables hold a few thousand rows, so a statement
that runs longer has a bad plan, and it must fail the test rather than hold the whole run.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import socket
from collections.abc import Mapping
from decimal import Decimal
from functools import cache
from typing import Any

from maratus.dialect import SqlServer as SqlServerSQL

PG = os.environ.get("MARATUS_PG", "host=127.0.0.1 port=5432 dbname=maratus_test user=bench password=bench connect_timeout=2")
CH = os.environ.get("MARATUS_CH", "127.0.0.1:8123/maratus_test")
MSSQL = os.environ.get("MARATUS_MSSQL", "sa:Bench_bench1@127.0.0.1:1433/maratus_test")
TRINO = os.environ.get("MARATUS_TRINO", "127.0.0.1:18080/memory")
ORA = os.environ.get("MARATUS_ORACLE", "127.0.0.1:1521/FREEPDB1")     # the admin (system) creates a user per worker, the tests run as it
ORA_ADMIN, ORA_PASSWORD = os.environ.get("MARATUS_ORACLE_ADMIN", "system"), os.environ.get("MARATUS_ORACLE_PASSWORD", "bench_bench1")
WORKER = os.environ.get("MARATUS_TEST_PREFIX", "") + os.environ.get("PYTEST_XDIST_WORKER", "main")   # a prefix per checkout
TIMEOUT = int(os.environ.get("MARATUS_QUERY_TIMEOUT", "30"))
CH_MEMORY = 2_000_000_000        # bytes a statement of ClickHouse may take while it runs: over a few thousand rows, more is a bad plan

CH_TYPES = {"INTEGER": "Int32", "BIGINT": "Int64", "HUGEINT": "Int128", "DOUBLE": "Float64", "FLOAT": "Float32",
            "VARCHAR": "String", "DATE": "Date32", "BOOLEAN": "Bool", "DECIMAL(18,2)": "Decimal(18, 2)",
            "TIMESTAMP": "DateTime64(6, 'UTC')",   # wall-clock times as in DuckDB, not shown in the server's time zone
            "TIMESTAMP WITH TIME ZONE": "DateTime64(6, 'UTC')"}    # an instant: every DateTime of ClickHouse is one


Types = Mapping[str, Mapping[str, str]]        # table -> column -> the database's own type for it, where the loader's is not wanted (fields_sweep.py)
NONE: Types = {}


def _ch_type(kind: str) -> str:
    return f"Decimal({kind[8:-1]})" if kind.startswith("DECIMAL(") else CH_TYPES[kind]


def _columns(duck, table: str) -> list[tuple[str, str]]:
    return [(r[0], r[1]) for r in duck.execute(f'DESCRIBE "{table}"').fetchall()]


def _low(name: str) -> str:
    """A column's name as PostgreSQL and Trino read it without quotes, in quotes: a word of SQL (start, date) is a name too."""
    return f'"{name.lower()}"'


class Postgres:
    name = "postgres"
    schema = f"w_{WORKER}"

    def __init__(self):
        import psycopg
        self.con = psycopg.connect(PG, autocommit=True)
        self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
        self.con.execute(f"SET search_path = {self.schema}")
        self.con.execute(f"SET statement_timeout = '{TIMEOUT}s'")

    def load(self, duck, tables: list[str], types: Types = NONE) -> None:
        for t in tables:
            cols = _columns(duck, t)
            self.con.execute(f"DROP TABLE IF EXISTS {t} CASCADE")      # with the views a test made over it
            pg_type = {"DOUBLE": "DOUBLE PRECISION", "HUGEINT": "NUMERIC"}
            self.con.execute(f"CREATE TABLE {t} ({', '.join(f'{_low(c)} {types.get(t, NONE).get(c) or pg_type.get(ty, ty)}' for c, ty in cols)})")
            rows = duck.execute(f'SELECT * FROM "{t}"').fetchall()
            with self.con.cursor() as cur, cur.copy(f"COPY {t} FROM STDIN") as copy:
                for r in rows:
                    copy.write_row(r)
            self.con.execute(f"ANALYZE {t}")

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        return self.con.execute(sql).fetchall()


class PgDuckDB(Postgres):
    """PostgreSQL with pg_duckdb: the same tables, every statement executed by DuckDB inside PostgreSQL. A statement
    DuckDB fails to plan is run by PostgreSQL with a warning ("(PGDuckDB/CreatePlan) Prepared query returned an
    error: ..."): the test fails on it (FellBack), so that the tests of pg_duckdb test DuckDB."""
    name = "pg_duckdb"
    schema = f"w_{WORKER}_duck"

    def __init__(self):
        super().__init__()
        ext = self.con.execute("SELECT extnamespace::regnamespace::text FROM pg_extension WHERE extname = 'pg_duckdb'").fetchone()
        if not ext:
            raise RuntimeError("pg_duckdb is not installed in this database")
        self.con.execute(f"SET search_path = {self.schema}, {ext[0]}")    # the extension's functions (approx_count_distinct)
        self.said: list[str] = []
        self.con.add_notice_handler(lambda d: self.said.append(d.message_primary or "") if (d.message_primary or "").startswith("(PGDuckDB/") else None)

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        self.said.clear()
        with self.con.transaction():
            self.con.execute("SET LOCAL duckdb.force_execution = true")
            rows = self.con.execute(sql).fetchall()
        if self.said:
            raise FellBack(self.said[0].split("\n")[0])
        return rows


class FellBack(RuntimeError):
    """pg_duckdb ran a statement on PostgreSQL: DuckDB could not plan it (its warning)."""


def _zeros_under_nulls(column, of):
    """A column with nothing but 0 under its empty values."""
    import pyarrow as pa
    return pa.array(column.to_pylist(), type=of)


class ClickHouse:
    name = "clickhouse"
    all_nullable = False            # every column Nullable, as tables made without a thought of it (explain_sweep.py --types nullable)

    def __init__(self):
        import clickhouse_connect
        host, _, rest = CH.partition(":")
        port, _, database = rest.partition("/")
        database = f"{database or 'maratus_test'}_{WORKER}"
        admin = clickhouse_connect.get_client(host=host, port=int(port or 8123), connect_timeout=2)
        admin.command(f"CREATE DATABASE IF NOT EXISTS {database}")
        self.client = clickhouse_connect.get_client(host=host, port=int(port or 8123), database=database, autogenerate_session_id=False,
                                                    connect_timeout=2, send_receive_timeout=2 * TIMEOUT, settings={"join_use_nulls": 1, "max_execution_time": TIMEOUT, "max_memory_usage": CH_MEMORY,
                                                              "max_query_size": 4_000_000})   # as README says: the largest requests pass 256 KiB

    def load(self, duck, tables: list[str], types: Types = NONE) -> None:
        for t in tables:
            cols = _columns(duck, t)
            self.client.command(f"DROP TABLE IF EXISTS {t}")
            counts = ", ".join(f'count("{c}")' for c, _ in cols)
            held = duck.execute(f'SELECT count(*), {counts} FROM "{t}"').fetchall()[0]
            # a column is Nullable only when its rows hold a NULL, as people make their tables: over one that cannot hold it ClickHouse gives 0 where
            # SQL gives NULL (past the last row, over no rows), and with every column Nullable no test could tell (24 Dec 2026). An empty table: all
            kinds = {c: _ch_type(ty) if n == held[0] > 0 and not self.all_nullable else f"Nullable({_ch_type(ty)})" for (c, ty), n in zip(cols, held[1:], strict=True)}
            for c, to in types.get(t, NONE).items():
                low, of = to.startswith("LowCardinality("), to.removeprefix("LowCardinality(").removesuffix(")") if to.startswith("LowCardinality(") else to
                of = f"Nullable({of})" if kinds[c].startswith("Nullable(") else of
                kinds[c] = f"LowCardinality({of})" if low else of
            made = ", ".join(f'"{c}" {kind}' for c, kind in kinds.items())
            self.client.command(f"CREATE TABLE {t} ({made}) ENGINE = MergeTree ORDER BY tuple()")
            # a Float64 put into a Decimal is cut there, not rounded: 16.07 became 16.06
            shown = ", ".join(f'CAST("{c}" AS DECIMAL{kinds[c][kinds[c].index("Decimal") + 7:].rstrip(")")}))' + f' AS "{c}"' if ty == "DOUBLE" and "Decimal(" in kinds[c] else f'"{c}"' for c, ty in cols)
            table = duck.sql(f'SELECT {shown} FROM "{t}"').to_arrow_table()
            for j, field in enumerate(table.schema):          # what stands under an empty day, time or number with a fraction is any number, and ClickHouse before 26.9 counts with it
                if table.column(j).null_count and str(field.type).startswith(("date", "timestamp", "decimal", "double", "float")):
                    table = table.set_column(j, field, [_zeros_under_nulls(table.column(j), field.type)])
            self.client.insert_arrow(t, table)

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in self.client.query(sql).result_rows]


MSSQL_TYPES = {"DOUBLE": "FLOAT", "FLOAT": "REAL", "HUGEINT": "DECIMAL(38, 0)", "VARCHAR": "VARCHAR(4000) COLLATE Latin1_General_100_BIN2_UTF8", "BOOLEAN": "BIT",
               "TIMESTAMP": "DATETIME2(6)", "TIMESTAMP WITH TIME ZONE": "DATETIMEOFFSET(6)"}


def _json(v: Any) -> Any:
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return str(v) if isinstance(v, Decimal) else v


class SqlServer:
    """SQL Server 2022: a database per worker, dropped when the session ends. Its names and literals in UTF-8 (text of
    any language in a VARCHAR), case aside as on most servers; the text columns binary, so that they compare and sort as
    in DuckDB (by code point, 'a' apart from 'A')."""
    name = "mssql"

    def __init__(self):
        import pymssql
        login, _, rest = MSSQL.rpartition("@")
        user, _, password = login.partition(":")
        server, _, database = rest.partition("/")
        host, _, port = server.partition(":")
        self.database = f"{database or 'maratus_test'}_{WORKER}"
        self.connect = lambda db: pymssql.connect(server=host, port=port or "1433", user=user, password=password, login_timeout=2,
                                                  timeout=TIMEOUT, autocommit=True, database=db)
        self.con = self.connect("master")
        self.con.cursor().execute(f"IF DB_ID('{self.database}') IS NULL CREATE DATABASE [{self.database}] COLLATE Latin1_General_100_CI_AS_SC_UTF8")
        self.con.close()
        self.con = self.connect(self.database)

    def load(self, duck, tables: list[str], types: Types = NONE) -> None:
        cur = self.con.cursor()
        for t in tables:
            cols = _columns(duck, t)
            cur.execute(f"DROP TABLE IF EXISTS [{t}]")
            cur.execute(f"CREATE TABLE [{t}] ({', '.join(f'[{c}] {types.get(t, NONE).get(c) or MSSQL_TYPES.get(ty, ty)}' for c, ty in cols)})")
            # the rows as JSON texts read by OPENJSON: a VALUES of many rows takes SQL Server seconds to compile
            shape = ", ".join(f"[{c}] {MSSQL_TYPES.get(ty, ty).split(' COLLATE')[0]} '$[{j}]'" for j, (c, ty) in enumerate(cols))
            rows = duck.execute(f'SELECT * FROM "{t}"')
            while part := rows.fetchmany(5000):
                said = json.dumps([[_json(v) for v in r] for r in part])
                cur.execute(f"INSERT INTO [{t}] SELECT * FROM OPENJSON(N'{said.replace(chr(39), chr(39) * 2)}') WITH ({shape})")

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        try:
            cur = self.con.cursor()
            cur.execute(sql)
            return SqlServerSQL().fetch(cur)     # as the engine reads them: the lowest FLOAT is minus infinity
        except Exception:
            if not self.con._conn.connected:         # pymssql drops the connection when a statement is cut: a new one for the next
                self.con = self.connect(self.database)
            raise

    def close(self) -> None:
        cur = self.con.cursor()
        cur.execute(f"USE master; ALTER DATABASE [{self.database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [{self.database}]")
        self.con.close()


TRINO_TYPES = {"DOUBLE": "DOUBLE", "FLOAT": "REAL", "HUGEINT": "DECIMAL(38, 0)", "TIMESTAMP": "TIMESTAMP(6)",
               "TIMESTAMP WITH TIME ZONE": "TIMESTAMP(6) WITH TIME ZONE"}


def _trino_literal(v: Any) -> str:
    """A value of a DuckDB row as a Trino literal (a float is DOUBLE '...': a plain 1.5 is a DECIMAL in Trino)."""
    match v:
        case None:
            return "NULL"
        case bool():
            return "TRUE" if v else "FALSE"
        case int():
            return str(v)
        case float() if not math.isfinite(v):     # Trino reads no 'nan' or 'inf' literal
            return "nan()" if math.isnan(v) else "infinity()" if v > 0 else "-infinity()"
        case float():
            return f"DOUBLE '{v!r}'"
        case Decimal():
            return f"DECIMAL '{v}'"
        case dt.datetime():
            return f"TIMESTAMP '{v.isoformat(sep=' ')}'"
        case dt.date():
            return f"DATE '{v.isoformat()}'"
        case _:
            return "'" + str(v).replace("'", "''") + "'"


class Trino:
    """Trino's memory catalog: a schema per worker; the tables loaded by INSERT ... VALUES (no COPY, no transactions)."""
    name = "trino"
    schema = f"w_{WORKER}".lower()

    def __init__(self):
        import trino
        host, _, rest = TRINO.partition(":")
        port, _, catalog = rest.partition("/")
        args = {"host": host, "port": int(port or 8080), "user": "maratus_test", "catalog": catalog or "memory", "request_timeout": TIMEOUT + 10}
        trino.dbapi.connect(**args).cursor().execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
        # one driver per stage: Trino 484 runs each driver on a thread of its own, and a statement of a hundred stages
        # with 8 drivers each passed the 2 048 threads its container may start, which ended the server
        self.con = trino.dbapi.connect(**args, schema=self.schema, session_properties={
            "query_max_run_time": f"{TIMEOUT}s", "task_concurrency": "1", "query_max_stage_count": "700"})       # 150 by default: a large request passes it (docs/databases.md)

    def load(self, duck, tables: list[str], types: Types = NONE) -> None:
        for t in tables:
            cols = _columns(duck, t)
            self.query(f"DROP TABLE IF EXISTS {t}")
            kinds = {c: types.get(t, NONE).get(c) or TRINO_TYPES.get(ty, ty) for c, ty in cols}
            self.query(f"CREATE TABLE {t} ({', '.join(f'{_low(c)} {kind}' for c, kind in kinds.items())})")
            read = ", ".join(f"CAST({_low(c)} AS {kind})" for c, kind in kinds.items())
            rows = duck.execute(f'SELECT * FROM "{t}"').fetchall()
            shown = ["(" + ", ".join(map(_trino_literal, r)) + ")" for r in rows]
            step = min(2000, 900_000 // max(map(len, shown), default=1))        # a statement of Trino holds a million characters
            for at in range(0, len(rows), step):
                self.query(f"INSERT INTO {t} SELECT {read} FROM (VALUES {', '.join(shown[at:at + step])}) AS v ({', '.join(map(_low, kinds))})")

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        from trino.exceptions import TrinoUserError
        cur = self.con.cursor()
        try:
            cur.execute(sql)
        except TrinoUserError as e:
            if e.error_name == "QUERY_HAS_TOO_MANY_STAGES":
                raise TooManyStages(e.message) from e
            raise
        return [tuple(r) for r in cur.fetchall()]


class TooManyStages(RuntimeError):
    """Trino refused a statement for its number of stages (exchanges between parts of the plan; at most 150 by default,
    the server's query.max-stage-count): the database's limit, not a wrong answer. Trino plans a CTE again wherever it is
    read, so the largest requests of the differential test pass it."""


ORA_TYPES = {"INTEGER": "NUMBER(10)", "BIGINT": "NUMBER(19)", "HUGEINT": "NUMBER(38)", "DOUBLE": "BINARY_DOUBLE", "FLOAT": "BINARY_FLOAT",
             "VARCHAR": "VARCHAR2(4000)", "DATE": "DATE", "BOOLEAN": "BOOLEAN", "TIMESTAMP": "TIMESTAMP(6)", "DECIMAL(18,2)": "NUMBER(18, 2)",
             "TIMESTAMP WITH TIME ZONE": "TIMESTAMP(6) WITH TIME ZONE"}


class Oracle:
    """Oracle Database (23ai or later: BOOLEAN columns), a user of its own per worker; its DATE is read back as a date."""
    name = "oracle"
    user = f"w_{WORKER}".upper()

    def __init__(self):
        import oracledb
        self.db = oracledb
        admin = oracledb.connect(user=ORA_ADMIN, password=ORA_PASSWORD, dsn=ORA, tcp_connect_timeout=2)
        if not admin.cursor().execute("SELECT 1 FROM all_users WHERE username = :u", u=self.user).fetchall():
            admin.cursor().execute(f'CREATE USER {self.user} IDENTIFIED BY "{ORA_PASSWORD}"')
            admin.cursor().execute(f"GRANT CREATE SESSION, CREATE TABLE, CREATE VIEW, UNLIMITED TABLESPACE TO {self.user}")
        admin.close()
        self._connect()

    def _connect(self) -> None:
        self.con = self.db.connect(user=self.user, password=ORA_PASSWORD, dsn=ORA, tcp_connect_timeout=2)
        self.con.autocommit = True
        self.con.call_timeout = TIMEOUT * 1000      # the client closes the connection when it cuts a statement
        self.con.outputtypehandler = self._dates

    def _dates(self, cursor, metadata):
        if metadata.type_code is self.db.DB_TYPE_DATE:      # Oracle's DATE holds a time: the engine's dates are at midnight
            return cursor.var(self.db.DB_TYPE_DATE, arraysize=cursor.arraysize, outconverter=lambda v: v.date())
        return None

    def load(self, duck, tables: list[str], types: Types = NONE) -> None:
        sizes = {"DOUBLE": self.db.DB_TYPE_BINARY_DOUBLE, "TIMESTAMP": self.db.DB_TYPE_TIMESTAMP, "BOOLEAN": self.db.DB_TYPE_BOOLEAN}
        for t in tables:
            cols = _columns(duck, t)
            cur = self.con.cursor()
            cur.execute(f"DROP TABLE IF EXISTS {t} CASCADE CONSTRAINTS PURGE")
            made = ", ".join(f'"{c.upper()}" {types.get(t, NONE).get(c) or ORA_TYPES.get(ty) or ty.replace("DECIMAL", "NUMBER")}' for c, ty in cols)
            cur.execute(f"CREATE TABLE {t} ({made})")
            # an instant bound as its time in UTC (the driver drops a datetime's zone), read as one there
            zoned = {i for i, (_, ty) in enumerate(cols) if ty == "TIMESTAMP WITH TIME ZONE"}
            rows = [tuple(v.astimezone(dt.UTC).replace(tzinfo=None) if i in zoned and v is not None else v for i, v in enumerate(r))
                    for r in duck.execute(f'SELECT * FROM "{t}"').fetchall()]
            cur.setinputsizes(*[sizes.get("TIMESTAMP" if i in zoned else ty) for i, (_, ty) in enumerate(cols)])
            values = ", ".join(f"FROM_TZ(:{i + 1}, 'UTC')" if i in zoned else f":{i + 1}" for i in range(len(cols)))
            cur.executemany(f"INSERT INTO {t} VALUES ({values})", rows)
            cur.callproc("DBMS_STATS.GATHER_TABLE_STATS", [self.user, t.upper()])     # as ANALYZE above: no plan made blind

    def query(self, sql: str) -> list[tuple[Any, ...]]:
        try:
            return self.con.cursor().execute(sql).fetchall()
        except self.db.Error:
            if not self.con.is_healthy():           # cut after TIMEOUT: the next statement gets a new connection
                self._connect()
            raise


LOOPBACK = ("127.0.0.1", "localhost")
ADDRESS = {"postgres": PG, "pg_duckdb": PG, "clickhouse": CH, "mssql": MSSQL, "trino": TRINO, "oracle": ORA}


@cache
def _listens(address: str) -> bool:
    """Whether something listens on an address of this machine. Windows answers for a closed port of its own after two
    seconds, and the clients try again: 19 s in every test process with the databases off (22 Dec 2026). An address of
    another machine is left to its client."""
    pg = dict(x.split("=", 1) for x in address.split() if "=" in x)
    host, _, port = address.rpartition("@")[2].partition("/")[0].partition(":")
    host, port = (pg.get("host", ""), pg.get("port", "5432")) if pg else (host, port)
    if host not in LOOPBACK or not port.isdigit():
        return True
    try:
        socket.create_connection((host, int(port)), timeout=0.25).close()
    except OSError:
        return False
    return True


def connect(name: str):
    """A backend loaded with nothing yet, or None when it cannot be reached."""
    if name not in os.environ.get("MARATUS_REQUIRE", "").split(",") and not _listens(ADDRESS[name]):
        return None
    try:
        return {"postgres": Postgres, "pg_duckdb": PgDuckDB, "clickhouse": ClickHouse, "mssql": SqlServer, "trino": Trino, "oracle": Oracle}[name]()
    except Exception:          # noqa: BLE001 — any failure to connect means "not available here"
        return None
