"""`sample: {fraction, whole}`: the large customers read with every one of them, each weighing 1, the others by the hash
of their key, each weighing 1 / fraction (a stratified sample).

The reference queries find the large customers by hand (their own revenue of the period above its 90 % quantile over the
customers with any), sum the two strata apart and weigh them, and take each interval's variance from the sampled
stratum's customers alone."""
from __future__ import annotations

import duckdb
import pytest
from conftest import DATA, MODEL, shop_engine
from test_differential import DIRT, REF_MODEL
from test_sampling import SAMPLED, few_sql

from maratus import Engine, QueryError, build
from maratus.dialect import DuckDB
from maratus.errors import Conflict

Z = 1.959963984540054
DAYS = "BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
WHALES = f"""w AS (SELECT customer_id FROM (SELECT customer_id, sum(amount) AS s FROM orders WHERE order_date {DAYS} GROUP BY 1)
                  WHERE s > (SELECT quantile_cont(CAST(s AS DOUBLE), 0.9) FROM (SELECT sum(amount) AS s FROM orders WHERE order_date {DAYS} GROUP BY customer_id)))"""
# the orders of the sample with their customer's weight: 1 for a large one, 4 for a sampled other (no guests: no customer)
WEIGHED = f"""{WHALES},
     o AS (SELECT *, CASE WHEN customer_id IN (FROM w) THEN 1.0 ELSE 4.0 END AS k FROM orders
           WHERE customer_id IN (FROM w) OR {SAMPLED.format(t='40000000')})"""
REQUEST = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
           "sample": {"fraction": 0.25, "whole": {"measure": "revenue", "above_quantile": 0.9}}}


def test_the_large_customers_weigh_one_and_the_interval_is_the_others(check):
    """revenue, orders and buyers by month and in the totals row; aov a ratio of the weighed sums; spend read whole. The
    variance is (1 - f) / f^2 = 12 times the sampled others' squared totals: the large customers add none."""
    check({**REQUEST, "measures": ["revenue", "orders", "buyers", "aov", "spend"], "totals": True}, f"""
WITH {WEIGHED},
     e AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, FALSE AS total, customer_id, k, sum(amount) AS a, count(*) AS n FROM o
           WHERE order_date {DAYS} GROUP BY ALL
           UNION ALL SELECT NULL, TRUE, customer_id, k, sum(amount), count(*) FROM o WHERE order_date {DAYS} GROUP BY ALL),
     c AS (SELECT m, total, sum(k * a) AS a, sum(k * n) AS n, sum(k) AS b, 12 * sum(a * a) FILTER (k = 4) AS a2, 12 * sum(n * n) FILTER (k = 4) AS n2,
                  12 * count(*) FILTER (k = 4) AS b2 FROM e GROUP BY ALL),
     s AS (SELECT CAST(date_trunc('month', day) AS DATE) AS m, FALSE AS total, sum(cost) AS cost FROM ad_spend WHERE day {DAYS} GROUP BY ALL
           UNION ALL SELECT NULL, TRUE, sum(cost) FROM ad_spend WHERE day {DAYS}),
     r AS (SELECT m, total, customer_id, a, n, 1 AS b FROM e WHERE k = 4),
     f AS ({few_sql("(SELECT * FROM r WHERE NOT total)", ["m", "total"], ["a", "n", "b"])}
           UNION ALL {few_sql("(SELECT * FROM r WHERE total)", ["m", "total"], ["a", "n", "b"])})
SELECT c.m, c.a, c.n, c.b, c.a / c.n, s.cost, c.a - {Z} * sqrt(a2), c.a + {Z} * sqrt(a2), c.n - {Z} * sqrt(n2), c.n + {Z} * sqrt(n2),
       c.b - {Z} * sqrt(b2), c.b + {Z} * sqrt(b2), NULL, NULL, s.cost, s.cost, f.few, c.total
FROM c JOIN s ON c.m IS NOT DISTINCT FROM s.m JOIN f ON f.m IS NOT DISTINCT FROM c.m ORDER BY c.total, c.m""", notes=["SAMPLED"])


