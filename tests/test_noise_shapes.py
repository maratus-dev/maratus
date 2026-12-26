"""`intervals` of the shapes whose values are still sums over the entities of their own (docs/design/noise.md, step 7):
a window over dates, a funnel's step, a nested measure per entity, a state. The references sum each customer's own totals by hand (a window's over the row's
window) or take them from the reference evaluator by customer (a funnel's keys that reached a step), and write each
variance in its textbook form."""
from __future__ import annotations

import datetime as dt
import math
import random

import pytest
from conftest import MODEL
from reference import Evaluator, with_roles
from test_noise import COVERAGE_MODEL, _poisson

from maratus import Engine, build, load
from maratus.features import entity_key

Z = 1.959963984540054
LATER = "order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'"
PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}


def test_a_window_counts_each_customer_over_the_rows_window(check):
    """revenue@last(2, month) by month: a customer's total over the month and the one before (a2), the variance the sum
    of a2^2; buyers@to_date(quarter): a customer who bought from the quarter's start to the month's end counts 1, the
    variance the buyers' number; revenue / revenue@last(2, month): each customer's (a - r a2) / A2, its month's revenue
    against its window's, so a customer of both counts its own pair. From February: January's window is its month alone
    (r = 1, an interval of 0)."""
    check({"measures": ["revenue@last(2, month)", "buyers@to_date(quarter)", "r"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30",
           "formulas": {"r": "revenue / revenue@last(2, month)"}, "intervals": True},
          f"""WITH ms AS (SELECT DISTINCT CAST(date_trunc('month', order_date) AS DATE) AS m FROM orders WHERE {LATER}),
                   w AS (SELECT ms.m, o.customer_id, sum(o.amount) AS a2 FROM ms JOIN orders o
                         ON o.order_date >= ms.m - INTERVAL 1 MONTH AND o.order_date < ms.m + INTERVAL 1 MONTH GROUP BY 1, 2),
                   q AS (SELECT ms.m, count(DISTINCT o.customer_id) AS nb FROM ms JOIN orders o
                         ON o.order_date >= DATE '2026-01-01' AND o.order_date < ms.m + INTERVAL 1 MONTH GROUP BY 1),
                   p AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, sum(amount) AS a FROM orders WHERE {LATER} GROUP BY 1, 2),
                   e AS (SELECT coalesce(w.m, p.m) AS m, coalesce(w.a2, 0) AS a2, coalesce(p.a, 0) AS a FROM w FULL JOIN p ON w.m = p.m AND w.customer_id = p.customer_id),
                   t AS (SELECT m, sum(a2) AS a2, sum(a) / sum(a2) AS r, sum(a2 * a2) AS v2 FROM e GROUP BY m),
                   v AS (SELECT t.m, t.a2, t.r, t.v2, sum((e.a - t.r * e.a2) ^ 2) / (t.a2 * t.a2) AS vr FROM t JOIN e USING (m) GROUP BY 1, 2, 3, 4)
              SELECT v.m, v.a2, q.nb, v.r, v.a2 - {Z} * sqrt(v.v2), v.a2 + {Z} * sqrt(v.v2), q.nb - {Z} * sqrt(q.nb), q.nb + {Z} * sqrt(q.nb),
                     v.r - {Z} * sqrt(v.vr), v.r + {Z} * sqrt(v.vr) FROM v JOIN q USING (m) ORDER BY 1""", notes=1)


def test_a_funnels_steps_count_each_customers_keys(con):
    """purchase (per customer) and session_purchase (per session) by channel: a customer's total of a step is the number of
    its keys that reached it, from the reference evaluator by channel and customer; a step's variance the sum of their
    squares, the conversion's the customers' (bought - c viewed)^2 over viewed^2."""
    measures = ["purchase.viewed", "purchase.bought", "session_purchase.viewed", "session_purchase.bought"]
    request = {"measures": [*measures, "purchase_conversion", "sc"], "by": ["channel"], **PERIOD,
               "formulas": {"sc": "session_purchase.bought / nullif(session_purchase.viewed, 0)"}, "intervals": True}
    got = Engine.from_file(MODEL, con=con).run(request)
    m, ent = entity_key(load(MODEL))
    per = Evaluator(with_roles(m), con).answer({"measures": measures, "by": ["channel", ent], **PERIOD})
    assert [n.code for n in got.notes] == ["NOISE"]
    for row in got.rows:
        mine = [[x or 0 for x in r[2:]] for r in per if r[0] == row[0]]
        want = []
        for j in range(4):
            v = sum(x[j] ** 2 for x in mine)
            want += [row[1 + j] - Z * math.sqrt(v), row[1 + j] + Z * math.sqrt(v)]
        for a, b in ((0, 1), (2, 3)):
            c = row[1 + b] / row[1 + a]
            v = sum((x[b] - c * x[a]) ** 2 for x in mine) / row[1 + a] ** 2
            want += [c - Z * math.sqrt(v), c + Z * math.sqrt(v)]
        assert list(row[7:]) == pytest.approx(want, rel=1e-9), row[0]


def _by_customer(con, measures: list[str], by: list[str]) -> list[tuple]:
    """The measures by `by` and customer, from the reference evaluator."""
    m, ent = entity_key(load(MODEL))
    return Evaluator(with_roles(m), con).answer({"measures": measures, "by": [*by, ent], **PERIOD})


def test_a_nested_measure_per_customer_counts_each_customers_value(con):
    """avg_aov (each customer's aov, averaged) and campaigns_per_customer by month: each customer's value v is its draw,
    the average's variance the sum of (v - mean)^2 over the customers' number squared. The customers are those with
    orders in the month (an aov), the evaluator's zero of campaigns_used for the others is not one of the values."""
    got = Engine.from_file(MODEL, con=con).run({"measures": ["avg_aov", "campaigns_per_customer"], "by": ["month"], **PERIOD, "intervals": True})
    per = _by_customer(con, ["aov", "campaigns_used"], ["month"])
    for row in got.rows:
        want = []
        for j in range(2):
            vs = [r[2 + j] for r in per if r[0] == row[0] and r[2] is not None]
            mean = sum(vs) / len(vs)
            half = Z * math.sqrt(sum((v - mean) ** 2 for v in vs)) / len(vs)
            assert row[1 + j] == pytest.approx(mean, rel=1e-9)
            want += [mean - half, mean + half]
        assert list(row[3:]) == pytest.approx(want, rel=1e-9), row[0]


def test_a_sampled_nested_measure_per_customer_counts_each_sampled_customers_value(con):
    """The same under `sample: 0.5`: each sampled customer's value is its draw, read as it is (every row of a sampled
    customer is in the sample), so the average and its interval are those of the sampled customers' values; the
    fraction cancels in a ratio (1 / f in the sum and in the count). Without the sample's customers the numbers differ."""
    got = Engine.from_file(MODEL, con=con).run({"measures": ["avg_aov", "campaigns_per_customer"], "by": ["month"], **PERIOD, "intervals": True,
                                                "sample": 0.5})
    sampled = {r[0] for r in con.execute("SELECT customer_id FROM customers WHERE substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) < '80000000'").fetchall()}
    per = [r for r in _by_customer(con, ["aov", "campaigns_used"], ["month"]) if r[1] in sampled]
    assert 0.3 < len({r[1] for r in per}) / len({r[1] for r in _by_customer(con, ["aov"], ["month"])}) < 0.7
    zs: dict = {}               # is_few_sampled (tests/test_noise_few.py): each customer's (v - mean) / sqrt(1 + mean^2) per measure and month
    for row in got.rows:
        want = []
        for j in range(2):
            vs = [r[2 + j] for r in per if r[0] == row[0] and r[2] is not None]
            mean = sum(vs) / len(vs)
            half = Z * math.sqrt(sum((v - mean) ** 2 for v in vs)) / len(vs)
            assert row[1 + j] == pytest.approx(mean, rel=1e-9)
            want += [mean - half, mean + half]
            zs.setdefault(j, {})[row[0]] = [(v - mean) / math.sqrt(1 + mean * mean) for v in vs]
        assert list(row[3:-1]) == pytest.approx(want, rel=1e-9), row[0]
    few = {}
    for j, by_month in zs.items():     # Cochran's rule, the skewness pooled over the months (each month's z about its mean: 0)
        p2 = sum(sum(z * z for z in v) for v in by_month.values())
        p3 = sum(sum(z ** 3 for z in v) for v in by_month.values())
        big = sum(len(v) for v in by_month.values())
        g1 = (p3 / big) ** 2 / (p2 / big) ** 3
        for m, v in by_month.items():
            few[m] = few.get(m, False) or len(v) < 30 or len(v) < 25 * g1
    assert {r[0]: r[-1] for r in got.rows} == few
    assert got.columns[-1] == "is_few_sampled"
    assert "avg_aov, campaigns_per_customer: read from the sample as it is, not scaled" in str(got.notes)
    assert "no interval" not in str(got.notes)


def test_a_state_counts_what_each_customer_holds(con):
    """Every way a state is read (the first and the last day, any day, the days, their average, a sum spread over the
    days, a balance), by month: a customer's total is what it holds there, from the reference evaluator by customer; the
    variance the sum of their squares. The values are those without `intervals` (whose sums run over the days instead)."""
    measures = ["subscribers_at_start", "subscribed", "avg_subscriptions", "subscription_days", "earned", "balance", "ticket_days"]
    engine = Engine.from_file(MODEL, con=con)
    got = engine.run({"measures": measures, "by": ["month"], **PERIOD, "intervals": True})
    plain = engine.run({"measures": measures, "by": ["month"], **PERIOD}).rows
    assert [r[0] for r in got.rows] == [r[0] for r in plain]
    for a, b in zip(got.rows, plain, strict=True):
        assert list(a[1:8]) == pytest.approx(list(b[1:8]), rel=1e-9), a[0]
    per = _by_customer(con, measures, ["month"])
    for row in got.rows:
        want = []
        for j in range(len(measures)):
            half = Z * math.sqrt(sum((r[2 + j] or 0) ** 2 for r in per if r[0] == row[0]))
            want += [row[1 + j] - half, row[1 + j] + half]
        assert list(row[8:]) == pytest.approx(want, rel=1e-9), row[0]


def test_what_is_still_without_one_says_why(con):
    """A window of a median and a nested median (by the delta method) keep a note with the reason; a trimmed window and
    a nested average per day have one since step 10 (test_noise_shapes2.py)."""
    c = Engine.from_file(MODEL, con=con).compile({"measures": ["median_order@last(2, month)", "revenue@last(2, month)@no_whales", "revenue@last(2, month)",
                                                               "median_customer", "daily_revenue"],
                                                  "by": ["month"], **PERIOD, "intervals": True})
    noise = next(n for n in c.notes if n.code == "NOISE")
    assert noise.endswith("revenue@last(2, month)@no_whales, revenue@last(2, month), daily_revenue: with an interval; "
                          "median_order@last(2, month): no interval (a window over dates of a quantile or a standard deviation); "
                          "median_customer: no interval (a nested measure: the median of the entities' values; the bootstrap gives one: "
                          "`intervals: {bootstrap: 200}`)")


def _runs(kind: str):
    """400 runs, each a Poisson(200) number of customers. `orders`: each with 1 + Poisson(1) orders of Exp(mean 50)
    amounts on days drawn evenly from 1 to 31 January. `events`: each views once on a day of January and buys within the
    hour with probability 0.3 (a funnel's conversion of 0.3). `subscriptions`: each subscribes once, from a day drawn
    evenly from 1 to 31 January, for 1 to 20 days drawn evenly."""
    import duckdb
    rng = random.Random(20261217)
    customers, runs, rows = [], [], []
    for run in range(400):
        for _ in range(_poisson(rng, 200)):
            c = len(customers) + 1
            customers.append(c)
            runs.append(run)
            if kind == "events":
                t = dt.datetime(2026, 1, 1) + dt.timedelta(minutes=rng.randrange(30 * 24 * 60))
                rows.append((c, t, "view"))
                if rng.random() < 0.3:
                    rows.append((c, t + dt.timedelta(minutes=rng.randrange(1, 60)), "buy"))
            elif kind == "orders":
                rows += [(c, dt.date(2026, 1, 1) + dt.timedelta(days=rng.randrange(31)), rng.expovariate(1 / 50)) for _ in range(1 + _poisson(rng, 1))]
            else:
                start = dt.date(2026, 1, 1) + dt.timedelta(days=rng.randrange(31))
                rows.append((c, start, start + dt.timedelta(days=rng.randrange(1, 21))))
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [customers, runs])
    columns = {"events": "t, kind", "orders": "day, amount", "subscriptions": "started_on, ended_on"}[kind].split(", ")
    con.execute(f"CREATE TABLE {kind} AS SELECT unnest($1) AS customer_id, unnest($2) AS {columns[0]}, unnest($3) AS {columns[1]}",
                [[r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]])
    return con


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_about_95_percent_of_the_windows_hold_the_truth(intervals):
    """By run: revenue over the last 10 days of January (expected 200 * 2 * 50 * 10 / 31) and its share of the month's
    (10 / 31), each customer's window total paired with its month's. About 95 % of the 400 intervals hold the truth."""
    rows = Engine(build(COVERAGE_MODEL), con=_runs("orders")).run({"measures": ["revenue@last(10, day)", "share"], "by": ["run"], "as_of": "2026-01-31",
                                                                  "formulas": {"share": "revenue@last(10, day) / revenue"}, "intervals": intervals}).rows
    assert len(rows) == 400
    for value, lo, hi in ((20000 * 10 / 31, 3, 4), (10 / 31, 5, 6)):
        assert 0.92 <= sum(1 for r in rows if r[lo] <= value <= r[hi]) / 400 <= 0.98, value


