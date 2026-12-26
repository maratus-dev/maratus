"""Alternative answer for q17: per-player dictionaries and Python means."""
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
prompt_rows = con.execute(
    f"SELECT pid, response FROM read_parquet('{DATA}/study_prompt_answered.parquet') "
    "WHERE LastStudyPromptType = 'Wellbeing' AND response IS NOT NULL"
).fetchall()
menu_rows = con.execute(
    f"SELECT pid, response FROM read_parquet('{DATA}/mood_reported.parquet') "
    "WHERE response IS NOT NULL"
).fetchall()
con.close()

p_sum, p_n = defaultdict(float), defaultdict(int)
for pid, r in prompt_rows:
    p_sum[pid] += r
    p_n[pid] += 1

m_sum, m_n = defaultdict(float), defaultdict(int)
for pid, r in menu_rows:
    m_sum[pid] += r
    m_n[pid] += 1

both = sorted(set(p_sum) & set(m_sum))
menu_means, prompt_means, diffs = [], [], []
for pid in both:
    mm = m_sum[pid] / m_n[pid]
    pm = p_sum[pid] / p_n[pid]
    menu_means.append(mm)
    prompt_means.append(pm)
    diffs.append(mm - pm)

k = len(both)
print("players_both | mean_menu | mean_prompt | mean_paired_difference | median_paired_difference")
print(f"{k} | {round(sum(menu_means)/k, 2)} | {round(sum(prompt_means)/k, 2)} | "
      f"{round(sum(diffs)/k, 2)} | {round(median(diffs), 2)}")
