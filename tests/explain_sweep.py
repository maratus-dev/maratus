"""The corpus of compile_diff.py (the controls of every model, each measure and dimension of the shop, drawn requests) sent to a
live database, which only has to plan each statement: thousands of statements in minutes, every construct the database refuses
met at once, where the tests meet them one by one.

    python tests/explain_sweep.py clickhouse                    # EXPLAIN of each statement of the corpus with 1,000 drawn requests
    python tests/explain_sweep.py postgres --n 3000 --seed 7    # other requests, more of them
    python tests/explain_sweep.py clickhouse --rows             # run each one too, and compare its rows with DuckDB's
    python tests/explain_sweep.py clickhouse --rows --types real    # ... over tables of UInt32, LowCardinality, Enum8, DateTime and the like
    python tests/explain_sweep.py trino --rows --types real         # ... of CHAR(3), TIMESTAMP(3), DECIMAL(20, 6); of MONEY, DATETIME and NVARCHAR on SQL Server, of NUMBER and DATE on Oracle
    PGTZ=UTC python tests/explain_sweep.py postgres --rows --types real    # ... of NUMERIC, SMALLINT, an enum, CHAR(3), TIMESTAMPTZ; PGTZ: the session's zone
    python tests/explain_sweep.py trino --data ../data          # the bench models too, over the shapes of their files' tables

The connections are the tests' own (tests/backends.py). The tables: the shop with the dirt of the differential test, and with
`--data` 300 rows of each table of a bench model's DuckDB file; a model without a file is left out and counted. The failures
are grouped by the database's own words, names and numbers cut out, with a request and the statement of the first of each group
written to `--out`. `--rows` leaves out what no two databases answer alike: a sample, an approximate count, a bootstrap.

A statement that takes a minute stops the sweep. On ClickHouse the plan is asked for with `pretty = 0`: a plain EXPLAIN of 26.11 writes each
column by its whole definition, every reference replaced again, and the text of a projection's tail filled the server's memory for minutes,
past its limits and KILL QUERY; the statement itself runs in a second. Listed at the end: the slowest statements (over tables of a few
thousand rows a second is a bad plan), and those that read tables most often where a database puts a CTE in place at each reading, as
ClickHouse and Trino do. It is not a test (pytest does not collect it): it says where to look, a test over hand-written SQL says what is right.
"""
from __future__ import annotations

import argparse
import collections
import copy
import datetime as dt
import importlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import compile_diff

ROOT = compile_diff.ROOT
FILES = {m: f"{m}/{m}.duckdb" for m in ("online_retail", "oulad", "rees46")}      # bench/<model> -> its data
PLAIN = {"INTEGER", "BIGINT", "HUGEINT", "DOUBLE", "FLOAT", "VARCHAR", "DATE", "BOOLEAN", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "DECIMAL(18,2)"}
UNLIKE = re.compile(r'"sample"|"approximate"|"bootstrap"|~')         # requests whose numbers differ between databases by design
ZONE = "EXPLAIN_SWEEP_ZONE"                                          # the zone of ClickHouse's session (--zone), for the child processes
LONGEST = 60                                                         # seconds: a plan that takes longer ends the sweep, and no other is sent beside it
KEPT = 300                                                           # rows of each table of a bench model


# ---- the tables ------------------------------------------------------------------------------------------------------

def shop_tables() -> Any:
    """The shop with the differential test's dirt, and the plans of test_empty_time, in DuckDB."""
    import duckdb
    from conftest import DATA
    from test_differential import DIRT
    from test_empty_time import PLANS
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(DIRT)
    con.execute("CREATE TABLE et_owners AS SELECT i AS id, DATE '2026-03-01' AS joined FROM range(1, 4) r(i)")
    con.execute("CREATE TABLE et_plans AS SELECT * FROM (VALUES " + ", ".join(
        f"({o}, {u}, DATE '{d}', CAST({repr(f'{d} {t}:00') if t else 'NULL'} AS TIMESTAMP), '{p}')" for o, u, d, t, p in PLANS) + ") s(owner, units, day, clock, plan)")
    return con


