"""Ask the taxi field's 20 questions through the engine and against the hand SQL.

Usage:
    python bench/taxi/check.py DATA_DIR [qNN ...]

DATA_DIR holds the parquet files (yellow_trips.parquet, green_trips.parquet,
fhvhv_trips.parquet, taxi_zone.parquet).  Every question is ONE engine request
and ONE hand query; the engine's rows are compared with the hand rows value by
value (counts and text exactly, floats with the tolerance of the hand SQL's
rounding, stated beside the question).

The engine is the checkout this file lives in (src/ is put first on sys.path).
A DuckDB connection is opened with two threads, a 2 GB limit and a temporary
directory inside bench/taxi/.slot/tmp; one query runs at a time.
"""
from __future__ import annotations

import argparse
import datetime as dt
import math
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))

import duckdb

import maratus
from maratus import Engine

MODEL = HERE / "model.yaml"
HAND = HERE / "hand"
TMP = Path(os.environ.get("BENCH_TMP") or HERE / ".slot" / "tmp")

# One request per question.  Every request gives as_of at the last day of the
# published slice so that the answer does not depend on the day it is run.
AS_OF = "2026-03-31"
YELLOW_SLICE = ["2025-11-01", "2026-03-31"]
FH_SLICE = ["2025-12-01", "2026-03-31"]

REQUESTS: dict[str, dict] = {
    "q01": {
        "measures": ["yellow_trips", "yellow_net_charges", "yellow_avg_charge"],
        "by": ["month"],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q02": {
        "measures": ["yellow_valid_trips", "yellow_avg_distance", "yellow_avg_duration_min"],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q03": {
        "measures": ["yellow_trips", "yellow_evening_trips_all_hours", "yellow_peak_share_pct", "yellow_evening_share_pct"],
        "by": ["hour_of_day"],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
        "sort": ["yellow_trips", "desc"],
        "limit": 1,
    },
    "q04": {
        "measures": ["yellow_trips", "yellow_tips", "yellow_fares", "yellow_tip_rate_pct", "yellow_avg_tip_amount"],
        "by": ["payment_type"],
        "filters": {"payment_type": 1},
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q05": {
        "measures": ["yellow_trips", "yellow_payment_share_pct", "yellow_avg_total_amount", "yellow_avg_tip_amount"],
        "by": ["payment_type"],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q06": {
        "measures": ["fhvhv_trips"],
        "by": ["dropoff_location_id", "dropoff_borough", "dropoff_zone_name"],
        "filters": {"dropoff_is_nyc": True},
        "period": FH_SLICE,
        "as_of": AS_OF,
        "sort": ["fhvhv_trips", "desc"],
        "limit": 5,
    },
    "q07": {
        "measures": [
            "green_airport_pickups",
            "green_airport_dropoffs",
            "green_airport_touching_trips",
            "green_airport_both_ends",
        ],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q08": {
        "measures": ["fhvhv_shared_requests", "fhvhv_shared_matched", "fhvhv_shared_match_rate_pct"],
        "by": ["license", "platform"],
        "period": FH_SLICE,
        "as_of": AS_OF,
    },
    "q09": {
        "measures": [
            "fhvhv_trips",
            "fhvhv_wav_requests",
            "fhvhv_wav_requests_matched",
            "fhvhv_wav_request_match_rate_pct",
            "fhvhv_wav_match_flag_trips",
            "fhvhv_wav_request_share_pct",
        ],
        "period": FH_SLICE,
        "as_of": AS_OF,
    },
    "q10": {
        "measures": [
            "fhvhv_driver_pay",
            "fhvhv_gross_rider_charges",
            "fhvhv_driver_share_of_gross_pct",
            "fhvhv_driver_share_of_base_fare_pct",
        ],
        "by": ["license", "platform"],
        "period": FH_SLICE,
        "as_of": AS_OF,
    },
    "q11": {
        "measures": [
            "yellow_jfk_pickups",
            "yellow_jfk_flat_rate",
            "yellow_jfk_flat_share_pct",
            "yellow_flat_rate_trips",
            "yellow_flat_over_jfk_pct",
        ],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q12": {
        "measures": ["nye_crossings", "dec31_23h_pickups", "jan1_pickups"],
        "by": ["service"],
        "period": ["2025-12-31", "2026-01-01"],
        "as_of": AS_OF,
    },
    "q13": {
        "measures": ["fhvhv_valid_trips", "fhvhv_total_miles", "fhvhv_total_hours", "fhvhv_avg_speed_mph"],
        "by": ["license", "platform"],
        "period": FH_SLICE,
        "as_of": AS_OF,
    },
    "q14": {
        "measures": [
            "yellow_trips",
            "yellow_positive_passenger_trips",
            "yellow_avg_passengers_positive",
            "yellow_missing_or_zero_passengers",
            "yellow_missing_or_zero_share_pct",
            "yellow_avg_passengers_zero_filled",
        ],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q15": {
        "measures": [
            "fhvhv_trips",
            "fhvhv_avg_base_fare",
            "fhvhv_avg_tip",
            "fhvhv_avg_driver_pay",
            "fhvhv_avg_tip_when_tipped",
        ],
        "by": ["license", "platform"],
        "period": ["2026-03-01", "2026-03-31"],
        "as_of": AS_OF,
    },
    "q16": {
        "measures": ["cbd_trips_paying_fee", "cbd_negative_fee_rows", "cbd_net_fee_revenue", "cbd_fee_per_paying_trip"],
        "by": ["service"],
        "totals": True,
        "period": ["2025-12-01", "2025-12-31"],
        "as_of": AS_OF,
    },
    "q17": {
        "measures": ["finding", "fhvhv_net_trips"],
        "by": ["net_zone_location_id", "net_zone_name"],
        "filters": {"net_zone_is_nyc": True},
        "formulas": {
            "finding": "CASE WHEN rank(fhvhv_net_trips) = 1 THEN 'largest net inflow' WHEN rank(-fhvhv_net_trips) = 1 THEN 'largest net outflow' END",
        },
        "having": {"finding": ["largest net inflow", "largest net outflow"]},
        "sort": ["fhvhv_net_trips", "desc"],
        "as_of": AS_OF,
    },
    "q18": {
        "measures": [
            "fhvhv_dst_crossing_trips",
            "fhvhv_dst_wall_hours",
            "fhvhv_dst_trip_time_hours",
            "fhvhv_dst_overstated_hours",
            "fhvhv_dst_skipped_hour_pickups",
        ],
        "period": ["2026-03-08", "2026-03-08"],
        "as_of": AS_OF,
    },
    "q19": {
        "measures": [
            "yellow_valid_trips",
            "yellow_total_miles",
            "yellow_total_hours",
            "yellow_avg_speed_mph",
            "yellow_mean_trip_speed_mph",
        ],
        "period": YELLOW_SLICE,
        "as_of": AS_OF,
    },
    "q20": {
        "measures": ["trips_all", "fhvhv_trips", "fhvhv_share_pct"],
        "by": ["month"],
        "period": YELLOW_SLICE,
        "having": {"yellow_trips": {"gt": 0}, "green_trips": {"gt": 0}, "fhvhv_trips": {"gt": 0}},
        "totals": "shown",
        "as_of": AS_OF,
    },
}


