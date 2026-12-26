"""Second way for q04: the weights of week 63 added person by person."""
import sys
from pathlib import Path

import duckdb

ITEMS = "SEEING, HEARING, REMEMBERING, MOBILITY, SELFCARE, UNDERSTAND"


def main() -> None:
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    rows = con.execute(f"SELECT PWEIGHT, {ITEMS} FROM read_parquet('{data_dir}/pulse_puf.parquet') WHERE WEEK = 63").fetchall()
    above = below = 0.0
    for weight, *items in rows:
        if any(item is None or item < 1 for item in items):
            continue
        below += weight
        if any(item in (3, 4) for item in items):
            above += weight
    print(63, round(100 * above / below, 3))


if __name__ == "__main__":
    main()
