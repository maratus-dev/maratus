"""Second way for q07: plain Python loop over fetched rows."""
import sys
import time
from collections import defaultdict
from pathlib import Path

import duckdb


def recode(x: int) -> int:
    return x - 1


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
        "SELECT WEEK, ANXIOUS, WORRY, PWEIGHT "
        f"FROM read_parquet('{data_dir}/pulse_puf.parquet')"
    ).fetchall()
    numerator = defaultdict(float)
    denominator = defaultdict(float)
    for week, anxious, worry, w in rows:
        if anxious in (1, 2, 3, 4) and worry in (1, 2, 3, 4):
            denominator[week] += w
            if recode(anxious) + recode(worry) >= 3:
                numerator[week] += w
    for week in sorted(denominator):
        print(week, round(100.0 * numerator[week] / denominator[week], 3))
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