def _month(value):
    if isinstance(value, (dt.date, dt.datetime)):
        return value.strftime("%Y-%m")
    return value


def _columns(engine_columns: tuple, mapping: list[tuple[str, str, str]]) -> list[str]:
    """The hand column names this question compares, in order."""
    return [hand for _, hand, _ in mapping]


def adapt(qid: str, columns: tuple, rows: tuple) -> tuple[list[str], list[tuple]]:
    """Rename the engine's columns to the hand names (no arithmetic).

    A totals row flagged is_total is labelled as the hand SQL labels it:
    'all' in q16 and 'three complete months' in q20; a month date is written
    YYYY-MM as the hand SQL does.
    """
    idx = {name: i for i, name in enumerate(columns)}
    if qid == "q16":
        out = []
        for row in rows:
            is_total = bool(row[idx["is_total"]])
            out.append(
                (
                    "all" if is_total else row[idx["service"]],
                    row[idx["cbd_trips_paying_fee"]],
                    row[idx["cbd_negative_fee_rows"]],
                    row[idx["cbd_net_fee_revenue"]],
                    row[idx["cbd_fee_per_paying_trip"]],
                )
            )
        cols = ["service", "trips_paying_fee", "negative_fee_rows", "net_fee_revenue", "fee_per_paying_trip"]
        return cols, out
    if qid == "q20":
        out = []
        for row in rows:
            is_total = bool(row[idx["is_total"]])
            out.append(
                (
                    "three complete months" if is_total else _month(row[idx["month"]]),
                    row[idx["trips_all"]],
                    row[idx["fhvhv_trips"]],
                    row[idx["fhvhv_share_pct"]],
                )
            )
        return ["month", "total_trips", "fhvhv_trips", "fhvhv_share_pct"], out
    mapping = ADAPTERS[qid]
    out = []
    for row in rows:
        values = []
        for engine_col, _, kind in mapping:
            value = row[idx[engine_col]]
            if kind == "month":
                value = _month(value)
            values.append(value)
        out.append(tuple(values))
    return [hand for _, hand, _ in mapping], out


