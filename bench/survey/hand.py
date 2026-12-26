"""Run the hand-written survey queries with DuckDB.

Usage: python hand.py DATA_DIR [qNN ...]
Every query is a single DuckDB statement reading {data}/<table>.parquet.
The runner replaces {data}, applies the resource limits, runs one query at a
time and prints the columns, rows and elapsed seconds.
"""
import sys
import time
from pathlib import Path

import duckdb


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: hand.py DATA_DIR [qNN ...]")
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    here = Path(__file__).resolve().parent
    tmp_dir = (here / ".slot" / "tmp").resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)

    names = sys.argv[2:]
    if not names:
        names = [f"q{i:02d}" for i in range(1, 21)]

    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp_dir.as_posix()}'")

    for name in names:
        path = here / "hand" / f"{name}.sql"
        sql = path.read_text(encoding="utf-8").replace("{data}", data_dir)
        started = time.perf_counter()
        cur = con.execute(sql)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        seconds = time.perf_counter() - started
        print(f"== {name} : {seconds:.3f} s")
        print("columns:", ", ".join(cols))
        for row in rows:
            print(row)
        print(f"rows: {len(rows)}")
    con.close()


if __name__ == "__main__":
    main()
