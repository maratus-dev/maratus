"""A standard deviation in a rollup: kept as (n, mean, M2), merged by Chan, Golub and LeVeque's formula, empty with
fewer than two values, and read only where it gives the rows' numbers."""
from __future__ import annotations

import copy
import datetime as dt
import statistics

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, known

from maratus import Engine, build, compile_query, rollup_sql
from maratus.dialect import DIALECTS

BUILT = "2026-06-30"
AS_OF = "2026-03-20"
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["measures"].update({
    "spread_paid": {"fact": "orders", "agg": "stddev", "expr": "amount", "where": "status = 'completed'"},
    "spread_tip": {"fact": "orders", "agg": "stddev", "expr": "tip"},
})
RAW["rollups"] = {
    "spread_day": {"measures": ["revenue", "order_spread", "spread_paid", "spread_tip"], "dimensions": ["channel", "country", "status"]},
    "spread_month": {"measures": ["revenue", "order_spread", "spread_tip"], "dimensions": ["channel"], "grain": "month"},
}
ROLLED = build(RAW)
BUILT_ALL = {name: BUILT for name in ROLLED.rollups}


@pytest.fixture(scope="module")
def db():
    c = duckdb.connect()
    c.execute(DATA)
    for name in ROLLED.rollups:
        c.execute(f"CREATE TABLE {name} AS {rollup_sql(ROLLED, name, BUILT)}")
    yield c
    c.close()


def _close(a, b, tol=1e-9) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return a == pytest.approx(b, rel=tol, abs=tol)
    return a == b


def _same(got, want, tol=1e-9) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w)
        assert all(_close(a, b, tol) for a, b in zip(g, w)), (g, w)


def test_a_standard_deviation_is_a_count_a_mean_and_m2(db):
    """The rollup holds n, the mean (under the measure's name) and M2, not the sum of raw squares: its M2 of
    1e9 + small noise stays exact where the sum of squares loses every digit."""
    big = duckdb.connect()
    try:
        big.execute("""CREATE TABLE big (id INTEGER, day DATE, grp VARCHAR, x DOUBLE, tip DOUBLE)""")
        values = {
            (dt.date(2026, 1, 2), "a"): [1e9 + 1.0, 1e9 + 2.5, 1e9 + 0.25],
            (dt.date(2026, 1, 2), "b"): [1e9 + 0.1],
            (dt.date(2026, 1, 3), "a"): [1e9 - 1.0, 1e9 + 0.5],
            (dt.date(2026, 1, 3), "b"): [1e9 + 0.1, 1e9 + 0.2, 1e9 + 0.3],
            (dt.date(2026, 2, 4), "a"): [1e9 + 7.0, 1e9 + 8.0, 1e9 + 9.0, 1e9 + 10.0],
        }
        rows = []
        k = 0
        for (day, grp), xs in values.items():
            for x in xs:
                k += 1
                rows.append((k, day, grp, x, None))
        rows.append((k + 1, dt.date(2026, 2, 5), "c", None, None))      # empty group: x and tip are null
        big.executemany("INSERT INTO big VALUES (?, ?, ?, ?, ?)", rows)
        raw = {
            "name": "big", "tables": {"big": {"key": "id"}},
            "facts": {"vals": {"table": "big", "date": "day"}},
            "dimensions": {"grp": {"table": "big", "expr": "grp"}},
            "measures": {"spread": {"fact": "vals", "agg": "stddev", "expr": "x"},
                         "spread_tip": {"fact": "vals", "agg": "stddev", "expr": "tip"},
                         "total": {"fact": "vals", "agg": "sum", "expr": "x"}},
            "rollups": {"big_day": {"measures": ["spread", "spread_tip", "total"], "dimensions": ["grp"]},
                        "big_month": {"measures": ["spread", "spread_tip"], "dimensions": ["grp"], "grain": "month"}},
        }
        model = build(raw)
        built = {n: BUILT for n in model.rollups}
        for name in model.rollups:
            big.execute(f"CREATE TABLE {name} AS {rollup_sql(model, name, BUILT)}")
        engine = Engine(model, con=big, rollups=built)
        query = {"measures": ["spread"], "by": ["month", "grp"], "as_of": BUILT, "fill": False}
        got = {(r[0], r[1]): r[2] for r in engine.run(query).rows}
        # the reference by plain Python: no code of the engine, on the raw rows inserted above
        want = {}
        for (day, grp), xs in values.items():
            want.setdefault((day.replace(day=1), grp), []).extend(xs)
        for key, xs in want.items():
            want[key] = statistics.stdev(xs) if len(xs) > 1 else None
        for key, value in want.items():
            if value is None:
                assert got[key] is None
            else:
                assert got[key] == pytest.approx(value, rel=1e-5, abs=0), (key, got[key], value)
        # every group across days was merged: a wrong sum of squares is far off on the 1e9 + noise values
        naive = big.execute("""WITH g AS (SELECT date_trunc('month', day) m, grp, count(x) n, sum(x) s, sum(x*x) q
                                            FROM big WHERE x IS NOT NULL GROUP BY 1, 2)
                               SELECT sqrt(greatest(sum(q) - sum(s) * sum(s) / sum(n), 0) / (sum(n) - 1)) FROM g
                               WHERE grp = 'a' GROUP BY m ORDER BY m""").fetchall()
        exact = [want[(dt.date(2026, 1, 1), 'a')], want[(dt.date(2026, 2, 1), 'a')]]
        assert all(abs(a - b) > 0.5 * b for (a,), b in zip(naive, exact)), (naive, exact)
        # an empty group (x and tip null) and a single value: empty, as the rows' stddev
        q = {"measures": ["spread", "spread_tip"], "by": ["grp"], "as_of": BUILT, "period": ["2026-02-01", "2026-02-28"], "fill": False}
        got = {r[0]: (r[1], r[2]) for r in engine.run(q).rows}
        assert got["a"][0] == pytest.approx(statistics.stdev(values[(dt.date(2026, 2, 4), "a")]), rel=1e-5)
        assert got["c"] == (None, None)
        # a single value in a group of the day rollup
        single = engine.run({"measures": ["spread"], "by": ["day", "grp"], "period": ["2026-01-02", "2026-01-02"], "as_of": BUILT, "fill": False})
        got_day = {(r[0], r[1]): r[2] for r in single.rows}
        assert got_day[(dt.date(2026, 1, 2), "b")] is None
    finally:
        big.close()


