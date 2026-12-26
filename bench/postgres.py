"""PostgreSQL bench: the controls of every bench model run on PostgreSQL, with their time and what the plan says.

    python bench/postgres.py DATA_DIR [MODEL ...] [--load] [--replace] [--drop] [--prefix bench_] [--only TEXT]
                             [--runs 3] [--timeout 30] [--dialect postgres|pg_duckdb] [--set NAME=VALUE] [--no-check]
                             [--plan] [--json FILE] [--pg "host=127.0.0.1 port=5432 dbname=rees46 user=bench password=bench"]

MODEL is a folder of bench/ (online_retail, oulad, rees46; all when none is named). The typical requests of a model are its controls. Each runs on PostgreSQL under a statement
timeout (`--timeout`, else MARATUS_QUERY_TIMEOUT, else 30 s, as in the tests): PostgreSQL's planner misjudges the rows of
CTEs and derived tables and has no adaptive execution, so a statement fine on DuckDB can run for hours there, and a
bench must not hold a shared server for that long.

Data: the tables of DATA_DIR/<model>/<model>.duckdb (made by the model's prepare.py) are copied into the schema
<prefix><model> of the database (`--load`; a schema already loaded is kept, `--replace` loads it again): DuckDB's
postgres extension, binary COPY, then an index on each key the model joins on and ANALYZE. The views of a DuckDB file are created as views, translated by sqlglot. REES46 is read from the
schema public, loaded by bench/rees46/load.py. `--drop` drops the schemas of the models named and stops.

For each control, one line:
    rows        rows of the answer
    s           the best of `--runs` runs (after EXPLAIN ANALYZE, which is the first run); "timeout" past the timeout
    check       the rows compared with the control's query written by hand, run in DuckDB on the model's file
                (`--no-check` skips it); "DIFFERS" says the answer is wrong
    misjudged   the worst estimate of the plan: estimated rows -> actual rows of the node most off (per loop), and the
                node; a CTE or a subquery estimated at 1 row that holds thousands is what makes PostgreSQL nest loops
    reads       executions of scans of tables (a table read once per row of a nested loop shows here) / of CTEs
    rows read   rows that scans of tables returned or removed by a filter, over all their executions
    joined out  rows a join compared and removed by its join filter: a nested loop over a condition a hash join
                cannot take (`IS NOT DISTINCT FROM`) shows here as rows times rows
    buffers     shared buffers hit or read by the whole statement (8 kB pages)
The last four do not depend on the load of the machine: compare them when the times are noisy. `--set NAME=VALUE`
changes an attribute of the dialect for the run (`--set materialize_small=false`), so that a choice of the dialect can
be measured with and without it; `--plan` prints the plan of each control (EXPLAIN ANALYZE, text); `--json` writes
the lines to a file.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import duckdb
import sqlglot

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine
from maratus.dialect import dialect as get_dialect
from maratus.formula import fill_tables
from maratus.model import load
from maratus.reconcile import chosen, compare

# model folder of bench/ -> its DuckDB file under DATA_DIR
FILES = {"online_retail": "online_retail/online_retail.duckdb", "oulad": "oulad/oulad.duckdb",
         "rees46": "rees46/rees46.duckdb"}
LOADED_ELSEWHERE = {"rees46": "public"}       # loaded by bench/rees46/load.py, with its own indexes
DONE = "loaded by bench/postgres.py"           # the schema's comment once every table and view is there
PG = "host=127.0.0.1 port=5432 dbname=rees46 user=bench password=bench connect_timeout=5"


@dataclass(frozen=True, slots=True)
class Line:
    model: str
    control: str
    rows: int | None
    seconds: float | None
    status: str                 # ok, DIFFERS, timeout, error: ...
    misjudged: str              # "1 -> 12k CTE Scan" (estimated -> actual rows per loop, the node)
    misjudged_factor: float
    table_reads: int
    cte_reads: int
    rows_read: int
    joined_out: int
    buffers: int


def schema_of(model: str, prefix: str) -> str:
    return LOADED_ELSEWHERE.get(model) or f"{prefix}{model}"


def q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# ---------------------------------------------------------------- loading

def loaded(pg: Any, schema: str) -> bool:
    row = pg.execute("SELECT obj_description(oid, 'pg_namespace') FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone()
    return bool(row and row[0] == DONE)


def load_model(name: str, data: Path, prefix: str, dsn: str, replace: bool) -> None:
    import psycopg
    schema = schema_of(name, prefix)
    pg = psycopg.connect(dsn, autocommit=True)
    if loaded(pg, schema) and not replace:
        print(f"   skip  {schema}: already loaded", flush=True)
        return
    t0 = time.perf_counter()
    pg.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    pg.execute(f"CREATE SCHEMA {schema}")
    src = duckdb.connect(str(data / FILES[name]), read_only=True)
    tables = [r[0] for r in src.execute("SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main' ORDER BY table_name").fetchall()]
    views = dict(src.execute("SELECT view_name, sql FROM duckdb_views() WHERE NOT internal AND schema_name = 'main'").fetchall())
    src.close()
    duck = duckdb.connect()
    duck.execute("LOAD postgres")
    duck.execute(f"ATTACH {q(str(data / FILES[name]))} AS src (READ_ONLY)")
    duck.execute(f"ATTACH {q(dsn)} AS pg (TYPE postgres, SCHEMA {q(schema)})")
    for t in tables:
        t1 = time.perf_counter()
        duck.execute(f'CREATE TABLE pg.{schema}."{t}" AS SELECT * FROM src.main."{t}"')
        print(f"{time.perf_counter() - t1:7.1f} s  {schema}.{t}", flush=True)
    duck.close()
    pg.execute(f"SET search_path = {schema}")
    pending = dict(views)
    while pending:                     # a view may read another: create those whose tables are there, until none is left
        made = []
        for v, sql in pending.items():
            try:
                with pg.transaction():
                    pg.execute(sqlglot.transpile(sql, read="duckdb", write="postgres")[0])
                made.append(v)
            except psycopg.Error as e:
                last = f"{v}: {e}"
        if not made:
            raise SystemExit(f"views that cannot be created on PostgreSQL: {', '.join(pending)} ({last})")
        for v in made:
            del pending[v]
    model = load(ROOT / "bench" / name / "model.yaml")
    for table, key in model.tables.items():          # the keys the model joins on, as a database of record would have
        phys = model.source(table)
        if key and phys in tables:
            pg.execute(f'CREATE INDEX IF NOT EXISTS "{phys}_{key}" ON "{phys}" ("{key}")')
    pg.execute("VACUUM ANALYZE")      # only this schema's tables are new; the others are analysed already and skip fast
    pg.execute(f"COMMENT ON SCHEMA {schema} IS {q(DONE)}")
    print(f"{time.perf_counter() - t0:7.1f} s  {schema}: {len(tables)} tables, {len(views)} views", flush=True)


def drop_model(name: str, prefix: str, dsn: str) -> None:
    import psycopg
    if name in LOADED_ELSEWHERE:
        return
    with psycopg.connect(dsn, autocommit=True) as pg:
        pg.execute(f"DROP SCHEMA IF EXISTS {schema_of(name, prefix)} CASCADE")
    print(f"dropped {schema_of(name, prefix)}")


# ---------------------------------------------------------------- the plan

def nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    out = [plan]
    for p in plan.get("Plans", []):
        out += nodes(p)
    return out


def short(n: float) -> str:
    for unit, size in (("M", 1e6), ("k", 1e3)):
        if n >= size:
            return f"{n / size:.3g}{unit}"
    return f"{n:.0f}"


def measures(explained: Any) -> dict[str, Any]:
    """What EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) says, in numbers that do not depend on the load of the machine."""
    top = explained[0]["Plan"]
    every = [n for n in nodes(top) if n.get("Actual Loops", 0) > 0]
    worst, factor = None, 1.0
    for n in every:
        est, act = max(n["Plan Rows"], 1), max(n["Actual Rows"], 1)
        f = max(est, act) / min(est, act)
        if f > factor:
            worst, factor = n, f
    scans = [n for n in every if "Relation Name" in n]
    what = (f"{short(worst['Plan Rows'])} -> {short(worst['Actual Rows'])} {worst['Node Type']}"
            f"{' ' + (worst.get('Relation Name') or worst.get('CTE Name') or worst.get('Alias') or '') if worst else ''}") if worst else ""
    return {"misjudged": what.strip(), "misjudged_factor": round(factor, 1),
            "table_reads": sum(n["Actual Loops"] for n in scans),
            "cte_reads": sum(n["Actual Loops"] for n in every if n["Node Type"] == "CTE Scan"),
            "rows_read": int(sum((n["Actual Rows"] + n.get("Rows Removed by Filter", 0)) * n["Actual Loops"] for n in scans)),
            "joined_out": int(sum(n.get("Rows Removed by Join Filter", 0) * n["Actual Loops"] for n in every)),
            "buffers": top.get("Shared Hit Blocks", 0) + top.get("Shared Read Blocks", 0)}


# ---------------------------------------------------------------- running

def run(con: Any, sql: str, setting: str | None) -> list[tuple[Any, ...]]:
    with con.transaction():
        if setting:
            con.execute(f"SET LOCAL {setting} = true")
        return [tuple(r) for r in con.execute(sql).fetchall()]


def timed_out(e: Exception) -> bool:
    return "statement timeout" in str(e) or "canceling statement" in str(e)


def bench_model(name: str, a: argparse.Namespace) -> list[Line]:
    import psycopg
    schema = schema_of(name, a.prefix)
    model = load(ROOT / "bench" / name / "model.yaml")
    d = get_dialect(a.dialect)
    for setting in a.set or []:
        key, _, value = setting.partition("=")
        if not hasattr(d, key):
            raise SystemExit(f"--set {setting}: the dialect has no {key}")
        setattr(d, key, {"true": True, "false": False, "none": None}.get(value.lower(), int(value) if value.isdigit() else value))
    con = psycopg.connect(a.pg, autocommit=True, options=f"-c search_path={schema} -c statement_timeout={a.timeout}s")
    if not con.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone():
        raise SystemExit(f"schema {schema} is not there: run with --load first")
    engine = Engine(model, dialect=d, con=con)
    ref = Engine(model, con=duckdb.connect(str(a.data / FILES[name]), read_only=True)) if a.check else None
    out = []
    for c in model.controls.values():
        if not chosen(c.name, a.only):
            continue
        sql = engine.compile(c.request).sql
        line = {"model": name, "control": c.name, "rows": None, "seconds": None, "status": "ok", "misjudged": "", "misjudged_factor": 1.0,
                "table_reads": 0, "cte_reads": 0, "rows_read": 0, "joined_out": 0, "buffers": 0}
        try:
            if d.name == "postgres":       # pg_duckdb's EXPLAIN is DuckDB's plan, not PostgreSQL's
                line |= measures(con.execute(f"EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) {sql}").fetchone()[0])
                if a.plan:
                    print(f"--- {name} {c.name}\n{sql}\n" + "\n".join(r[0] for r in con.execute(f"EXPLAIN (ANALYZE, TIMING OFF) {sql}").fetchall()))
            best, rows = None, None
            for _ in range(a.runs):
                t = time.perf_counter()
                rows = run(con, sql, d.setting)
                s = time.perf_counter() - t
                best = s if best is None else min(best, s)
            line |= {"rows": len(rows or []), "seconds": best}
            if ref is not None and rows is not None:
                want = c.expect if c.expect is not None else ref._rows(fill_tables(c.sql or "", ref._rel))
                compiled = engine.compile(c.request)
                n = len(compiled.columns)
                keys = [*range(len(c.request.get("by") or [])), *range(n - len(compiled.flags), n)]
                if compare(rows, [tuple(r) for r in want], keys, n, c.tolerance):
                    line["status"] = "DIFFERS"
        except psycopg.Error as e:
            line["status"] = "timeout" if timed_out(e) else "error: " + (str(e).strip().splitlines() or [type(e).__name__])[0][:120]
        out.append(Line(**line))
        print(row(out[-1]), flush=True)
    return out


HEADER = ("| model | control | rows | s | check | misjudged (est -> actual) | x | table reads | CTE reads | rows read | joined out | buffers |\n"
          "|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|")


def row(x: Line) -> str:
    s = f"{x.seconds:.3f}" if x.seconds is not None else "-"
    return (f"| {x.model} | {x.control} | {'' if x.rows is None else x.rows} | {s} | {x.status} | {x.misjudged} | {x.misjudged_factor:g} "
            f"| {x.table_reads} | {x.cte_reads} | {short(x.rows_read)} | {short(x.joined_out)} | {x.buffers} |")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data", type=Path)
    ap.add_argument("models", nargs="*", help=f"of {', '.join(FILES)}; all when none is named")
    ap.add_argument("--load", action="store_true", help="copy the models' tables into PostgreSQL first")
    ap.add_argument("--replace", action="store_true", help="with --load: load a schema already loaded again")
    ap.add_argument("--drop", action="store_true", help="drop the models' schemas and stop")
    ap.add_argument("--prefix", default="bench_", help="of the schemas the models are loaded into")
    ap.add_argument("--only", action="append", help="the controls whose name contains this text")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=int(os.environ.get("MARATUS_QUERY_TIMEOUT", "30")), help="seconds")
    ap.add_argument("--dialect", default="postgres", choices=["postgres", "pg_duckdb"])
    ap.add_argument("--set", action="append", help="NAME=VALUE: an attribute of the dialect for this run")
    ap.add_argument("--no-check", dest="check", action="store_false", help="do not compare the rows with the controls' queries")
    ap.add_argument("--plan", action="store_true", help="print each control's SQL and plan")
    ap.add_argument("--json", type=Path, help="write the lines to this file")
    ap.add_argument("--pg", default=PG)
    a = ap.parse_args()
    models = a.models or list(FILES)
    if unknown := [m for m in models if m not in FILES]:
        raise SystemExit(f"unknown models {unknown}: of {', '.join(FILES)}")
    if a.drop:
        for m in models:
            drop_model(m, a.prefix, a.pg)
        return
    if a.load:
        for m in models:
            if m not in LOADED_ELSEWHERE:
                load_model(m, a.data, a.prefix, a.pg, a.replace)
    print(HEADER)
    lines = [x for m in models for x in bench_model(m, a)]
    total = sum(x.seconds or 0 for x in lines)
    bad = [x for x in lines if x.status != "ok"]
    print(f"\n{len(lines)} controls, {total:.1f} s in all; {len(bad)} not ok: "
          + ", ".join(f"{x.model}.{x.control} ({x.status})" for x in bad))
    if a.json:
        a.json.write_text(json.dumps([asdict(x) for x in lines], indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