def bench_tables(file: Path) -> Any:
    """Some rows of every table and view of a bench model's file, their columns in the types the tests load."""
    import duckdb
    con = duckdb.connect()
    con.execute(f"ATTACH '{str(file).replace(chr(39), chr(39) * 2)}' AS src (READ_ONLY)")
    names = [r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_catalog = 'src'").fetchall()]
    for name in names:
        shown = []
        for column, kind in [r[:2] for r in con.execute(f'DESCRIBE src."{name}"').fetchall()]:
            to = kind if kind in PLAIN else "DECIMAL(18,2)" if kind.startswith("DECIMAL") else "BIGINT" if "INT" in kind else "TIMESTAMP" if kind.startswith("TIMESTAMP") else "VARCHAR"
            shown.append(f'CAST("{column}" AS {to}) AS "{column}"')
        con.execute(f'CREATE TABLE "{name}" AS SELECT {", ".join(shown)} FROM src."{name}" LIMIT {KEPT}')
    con.execute("DETACH src")
    return con


def file_of(model: str, data: Path | None) -> Path | None:
    m = re.fullmatch(r"bench/(\w+)/model\.yaml", model)
    file = data / FILES[m[1]] if data and m and m[1] in FILES else None
    return file if file and file.exists() else None


def group_of(model: str, data: Path | None) -> str | None:
    """The tables a model of the corpus is read from: "shop", its own (its key), or None: no data for it here."""
    if model in ("diff", "min_group", "marked", "order", "hours", "examples/shop/model.yaml"):
        return "shop"
    return model if file_of(model, data) else None


def hours_items(n: int, seed: int) -> compile_diff.Corpus:
    """n requests with an hour or a minute as a key or a filter, n with windows counted in hours (both drawn as their differential tests do), and
    every duration of the shop by every clock key and some of the calendar: rare in the corpus, and on a server outside UTC wrong three times."""
    from test_hours_differential import clock_requests
    from test_window_in_hours import HOURS_RAW, hour_requests
    items = [(f"clock#{i}", "diff", r) for i, r in enumerate(compile_diff._draw(clock_requests(), n, seed), 1)]
    items += [(f"in_hours#{i}", "hours", r) for i, r in enumerate(compile_diff._draw(hour_requests(), n, seed + 1), 1)]
    days = {"period": ["2026-03-26", "2026-03-31"], "as_of": "2026-04-30"}
    items += [(f"duration:{m}:{k}", "diff", {"measures": [m], "by": [k], **(days if k in ("hour", "minute") else {"as_of": "2026-05-01"})})
              for m in ("ticket_hours", "longest_ticket", "covered_hours", "covered_country", "longest_stretch") for k in ("week", "month", "country", "hour_of_day", "hour", "life_day")]
    return {"diff": ("raw", compile_diff.drawn_items(1, 0)[0]["diff"][1]), "hours": ("raw", HOURS_RAW)}, items


# ---- one database ----------------------------------------------------------------------------------------------------

class Planned:
    """A backend of the tests that plans a statement without running it."""

    def __init__(self, dialect: str, tag: str) -> None:
        os.environ["MARATUS_TEST_PREFIX"], os.environ["MARATUS_REQUIRE"] = tag, dialect
        import backends
        self.b = importlib.reload(backends).connect(dialect)            # a schema of its own per model and process
        if self.b is None:
            raise SystemExit(f"{dialect} is not reachable")
        self.dialect, self.tables = dialect, []
        if dialect == "clickhouse" and os.environ.get(ZONE):
            self.b.client.set_client_setting("session_timezone", os.environ[ZONE])

    def load(self, duck: Any) -> None:
        self.tables = [r[0] for r in duck.execute("SELECT table_name FROM duckdb_tables() ORDER BY 1").fetchall()]
        self.b.load(duck, self.tables)

    def plan(self, sql: str) -> None:
        match self.dialect:
            case "mssql":                                               # compiled to a plan, not run; each SET is a batch of its own
                cur = self.b.con.cursor()
                cur.execute("SET SHOWPLAN_XML ON")
                try:
                    cur.execute(sql)
                    cur.fetchall()
                finally:
                    cur.execute("SET SHOWPLAN_XML OFF")
            case "oracle":
                self.b.con.cursor().execute(f"EXPLAIN PLAN FOR {sql}")
            case "clickhouse":
                self.b.query(f"EXPLAIN pretty = 0 {sql}")
            case _:
                self.b.query(f"EXPLAIN {sql}")

    def close(self) -> None:
        if hasattr(self.b, "close"):
            self.b.close()
            return
        cur = self.b.con.cursor() if hasattr(self.b, "con") else None
        for t in self.tables:
            (cur.execute if cur else self.b.client.command)(f"DROP TABLE IF EXISTS {t}")


def real_types(db: Planned, duck: Any) -> dict[str, str]:
    """ClickHouse's tables again with the types people give them there, the same values: numbers without a sign UInt32 and UInt64,
    texts of few values LowCardinality(String), the status of the orders an Enum8, a code of one length a FixedString, a time in whole
    seconds a DateTime (of the tickets in the server's zone, of the events in UTC), an instant a DateTime('America/New_York'), the day of
    an order a Date, a DECIMAL a Float64. Returns column -> type."""
    done: dict[str, str] = {}
    for table in db.tables:
        shown = []
        for column, kind in [r[:2] for r in duck.execute(f"DESCRIBE {table}").fetchall()]:
            low, distinct, rows, held = duck.execute(f"SELECT min({column}), count(DISTINCT {column}), count(*), count({column}) FROM {table}").fetchall()[0]
            to, value = None, column
            match kind:
                case "INTEGER" | "BIGINT" if held and low >= 0:
                    to = "UInt32" if kind == "INTEGER" else "UInt64"
                case "VARCHAR" if held:
                    values = [r[0] for r in duck.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY 1").fetchall()]
                    if (table, column) == ("orders", "status"):
                        to = f"Enum8({', '.join(f'{chr(39)}{v}{chr(39)} = {n}' for n, v in enumerate(values, 1))})"
                    elif column == "currency" and len({len(v.encode()) for v in values}) == 1:
                        to = f"FixedString({len(values[0].encode())})"
                    elif distinct <= 100:
                        to = "LowCardinality"
                case "DATE" if (table, column) == ("orders", "order_date"):
                    to = "Date"
                case "TIMESTAMP" if not duck.execute(f"SELECT count(*) FROM {table} WHERE {column} <> date_trunc('second', {column})").fetchall()[0][0]:
                    to, value = ("DateTime", f"toString({column})") if table == "tickets" else ("DateTime('UTC')", column)
                case "TIMESTAMP WITH TIME ZONE":
                    to = "DateTime('America/New_York')"
                case "DECIMAL(18,2)":
                    to = "Float64"
            if to is not None:
                inside = "String" if to == "LowCardinality" else to
                inside = inside if held == rows else f"Nullable({inside})"
                done[f"{table}.{column}"] = whole = f"LowCardinality({inside})" if to == "LowCardinality" else inside
                shown.append(f"CAST({value} AS {whole}) AS {column}")
            else:
                shown.append(column)
        db.b.client.command(f"CREATE TABLE {table}__real ENGINE = MergeTree ORDER BY tuple() AS SELECT {', '.join(shown)} FROM (SELECT * FROM {table}) AS s SETTINGS prefer_column_name_to_alias = 1")
        db.b.client.command(f"EXCHANGE TABLES {table} AND {table}__real")
        db.b.client.command(f"DROP TABLE {table}__real")
    return done


def postgres_types(db: Planned, duck: Any) -> dict[str, str]:
    """PostgreSQL's tables with the types people give them there, the same values: a DECIMAL or a DOUBLE NUMERIC without a precision, a
    small whole number SMALLINT, the status of the orders an enum, a currency CHAR(3), other texts VARCHAR(80), the times of the tickets
    TIMESTAMP(0), of the events TIMESTAMPTZ, the day a customer first ordered a TIMESTAMP. pg_duckdb reads no NUMERIC without a
    precision and no enum (it says so): NUMERIC(20, 6) and VARCHAR(80) there. Returns column -> type."""
    done: dict[str, str] = {}
    for table in db.tables:
        for column, kind in [r[:2] for r in duck.execute(f"DESCRIBE {table}").fetchall()]:
            to = None
            match kind:
                case "INTEGER" if duck.execute(f"SELECT coalesce(max(abs({column})), 0) < 32000 FROM {table}").fetchall()[0][0] and not column.endswith("_id"):
                    to = "SMALLINT"
                case "DOUBLE" | "DECIMAL(18,2)":
                    to = "NUMERIC" if db.dialect == "postgres" else "NUMERIC(20, 6)"
                case "VARCHAR" if (table, column) == ("orders", "status") and db.dialect == "postgres":
                    values = [r[0] for r in duck.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL ORDER BY 1").fetchall()]
                    db.b.con.execute("DROP TYPE IF EXISTS order_status CASCADE")
                    db.b.con.execute(f"CREATE TYPE order_status AS ENUM ({', '.join(repr(v) for v in values)})")
                    to = "order_status"
                case "VARCHAR":
                    to = "CHAR(3)" if column == "currency" else "VARCHAR(80)"
                case "DATE" if column == "first_order_date":
                    to = "TIMESTAMP"
                case "TIMESTAMP" if table in ("tickets", "events"):
                    to = "TIMESTAMP(0)" if table == "tickets" else "TIMESTAMPTZ"
            if to is not None:
                db.b.con.execute(f"ALTER TABLE {table} ALTER COLUMN {column} TYPE {to} USING {column}::{'text::' if to == 'order_status' else ''}{to}")
                done[f"{table}.{column}"] = to
        db.b.con.execute(f"ANALYZE {table}")
    return done


def other_types(db: Planned, duck: Any) -> dict[str, str]:
    """The tables of Trino, SQL Server and Oracle with the types people give them there, the same values, each table written again: small
    whole numbers, a currency of a fixed length, texts with a length (on SQL Server Unicode; in
    the usual collation, blind to case, 'DE' and 'de' of the test data are one key, which is all that differed there on 25 Dec 2026),
    times in whole seconds or milliseconds, the day of an order a time at midnight, money. Returns column -> type."""
    trino = {"small": "SMALLINT", "code": "CHAR(3)", "text": "VARCHAR(80)", "seconds": "TIMESTAMP(0)", "millis": "TIMESTAMP(3)", "money": "DECIMAL(20, 6)", "day": "TIMESTAMP(3)"}
    kinds = {"trino": trino,
             "mssql": {"small": "SMALLINT", "code": "CHAR(3)", "text": "NVARCHAR(80) COLLATE Latin1_General_100_BIN2", "seconds": "DATETIME2(0)", "millis": "DATETIME", "money": "MONEY", "day": "DATETIME"},
             "oracle": {"small": "NUMBER(5)", "code": "CHAR(3)", "text": "VARCHAR2(80)", "seconds": "DATE", "millis": "TIMESTAMP(3)", "money": "NUMBER", "day": "DATE"}}[db.dialect]
    done: dict[str, str] = {}

    def run(sql: str) -> None:
        if db.dialect == "trino":
            db.b.query(sql)
        else:
            db.b.con.cursor().execute(sql)
    for table in db.tables:
        shown = []
        for column, kind in [r[:2] for r in duck.execute(f"DESCRIBE {table}").fetchall()]:
            what = None
            match kind:
                case "INTEGER" if duck.execute(f"SELECT coalesce(max(abs({column})), 0) < 32000 FROM {table}").fetchall()[0][0] and not column.endswith("_id"):
                    what = "small"
                case "DECIMAL(18,2)":
                    what = "money"
                case "VARCHAR":
                    what = "code" if column == "currency" else "text"
                case "DATE" if column == "order_date":
                    what = "day"
                case "TIMESTAMP" if not duck.execute(f"SELECT count(*) FROM {table} WHERE {column} <> date_trunc('second', {column})").fetchall()[0][0]:
                    what = "seconds" if table == "tickets" else "millis"
            name = f"[{column}]" if db.dialect == "mssql" else f'"{column.upper() if db.dialect == "oracle" else column.lower()}"'      # `plan` is a word of SQL
            if what is None:
                shown.append(name)
                continue
            done[f"{table}.{column}"] = to = kinds[what]
            bare, _, collation = to.partition(" COLLATE ")
            shown.append(f"CAST({name} AS {bare}){' COLLATE ' + collation if collation else ''} AS {name}")
        if db.dialect == "mssql":
            run(f"SELECT {', '.join(shown)} INTO {table}__real FROM {table}")
        else:
            run(f"CREATE TABLE {table}__real AS SELECT {', '.join(shown)} FROM {table}")
        run(f"DROP TABLE {table}")
        run(f"EXEC sp_rename '{table}__real', '{table}'" if db.dialect == "mssql" else f"ALTER TABLE {table}__real RENAME TO {table}")
    return done


# ---- the rows --------------------------------------------------------------------------------------------------------

def plain(v: Any) -> Any:
    if isinstance(v, Decimal | bool):
        return float(v)
    if isinstance(v, bytes):                  # a FixedString, which its driver gives as bytes (the engine reads it as text: ClickHouse.fetch)
        return v.decode()
    return v.replace(tzinfo=None) if isinstance(v, dt.datetime) else v


def unlike(got: list[tuple[Any, ...]], want: list[tuple[Any, ...]]) -> str | None:
    """How two answers differ, their rows in any order: None when they do not (floats to nine digits)."""
    if len(got) != len(want):
        return f"{len(got)} rows, DuckDB {len(want)}"

    def ordered(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
        flat = [tuple(map(plain, r)) for r in rows]
        return sorted(flat, key=lambda r: [(v is None, type(v).__name__ if not isinstance(v, int | float) else "", f"{v:.6g}" if isinstance(v, int | float) else str(v)) for v in r])
    for a, b in zip(ordered(got), ordered(want), strict=True):
        for x, y in zip(a, b, strict=True):
            near = isinstance(x, int | float) and isinstance(y, int | float) and (abs(x - y) <= max(1e-9 * max(abs(x), abs(y)), 1e-9) or math.isnan(x) and math.isnan(y))
            if not near and x != y:
                return f"rows differ: {a} | DuckDB {b}"
    return None


def readings(sql: str, dialect: str) -> int:
    """How often a statement reads a table when every CTE is put in place where it is read: the product of the references along a chain."""
    import sqlglot
    from sqlglot import exp

    def count(node: exp.Expr, ctes: dict[str, int]) -> int:
        if isinstance(node, exp.Table):
            return ctes.get(node.name, 1) if not node.args.get("db") else 1
        if (with_ := node.args.get("with_")) is not None:
            ctes = dict(ctes)
            for c in with_.expressions:
                ctes[c.alias] = count(c.this, ctes)
        return sum(count(c, ctes) for k, v in node.args.items() if k != "with_" for c in (v if isinstance(v, list) else [v]) if isinstance(c, exp.Expr))
    return count(sqlglot.parse_one(sql, read={"pg_duckdb": "postgres", "mssql": "tsql"}.get(dialect, dialect)), {})


# ---- the sweep -------------------------------------------------------------------------------------------------------

def compiled(model: Any, request: dict[str, Any], dialect: str, answer: bool = False) -> str | None:
    """The statement `run` sends for a request (`answer`: without the probe beside its rows, whose columns differ between databases), or None when it is refused."""
    from maratus import ModelError, QueryError, compiler
    from maratus.features import compile_features
    asked = copy.deepcopy(request)
    how = asked.pop(compile_diff.FEATURES, None)
    try:
        r = compiler.compile_query(model, asked, dialect=dialect) if how is None else compile_features(model, asked, dialect=dialect, **how)
    except (QueryError, ModelError):
        return None
    return p.sql if (p := getattr(r, "probe", None)) is not None and not answer else r.sql


def sweep(corpus_file: Path, claims: Path, out: Path, dialect: str, rows: bool, data: Path | None, tag: str, types: str = "plain") -> None:
    """The pieces this process claims, group by group (a group's tables are loaded once a process), one JSON line each request."""
    import pickle

    from conftest import rows_of

    from maratus import build, load
    models, items = pickle.loads(corpus_file.read_bytes())
    groups: dict[str, list[tuple[str, str, dict[str, Any]]]] = collections.defaultdict(list)
    for item in items:
        if (g := group_of(item[1], data)) is not None:
            groups[g].append(item)
    built: dict[str, Any] = {}
    with out.open("w", encoding="utf-8") as f:
        for i, (group, asked) in enumerate(groups.items()):
            if (claims / "stop").exists():
                return
            mine, duck, db = claims / str(i), None, None
            mine.mkdir(exist_ok=True)
            n = -(-len(asked) // compile_diff.PIECE)
            for piece in compile_diff.pieces_left(mine, n):
                if db is None:
                    duck = shop_tables() if group == "shop" else bench_tables(file_of(group, data))      # type: ignore[arg-type]
                    db = Planned(dialect, f"sweep{tag}g{i}_")
                    if types == "nullable":
                        db.b.all_nullable = True
                    db.load(duck)
                    if types == "real":
                        found = (real_types if dialect == "clickhouse" else postgres_types if dialect in ("postgres", "pg_duckdb") else other_types)(db, duck)
                        if tag == "0":
                            print(f"{group}: " + ", ".join(f"{c} {k}" for c, k in found.items()), flush=True)
                for origin, mk, req in asked[piece::n]:
                    if mk not in built:
                        kind, v = models[mk]
                        built[mk] = load(ROOT / v) if kind == "path" else build(copy.deepcopy(v))
                    said: dict[str, Any] = {"origin": origin, "model": mk, "request": req}
                    if (sql := compiled(built[mk], req, dialect, rows)) is None:
                        said["refused"] = True
                    else:
                        said["readings"] = readings(sql, dialect)
                        t = time.perf_counter()
                        try:
                            if rows:
                                got = db.b.query(sql)
                                said["seconds"] = round(time.perf_counter() - t, 3)
                                if not UNLIKE.search(json.dumps(req, default=str)) and (theirs := compiled(built[mk], req, "duckdb", True)) is not None:
                                    said["error"] = unlike(got, rows_of(duck, theirs))
                                    said["rows"] = len(got)
                            else:
                                db.plan(sql)
                                said["seconds"] = round(time.perf_counter() - t, 3)
                        except Exception as e:  # noqa: BLE001  (any refusal of the database is what is looked for)
                            said |= {"error": f"{type(e).__name__}: {e}", "seconds": round(time.perf_counter() - t, 3)}
                        if said.get("error"):
                            said["sql"] = sql
                    f.write(json.dumps(said, default=str) + "\n")
                    f.flush()
                    if said.get("seconds", 0) >= LONGEST:       # a client gives up, the server may go on planning: said, and nothing more is asked of it
                        (claims / "stop").touch()
                    if (claims / "stop").exists():
                        return
            if db is not None:
                db.close()


def cause(error: str) -> str:
    """An error with its names, numbers and the statement cut out."""
    said = re.split(r"In scope|: In query|while executing|LINE \d", error)[0] if not error.startswith("rows differ") else "rows differ"
    return re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`|\d+", "~", said.split("\n")[0])[:170]


def report(lines: list[dict[str, Any]], out: Path) -> int:
    bad: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in lines:
        if r.get("error"):
            bad[cause(r["error"])].append(r)
    for i, (why, rs) in enumerate(sorted(bad.items(), key=lambda x: -len(x[1])), 1):
        first = min(rs, key=lambda r: len(r["sql"]))
        (out / f"cause{i:02}.txt").write_text(f"{first['origin']} ({first['model']})\n{json.dumps(first['request'], default=str)}\n\n{first['error']}\n\n{first['sql']}\n", encoding="utf-8")
        print(f"{len(rs):5} {why}\n      cause{i:02}.txt: {first['origin']} {json.dumps(first['request'], default=str)[:200]}\n      {first['error'][:300]!r}")
    slow = sorted((r for r in lines if r.get("seconds")), key=lambda r: -r["seconds"])[:8]
    print("slowest: " + "; ".join(f"{r['seconds']} s {r['origin']}" for r in slow))
    if often := sorted((r for r in lines if r.get("readings")), key=lambda r: -r["readings"])[:10]:
        print("tables read most often: " + "; ".join(f"{r['readings']} {r['origin']}" for r in often))
    if compared := [r["rows"] for r in lines if "rows" in r]:
        print(f"{len(compared)} answers compared with DuckDB's, {sum(map(bool, compared))} of them with rows")
    print(f"{len(lines)} requests, {sum(bool(r.get('refused')) for r in lines)} refused by the engine, {sum(map(len, bad.values()))} failures of {len(bad)} causes")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))
    if argv[:1] == ["_sweep"]:
        corpus_file, claims, out, dialect, rows, data, tag, types = argv[1:]
        sweep(Path(corpus_file), Path(claims), Path(out), dialect, rows == "rows", Path(data) if data else None, tag, types)
        return 0
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dialect", choices=compile_diff.DIALECTS[1:])
    ap.add_argument("--n", type=int, default=1000, help="requests drawn from the differential test's strategies (default 1000)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--hours", type=int, default=0, help="so many drawn requests more with hours and minutes, and as many with windows in hours")
    ap.add_argument("--no-controls", action="store_true", help="the drawn requests only")
    ap.add_argument("--rows", action="store_true", help="run each statement and compare its rows with DuckDB's")
    ap.add_argument("--data", default="", help="the folder of the bench models' data")
    ap.add_argument("--types", choices=("plain", "nullable", "real"), default="plain", help="nullable: every column of ClickHouse's tables Nullable; real: the tables with the types people use there (UInt32, LowCardinality, Enum8 ...; NUMERIC, an enum, CHAR(3), TIMESTAMPTZ ...)")
    ap.add_argument("--zone", default="", help="ClickHouse's session_timezone: a DateTime without a zone of its own is in it (Asia/Tokyo)")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", default="", help="where the lines and the first statement of each cause go (default: a new temporary folder)")
    args = ap.parse_args(argv)
    if (args.zone or args.types == "nullable") and args.dialect != "clickhouse":
        ap.error("--types nullable and --zone are ClickHouse's (for PostgreSQL's session set PGTZ)")
    os.environ[ZONE] = args.zone
    compile_diff.lower_priority()
    out = Path(args.out or tempfile.mkdtemp(prefix="explain_sweep_"))
    out.mkdir(parents=True, exist_ok=True)
    import pickle
    models, items = compile_diff.corpus(args.n, args.seed, not args.no_controls)
    if args.hours:
        more, asked = hours_items(args.hours, args.seed)
        models, items = models | more, items + asked
    data = Path(args.data).resolve() if args.data else None
    (out / "corpus.pickle").write_bytes(pickle.dumps((models, items)))
    left = collections.Counter(mk for _, mk, _ in items if group_of(mk, data) is None)
    print(f"{len(items)} requests, {sum(left.values())} of them of models without data here: {', '.join(left)}; {out}", flush=True)
    with tempfile.TemporaryDirectory(dir=out) as claims:
        files = [out / f"lines{i}.jsonl" for i in range(args.jobs)]
        procs = [subprocess.Popen([sys.executable, __file__, "_sweep", str(out / "corpus.pickle"), claims, str(f), args.dialect, "rows" if args.rows else "plan", str(data or ""), str(i), args.types])
                 for i, f in enumerate(files)]
        codes = [p.wait() for p in procs]
        if (Path(claims) / "stop").exists():
            print(f"STOPPED: a statement took over {LONGEST} s (the slowest below); look whether the server still works on it before the next sweep")
    done = report([json.loads(x) for f in files for x in f.read_text(encoding="utf-8").splitlines()], out)
    return max(done, *codes)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