def test_every_kind_of_measure_reads_its_strata(check):
    """By month: a window over dates, a nested measure per customer (an average of the customers' values), a filter, a
    formula, a guard (which counts the rows read, not the estimate): each the weighed sums of its own rows."""
    check({**REQUEST, "measures": ["revenue@last(7, day)", "campaigns_per_customer", "lo", "ads", "g"],
           "formulas": {"g": "CASE WHEN buyers >= 1 THEN revenue / buyers END", "lo": "revenue - 2 * orders", "ads": "1 * revenue@paid"}}, f"""
WITH {WEIGHED},
     m AS (SELECT unnest([DATE '2026-01-01', DATE '2026-02-01', DATE '2026-03-01']) AS m),
     p AS (SELECT *, CAST(date_trunc('month', order_date) AS DATE) AS m FROM o WHERE order_date {DAYS}),
     v AS (SELECT m, customer_id, k, count(DISTINCT campaign_id) AS c, sum(amount) AS a FROM p GROUP BY ALL)
SELECT m.m, (SELECT sum(k * amount) FROM o WHERE order_date BETWEEN last_day(m.m) - 6 AND last_day(m.m)),
       (SELECT sum(k * c) / sum(k) FROM v WHERE v.m = m.m),
       (SELECT sum(k * amount) - 2 * sum(k) FROM p WHERE p.m = m.m),
       (SELECT sum(k * amount) FROM p JOIN campaigns USING (campaign_id) WHERE p.m = m.m AND channel = 'paid'),
       (SELECT sum(k * a) / sum(k) FROM v WHERE v.m = m.m),
       {', '.join(['NULL'] * 11)}
FROM m ORDER BY 1""", notes=["UNITS_MIXED", "SAMPLED"])


def test_without_a_breakdown(check):
    """A life window, an average per day and per a country's day (each day's revenue weighed before the average), cohort
    sizes counted from another anchor."""
    request = {k: v for k, v in REQUEST.items() if k != "by"}
    check({**request, "measures": ["d7", "daily_revenue", "country_day_revenue", "new_customers@anchor(signup)"],
           "formulas": {"d7": "1 * orders@D7"}}, f"""
WITH {WEIGHED}, p AS (SELECT o.*, c.country FROM o JOIN customers c USING (customer_id) WHERE order_date {DAYS}),
     cs AS (SELECT *, CASE WHEN customer_id IN (FROM w) THEN 1.0 ELSE 4.0 END AS k FROM customers WHERE customer_id IN (FROM w) OR {SAMPLED.format(t='40000000')})
SELECT (SELECT sum(k) FROM o JOIN customers c USING (customer_id) WHERE first_order_date {DAYS} AND order_date BETWEEN first_order_date AND first_order_date + 6),
       (SELECT avg(a) FROM (SELECT sum(k * amount) AS a FROM p GROUP BY order_date)),
       (SELECT avg(a) FROM (SELECT sum(k * amount) AS a FROM p WHERE country IS NOT NULL GROUP BY order_date, country)),
       (SELECT sum(k) FROM cs WHERE first_order_date {DAYS}), {', '.join(['NULL'] * 9)}""", notes=["SAMPLED"])


def test_the_delta_methods_intervals_weigh_each_stratum(check):
    """With `intervals` each customer is a draw: the variance is the sum over the customers of their weighed, linearised
    values squared (a large one 1, a sampled other 4)."""
    check({"measures": ["revenue", "aov"], "period": REQUEST["period"], "as_of": REQUEST["as_of"], "sample": REQUEST["sample"], "intervals": True}, f"""
WITH {WEIGHED}, e AS (SELECT customer_id, k, sum(amount) AS a, count(*) AS n FROM o WHERE order_date {DAYS} GROUP BY ALL),
     t AS (SELECT sum(k * a) AS ta, sum(k * n) AS tn FROM e),
     z AS (SELECT CAST(k * a AS DOUBLE) AS x, CAST(k * (a - ta / tn * n) / tn AS DOUBLE) AS y FROM e, t),
     f AS (SELECT count(*) AS n, avg(x) AS mx, avg(y) AS my FROM z),
     g AS (SELECT sum((x - mx) ^ 2) AS x2, sum((x - mx) ^ 3) AS x3, sum((y - my) ^ 2) AS y2, sum((y - my) ^ 3) AS y3 FROM z, f)
SELECT ta, ta / tn, ta - {Z} * sqrt((SELECT sum(x * x) FROM z)), ta + {Z} * sqrt((SELECT sum(x * x) FROM z)),
       ta / tn - {Z} * sqrt((SELECT sum(y * y) FROM z)), ta / tn + {Z} * sqrt((SELECT sum(y * y) FROM z)),
       n < 30 OR n * x2 ^ 3 < 25 * n * x3 ^ 2 OR n * y2 ^ 3 < 25 * n * y3 ^ 2
FROM t, f, g""", notes=["NOISE", "SAMPLED"])


