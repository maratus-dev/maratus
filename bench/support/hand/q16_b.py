"""Second way for q16: replay the event log in Python up to the cutoff."""
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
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
        "SELECT number, opened_at, sys_mod_count, sys_updated_at, incident_state "
        "FROM read_parquet(?)",
        [path],
    ).fetchall()
    events = defaultdict(list)
    opened = {}
    for number, op, mod, updated, state in rows:
        events[number].append((mod, updated, state))
        if number not in opened or op < opened[number]:
            opened[number] = op
    cutoff = datetime(2016, 4, 15, 23, 59, 59)
    counts = Counter()
    for number, evs in events.items():
        if opened[number] > cutoff:
            continue
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        state = None
        for _mod, updated, st in evs:
            if updated <= cutoff:
                state = st
        if state is not None and state != "Closed":
            counts[state] += 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    print(f"q16_b: {len(ordered)} rows in {time.perf_counter() - started:.3f} s")
    print("state | incidents")
    for state, n in ordered:
        print(f"{state} | {n}")


if __name__ == "__main__":
    main(sys.argv[1])
