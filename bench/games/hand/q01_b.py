"""Alternative answer for q01: plain Python loops over the small 14-day slice."""
import sys
from collections import defaultdict
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[3]
TMP = ROOT / ".slot" / "tmp"
DATA = Path(sys.argv[1]).resolve().as_posix()
TMP.mkdir(parents=True, exist_ok=True)


def parquet(name: str) -> str:
    return f"read_parquet('{DATA}/{name}.parquet')"


con = duckdb.connect()
con.execute("SET threads=2")
con.execute("SET memory_limit='2GB'")
con.execute(f"SET temp_directory='{TMP.as_posix()}'")

logins = con.execute(
    f"SELECT pid, Time_utc FROM {parquet('player_logged_in')} "
    "WHERE Time_utc >= TIMESTAMP '2023-03-15' AND Time_utc < TIMESTAMP '2023-03-29'"
).fetchall()
firsts = con.execute(
    f"SELECT first_login FROM {parquet('demographics')} "
    "WHERE first_login >= TIMESTAMP '2023-03-15' AND first_login < TIMESTAMP '2023-03-29'"
).fetchall()
con.close()

sessions = defaultdict(int)
pids = defaultdict(set)
for pid, ts in logins:
    d = ts.date()
    sessions[d] += 1
    pids[d].add(pid)

new = defaultdict(int)
for (ts,) in firsts:
    new[ts.date()] += 1

print("day | dau | sessions | new_players")
for d in sorted(sessions):
    print(f"{d} | {len(pids[d])} | {sessions[d]} | {new.get(d, 0)}")