def test_a_threshold_instead_of_a_quantile_and_what_the_note_says(con):
    """`above_value`: the entities above a value of the measure; the note says who is kept whole. A quantile of rows that weigh
    differently is not estimated."""
    engine = Engine.from_file(MODEL, con=con)
    request = {"measures": ["buyers", "median_order"], "as_of": "2026-04-30", "sample": {"fraction": 0.25, "whole": {"measure": "orders@paid", "above_value": 5}}}
    got = engine.run(request)
    want = con.execute(f"""WITH o AS (FROM orders WHERE order_date <= DATE '2026-04-30'),
                                w AS (SELECT customer_id FROM o JOIN campaigns USING (campaign_id) WHERE channel = 'paid' GROUP BY 1 HAVING count(*) > 5)
                           SELECT CAST(sum(CASE WHEN customer_id IN (FROM w) THEN 1.0 ELSE 4.0 END) AS DOUBLE) FROM (SELECT DISTINCT customer_id FROM o)
                           WHERE customer_id IN (FROM w) OR {SAMPLED.format(t='40000000')}""").fetchone()
    assert got.rows[0][0] == pytest.approx(want[0]) and got.rows[0][1] is None
    assert [n.code for n in got.notes] == ["SAMPLED", "NOT_ESTIMATED"]
    assert "the entities whose orders@paid in the period is above 5: all of them are read, each weighing 1, and only the others are scaled" in got.notes[0]


@pytest.mark.parametrize("sample, message", [
    ({"fraction": 0.1, "whole": {"measure": "revenue"}}, "expected one of `above_quantile`"),
    ({"fraction": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.9, "above_value": 3}}, "expected one of `above_quantile`"),
    ({"fraction": 0.1, "whole": {"measure": "revenue", "above_quantile": 1}}, "a quantile between 0 and 1"),
    ({"fraction": 0.1, "whole": {"measure": "income", "above_quantile": 0.9}}, "expected a measure of the model"),
    ({"fraction": 0.1, "whole": {"measure": "revenue", "above_value": "x"}}, "sample.whole.above_value: expected a number"),
    ({"fraction": 1, "whole": {"measure": "revenue", "above_quantile": 0.9}}, "every entity is read"),
    ({"fraction": 0.1, "size": 3}, "unknown key 'size'"),
    ({"whole": {"measure": "revenue", "above_quantile": 0.9}}, "expected `fraction`"),
])
def test_the_spec_is_checked(sample, message):
    with pytest.raises(QueryError, match=message):
        shop_engine("duckdb").compile({"measures": ["revenue"], "as_of": "2026-04-30", "sample": sample})


def test_what_is_refused():
    """A trim's threshold among rows that weigh differently, and the bootstrap: refused with the reason."""
    engine = shop_engine("duckdb")
    base = {"as_of": "2026-04-30", "sample": REQUEST["sample"]}
    with pytest.raises(Conflict, match="no_whales finds its threshold among the entities read"):
        engine.compile({**base, "measures": ["revenue@no_whales"]})
    with pytest.raises(Conflict, match="bootstrap of a sample with entities kept whole is not built"):
        engine.compile({**base, "measures": ["revenue"], "intervals": {"bootstrap": 50}})


def test_a_state_is_cut_to_each_stratum(check):
    """What subscriptions hold at the end of each month: the running totals of a state add its customers up before they
    meet the days, and a stratum needs each row's customer (it gave 0, not the sum)."""
    held = "s.started_on <= last_day(m.m) AND (s.ended_on IS NULL OR s.ended_on > last_day(m.m))"
    check({**REQUEST, "measures": ["mrr", "subscribers"]}, f"""
WITH {WEIGHED},
     m AS (SELECT unnest([DATE '2026-01-01', DATE '2026-02-01', DATE '2026-03-01']) AS m),
     s AS (SELECT *, CASE WHEN customer_id IN (FROM w) THEN 1.0 ELSE 4.0 END AS k FROM subscriptions
           WHERE customer_id IN (FROM w) OR {SAMPLED.format(t='40000000')})
SELECT m.m, (SELECT sum(k * mrr) FROM s WHERE {held}), (SELECT sum(k) FROM (SELECT DISTINCT customer_id, k FROM s WHERE {held})),
       NULL, NULL, NULL, NULL, NULL
FROM m ORDER BY 1""", notes=["SAMPLED"])


