"""Second way for q01: plain Python loops over raw rows, no GROUP BY."""
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import duckdb


def main(data_dir):
    started = time.perf_counter()
    tmp = Path(__file__).resolve().parents[3] / ".slot" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp.as_posix()}'")
    path = data_dir.rstrip("/") + "/incident_event_log.parquet"
    rows = con.execute(
        "SELECT number, opened_at FROM read_parquet(?)", [path]
    ).fetchall()
    left, right = date(2016, 4, 11), date(2016, 4, 18)
    by_day = defaultdict(set)
    for number, opened_at in rows:
        d = opened_at.date()
        if left <= d < right:
            by_day[d].add(number)
    print(f"q01_b: {len(by_day)} rows in {time.perf_counter() - started:.3f} s")
    print("day | incidents_opened")
    for d in sorted(by_day):
        print(f"{d} | {len(by_day[d])}")


if __name__ == "__main__":
    main(sys.argv[1])
