"""Run the engine's requests for the support field and compare them with hand SQL.

Usage:
    python check.py DATA_DIR [qNN ...]

DATA_DIR is the directory containing incident_event_log.parquet (read-only).
With no qNN arguments all q01..q20 are run in order.
"""
import json
import os
import sys
import time
from datetime import date, datetime
from pathlib import Path

import duckdb

from maratus import Engine

HERE = Path(__file__).resolve().parent
HAND = HERE / "hand"
MODEL = HERE / "model.yaml"
TMP = HERE.parent.parent / ".slot" / "tmp"

APR15 = ["2016-04-15", "2016-04-15"]
APR = ["2016-04-01", "2016-04-30"]
WEEK = ["2016-04-11", "2016-04-17"]

# One request per question: the answer is the engine's rows, no Python arithmetic around them.
SLA = ["incidents", "missed_sla", "miss_share"]
REQUESTS = {
    "q01": {"measures": ["incidents"], "by": ["day"], "period": WEEK},
    "q02": {"measures": ["resolutions", "incidents_resolved"], "by": ["day"], "period": WEEK},
    "q03": {"measures": ["incidents"], "by": ["priority"], "period": APR15, "fill": ["priority"]},
    "q04": {
        "measures": ["incidents"],
        "by": ["opening_group"],
        "period": APR15,
        "filters": {"opening_group": {"not": ["?"]}},
        "sort": [["incidents", "desc"], ["opening_group", "asc"]],
        "limit": 10,
    },
    "q05": {"measures": SLA, "period": APR15},
    "q06": {
        "measures": ["handovers"],
        "by": ["from_group", "to_group"],
        "period": APR,
        "filters": {"from_group": {"not": ["?"]}, "to_group": {"not": ["?"]}},
        "sort": [["handovers", "desc"], ["from_group", "asc"], ["to_group", "asc"]],
        "limit": 10,
    },
    "q07": {"measures": SLA, "by": ["priority"], "period": APR, "totals": True},
    "q08": {
        "measures": ["resolved", "median_days_to_close", "mean_days_to_close", "before_5", "in_5_to_6", "after_6"],
        "formulas": {
            "before_5": "closed_before_5_days / resolved",
            "in_5_to_6": "closed_in_5_to_6_days / resolved",
            "after_6": "closed_after_6_days / resolved",
        },
        "period": APR,
    },
    "q09": {"measures": SLA, "by": ["reassignments"], "period": APR},
    "q10": {"measures": ["resolved", "reopened", "reopen_share", "max_reopens"], "period": APR},
    "q11": {
        "measures": ["incidents_in_state", "share_in_state"],
        "by": ["state"],
        "filters": {"opened_on": {"between": APR}, "state": {"starts_with": "Awaiting "}},
        "totals": True,
    },
    "q12": {
        "measures": SLA,
        "by": ["category"],
        "period": APR,
        "sort": [["incidents", "desc"], ["category", "asc"]],
        "limit": 10,
    },
    "q13": {"measures": ["incidents", "resolved", "closed"], "by": ["month"], "period": ["2016-03-01", "2016-05-31"]},
    "q14": {
        "measures": ["changed_priority"],
        "by": ["priority", "final_priority"],
        "period": APR,
        "having": {"changed_priority": {"gt": 0}},
        "sort": [["changed_priority", "desc"], ["priority", "asc"], ["final_priority", "asc"]],
    },
    "q15": {"measures": SLA, "by": ["hours"], "period": APR},
    "q16": {
        "measures": ["incidents"],
        "by": ["current_state"],
        "as_of": "2016-04-15",
        "filters": {"current_state": {"not": ["Closed"]}},
        "sort": [["incidents", "desc"], ["current_state", "asc"]],
    },
    "q17": {
        "measures": ["with_resolution", "median_hours_to_resolve", "mean_hours_to_resolve"],
        "by": ["priority"],
        "period": APR,
    },
    "q18": {
        "measures": ["incidents", "waited", "median_hours_waiting", "mean_hours_waiting"],
        "by": ["priority"],
        "period": APR,
    },
    "q19": {
        "measures": SLA,
        "by": ["resolving_group"],
        "period": APR,
        "filters": {"resolving_group": {"not": ["?"]}},
        "having": {"incidents": {"between": [50, None]}},
        "sort": [["miss_share", "desc"], ["incidents", "desc"], ["resolving_group", "asc"]],
        "limit": 10,
    },
    "q20": {
        "measures": ["incidents", "picked_up", "never_picked_up", "median_minutes_to_pickup"],
        "by": ["priority"],
        "period": APR,
    },
}