# customers 1-10 are the large ones (above 1000 in January), the others weigh 4; an amount may be empty. By month: 1 everyone
# has amounts; 2 the large ones alone, their amounts empty; 3 the large ones alone; 4 nobody has an amount; 5 the large ones
# only have one; 6 the others only; 7 the others alone, their amounts empty; 8 the others alone
ROWS = """
SELECT row_number() OVER () AS sale, CAST(id AS INTEGER) AS customer, make_date(2026, CAST(m AS INTEGER), 5) AS day, CASE WHEN id <= 10 THEN a ELSE b END AS amount
FROM (SELECT i AS id FROM range(1, 201) t(i)) c,
     (VALUES (1, 'both', 2000.5, 7.25), (2, 'large', NULL, NULL), (3, 'large', 30.5, NULL), (4, 'both', NULL, NULL), (5, 'both', 20.25, NULL),
             (6, 'both', NULL, 3.5), (7, 'others', NULL, NULL), (8, 'others', NULL, 2.5)) v(m, who, a, b)
WHERE who = 'both' OR (who = 'large') = (id <= 10)"""


@pytest.mark.parametrize("stacked", [False, True])
def test_a_cell_of_one_stratum_with_empty_values(stacked, monkeypatch):
    """A sum over rows whose values are all empty is empty, not 0, whichever stratum the rows are of, and so is what reads
    it; a count there is 0. An estimate that rests on the large ones alone is its interval. In the months of the period
    without a row a sum is 0. `stacked`: the parts put together as ClickHouse has them."""
    monkeypatch.setattr(DuckDB, "stack_parts", stacked)
    con = duckdb.connect()
    con.execute(f"CREATE TABLE sales AS {ROWS}")
    con.execute("CREATE TABLE customers AS SELECT DISTINCT customer AS id, DATE '2025-12-01' AS first FROM sales")
    sale = {"fact": "sales"}
    model = build({"entity": {"table": "customers", "key": "id", "anchor": "first"},
                   "facts": {"sales": {"table": "sales", "date": "day", "entity": "customer"}},
                   "measures": {"revenue": {**sale, "agg": "sum", "expr": "amount"}, "orders": {**sale, "agg": "count"},
                                "priced": {**sale, "agg": "count", "expr": "amount"}, "typical": {**sale, "agg": "avg", "expr": "amount"},
                                "ratio": {"expr": "revenue / orders"}, "spent": {"agg": "sum", "of": "revenue", "per": "entity"},
                                "daily": {"agg": "sum", "of": "revenue", "per": "day"}}})
    names = ["revenue", "orders", "priced", "typical", "ratio", "spent", "daily"]
    request = {"measures": names, "period": ["2026-01-01", "2026-09-30"], "as_of": "2026-09-30",
               "sample": {"fraction": 0.25, "whole": {"measure": "revenue", "above_value": 1000}}}
    weighed = """(SELECT *, CASE WHEN customer <= 10 THEN 1.0 ELSE 4.0 END AS k FROM sales
                  WHERE customer <= 10 OR substr(md5(CAST(customer AS VARCHAR)), 1, 8) < '40000000')"""
    values = """sum(k * amount) AS a, coalesce(sum(k), 0) AS n, coalesce(sum(k) FILTER (amount IS NOT NULL), 0) AS p, count(k) AS h,
                12 * coalesce(sum(amount * amount) FILTER (k = 4), 0) AS v"""
    shown = f"""CASE WHEN h = 0 THEN 0 ELSE a END, n, p, a / nullif(p, 0), CASE WHEN h > 0 THEN a / n END, CASE WHEN h = 0 THEN 0 ELSE a END, CASE WHEN h = 0 THEN 0 ELSE a END,
                CASE WHEN h = 0 THEN 0 ELSE a - {Z} * sqrt(v) END, CASE WHEN h = 0 THEN 0 ELSE a + {Z} * sqrt(v) END"""
    engine = Engine(model, con=con)

    def compared(request: dict, sql: str) -> None:
        got, want = engine.run(request), con.execute(sql).fetchall()
        at = [*range(len(request.get("by", [])) + len(names)), *(got.columns.index(f"revenue__{end}") for end in ("low", "high"))]
        assert len(got.rows) == len(want)
        for g, w in zip(got.rows, want, strict=True):
            for j, x in zip(at, w, strict=True):
                assert (g[j] is None) == (x is None) and (x is None or g[j] == x or float(g[j]) == pytest.approx(float(x))), (g, w, got.columns[j])

    compared({**request, "by": ["month"]}, f"""
        SELECT m, {shown} FROM (SELECT m, {values} FROM (SELECT make_date(2026, CAST(i AS INTEGER), 1) AS m FROM range(1, 10) t(i))
                                LEFT JOIN {weighed} ON date_trunc('month', day) = m GROUP BY m) ORDER BY m""")
    for month in range(1, 10):         # without a breakdown: whoever is large in the month alone (in January only) is kept whole
        days = [f"2026-{month:02d}-01", f"2026-{month:02d}-28"]
        size = {"whole": {"measure": "revenue", "above_value": 25}}
        alone = weighed.replace("customer <= 10", "(customer <= 10 AND month(day) IN (1, 3))")
        compared({**request, "period": days, "sample": {"fraction": 0.25, **size}}, f"SELECT {shown} FROM (SELECT {values} FROM {alone} WHERE month(day) = {month})")


