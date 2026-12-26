"""Second way for q18: plain Python loop over the 8 March 2026 slice."""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
TMP = HERE.parent / ".slot" / "tmp"


def main() -> None:
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    TMP.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        "SET threads=2; SET memory_limit='2GB'; SET temp_directory=?",
        [TMP.as_posix()],
    )
    con.execute("SET preserve_insertion_order=false")
    rows = con.execute(
        f"""
        SELECT pickup_datetime, dropoff_datetime, trip_time
        FROM read_parquet('{data_dir}/fhvhv_trips.parquet')
        WHERE pickup_datetime >= TIMESTAMP '2026-03-08 00:00:00'
          AND pickup_datetime <  TIMESTAMP '2026-03-09 00:00:00'
        """
    ).fetchall()

    gap_start = datetime(2026, 3, 8, 2, 0)
    gap_end = datetime(2026, 3, 8, 3, 0)
    crossing = 0
    wall_seconds = 0
    trip_seconds = 0
    pickups_in_gap = 0
    for pickup, dropoff, trip_time in rows:
        if gap_start <= pickup < gap_end:
            pickups_in_gap += 1
        if pickup < gap_start and dropoff >= gap_end:
            crossing += 1
            wall_seconds += int((dropoff - pickup).total_seconds())
            trip_seconds += int(trip_time)

    payload = {
        "columns": [
            "crossing_trips",
            "wall_clock_hours",
            "trip_time_hours",
            "overstated_hours",
            "pickups_in_skipped_hour",
        ],
        "rows": [
            [
                crossing,
                round(wall_seconds / 3600.0, 1),
                round(trip_seconds / 3600.0, 1),
                round((wall_seconds - trip_seconds) / 3600.0, 1),
                pickups_in_gap,
            ]
        ],
    }
    print(json.dumps(payload))


if __name__ == "__main__":
    main()