VERDICTS = dict.fromkeys(REQUESTS, "SAID")

KEYS = {
    "q01": ["day"],
    "q02": ["day"],
    "q03": ["priority"],
    "q04": ["assignment_group"],
    "q05": [],
    "q06": ["from_group", "to_group"],
    "q07": ["priority"],
    "q08": [],
    "q09": ["reassignments"],
    "q10": [],
    "q11": ["state"],
    "q12": ["category"],
    "q13": ["month"],
    "q14": ["priority_at_opening", "priority_final"],
    "q15": ["hours"],
    "q16": ["state"],
    "q17": ["priority"],
    "q18": ["priority"],
    "q19": ["resolving_group"],
    "q20": ["priority"],
}

# The hand SQL rounds shares to 4 decimals, durations to 2 decimals and minutes to 1;
# the engine keeps full precision, so values are equal within the hand's rounding unit.
TOLERANCES = {
    "miss_share": 5e-5,
    "reopen_share": 5e-5,
    "share_of_opened": 5e-5,
    "share_lt_5d": 5e-5,
    "share_5_to_6d": 5e-5,
    "share_gt_6d": 5e-5,
    "median_days": 5e-3,
    "mean_days": 5e-3,
    "median_hours": 5e-3,
    "mean_hours": 5e-3,
    "median_waiting_hours": 5e-3,
    "mean_waiting_hours": 5e-3,
    "median_minutes_to_pickup": 5e-2,
    "median_hours_per_waiting_incident": 5e-3,
    "mean_hours_per_waiting_incident": 5e-3,
}

def open_db(data_dir, tmp_dir):
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp_dir.as_posix()}'")
    data = Path(data_dir).as_posix().rstrip("/")
    con.execute(f"CREATE VIEW incident_event_log AS SELECT * FROM read_parquet('{data}/incident_event_log.parquet')")
    return con


def norm(value):
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return value


def key_of(values, n):
    return tuple(norm(v) for v in values[:n])


def same_value(hand_value, engine_value, column, tolerance):
    if hand_value is None or engine_value is None:
        return hand_value is None and engine_value is None
    h = norm(hand_value)
    e = norm(engine_value)
    if isinstance(hand_value, str) and isinstance(engine_value, (date, datetime)):
        # hand q13 prints 'YYYY-MM' for the month of a date key
        if len(hand_value) == 7 and e.startswith(hand_value):
            return True
        return bool(len(hand_value) == 10 and e.startswith(hand_value))
    if tolerance is not None and isinstance(hand_value, (int, float)) and isinstance(engine_value, (int, float)):
        return abs(float(hand_value) - float(engine_value)) <= tolerance
    if isinstance(hand_value, float) or isinstance(engine_value, float):
        return float(hand_value) == float(engine_value)
    return h == e


def compare(hand_cols, hand_rows, engine_cols, engine_rows, qname, labels):
    nkeys = len(KEYS[qname])
    # Drop the engine's flag columns (is_total and friends), remembering the total row.
    flag_idx = [i for i, c in enumerate(engine_cols) if c.startswith("is_")]
    keep = [i for i in range(len(engine_cols)) if i not in flag_idx]
    norm_engine = []
    for row in engine_rows:
        vals = [labels.get(engine_cols[i], {}).get(row[i], row[i]) for i in keep]  # a bin is read by its label
        total = any(row[i] for i in flag_idx) if flag_idx else False
        label = None
        if total and qname == "q07":
            label = ("All",)
        elif total and qname == "q11":
            label = ("Any awaiting state",)
        if label is not None:
            vals[0] = label[0]
        if qname == "q13":
            vals[0] = norm(vals[0])[:7]  # hand prints the month as YYYY-MM
        norm_engine.append(vals)

    problems = []
    if len(hand_cols) != len(keep):
        problems.append(f"column count: hand {len(hand_cols)} vs engine {len(keep)} ({engine_cols})")

    hand_by_key = {}
    for row in hand_rows:
        k = key_of(row, nkeys) if nkeys else ()
        hand_by_key[k] = row
    engine_by_key = {}
    for row in norm_engine:
        k = key_of(row, nkeys) if nkeys else ()
        if k in engine_by_key:
            problems.append(f"duplicate engine key {k}")
        engine_by_key[k] = row

    missing = [k for k in hand_by_key if k not in engine_by_key]
    extra = [k for k in engine_by_key if k not in hand_by_key]
    if missing:
        problems.append(f"missing engine rows: {missing}")
    if extra:
        problems.append(f"unexpected engine rows: {extra}")

    compared = 0
    tol_used = set()
    for k, hrow in hand_by_key.items():
        erow = engine_by_key.get(k)
        if erow is None:
            continue
        compared += 1
        for i, (hv, ev) in enumerate(zip(hrow, erow)):
            col = hand_cols[i] if i < len(hand_cols) else f"col{i}"
            tol = TOLERANCES.get(col)
            if not same_value(hv, ev, col, tol):
                problems.append(f"row {k} col {col}: hand={hv!r} engine={ev!r}")
            elif tol is not None and not isinstance(hv, int):
                tol_used.add(f"{col} (tolerance {tol:g}, {hv!r} vs {ev!r})")

    order_diff = False
    if nkeys and not missing and not extra:
        hand_order = [key_of(r, nkeys) for r in hand_rows]
        engine_order = [key_of(r, nkeys) for r in norm_engine]
        order_diff = hand_order != engine_order

    return {
        "compared": compared,
        "hand_rows": len(hand_rows),
        "engine_rows": len(engine_rows),
        "problems": problems,
        "tol_used": sorted(tol_used),
        "order_diff": order_diff,
    }