def test_stddev_rollups_equal_hand_sql_and_the_rows(db):
    """Shop amounts and tips by day and month from the rollup equal `stddev_samp` by hand; days merged to months,
    with empty tips in January and a measure with `where`."""
    engine = Engine(ROLLED, con=db, rollups=BUILT_ALL)
    query = {"measures": ["revenue", "order_spread", "spread_paid", "spread_tip"], "by": ["month"], "as_of": AS_OF}
    compiled = engine.compile(query)
    assert "spread_day AS r" in compiled.sql
    assert all(u.verdict == "read" for u in compiled.rollups if u.rollup == "spread_day")
    got = engine.run(query).rows
    want = known(db, AS_OF).execute("""SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount),
                                               CASE WHEN count(amount) > 1 THEN stddev_samp(amount) END,
                                               CASE WHEN count(amount) FILTER (WHERE status = 'completed') > 1
                                                    THEN stddev_samp(amount) FILTER (WHERE status = 'completed') END,
                                               CASE WHEN count(tip) > 1 THEN stddev_samp(tip) END
                                        FROM orders GROUP BY 1 ORDER BY 1""").fetchall()
    _same(got, want)
    assert got[0][4] is None      # January has no tips: empty, not 0
    # a measure with a where read from the rollup by a filter on the same column
    q2 = {"measures": ["spread_paid"], "by": ["channel"], "filters": {"status": ["completed"]}, "as_of": AS_OF, "fill": False}
    got = engine.run(q2).rows
    want = known(db, AS_OF).execute("""SELECT c.channel, CASE WHEN count(o.amount) > 1 THEN stddev_samp(o.amount) END
                                      FROM orders o LEFT JOIN campaigns c USING (campaign_id)
                                      WHERE o.status = 'completed' GROUP BY 1 ORDER BY 1""").fetchall()
    _same(got, want)
    assert "spread_day AS r" in engine.compile(q2).sql
    # a where that matches no row makes no row of its own, as from the rows
    q3 = {"measures": ["spread_paid"], "by": ["channel"], "filters": {"status": ["refunded"]}, "as_of": AS_OF, "fill": False}
    assert engine.run(q3).rows == Engine(ROLLED, con=db, rollups={}).run(q3).rows == ()