def test_about_95_percent_of_the_conversions_hold_the_truth():
    """By run: the funnel view -> buy within a day, its conversion 0.3. About 95 % of the 400 intervals hold it."""
    model = {**COVERAGE_MODEL, "facts": {"events": {"table": "events", "date": "t", "entity": "customer_id"}},
             "measures": {"conversion": {"expr": "funnel.bought / nullif(funnel.viewed, 0)"}},
             "funnels": {"funnel": {"fact": "events", "within": "1 day", "steps": {"viewed": "kind = 'view'", "bought": "kind = 'buy'"}}}}
    rows = Engine(build(model), con=_runs("events")).run({"measures": ["conversion"], "by": ["run"], "as_of": "2026-02-28", "intervals": True}).rows
    assert len(rows) == 400
    assert 0.92 <= sum(1 for r in rows if r[2] <= 0.3 <= r[3]) / 400 <= 0.98


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_about_95_percent_of_the_averages_per_customer_hold_the_truth(intervals):
    """By run: each customer's revenue in January, averaged over the customers (a nested measure per entity): expected
    (1 + 1) * 50 = 100. About 95 % of the 400 intervals hold it."""
    model = {**COVERAGE_MODEL, "measures": {**COVERAGE_MODEL["measures"], "per_customer": {"agg": "avg", "of": "revenue", "per": "entity"}}}
    rows = Engine(build(model), con=_runs("orders")).run({"measures": ["per_customer"], "by": ["run"], "as_of": "2026-01-31", "intervals": intervals}).rows
    assert len(rows) == 400
    assert 0.92 <= sum(1 for r in rows if r[2] <= 100 <= r[3]) / 400 <= 0.98


