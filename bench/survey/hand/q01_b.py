"""Second way for q01: plain Python loop over fetched rows."""
import sys
import time
from collections import defaultdict
from pathlib import Path

import duckdb


def main() -> None:
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    tmp_dir = (Path(__file__).resolve().parent / ".slot" / "tmp").resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp_dir.as_posix()}'")
    started = time.perf_counter()
    rows = con.execute(
        f"SELECT WEEK, PWEIGHT FROM read_parquet('{data_dir}/pulse_puf.parquet')"
    ).fetchall()
    weight = defaultdict(float)
    count = defaultdict(int)
    for week, w in rows:
        weight[week] += w
        count[week] += 1
    for week in sorted(weight):
        print(week, round(weight[week]), count[week], round(weight[week] / 1e6, 3))
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
