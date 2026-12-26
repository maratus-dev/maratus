"""Second way for q19: Python per-incident aggregation by resolving group."""
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import duckdb


def main(data_dir):
    started = time.perf_counter()
    tmp = Path(__file__).resolve().parents[3] / ".slot" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp.as_posix()}'")
    path = data_dir.rstrip("/") + "/incident_event_log.parquet"
    rows = con.execute(
        "SELECT number, opened_at, sys_mod_count, sys_updated_at, incident_state, "
        "assignment_group, made_sla FROM read_parquet(?)",
        [path],
    ).fetchall()
    events = defaultdict(list)
    opened = {}
    for number, op, mod, updated, state, grp, made in rows:
        events[number].append((mod, updated, state, grp, made))
        if number not in opened or op < opened[number]:
            opened[number] = op
    stats = defaultdict(lambda: [0, 0])
    left, right = date(2016, 4, 1), date(2016, 5, 1)
    for number, evs in events.items():
        op = opened[number]
        if not (left <= op.date() < right):
            continue
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        all_made = all(x[4] for x in evs)
        resolving = evs[-1][3]
        if resolving == "?":
            continue
        stats[resolving][0] += 1
        if not all_made:
            stats[resolving][1] += 1
    eligible = [(g, n, m) for g, (n, m) in stats.items() if n >= 50]
    eligible.sort(key=lambda t: (-(t[2] / t[1]), -t[1], t[0]))
    eligible = eligible[:10]
    print(f"q19_b: {len(eligible)} rows in {time.perf_counter() - started:.3f} s")
    print("resolving_group | incidents | missed_sla | miss_share")
    for g, n, m in eligible:
        print(f"{g} | {n} | {m} | {round(m / n, 4)}")


if __name__ == "__main__":
    main(sys.argv[1])
