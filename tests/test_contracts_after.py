"""The contracts after the first version (docs/design/contracts.md, "After the contracts"): late rows told by a fact's
`loaded_at`, a fact's freshness, a table's `orphans`, and volumes judged against thresholds learnt from the previous
reports. Each on the shop's data changed on purpose, its numbers counted by hand on the raw tables; the method of the
volumes on generated data, its false alarms counted."""
from __future__ import annotations

import datetime as dt
import json
import math
import random
import statistics

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, TABLES, Backend

from maratus import Engine, ModelError, build
from maratus.contracts.loads import THRESHOLD, Band, band

UTC = dt.UTC
LATE_DAY, GONE_DAY = dt.date(2026, 3, 10), dt.date(2026, 3, 11)
FIRST_RUN = dt.datetime(2026, 7, 1, 3, 0, tzinfo=UTC)          # the last run, as of 30 June; the rows were all loaded by then
SECOND_RUN = dt.datetime(2026, 7, 2, 3, 0, tzinfo=UTC)
AS_OF = {"as_of": "2026-06-30"}
# every order loaded at 06:00 UTC the day after its date
LOADED = "ALTER TABLE orders ADD COLUMN loaded_at TIMESTAMP; UPDATE orders SET loaded_at = CAST(order_date AS TIMESTAMP) + INTERVAL 30 HOUR;"
# after the first run: two orders of 10 March come late, one order of 11 March is deleted
LATE = f"""
INSERT INTO orders VALUES (900001, 247, 6, DATE '{LATE_DAY}', 77.7, 'completed', NULL, 'USD', NULL, TIMESTAMP '2026-07-01 10:00:00');
INSERT INTO orders VALUES (900002, 12, 2, DATE '{LATE_DAY}', 22.3, 'completed', NULL, 'USD', NULL, TIMESTAMP '2026-07-01 11:30:00');
DELETE FROM orders WHERE order_id = (SELECT min(order_id) FROM orders WHERE order_date = DATE '{GONE_DAY}');
"""


def model(**changes):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["loaded_at"] = "loaded_at"
    for path, value in changes.items():
        where = raw
        *head, last = path.split(".")
        for k in head:
            where = where.setdefault(k, {})
        where[last] = value
    return build(raw)


def _engine(backend, c, m):
    if backend.other is None:
        return Engine(m, con=c), c
    for t in TABLES:
        c.execute(f"CREATE OR REPLACE TABLE ca_{t} AS SELECT * FROM {t}")
    tables = Backend(backend.name, c, backend.other).load(TABLES, prefix="ca_")
    return Engine(m, tables=tables, dialect=backend.name), getattr(backend.other, "con", None) or backend.other.client


def _one(report, name):
    found = [c for c in report.results if c.name == name]
    assert len(found) == 1, [c.name for c in report.results]
    return found[0]