@pytest.mark.parametrize("measure, truth", [("revenue@last(10, day)", 20000 * 10 / 31), ("per_customer", 100.0), ("share", 10 / 31)])
def test_about_95_percent_of_the_sampled_intervals_hold_the_truth(measure, truth):
    """The same runs read from half of their customers (`sample: 0.5`, about 100 a run): the window's total scaled back,
    the average per customer and the window's share as the sample gives them. The interval holds the process's noise
    and the sample's (1 / f^2 times the sampled customers' squares for a total; f cancels in an average and a ratio):
    about 95 % of the 400 intervals hold the truth."""
    model = {**COVERAGE_MODEL, "measures": {**COVERAGE_MODEL["measures"], "per_customer": {"agg": "avg", "of": "revenue", "per": "entity"}}}
    rows = Engine(build(model), con=_runs("orders")).run({"measures": [measure], "by": ["run"], "as_of": "2026-01-31", "intervals": True, "sample": 0.5,
                                                          "formulas": {"share": "revenue@last(10, day) / revenue"}}).rows
    assert len(rows) == 400
    assert 0.90 <= sum(1 for r in rows if r[2] <= truth <= r[3]) / 400 <= 0.98, measure      # 0.92-0.94: a hundred customers, skewed amounts


def test_about_95_percent_of_the_days_of_subscriptions_hold_the_truth():
    """By run: the days of January the subscriptions hold (read: each_day), and the subscriptions in force on its last day
    (read: closing). A subscription from day s for L days holds min(L, 32 - s) of them, and on 31 January when s + L > 31:
    the expected totals are 200 times their means over s and L. About 95 % of the 400 intervals hold each."""
    model = {**COVERAGE_MODEL, "facts": {"subscriptions": {"table": "subscriptions", "from": "started_on", "to": "ended_on", "entity": "customer_id"}},
             "measures": {"days": {"fact": "subscriptions", "agg": "count", "read": "each_day"},
                          "held": {"fact": "subscriptions", "agg": "count", "read": "closing"}}}
    pairs = [(s, n) for s in range(1, 32) for n in range(1, 21)]
    days, held = (200 * sum(min(n, 32 - s) for s, n in pairs) / len(pairs), 200 * sum(1 for s, n in pairs if s + n > 31) / len(pairs))
    rows = Engine(build(model), con=_runs("subscriptions")).run({"measures": ["days", "held"], "by": ["run"], "period": ["2026-01-01", "2026-01-31"],
                                                                  "as_of": "2026-01-31", "intervals": True}).rows
    assert len(rows) == 400
    for value, lo, hi in ((days, 3, 4), (held, 5, 6)):
        assert 0.92 <= sum(1 for r in rows if r[lo] <= value <= r[hi]) / 400 <= 0.98, value