@pytest.mark.parametrize("by", [[], ["month"]])
def test_every_measure_of_the_model_is_read_or_named(by):
    """Every measure of the differential tests' model (states read closing, each day, on average, funnels and their times, nested
    measures, windows, bridges): with nobody large enough to be kept whole the answer is the plain sample's, and with a
    fifth kept and nearly every other one sampled that of `sample: 1`; else empty, and named in the note."""
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(DIRT)
    engine = Engine(REF_MODEL, con=con)
    pairs = [(0.25, {"fraction": 0.25, "whole": {"measure": "revenue", "above_value": 1e15}}), (1, {"fraction": 0.999999999, "whole": {"measure": "revenue", "above_quantile": 0.8}})]
    base = {"by": by, "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-01"}

    def asked(name: str) -> bool:
        """Not a trim's (refused, its threshold), nor a state by a step of life, not built by month with or without a sample."""
        try:
            engine.compile({**base, "measures": [name], "sample": pairs[0][1]})
        except Conflict as e:
            assert "finds its threshold among the entities read" in str(e) or "by a step of life" in str(e), (name, e)
            return False
        return True
    names, empty = [m for m in REF_MODEL.measures if asked(m)], set()
    for at in range(0, len(names), 12):
        some = names[at:at + 12]
        for plain, kept in pairs:
            want, got = (engine.run({**base, "measures": some, "sample": s}) for s in (plain, kept))
            told = " ".join(str(n) for n in got.notes if n.code == "NOT_ESTIMATED")
            assert len(got.rows) == len(want.rows)
            for g, w in zip(got.rows, want.rows, strict=True):
                for name, x, y in zip(got.columns[:len(by) + len(some)], g, w, strict=False):
                    if x is None and y is not None:
                        assert name in told, (name, some)
                        empty.add(name)
                    else:
                        assert x == y or float(x) == pytest.approx(float(y), rel=1e-7, abs=1e-7), (name, x, y, some)
    assert "median_customer" in empty and len(empty) < len(names) / 2, empty


def test_a_time_to_convert_weighs_its_strata():
    """Customer i carts i hours after a view: the average time is the weighed mean of the customers' times (it was 1, the step
    counted twice); of a funnel per session, whose rows may be of customers of both strata, it is empty, with the note."""
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT CAST(i AS INTEGER) AS id, DATE '2025-12-01' AS first FROM range(1, 201) t(i)")
    con.execute("""CREATE TABLE events AS SELECT id AS customer, 'view' AS kind, id AS session, TIMESTAMP '2026-01-05' AS moment FROM customers
                   UNION ALL SELECT id, 'cart', id, TIMESTAMP '2026-01-05' + to_hours(id) FROM customers""")
    funnel = {"fact": "events", "within": "30 days", "steps": {"viewed": "kind = 'view'", "carted": "kind = 'cart'"}, "times": {"hours": {"agg": "avg", "unit": "hour"}}}
    model = build({"entity": {"table": "customers", "key": "id", "anchor": "first"},
                   "facts": {"events": {"table": "events", "date": "moment", "time": "moment", "entity": "customer"}}, "dimensions": {"session": {"table": "events", "expr": "session"}},
                   "funnels": {"buy": funnel, "visit": {**funnel, "per": "session"}},
                   "measures": {"key_of": {"fact": "events", "agg": "max", "expr": "customer"}}})
    got = Engine(model, con=con).run({"measures": ["buy.hours", "visit.hours", "buy.carted"], "as_of": "2026-04-30", "guards": False,
                                      "sample": {"fraction": 0.25, "whole": {"measure": "key_of", "above_value": 190}}})
    want = con.execute("""SELECT sum(k * id) / sum(k), sum(k) FROM (SELECT id, CASE WHEN id > 190 THEN 1.0 ELSE 4.0 END AS k FROM customers
                          WHERE id > 190 OR substr(md5(CAST(id AS VARCHAR)), 1, 8) < '40000000')""").fetchone()
    assert got.rows[0][0] == pytest.approx(want[0]) and got.rows[0][1] is None and got.rows[0][2] == pytest.approx(float(want[1]))
    assert "visit.hours: empty" in " ".join(str(n) for n in got.notes if n.code == "NOT_ESTIMATED")
