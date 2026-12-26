"""Second way for q20: Python first-worked-state replay."""
import statistics
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import duckdb

WORKED = {
    "Active", "Awaiting User Info", "Awaiting Vendor",
    "Awaiting Problem", "Awaiting Evidence",
}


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
    left, right = date(2016, 4, 1), date(2016, 5, 1)
    agg = defaultdict(lambda: {"opened": 0, "picked": 0, "never": 0, "mins": []})
    for number, evs in events.items():
        op = opened[number]
        if not (left <= op.date() < right):
            continue
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        first_worked = None
        for _mod, updated, state in evs:
            if state in WORKED:
                first_worked = updated
                break
        pri = first_pri[number][1]
        rec = agg[pri]
        rec["opened"] += 1
        if first_worked is None:
            rec["never"] += 1
        else:
            rec["picked"] += 1
            rec["mins"].append((first_worked - op).total_seconds() / 60.0)
    print(f"q20_b: {len(agg)} rows in {time.perf_counter() - started:.3f} s")
    print("priority | incidents_opened | picked_up | never_picked_up | median_minutes_to_pickup")
    for pri in sorted(agg):
        rec = agg[pri]
        med = round(statistics.median(rec["mins"]), 1) if rec["mins"] else None
        print(f"{pri} | {rec['opened']} | {rec['picked']} | {rec['never']} | {med}")


if __name__ == "__main__":
    main(sys.argv[1])