# (engine column, hand column, value kind/tolerance)
#   "int", "text", "bool": exact
#   "month": the engine's date written YYYY-MM, then exact
#   a float: absolute tolerance, from the hand SQL's rounding (half a unit of
#   the last printed digit) plus a little room for binary float representation.
T2 = 0.005   # hand rounds to 2 decimals
T3 = 0.0005  # hand rounds to 3 decimals
T1 = 0.05    # hand rounds to 1 decimal
TBIG = 0.02  # sum of tens of millions of double money values around 6e8
TOL_REASON = {
    T2: "hand rounded to 2 decimals: half a unit in the last place, 0.005",
    T3: "hand rounded to 3 decimals: half a unit in the last place, 0.0005",
    T1: "hand rounded to 1 decimal: half a unit in the last place, 0.05",
    TBIG: "hand rounded to 2 decimals, and the sum is tens of millions of double rows around 6e8: parallel summation order moves the last bits by about 0.02, more than half a cent",
}

ADAPTERS: dict[str, list[tuple[str, str, int | float | str]]] = {
    "q01": [
        ("month", "month", "month"),
        ("yellow_trips", "trips", "int"),
        ("yellow_net_charges", "net_rider_charges", T2),
        ("yellow_avg_charge", "avg_charge_per_trip", T2),
    ],
    "q02": [
        ("yellow_valid_trips", "valid_trips", "int"),
        ("yellow_avg_distance", "avg_distance_mi", T3),
        ("yellow_avg_duration_min", "avg_duration_min", T2),
    ],
    "q03": [
        ("hour_of_day", "peak_hour", "int"),
        ("yellow_trips", "peak_trips", "int"),
        ("yellow_peak_share_pct", "peak_share_pct", T2),
        ("yellow_evening_trips_all_hours", "evening_17_19_trips", "int"),
        ("yellow_evening_share_pct", "evening_share_pct", T2),
    ],
    "q04": [
        ("payment_type", "payment_type", "int"),
        ("yellow_trips", "trips", "int"),
        ("yellow_tips", "total_tips", T2),
        ("yellow_fares", "total_metered_fares", T2),
        ("yellow_tip_rate_pct", "tip_rate_pct", T2),
        ("yellow_avg_tip_amount", "avg_tip_per_trip", T2),
    ],
    "q05": [
        ("payment_type", "payment_type", "int"),
        ("yellow_trips", "trips", "int"),
        ("yellow_payment_share_pct", "share_pct", T2),
        ("yellow_avg_total_amount", "avg_total_amount", T2),
        ("yellow_avg_tip_amount", "avg_tip", T2),
    ],
    "q06": [
        ("dropoff_location_id", "location_id", "int"),
        ("dropoff_borough", "borough", "text"),
        ("dropoff_zone_name", "zone", "text"),
        ("fhvhv_trips", "dropoffs", "int"),
    ],
    "q07": [
        ("green_airport_pickups", "airport_pickups", "int"),
        ("green_airport_dropoffs", "airport_dropoffs", "int"),
        ("green_airport_touching_trips", "airport_touching_trips", "int"),
        ("green_airport_both_ends", "both_ends_at_airport", "int"),
    ],
    "q08": [
        ("license", "license", "text"),
        ("platform", "platform", "text"),
        ("fhvhv_shared_requests", "shared_requests", "int"),
        ("fhvhv_shared_matched", "shared_matched", "int"),
        ("fhvhv_shared_match_rate_pct", "match_rate_pct", T2),
    ],
    "q09": [
        ("fhvhv_trips", "all_trips", "int"),
        ("fhvhv_wav_requests", "wav_requests", "int"),
        ("fhvhv_wav_requests_matched", "wav_requests_matched", "int"),
        ("fhvhv_wav_request_match_rate_pct", "request_match_rate_pct", T2),
        ("fhvhv_wav_match_flag_trips", "wav_match_flag_y_trips", "int"),
        ("fhvhv_wav_request_share_pct", "request_share_pct", T3),
    ],
    "q10": [
        ("license", "license", "text"),
        ("platform", "platform", "text"),
        ("fhvhv_driver_pay", "driver_pay", T2),
        ("fhvhv_gross_rider_charges", "gross_rider_charges", TBIG),
        ("fhvhv_driver_share_of_gross_pct", "driver_share_of_gross_pct", T2),
        ("fhvhv_driver_share_of_base_fare_pct", "driver_share_of_base_fare_pct", T2),
    ],
    "q11": [
        ("yellow_jfk_pickups", "jfk_pickups", "int"),
        ("yellow_jfk_flat_rate", "jfk_pickups_flat_rate", "int"),
        ("yellow_jfk_flat_share_pct", "flat_rate_share_pct", T2),
        ("yellow_flat_rate_trips", "all_flat_rate_trips", "int"),
        ("yellow_flat_over_jfk_pct", "all_flat_over_jfk_pickups_pct", T2),
    ],
    "q12": [
        ("service", "service", "text"),
        ("nye_crossings", "crossing_midnight_nye", "int"),
        ("dec31_23h_pickups", "pickups_23h_dec31", "int"),
        ("jan1_pickups", "pickups_jan1", "int"),
    ],
    "q13": [
        ("license", "license", "text"),
        ("platform", "platform", "text"),
        ("fhvhv_valid_trips", "valid_trips", "int"),
        ("fhvhv_total_miles", "total_miles", T1),
        ("fhvhv_total_hours", "total_hours", T1),
        ("fhvhv_avg_speed_mph", "avg_speed_mph", T2),
    ],
    "q14": [
        ("yellow_trips", "trips", "int"),
        ("yellow_positive_passenger_trips", "trips_with_positive_count", "int"),
        ("yellow_avg_passengers_positive", "avg_passengers_positive", T3),
        ("yellow_missing_or_zero_passengers", "missing_or_zero_count", "int"),
        ("yellow_missing_or_zero_share_pct", "missing_or_zero_share_pct", T2),
        ("yellow_avg_passengers_zero_filled", "avg_if_missing_treated_as_zero", T3),
    ],
    "q15": [
        ("license", "license", "text"),
        ("platform", "platform", "text"),
        ("fhvhv_trips", "trips", "int"),
        ("fhvhv_avg_base_fare", "avg_base_passenger_fare", T2),
        ("fhvhv_avg_tip", "avg_tip", T2),
        ("fhvhv_avg_driver_pay", "avg_driver_pay", T2),
        ("fhvhv_avg_tip_when_tipped", "avg_tip_when_tipped", T2),
    ],
    "q17": [
        ("finding", "finding", "text"),
        ("net_zone_location_id", "location_id", "int"),
        ("net_zone_name", "zone", "text"),
        ("fhvhv_net_trips", "net_trips", "int"),
    ],
    "q18": [
        ("fhvhv_dst_crossing_trips", "crossing_trips", "int"),
        ("fhvhv_dst_wall_hours", "wall_clock_hours", T1),
        ("fhvhv_dst_trip_time_hours", "trip_time_hours", T1),
        ("fhvhv_dst_overstated_hours", "overstated_hours", T1),
        ("fhvhv_dst_skipped_hour_pickups", "pickups_in_skipped_hour", "int"),
    ],
    "q19": [
        ("yellow_valid_trips", "valid_trips", "int"),
        ("yellow_total_miles", "total_miles", T1),
        ("yellow_total_hours", "total_hours", T1),
        ("yellow_avg_speed_mph", "weighted_speed_mph", T2),
        ("yellow_mean_trip_speed_mph", "mean_trip_speed_mph", T2),
    ],
}

