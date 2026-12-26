"""Second way for q11: Python replay of state changes for April incidents."""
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
        "SELECT number, opened_at, sys_mod_count, sys_updated_at, incident_state "
        "FROM read_parquet(?)",
        [path],
    ).fetchall()
    incidents = defaultdict(list)
    opened = {}
    for number, op, mod, updated, state in rows:
        incidents[number].append((mod, updated, state))
        if number not in opened or op < opened[number]:
            opened[number] = op
    left, right = date(2016, 4, 1), date(2016, 5, 1)
    apr = {n for n, op in opened.items() if left <= op.date() < right}
    pairs = set()
    for number in apr:
        evs = incidents[number]
        evs.sort(key=lambda x: (x[0], x[1], x[2]))
        prev = None
        for _mod, _updated, state in evs:
            if state.startswith("Awaiting ") and state != prev:
                pairs.add((number, state))
            prev = state
    by_type = defaultdict(set)
    any_set = set()
    for number, state in pairs:
        by_type[state].add(number)
        any_set.add(number)
    total = len(apr)
    out = [("Any awaiting state", len(any_set))]
    out += [(s, len(by_type[s])) for s in sorted(by_type)]
    print(f"q11_b: {len(out)} rows in {time.perf_counter() - started:.3f} s")
    print("state | incidents | share_of_opened")
    for state, n in out:
        print(f"{state} | {n} | {round(n / total, 4)}")


if __name__ == "__main__":
    main(sys.argv[1])