def main(argv):
    if len(argv) < 2:
        print("usage: check.py DATA_DIR [qNN ...]", file=sys.stderr)
        return 2
    data_dir = argv[1]
    names = argv[2:] if len(argv) > 2 else [f"q{i:02d}" for i in range(1, 21)]
    con = open_db(data_dir, Path(os.environ.get("SUPPORT_TMP", TMP)))
    try:
        engine = Engine.from_file(MODEL, con=con)
    except Exception as exc:  # noqa: BLE001 - report any load error and stop
        print(f"model load failed: {exc}", file=sys.stderr)
        return 1
    failed = False
    summary = []
    for name in names:
        stem = name.removesuffix(".sql")
        qname = stem.lower()
        if qname not in REQUESTS:
            print(f"{stem}: unknown question", file=sys.stderr)
            failed = True
            continue
        request = REQUESTS[qname]
        hand_path = HAND / f"{qname}.sql"
        hand_sql = hand_path.read_text(encoding="utf-8").replace(
            "{data}", Path(data_dir).as_posix().rstrip("/")
        )
        started = time.perf_counter()
        cur = con.execute(hand_sql)
        hand_cols = [d[0] for d in cur.description]
        hand_rows = cur.fetchall()
        hand_seconds = time.perf_counter() - started

        started = time.perf_counter()
        error = None
        engine_rows = []
        engine_cols = []
        notes = []
        labels = {}
        try:
            res = engine.run(request)
            engine_rows = res.rows
            engine_cols = list(res.columns)
            notes = list(res.notes)
            labels = {c: dict(pairs) for c, pairs in (res.labels or {}).items()}
        except Exception as exc:  # noqa: BLE001 - report and keep going
            error = f"{type(exc).__name__}: {exc}"
        engine_seconds = time.perf_counter() - started

        verdict = VERDICTS[qname]
        print(f"=== {qname}  {verdict}  "
              f"engine={engine_seconds:.3f}s  hand={hand_seconds:.3f}s")
        print("request:", json.dumps(request, separators=(",", ":")))
        if error:
            print("ENGINE ERROR:", error)
            failed = True
            summary.append((qname, verdict, engine_seconds, hand_seconds, 0, len(hand_rows), "ERROR"))
            continue
        result = compare(hand_cols, hand_rows, engine_cols, engine_rows, qname, labels)
        if result["problems"]:
            status = "MISMATCH"
        elif result["order_diff"]:
            status = "MATCH (row order differs)"
        else:
            status = "MATCH"
        print(f"rows compared={result['compared']} (hand {result['hand_rows']}, engine {result['engine_rows']}) -> {status}")
        if result["tol_used"]:
            print("within tolerance:", "; ".join(result["tol_used"]))
        for problem in result["problems"]:
            print("  DIFF:", problem)
        if result["order_diff"]:
            print("  NOTE: same keyed rows and values, row order differs")
        if notes:
            for note in notes:
                print("  note:", note)
        else:
            print("  notes: none")
        if result["problems"]:
            failed = True
        summary.append(
            (
                qname,
                verdict,
                engine_seconds,
                hand_seconds,
                result["compared"],
                result["hand_rows"],
                status,
            )
        )
        print()

    print("=== summary ===")
    print("question  verdict    engine_s  hand_s  rows_cmp/hand  status")
    for qname, verdict, es, hs, compared, handn, status in summary:
        print(f"{qname:<8}  {verdict:<9}  {es:>8.3f}  {hs:>6.3f}  {compared:>6}/{handn:<4}  {status}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