def test_stddev_from_a_daily_rollup_windows_shifts_and_totals(db):
    """A window over dates, a shift and the totals row merge the daily rollup's (n, mean, M2) and equal the rows."""
    engine = Engine(ROLLED, con=db, rollups=BUILT_ALL)
    plain = Engine(ROLLED, con=db, rollups={})
    queries = [
        {"measures": ["order_spread@last(7, day)"], "by": ["day"], "period": ["2026-03-01", "2026-03-20"], "as_of": AS_OF},
        {"measures": ["order_spread"], "by": ["month", "channel"], "as_of": AS_OF, "totals": True},
        {"measures": ["order_spread@shift(-1, month)"], "by": ["month"], "as_of": "2026-03-31"},
        {"measures": ["order_spread@D7"], "by": ["cohort_month"], "as_of": "2026-06-30"},
        {"measures": ["order_spread"], "by": ["week", "country"], "as_of": AS_OF},
        {"measures": ["spread_tip"], "by": ["month"], "as_of": AS_OF},
    ]
    for q in queries:
        a, b = engine.run(q), plain.run(q)
        _same(a.rows, b.rows, tol=1e-7)
        assert a.notes == b.notes
    # the daily rollup is read for the window and the monthly one for whole months; the shift with as_of inside a month
    # reads the days, because a month moved by one month cannot be cut at 20 March
    c = engine.compile({"measures": ["order_spread@shift(-1, month)"], "by": ["month"], "as_of": AS_OF})
    assert any(u.verdict == "not_fit" and "the shift cuts" in u.why for u in c.rollups), c.rollups


def test_a_stale_stddev_rollup_is_completed_by_the_rows_after_it(db):
    """Built as of 19 March, read up to that day with the rows after it added: still the same standard deviation."""
    c = duckdb.connect()
    try:
        c.execute(DATA)
        model = build({**copy.deepcopy(RAW), "rollups": {"spread_day": RAW["rollups"]["spread_day"]}})
        c.execute(f"CREATE TABLE spread_day AS {rollup_sql(model, 'spread_day', '2026-03-19')}")
        rolled = Engine(model, con=c, rollups={"spread_day": "2026-03-19"})
        plain = Engine(model, con=c, rollups={})
        q = {"measures": ["order_spread"], "by": ["month", "channel"], "as_of": "2026-03-20"}
        a, b = rolled.run(q), plain.run(q)
        _same(a.rows, b.rows)
        assert "spread_day AS r" in a.sql and "FROM orders AS orders" in a.sql
    finally:
        c.close()


def test_min_group_merges_stddev_groups_by_chans_formula(db):
    """The small groups of the rows merge after the daily rollup's standard deviation is merged by its keys."""
    model = build({**copy.deepcopy(RAW), "min_group": "orders >= 300"})
    engine = Engine(model, con=db, rollups=BUILT_ALL)
    plain = Engine(model, con=db, rollups={})
    q = {"measures": ["order_spread", "orders"], "by": ["month", "country"], "as_of": "2026-04-30"}
    a, b = engine.run(q), plain.run(q)
    _same(a.rows, b.rows)
    assert "spread_day AS r" in a.sql and any(r[-1] for r in a.rows)


def test_stddev_rollup_sql_compiles_on_every_dialect():
    """The statement that fills a stddev rollup and the statement that reads it compile on all seven databases."""
    built = dict(BUILT_ALL)
    for name, cls in DIALECTS.items():
        raw = rollup_sql(ROLLED, "spread_day", BUILT, dialect=name)
        assert "stddev" in raw.lower() or "__m2_order_spread" in raw
        for q in ({"measures": ["order_spread"], "by": ["month"], "as_of": AS_OF},
                  {"measures": ["order_spread@last(7, day)"], "by": ["day"], "period": ["2026-03-01", "2026-03-20"], "as_of": AS_OF}):
            c = compile_query(ROLLED, q, {}, name, built)
            assert "spread_" in c.sql and cls is not None
