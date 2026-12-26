"""Second way for q02: explicit per-incident state replay in Python."""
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
        "SELECT number, sys_mod_count, sys_updated_at, incident_state "
        "FROM read_parquet(?)",
        [path],
    ).fetchall()
    incidents = defaultdict(list)
    for number, mod, updated, state in rows:
        incidents[number].append((mod, updated, state))
    left, right = date(2016, 4, 11), date(2016, 4, 18)
    events = defaultdict(int)
    distinct = defaultdict(set)
    for number, evs in incidents.items():
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        prev = None
        for _mod, updated, state in evs:
            if state == "Resolved" and prev != "Resolved":
                d = updated.date()
                if left <= d < right:
                    events[d] += 1
                    distinct[d].add(number)
            prev = state
    print(f"q02_b: {len(events)} rows in {time.perf_counter() - started:.3f} s")
    print("day | resolutions | incidents_resolved")
    for d in sorted(events):
        print(f"{d} | {events[d]} | {len(distinct[d])}")


if __name__ == "__main__":
    main(sys.argv[1])