# Our verdict for each question, and the reason in one line.
VERDICTS: dict[str, tuple[str, str]] = {
    q: ("SAID", "one request, rows and values match") for q in sorted(REQUESTS)
}
# Notes about how the engine answer was read (not arithmetic, only labels).
READING: dict[str, str] = {
    "q16": "engine totals row (is_total) is compared as the hand SQL's service='all' row",
    "q20": "engine totals row (is_total) is compared as the hand SQL's month='three complete months' row; months are dates written YYYY-MM",
}

# Columns that are keys rather than measures: a row is matched by these.
KEYS: dict[str, list[str]] = {
    "q01": ["month"],
    "q03": ["peak_hour"],
    "q04": ["payment_type"],
    "q05": ["payment_type"],
    "q06": ["location_id", "borough", "zone"],
    "q08": ["license", "platform"],
    "q10": ["license", "platform"],
    "q12": ["service"],
    "q13": ["license", "platform"],
    "q15": ["license", "platform"],
    "q16": ["service"],
    "q17": ["finding", "location_id", "zone"],
    "q20": ["month"],
}


def connect() -> duckdb.DuckDBPyConnection:
    TMP.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='2GB'; SET temp_directory=?", [TMP.as_posix()])
    con.execute("SET preserve_insertion_order=false")
    return con


