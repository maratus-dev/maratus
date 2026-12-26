"""Run the taxi field's hand-written questions with DuckDB.

Usage:
    python hand.py DATA_DIR [qNN ...]
    python hand.py DATA_DIR --alt [qNN ...]
    python hand.py DATA_DIR --check [qNN ...]

Every SQL file in hand/ is one DuckDB statement with {data} standing for
DATA_DIR.  The runner uses two threads, a 2 GB memory limit and a temporary
directory inside this folder's .slot/tmp.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
HAND = HERE / "hand"
TMP = Path(os.environ.get("BENCH_TMP") or HERE / ".slot" / "tmp")


def connect() -> duckdb.DuckDBPyConnection:
    TMP.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        "SET threads=2; SET memory_limit='2GB'; SET temp_directory=?",
        [TMP.as_posix()],
    )
    con.execute("SET preserve_insertion_order=false")
    return con


def load_sql(path: Path, data_dir: str) -> str:
    text = path.read_text(encoding="utf-8")
    return text.replace("{data}", data_dir)


def run_sql(con: duckdb.DuckDBPyConnection, path: Path, data_dir: str):
    sql = load_sql(path, data_dir)
    started = time.perf_counter()
    cur = con.execute(sql)
    columns = [d[0] for d in cur.description]
    rows = cur.fetchall()
    seconds = time.perf_counter() - started
    return columns, rows, seconds


def run_alternate(con: duckdb.DuckDBPyConnection, qid: str, data_dir: str):
    sql_path = HAND / f"{qid}_b.sql"
    py_path = HAND / f"{qid}_b.py"
    if sql_path.exists():
        return run_sql(con, sql_path, data_dir)
    if py_path.exists():
        started = time.perf_counter()
        env = os.environ.copy()
        env["TAXI_DATA_DIR"] = data_dir
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(py_path), data_dir],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        rows = [tuple(row) for row in payload["rows"]]
        return payload["columns"], rows, time.perf_counter() - started
    raise FileNotFoundError(f"no alternate for {qid}")


def format_value(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


def print_result(label: str, columns, rows, seconds: float) -> None:
    print(f"{label}: {len(rows)} row(s), {seconds:.2f}s")
    print(" | ".join(columns))
    for row in rows:
        print(" | ".join(format_value(v) for v in row))
    print()


def same_value(left, right) -> bool:
    if left is None or right is None:
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        if isinstance(left, int) and isinstance(right, int):
            return left == right
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)
    return left == right


def same_result(left, right) -> bool:
    cols_l, rows_l, _ = left
    cols_r, rows_r, _ = right
    if [c.lower() for c in cols_l] != [c.lower() for c in cols_r]:
        return False
    if len(rows_l) != len(rows_r):
        return False
    for row_l, row_r in zip(rows_l, rows_r):
        if len(row_l) != len(row_r):
            return False
        if not all(same_value(a, b) for a, b in zip(row_l, row_r)):
            return False
    return True


def all_qids() -> list[str]:
    return sorted(p.stem for p in HAND.glob("q[0-9][0-9].sql"))


def normalize_qid(text: str) -> str:
    text = text.strip().lower().removeprefix("q")
    return "q" + text.zfill(2)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", help="directory holding the parquet files")
    parser.add_argument("qids", nargs="*", help="question ids such as q01 or q16")
    parser.add_argument("--alt", action="store_true", help="run the alternate (qNN_b) answer files")
    parser.add_argument("--check", action="store_true", help="run and compare the main and alternate answers")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).resolve().as_posix()
    qids = [normalize_qid(q) for q in args.qids] if args.qids else all_qids()
    con = connect()

    if args.check:
        all_ok = True
        for qid in qids:
            main_result = run_sql(con, HAND / f"{qid}.sql", data_dir)
            try:
                alt_result = run_alternate(con, qid, data_dir)
            except FileNotFoundError:
                print(f"{qid}: no alternate file")
                continue
            print_result(f"{qid} main", *main_result)
            print_result(f"{qid} alternate", *alt_result)
            ok = same_result(main_result, alt_result)
            print(f"{qid}: {'EQUAL' if ok else 'DIFFERENT'}\n")
            all_ok = all_ok and ok
        return 0 if all_ok else 1

    for qid in qids:
        if args.alt:
            result = run_alternate(con, qid, data_dir)
            print_result(f"{qid} alternate", *result)
        else:
            result = run_sql(con, HAND / f"{qid}.sql", data_dir)
            print_result(qid, *result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
