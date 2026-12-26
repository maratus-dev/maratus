"""Second way for q14: plain Python loop over the weeks 60-62 slice."""
import sys
import time
from collections import defaultdict
from pathlib import Path

import duckdb

DOMAINS = ("SEEING", "HEARING", "REMEMBERING", "MOBILITY", "SELFCARE", "UNDERSTAND")


def main() -> None:
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    tmp_dir = (Path(__file__).resolve().parent / ".slot" / "tmp").resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp_dir.as_posix()}'")
    started = time.perf_counter()
    cols = ", ".join(DOMAINS)
    rows = con.execute(
        "SELECT WEEK, PWEIGHT, ANXIOUS, WORRY, " + cols +
        f" FROM read_parquet('{data_dir}/pulse_puf.parquet') "
        "WHERE WEEK IN (60, 61, 62)"
    ).fetchall()
    total = defaultdict(float)
    anxious_missing = defaultdict(float)
    disability_missing = defaultdict(float)
    gad2_num = defaultdict(float)
    gad2_den = defaultdict(float)
    for row in rows:
        week, w, anxious, worry = row[:4]
        domains = row[4:]
        total[week] += w
        if anxious == -88:
            anxious_missing[week] += w
        if any(value == -88 for value in domains):
            disability_missing[week] += w
        if anxious in (1, 2, 3, 4) and worry in (1, 2, 3, 4):
            gad2_den[week] += w
            if (anxious - 1) + (worry - 1) >= 3:
                gad2_num[week] += w
    for week in sorted(total):
        print(
            week,
            round(100.0 * anxious_missing[week] / total[week], 3),
            round(100.0 * disability_missing[week] / total[week], 3),
            round(100.0 * gad2_num[week] / gad2_den[week], 3),
            round(100.0 * gad2_num[week] / total[week], 3),
        )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