def parquet_dir(data_dir: Path) -> Path:
    if (data_dir / "yellow_trips.parquet").is_file():
        return data_dir
    if (data_dir / "parquet" / "yellow_trips.parquet").is_file():
        return data_dir / "parquet"
    raise SystemExit(f"no yellow_trips.parquet under {data_dir} or {data_dir / 'parquet'}")


def load_views(con: duckdb.DuckDBPyConnection, parquet: Path) -> None:
    for table in ("yellow_trips", "green_trips", "fhvhv_trips", "taxi_zone"):
        path = (parquet / f"{table}.parquet").as_posix().replace("'", "''")
        con.execute(f"CREATE OR REPLACE VIEW {table} AS SELECT * FROM read_parquet('{path}')")


def load_hand_sql(path: Path, data_dir: str) -> str:
    return path.read_text(encoding="utf-8").replace("{data}", data_dir)


def compare_one(cols: list[str], hand_cols: list[str], spec: list[tuple], engine_row, hand_row) -> list[str]:
    problems = []
    for (engine_col, hand_col, kind), left, right in zip(spec, engine_row, hand_row):
        if left is None or right is None:
            if left is not right:
                problems.append(f"{hand_col}: engine {left!r} != hand {right!r}")
            continue
        if isinstance(kind, float):
            if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
                problems.append(f"{hand_col}: engine {left!r} != hand {right!r} (not numbers)")
            elif not math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=kind):
                problems.append(f"{hand_col}: engine {left!r} != hand {right!r} (tolerance {kind})")
        elif kind in ("int", "text", "bool"):
            if left != right:
                problems.append(f"{hand_col}: engine {left!r} != hand {right!r}")
        else:
            if left != right:
                problems.append(f"{hand_col}: engine {left!r} != hand {right!r}")
    return problems


def compare(qid: str, spec: list[tuple], engine_cols: list[str], engine_rows: list[tuple], hand_cols: list[str], hand_rows: list[tuple]) -> list[str]:
    problems: list[str] = []
    if len(engine_rows) != len(hand_rows):
        problems.append(f"rows: engine {len(engine_rows)} != hand {len(hand_rows)}")
    if list(engine_cols) != list(hand_cols):
        problems.append(f"columns: engine {engine_cols} != hand {hand_cols}")
    keys = KEYS.get(qid, [])
    key_idx = [hand_cols.index(k) for k in keys]
    if not keys:
        for i, (e_row, h_row) in enumerate(zip(engine_rows, hand_rows)):
            problems.extend(f"row {i + 1}: {p}" for p in compare_one(engine_cols, hand_cols, spec, e_row, h_row))
        return problems
    keyed_hand: dict[tuple, tuple] = {}
    for row in hand_rows:
        key = tuple(row[i] for i in key_idx)
        if key in keyed_hand:
            problems.append(f"hand has duplicate key {key}")
        keyed_hand[key] = row
    seen = set()
    for e_row in engine_rows:
        key = tuple(e_row[i] for i in key_idx)
        if key not in keyed_hand:
            problems.append(f"engine row key {key} not in hand")
            continue
        if key in seen:
            problems.append(f"engine has duplicate key {key}")
        seen.add(key)
        problems.extend(f"row {key}: {p}" for p in compare_one(engine_cols, hand_cols, spec, e_row, keyed_hand[key]))
    for key in keyed_hand:
        if key not in seen:
            problems.append(f"hand row key {key} missing from engine")
    return problems


