"""Run the hand-written DuckDB queries for the support field.

Usage:
    python hand.py DATA_DIR [qNN ...]

DATA_DIR is the directory containing incident_event_log.parquet (read-only).
With no qNN arguments all q01..q20 are run in order.
"""
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
HAND = HERE / "hand"
ROOT = HERE.parent.parent
TMP = ROOT / ".slot" / "tmp"


def open_db():
    TMP.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{TMP.as_posix()}'")
    return con


def main(argv):
    if len(argv) < 2:
        print("usage: hand.py DATA_DIR [qNN ...]", file=sys.stderr)
        return 2
    data_dir = Path(argv[1]).as_posix().rstrip("/")
    names = argv[2:] if len(argv) > 2 else [f"q{i:02d}" for i in range(1, 21)]
    con = open_db()
    failed = False
    for name in names:
        stem = name.removesuffix(".sql")
        path = HAND / f"{stem}.sql"
        if not path.exists():
            print(f"{stem}: missing {path}", file=sys.stderr)
            failed = True
            continue
        sql = path.read_text(encoding="utf-8").replace("{data}", data_dir)
        started = time.perf_counter()
        try:
            cur = con.execute(sql)
            cols = [d[0] for d in cur.description]
            rows = cur.fetchall()
        except Exception as exc:  # noqa: BLE001 - report and keep going to the next query
            print(f"{stem}: ERROR {exc}", file=sys.stderr)
            failed = True
            continue
        elapsed = time.perf_counter() - started
        print(f"{stem}: {len(rows)} rows in {elapsed:.3f} s")
        print(" | ".join(cols))
        for row in rows:
            print(" | ".join("" if v is None else str(v) for v in row))
        print()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
