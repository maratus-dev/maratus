"""Run the hand-written DuckDB answers in hand/ against a data directory.

Usage: hand.py DATA_DIR [qNN ...]
"""
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TMP = ROOT / ".slot" / "tmp"
SQL_DIR = HERE / "hand"


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: hand.py DATA_DIR [qNN ...]", file=sys.stderr)
        return 2
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    names = sys.argv[2:] or [f"q{i:02d}" for i in range(1, 21)]
    TMP.mkdir(parents=True, exist_ok=True)

    for name in names:
        path = SQL_DIR / (name + ".sql")
        if not path.exists():
            print(f"{name}: no such file {path}", file=sys.stderr)
            return 2
        sql = path.read_text(encoding="utf-8").replace("{data}", data_dir)
        con = duckdb.connect()
        con.execute("SET threads=2")
        con.execute("SET memory_limit='2GB'")
        con.execute(f"SET temp_directory='{TMP.as_posix()}'")
        started = time.perf_counter()
        cur = con.execute(sql)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchall()
        seconds = time.perf_counter() - started
        con.close()
        print(f"{name}: {len(rows)} rows, {seconds:.3f} s")
        print(" | ".join(columns))
        for row in rows:
            print(" | ".join("" if v is None else str(v) for v in row))
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