@pytest.fixture(scope="module")
def late(backend):
    """(raw duckdb after the late rows, the first run's report, the second run's report)."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(LOADED)
    engine, db = _engine(backend, c, model())
    first = engine.contracts(db, AS_OF, only=["reported days of orders"], measures=["revenue", "orders"], now=FIRST_RUN)
    c.execute(LATE)
    engine, db = _engine(backend, c, model())
    second = engine.contracts(db, AS_OF, json.loads(first.json()), only=["reported days of orders"], measures=["revenue", "orders"], now=SECOND_RUN)
    yield c, first, second
    c.close()


def test_late_rows_are_told_from_the_rows_loaded_after_the_last_run(late):
    c, first, second = late
    assert _one(first, "reported days of orders unchanged").status == "skipped"
    r = _one(second, "reported days of orders unchanged")
    assert r.status == "fail", str(second)
    assert r.numbers["rows loaded after the last run"] == 2 and r.numbers["days changed"] == 2
    assert r.diagnosis[0] == f"{LATE_DAY}: 2 rows were loaded after the last run (2026-07-01 03:00 UTC): late data", r.diagnosis
    assert r.diagnosis[1].startswith(f"{GONE_DAY}: 1 row fewer than at the last run") and r.diagnosis[1].endswith(
        "no row of it was loaded after the last run (2026-07-01 03:00 UTC)"), r.diagnosis
    day_sum, day_count = c.execute(f"SELECT sum(amount), count(*) FROM orders WHERE order_date = DATE '{LATE_DAY}'").fetchone()
    cells = {(x.measure, x.keys["day"]): x for x in r.cells}
    rev = cells["revenue", LATE_DAY]
    assert math.isclose(rev.value, day_sum) and math.isclose(rev.part, 100.0) and math.isclose(rev.expected, day_sum - 100.0)
    assert rev.rows == 2 and rev.cause == "changed since the last run; 100 of it in the rows loaded after it", rev.cause
    assert (cells["orders", LATE_DAY].value, cells["orders", LATE_DAY].part, cells["orders", LATE_DAY].rows) == (day_count, 2, 2)
    assert sorted((x["customer_id"], x["revenue"]) for x in rev.behind) == [(12, 22.3), (247, 77.7)]   # the late rows, not the day's first
    assert (cells["orders", GONE_DAY].part, cells["orders", GONE_DAY].rows) == (-1, 0)
    assert cells["revenue", GONE_DAY].rows == 0 and len(cells["revenue", GONE_DAY].behind) == 5      # none came late: the day's first rows


def test_without_loaded_at_the_changed_day_says_what_it_did_before(backend):
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(LOADED)
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    engine, db = _engine(backend, c, build(raw))
    first = engine.contracts(db, AS_OF, only=["reported days of orders"], measures=["orders"], now=FIRST_RUN)
    c.execute(LATE)
    engine, db = _engine(backend, c, build(raw))
    r = _one(engine.contracts(db, AS_OF, json.loads(first.json()), only=["reported days of orders"], measures=["orders"], now=SECOND_RUN),
             "reported days of orders unchanged")
    assert r.diagnosis[0] == f"{LATE_DAY}: 2 rows more than at the last run (as of 2026-06-30): late data"
    assert "rows loaded after the last run" not in r.numbers


@pytest.mark.parametrize(("hours", "status", "ago"), [(6, "pass", ""), (20, "warn", "20.0 hours"), (60, "fail", "2.5 days")])
def test_freshness_reads_the_latest_load_time_against_the_model_s_limits(backend, hours, status, ago):
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(LOADED)
    m = model(**{"facts.orders.freshness": {"warn_after": {"count": 12, "period": "hour"}, "error_after": {"count": 2, "period": "day"}}})
    engine, db = _engine(backend, c, m)
    latest = c.execute("SELECT max(loaded_at) FROM orders").fetchone()[0].replace(tzinfo=UTC)
    r = _one(engine.contracts(db, AS_OF, only=["are fresh"], now=latest + dt.timedelta(hours=hours)), "rows of orders are fresh")
    assert r.status == status, str(r)
    assert r.numbers == {"latest": latest.isoformat(), "warn after": 12.0, "error after": 48.0, "age hours": float(hours)}
    if status != "pass":
        limit = "error_after (2.0 days)" if status == "fail" else "warn_after (12.0 hours)"
        assert r.diagnosis == (f"orders: the latest loaded_at was {ago} ago ({latest:%Y-%m-%d %H:%M} UTC), past {limit}: the load is late or stopped",)


def test_freshness_without_loaded_at_counts_from_the_end_of_the_last_day(backend):
    c = duckdb.connect()
    c.execute(DATA)
    m = model(**{"facts.spend.freshness": {"error_after": {"count": 1, "period": "day"}}})
    engine, db = _engine(backend, c, m)
    last = c.execute("SELECT max(day) FROM ad_spend").fetchone()[0]
    end = dt.datetime.combine(last + dt.timedelta(days=1), dt.time(), UTC)       # the model's zone is UTC
    fresh = _one(engine.contracts(db, AS_OF, only=["are fresh"], now=end + dt.timedelta(hours=23), today=last + dt.timedelta(days=1)),
                 "rows of spend are fresh")
    stale = _one(engine.contracts(db, AS_OF, only=["are fresh"], now=end + dt.timedelta(hours=25), today=last + dt.timedelta(days=2)),
                 "rows of spend are fresh")
    assert (fresh.status, stale.status) == ("pass", "fail")
    assert stale.numbers == {"latest": end.isoformat(), "error after": 24.0, "age hours": 25.0}
    assert stale.diagnosis[0].startswith(f"spend: the end of the last day with rows ({last}) was 25.0 hours ago")


@pytest.mark.parametrize(("said", "status"), [(None, "warn"), ("fail", "fail"), ("accept", "pass")])
def test_the_orphans_of_a_table_warn_fail_or_pass_as_the_model_says(backend, said, status):
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("UPDATE ad_spend SET campaign_id = 99 WHERE campaign_id = 3 AND day <= DATE '2026-01-03'")
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    if said:
        raw["tables"]["campaigns"]["orphans"] = said
    engine, db = _engine(backend, c, build(raw))
    r = _one(engine.contracts(db, AS_OF, only=["rows of spend find campaigns"]), "rows of spend find campaigns")
    n = c.execute("SELECT count(*) FROM ad_spend WHERE campaign_id NOT IN (SELECT campaign_id FROM campaigns)").fetchone()[0]
    assert r.status == status and r.numbers["without a row"] == n == 3, str(r)
    assert ("the model accepts them (campaigns's orphans: accept)" in r.notes) == (said == "accept")
    assert r.diagnosis[0].endswith(" (the model says they must not happen: campaigns's orphans: fail)") == (said == "fail")


def test_a_model_key_of_the_contracts_is_checked_when_the_model_is_loaded():
    with pytest.raises(ModelError, match="orphans is warn"):
        model(**{"tables.campaigns.orphans": "error"})
    with pytest.raises(ModelError, match="warn_after .* must be shorter than error_after"):
        model(**{"facts.orders.freshness": {"warn_after": {"count": 2, "period": "day"}, "error_after": {"count": 1, "period": "day"}}})
    with pytest.raises(ModelError, match=r"period: minute \| hour \| day"):
        model(**{"facts.orders.freshness": {"warn_after": {"count": 2, "period": "week"}}})
    with pytest.raises(ModelError, match="unknown key 'error'"):
        model(**{"facts.orders.freshness": {"error": {"count": 2, "period": "day"}}})


# ---- volumes against thresholds learnt from the previous reports


def by_hand(counts: dict[dt.date, int], day: dt.date, rows: int) -> tuple[float, float, float] | None:
    """The band written out from its definition (docs/design/contracts.md): level, spread, score."""
    window = [day - dt.timedelta(days=k) for k in range(1, 57)]
    known = {d: counts[d] for d in window if d in counts}
    same = [v for d, v in known.items() if (day - d).days % 7 == 0]
    if len(same) < 4:
        return None
    res = []
    for d, v in known.items():
        rest = sorted(known[e] for e in known if e != d and (d - e).days % 7 == 0)
        if len(rest) >= 2:
            mid = len(rest) // 2
            res.append(v - (rest[mid] if len(rest) % 2 else (rest[mid - 1] + rest[mid]) / 2))
    centre = statistics.median(res)
    spread = 1.4826 * statistics.median([abs(r - centre) for r in res])
    level = statistics.median(same)
    return level, spread, (rows - level) / spread


@pytest.fixture(scope="module")
def volumes(backend):
    """(the raw counts per day, the report of 8 April with 14 weeks of history, the runs of 9 April clean and with no rows)."""
    c = duckdb.connect()
    c.execute(DATA)
    m = model()
    engine, db = _engine(backend, c, m)
    history = engine.contracts(db, {"period": ["2026-01-01", "2026-04-08"], "as_of": "2026-04-08"}, only=["volume of orders"], now=FIRST_RUN)
    previous = json.loads(history.json())
    clean = engine.contracts(db, {"period": ["2026-04-01", "2026-04-09"], "as_of": "2026-04-09"}, previous, only=["volume of orders"], now=SECOND_RUN)
    counts = {d: n for d, n in c.execute("SELECT order_date, count(*) FROM orders GROUP BY 1").fetchall()}
    c.execute("DELETE FROM orders WHERE order_date = DATE '2026-04-09'")
    engine, db = _engine(backend, c, m)
    gone = engine.contracts(db, {"period": ["2026-04-01", "2026-04-09"], "as_of": "2026-04-09"}, previous, only=["volume of orders"], now=SECOND_RUN)
    yield counts, history, clean, gone
    c.close()


def test_a_day_s_volume_is_judged_against_the_band_its_weekday_learnt(volumes):
    counts, history, clean, gone = volumes
    first = _one(history, "volume of orders as learnt")
    assert first.status == "skipped" and first.notes == ("no previous report: no history to learn from",)
    day = dt.date(2026, 4, 9)
    level, spread, score = by_hand({d: n for d, n in counts.items() if d < day}, day, counts[day])
    r = _one(clean, "volume of orders as learnt")
    assert r.numbers == {"history days": 98, "days judged": 1, "unusual": int(abs(score) > THRESHOLD)}
    assert r.status == ("warn" if abs(score) > THRESHOLD else "pass"), (score, str(r))
    g = _one(gone, "volume of orders as learnt")
    zero = (0 - level) / spread
    assert g.status == "warn" and abs(zero) > THRESHOLD
    assert [dict(x) for x in g.rows] == [{"day": day, "rows": 0, "expected": round(level, 1), "low": round(level - 3.5 * spread, 1),
                                          "high": round(level + 3.5 * spread, 1), "score": round(zero, 2)}]
    assert g.diagnosis[0].startswith(f"{day}: 0 rows of orders, where the 8 Thursdays before had about {level:,.0f}")
    assert g.diagnosis[0].endswith("no rows at all: a load that did not run?")


def test_the_volume_s_history_is_every_previous_report_the_newest_wins():
    from maratus.contracts.loads import history
    old = {"reported": {"orders": {"first": "2026-01-01", "last": "2026-01-05", "days": {"2026-01-01": {"rows": 3}, "2026-01-04": {"rows": 9}}}}}
    new = {"reported": {"orders": {"first": "2026-01-04", "last": "2026-01-06", "days": {"2026-01-04": {"rows": 7}}}}}
    assert history([old, new], "orders") == {dt.date(2026, 1, 1): 3, dt.date(2026, 1, 2): 0, dt.date(2026, 1, 3): 0, dt.date(2026, 1, 4): 7,
                                              dt.date(2026, 1, 5): 0, dt.date(2026, 1, 6): 0}


def _poisson(rnd: random.Random, lam: float) -> int:
    if lam > 50:
        return max(0, round(rnd.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= limit:
            return k
        k += 1


def _alarms(rnd: random.Random, lam: float, weekends: float, change: float, trials: int) -> float:
    start = dt.date(2026, 1, 5)
    out = 0
    for t in range(trials):
        day = start + dt.timedelta(days=56 + t % 7)
        counts = {day - dt.timedelta(days=k): _poisson(rnd, lam * (weekends if (day - dt.timedelta(days=k)).weekday() >= 5 else 1)) for k in range(1, 57)}
        rows = round(_poisson(rnd, lam * (weekends if day.weekday() >= 5 else 1)) * (1 + change))
        got = band(counts, day, rows)
        out += isinstance(got, Band) and got.unusual
    return out / trials


def test_the_volume_threshold_s_false_alarms_and_catches_on_generated_data():
    """The table of docs/design/contracts.md, smaller: a day of the history's own distribution is flagged rarely, with or
    without a weekly pattern (a weekend is the level of a weekend, not an anomaly); a day without its load always."""
    rnd = random.Random(20261215)
    assert _alarms(rnd, 200, 1.0, 0.0, 3000) < 0.01
    assert _alarms(rnd, 200, 0.6, 0.0, 3000) < 0.01           # a score against all days alike flags every weekend here
    assert _alarms(rnd, 200, 0.6, -1.0, 300) == 1.0
    assert _alarms(rnd, 200, 1.0, -0.5, 300) > 0.95
    assert _alarms(rnd, 5000, 1.0, -0.3, 300) == 1.0
    assert band({}, dt.date(2026, 3, 1), 5) == "0 weeks of history before 2026-03-01 (at least 4)"
