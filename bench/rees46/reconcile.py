"""Reconciliation on REES46: the engine's answers against queries written by hand on the raw tables.

    python bench/rees46/reconcile.py DATA_DIR [duckdb] [postgres] [pg_duckdb] [clickhouse] [--only NAME] [--memory 8GB]

The requests and the queries written by hand are the controls of model.yaml. The hand-written queries run once, in DuckDB
on DATA_DIR/rees46.duckdb (built by prepare.py --duckdb); the engine's SQL runs on each database named (DuckDB by default;
PostgreSQL and ClickHouse hold the same tables, see load.py), so one reference checks all of them: the library's
`Engine.reconcile_on` (rows keyed by the breakdown, numbers within the control's tolerance); a note is a difference here, but for the notes that only say what a value counts.
Without the connection settings below the same is the command line's
`python -m maratus reconcile bench/rees46/model.yaml DATA_DIR/rees46.duckdb --on postgres="..." --on clickhouse=...`.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine
from maratus.reconcile import lines

MODEL = Path(__file__).with_name("model.yaml")


def connect(name: str, data: Path, memory: str):
    if name == "duckdb":
        con = duckdb.connect(str(data / "rees46.duckdb"), read_only=True)
        con.execute(f"SET memory_limit = '{memory}'; SET temp_directory = '{(data / 'tmp').as_posix()}'")
        return con
    if name in ("postgres", "pg_duckdb"):
        import psycopg
        return psycopg.connect("host=127.0.0.1 port=5432 dbname=rees46 user=bench password=bench", autocommit=True)
    import clickhouse_connect
    return clickhouse_connect.get_client(host="127.0.0.1", port=8123, database="rees46", send_receive_timeout=3600)


# the part of a young cohort that has lived the window, the cohorts too young for it left out; rows without an entity kept whole by a trim
SAYS_WHAT_IT_COUNTS = frozenset({"PARTLY_LIVED", "YOUNG_COHORTS", "NOT_RANKED"})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("databases", nargs="*", default=["duckdb"])
    ap.add_argument("--only", help="run the cases whose name contains this text")
    ap.add_argument("--memory", default="8GB")
    a = ap.parse_args()

    ref = Engine.from_file(MODEL, con=connect("duckdb", a.data, a.memory))
    targets = {d: (Engine(ref.model, dialect=d), ref.con if d == "duckdb" else connect(d, a.data, a.memory)) for d in a.databases}
    width = max(map(len, ref.model.controls))
    failed = 0
    for name, o in ref.reconcile_on(targets, a.only):
        # a note is a difference here, except one that says what the value counts, which the hand-written query counts too
        codes = {n.code for n in ref.compile(ref.model.controls[o.name].request).notes}
        if o.notes and not codes <= SAYS_WHAT_IT_COUNTS:
            o = replace(o, problems=(*o.problems, f"notes: {o.notes}"), notes=())
        failed += not o.ok
        print(*lines(o, width, where=f"{name:<11}"), sep="\n", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
