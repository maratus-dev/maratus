"""Alternative answer for q20: Python answer lists and bisect over unlock times."""
import bisect
import sys
from collections import defaultdict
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
ans_rows = con.execute(
    f"SELECT pid, Time_utc FROM read_parquet('{DATA}/study_prompt_answered.parquet')"
).fetchall()
un_rows = con.execute(
    f"SELECT pid, Time_utc, RewardId FROM read_parquet('{DATA}/study_reward_unlocked.parquet')"
).fetchall()
con.close()

answers = defaultdict(list)
for pid, ts in ans_rows:
    answers[pid].append(ts)
for pid in answers:
    answers[pid].sort()

unlocks = defaultdict(list)
for pid, ts, rid in un_rows:
    unlocks[pid].append((ts, rid))
for pid in unlocks:
    unlocks[pid].sort()

counts = defaultdict(list)
for pid, events in unlocks.items():
    times = answers.get(pid, [])
    for i, (ts, rid) in enumerate(events[:6], start=1):
        counts[i].append(bisect.bisect_right(times, ts))

print("unlock_rank | players | median_answers_before | share_within_one_of_rule")
for rank in sorted(counts):
    vals = counts[rank]
    share = sum(1 for v in vals if abs(v - 12 * rank) <= 1) / len(vals)
    print(f"{rank} | {len(vals)} | {round(float(median(vals)), 1)} | {round(share, 4)}")
