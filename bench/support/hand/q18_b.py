"""Second way for q18: Python replay of Awaiting User Info spells."""
import statistics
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
        "SELECT number, opened_at, sys_mod_count, sys_updated_at, incident_state, priority "
        "FROM read_parquet(?)",
        [path],
    ).fetchall()
    events = defaultdict(list)
    opened = {}
    first_pri = {}
    for number, op, mod, updated, state, pri in rows:
        key = (mod, updated, state)
        events[number].append((mod, updated, state))
        if number not in opened or op < opened[number]:
            opened[number] = op
        cur = first_pri.get(number)
        if cur is None or key < cur[0]:
            first_pri[number] = (key, pri)
    waits = defaultdict(list)
    left, right = date(2016, 4, 1), date(2016, 5, 1)
    for number, evs in events.items():
        op = opened[number]
        if not (left <= op.date() < right):
            continue
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        total = 0.0
        for i in range(len(evs) - 1):
            _m1, t1, state = evs[i]
            _m2, t2, _state2 = evs[i + 1]
            if state == "Awaiting User Info":
                total += (t2 - t1).total_seconds()
        if total > 0:
            waits[first_pri[number][1]].append(total / 3600.0)
    print(f"q18_b: {len(waits)} rows in {time.perf_counter() - started:.3f} s")
    print("priority | entered_waiting | median_hours | mean_hours")
    for pri in sorted(waits):
        vals = waits[pri]
        print(f"{pri} | {len(vals)} | {round(statistics.median(vals), 2)} | {round(sum(vals) / len(vals), 2)}")


if __name__ == "__main__":
    main(sys.argv[1])
