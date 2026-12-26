"""Alternative answer for q06: plain Python loops over the 8-week slice."""
import sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[3]
TMP = ROOT / ".slot" / "tmp"
DATA = Path(sys.argv[1]).resolve().as_posix()
TMP.mkdir(parents=True, exist_ok=True)
START = "TIMESTAMP '2023-01-30'"
END = "TIMESTAMP '2023-03-27'"


def parquet(name: str) -> str:
    return f"read_parquet('{DATA}/{name}.parquet')"


def week_of(ts):
    d = ts.date()
    return d - timedelta(days=d.weekday())


con = duckdb.connect()
con.execute("SET threads=2")
con.execute("SET memory_limit='2GB'")
con.execute(f"SET temp_directory='{TMP.as_posix()}'")

logins = con.execute(
    f"SELECT pid, Time_utc FROM {parquet('player_logged_in')} WHERE Time_utc >= {START} AND Time_utc < {END}"
).fetchall()
starts = con.execute(
    f"SELECT Time_utc FROM {parquet('job_started')} WHERE Time_utc >= {START} AND Time_utc < {END}"
).fetchall()
comps = con.execute(
    f"SELECT pid, Time_utc, LastJobCompleted FROM {parquet('job_completed')} WHERE Time_utc >= {START} AND Time_utc < {END}"
).fetchall()
purch = con.execute(
    f"SELECT Time_utc FROM {parquet('item_purchased')} WHERE Time_utc >= {START} AND Time_utc < {END}"
).fetchall()
con.close()

wau = defaultdict(set)
sessions = defaultdict(int)
for pid, ts in logins:
    w = week_of(ts)
    wau[w].add(pid)
    sessions[w] += 1

job_starts = defaultdict(int)
for (ts,) in starts:
    job_starts[week_of(ts)] += 1

comp_keys = set()
for pid, ts, job in comps:
    comp_keys.add((pid, ts, job))
job_completions = defaultdict(int)
for pid, ts, job in comp_keys:
    job_completions[week_of(ts)] += 1

purchases = defaultdict(int)
for (ts,) in purch:
    purchases[week_of(ts)] += 1

print("week_start | wau | sessions | job_starts | job_completions | purchases")
for w in sorted(wau):
    print(f"{w} | {len(wau[w])} | {sessions[w]} | {job_starts[w]} | {job_completions[w]} | {purchases[w]}")
