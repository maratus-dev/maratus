"""Alternative answer for q18: plain Python loops over exit rows for the last balance."""
import math
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[3]
TMP = ROOT / ".slot" / "tmp"
DATA = Path(sys.argv[1]).resolve().as_posix()
TMP.mkdir(parents=True, exist_ok=True)


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


con = duckdb.connect()
con.execute("SET threads=2")
con.execute("SET memory_limit='2GB'")
con.execute(f"SET temp_directory='{TMP.as_posix()}'")
rows = con.execute(
    f"SELECT pid, Time_utc, CurrentCreditAmount FROM read_parquet('{DATA}/exited_game.parquet') "
    "WHERE CurrentCreditAmount IS NOT NULL"
).fetchall()
con.close()

latest = {}
for pid, ts, bal in rows:
    if pid not in latest or ts > latest[pid][0]:
        latest[pid] = (ts, bal)

balances = sorted(v[1] for v in latest.values())
n = len(balances)
total = sum(balances)
mean = total / n
k = math.ceil(0.01 * n)
top_share = sum(balances[-k:]) / total
ge1m = sum(1 for b in balances if b >= 1000000)

print("players | median_balance | mean_balance | total_credits | players_ge_1m | top_1pct_share")
print(f"{n} | {round(median(balances), 2)} | {round(mean, 2)} | {round(total, 2)} | "
      f"{ge1m} | {round(top_share, 6)}")
