"""Second way for q17: Python loops with statistics.median per priority."""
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
        "SELECT number, opened_at, resolved_at, sys_mod_count, sys_updated_at, "
        "incident_state, priority FROM read_parquet(?)",
        [path],
    ).fetchall()
    events = defaultdict(list)
    opened = {}
    resolved = {}
    first_priority = {}
    for number, op, ra, mod, updated, state, pri in rows:
        key = (mod, updated, state)
        events[number].append((mod, updated, state))
        if number not in opened or op < opened[number]:
            opened[number] = op
        if ra is not None and (number not in resolved or ra > resolved[number]):
            resolved[number] = ra
        cur = first_priority.get(number)
        if cur is None or key < cur[0]:
            first_priority[number] = (key, pri)
    durations = defaultdict(list)
    left, right = date(2016, 4, 1), date(2016, 5, 1)
    for number, evs in events.items():
        op = opened[number]
        if not (left <= op.date() < right):
            continue
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        last_resolved_event = None
        for _mod, updated, state in evs:
            if state == "Resolved" and (
                last_resolved_event is None or updated > last_resolved_event
            ):
                last_resolved_event = updated
        ts = resolved.get(number, last_resolved_event)
        if ts is None:
            continue
        hours = (ts - op).total_seconds() / 3600.0
        durations[first_priority[number][1]].append(hours)
    print(f"q17_b: {len(durations)} rows in {time.perf_counter() - started:.3f} s")
    print("priority | incidents_resolved | median_hours | mean_hours")
    for pri in sorted(durations):
        vals = durations[pri]
        print(
            f"{pri} | {len(vals)} | {round(statistics.median(vals), 2)} | "
            f"{round(sum(vals) / len(vals), 2)}"
        )


if __name__ == "__main__":
    main(sys.argv[1])
