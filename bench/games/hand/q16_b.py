"""Alternative answer for q16: plain Python loops over valid exit lengths."""
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[3]
TMP = ROOT / ".slot" / "tmp"
DATA = Path(sys.argv[1]).resolve().as_posix()
TMP.mkdir(parents=True, exist_ok=True)


def percentile_linear(xs, p):
    pos = (len(xs) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] + (xs[hi] - xs[lo]) * frac


con = duckdb.connect()
con.execute("SET threads=2")
con.execute("SET memory_limit='2GB'")
con.execute(f"SET temp_directory='{TMP.as_posix()}'")
rows = con.execute(
    f"SELECT CurrentSessionLength FROM read_parquet('{DATA}/exited_game.parquet') "
    "WHERE CurrentSessionLength BETWEEN 0 AND 1440"
).fetchall()
con.close()

xs = sorted(r[0] for r in rows)
n = len(xs)
median = (xs[n // 2 - 1] + xs[n // 2]) / 2 if n % 2 == 0 else xs[n // 2]
mean = sum(xs) / n
p90 = percentile_linear(xs, 0.9)
total_hours = sum(xs) / 60.0

print("sessions_valid | median_minutes | mean_minutes | p90_minutes | total_hours")
print(f"{n} | {round(median, 1)} | {round(mean, 1)} | {round(p90, 1)} | {round(total_hours, 1)}")
