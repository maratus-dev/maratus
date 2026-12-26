"""Funnels on ClickHouse: the portable SQL (the next time of each step by a window function, then lookups by time), the
engine's SQL (ClickHouse's own `windowFunnel` where it can) and `windowFunnel` written by hand, on REES46 (database
`rees46`, see load.py).

    python bench/rees46/funnel_window.py [runs] [--host 127.0.0.1] [--only TEXT]

Each request is answered the three ways, `runs` times each (5), in turns, so that all see the same load; the best and
the median time are shown with the rows and bytes ClickHouse read and its peak memory (system.query_log), which do not
depend on the load, and the answers are compared. `windowFunnel` can answer a funnel only when no key of the answer
comes from its start row (it gives each key its level, not the start that reached it): no `by`, here.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine
from maratus.dialect import ClickHouse

MODEL = Path(__file__).with_name("model.yaml")
JANUARY = ("2020-01-01", "2020-01-31")


def window_funnel(key: str, within_s: int, steps: list[str], period: tuple[str, str], as_of: str, hold: str | None = None) -> str:
    """The same funnel with windowFunnel: per key (and held value), the furthest step from a start in the period whose
    window ends by as_of; a key's level is its best over the held values."""
    first = (f"{steps[0]} AND toDate(event_time) BETWEEN '{period[0]}' AND '{period[1]}' "
             f"AND event_time + INTERVAL {within_s} SECOND <= toDateTime('{as_of}', 'UTC') + INTERVAL 1 DAY")
    conds = ", ".join([first, *steps[1:]])
    rows = (f"SELECT {key} AS k, windowFunnel({within_s})(event_time, {conds}) AS lvl FROM events "
            f"WHERE event_time >= toDateTime('{period[0]}', 'UTC') AND event_time < toDateTime('{as_of}', 'UTC') + INTERVAL 1 DAY "
            f"AND event_time < toDateTime('{period[1]}', 'UTC') + INTERVAL 1 DAY + INTERVAL {within_s} SECOND "
            f"AND {key} IS NOT NULL{f' AND {hold} IS NOT NULL' if hold else ''} GROUP BY {key}{f', {hold}' if hold else ''}")
    if hold:
        rows = f"SELECT k, max(lvl) AS lvl FROM ({rows}) GROUP BY k"
    counts = ", ".join(["countIf(lvl >= 1)", *(f"countIf(lvl >= {n})" for n in range(2, len(steps) + 1))])
    return f"SELECT {counts} FROM ({rows}) WHERE lvl >= 1"


STEPS = ["event_type = 'view'", "event_type = 'cart'", "event_type = 'purchase'"]
CASES = {   # name: (request, the same with windowFunnel)
    "users, January": ({"measures": ["purchase.viewed", "purchase.carted", "purchase.bought"], "period": list(JANUARY), "as_of": "2020-04-30"},
                       window_funnel("user_id", 86400, STEPS, JANUARY, "2020-04-30")),
    "sessions, January": ({"measures": ["session_purchase.viewed", "session_purchase.carted", "session_purchase.bought"], "period": list(JANUARY),
                           "as_of": "2020-04-30"}, window_funnel("user_session", 7200, STEPS, JANUARY, "2020-04-30")),
    "same product, January": ({"measures": ["product_purchase.viewed", "product_purchase.carted", "product_purchase.bought"],
                               "period": list(JANUARY), "as_of": "2020-04-30"},
                              window_funnel("user_id", 86400, STEPS, JANUARY, "2020-04-30", hold="product_id")),
}


class Portable(ClickHouse):
    """ClickHouse without windowFunnel: the window functions every database runs."""
    window_funnel = False


def run(client, sql: str) -> tuple[float, list, str]:
    qid = str(uuid.uuid4())
    t = time.perf_counter()
    rows = client.query(sql, settings={"query_id": qid}).result_rows
    return time.perf_counter() - t, [tuple(r) for r in rows], qid


def stats(client, qids: list[str]) -> str:
    client.command("SYSTEM FLUSH LOGS")
    got = client.query("SELECT max(read_rows), max(read_bytes), max(memory_usage) FROM system.query_log "
                       f"WHERE type = 'QueryFinish' AND query_id IN ({', '.join(repr(q) for q in qids)})").result_rows[0]
    return f"read {got[0] / 1e6:.1f}M rows, {got[1] / 2**30:.2f} GiB, peak memory {got[2] / 2**30:.2f} GiB"


def main() -> None:
    import clickhouse_connect
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", type=int, nargs="?", default=5)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--only")
    a = ap.parse_args()
    client = clickhouse_connect.get_client(host=a.host, port=8123, database="rees46", send_receive_timeout=3600)
    engine, portable = Engine.from_file(MODEL, dialect="clickhouse"), Engine.from_file(MODEL, dialect=Portable())
    for name, (request, by_hand) in CASES.items():
        if a.only and a.only not in name:
            continue
        sqls = {"portable": portable.compile(request).sql, "engine": engine.compile(request).sql, "by hand": by_hand}
        times: dict[str, list[float]] = {k: [] for k in sqls}
        qids: dict[str, list[str]] = {k: [] for k in sqls}
        answers: dict[str, list] = {}
        for _ in range(a.runs):
            for k, sql in sqls.items():
                s, rows, qid = run(client, sql)
                times[k].append(s)
                qids[k].append(qid)
                answers[k] = rows
        same = all(a == answers["by hand"] for a in answers.values())
        print(f"{name}: {'equal' if same else 'DIFFERENT'} {answers['by hand']}" + ("" if same else f" ({answers})"))
        for k in sqls:
            print(f"  {k:<13} best {min(times[k]):6.2f} s, median {statistics.median(times[k]):6.2f} s; {stats(client, qids[k])}", flush=True)


if __name__ == "__main__":
    main()