def run_hand(con: duckdb.DuckDBPyConnection, qid: str, data_dir: str):
    sql = load_hand_sql(HAND / f"{qid}.sql", data_dir)
    started = time.perf_counter()
    cur = con.execute(sql)
    columns = [d[0].lower() for d in cur.description]
    rows = cur.fetchall()
    seconds = time.perf_counter() - started
    return columns, rows, seconds


def fmt(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_dir", help="directory with the parquet files (a parquet/ subfolder)")
    parser.add_argument("qids", nargs="*", help="question ids such as q01 or q16")
    args = parser.parse_args(argv)
    data_path = Path(args.data_dir).resolve()
    parquet = parquet_dir(data_path)
    data_dir = parquet.as_posix()
    qids = [q if q in REQUESTS else "q" + q.lstrip("q").zfill(2) for q in (args.qids or sorted(REQUESTS))]

    print(f"engine: {maratus.__file__}")
    con = connect()
    load_views(con, parquet)
    engine = Engine.from_file(str(MODEL), con=con)

    overall = True
    rows_out = []
    for qid in qids:
        if qid not in REQUESTS:
            print(f"{qid}: unknown question")
            overall = False
            continue
        request = REQUESTS[qid]
        started = time.perf_counter()
        result = engine.run(request)
        engine_seconds = time.perf_counter() - started
        engine_cols_raw = tuple(result.columns)
        engine_rows_raw = list(result.rows)
        hand_cols, hand_rows, hand_seconds = run_hand(con, qid, data_dir)
        if qid in ("q16", "q20"):
            engine_cols, engine_rows = adapt(qid, engine_cols_raw, engine_rows_raw)
            if qid == "q16":
                spec = [
                    ("service", "service", "text"),
                    ("trips_paying_fee", "trips_paying_fee", "int"),
                    ("negative_fee_rows", "negative_fee_rows", "int"),
                    ("net_fee_revenue", "net_fee_revenue", T2),
                    ("fee_per_paying_trip", "fee_per_paying_trip", T2),
                ]
            else:
                spec = [
                    ("month", "month", "text"),
                    ("total_trips", "total_trips", "int"),
                    ("fhvhv_trips", "fhvhv_trips", "int"),
                    ("fhvhv_share_pct", "fhvhv_share_pct", T2),
                ]
        else:
            engine_cols, engine_rows = adapt(qid, engine_cols_raw, engine_rows_raw)
            spec = ADAPTERS[qid]
        problems = compare(qid, spec, engine_cols, engine_rows, hand_cols, hand_rows)
        verdict, why = VERDICTS.get(qid, ("SAID", ""))
        if problems:
            if verdict in ("SAID", "CROOKED"):
                verdict = "WRONG"
            overall = False
        notes = result.notes if hasattr(result, "notes") else ()
        note_texts = [getattr(n, "text", n) for n in notes]
        print(f"\n=== {qid}  verdict: {verdict}  {'MATCH' if not problems else 'DIFFERENT'}")
        print(f"why: {why}")
        if qid in READING:
            print(f"reading: {READING[qid]}")
        print(f"request: {request}")
        print(f"engine: {len(engine_rows_raw)} row(s), {engine_seconds:.2f}s; hand: {len(hand_rows)} row(s), {hand_seconds:.2f}s")
        cols = [c for c in engine_cols]
        print("engine (as compared): " + " | ".join(cols))
        for row in engine_rows:
            print("  " + " | ".join(fmt(v) for v in row))
        print("hand: " + " | ".join(hand_cols))
        for row in hand_rows:
            print("  " + " | ".join(fmt(v) for v in row))
        if problems:
            print("differences:")
            for p in problems:
                print("  " + p)
        tolerances = [k for k in {s[2] for s in spec} if isinstance(k, float)]
        if tolerances:
            for tol in sorted(tolerances):
                print(f"tolerance {tol}: {TOL_REASON[tol]}")
        if note_texts:
            print("notes:")
            for text in note_texts:
                print("  " + str(text))
        else:
            print("notes: (none)")
        rows_out.append((qid, verdict, len(engine_rows), len(hand_rows), engine_seconds, hand_seconds))

    print("\n=== summary")
    print("qid  verdict  rows_engine  rows_hand  engine_s  hand_s")
    for qid, verdict, n_eng, n_hand, e_s, h_s in rows_out:
        print(f"{qid}  {verdict:8s} {n_eng:11d} {n_hand:10d} {e_s:9.2f} {h_s:7.2f}")
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
