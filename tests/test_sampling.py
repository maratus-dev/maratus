"""`sample`: a request read from a sample of the customers, chosen by the hash of their key, on every database.

The reference queries below pick the sample by hand (the first 8 hex digits of the md5 of the key below the fraction of
their range), scale sums and counts by hand and compute each interval from the customers' own totals in the row."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, shop_engine

from maratus import Engine, ModelError, QueryError, build

Z = 1.959963984540054
SAMPLED = "customer_id IN (SELECT customer_id FROM customers WHERE substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) < '{t}')"


def few_sql(rel: str, keys: list[str], totals: list[str]) -> str:
    """By hand, per keys: is_few_sampled over the measures whose entities' totals in a row are `totals` (columns of
    `rel`, one row per keys and customer): one of them has fewer than 30 customers with a total other than 0, or fewer
    than 25 g1^2 of them, g1 the skewness of the totals pooled over the rows (the sums over every row of the squared and
    cubed deviations from the row's own mean, over the sum of the counts; none when the spread is float noise)."""
    k = ", ".join(keys)
    per = " UNION ALL ".join(
        f"""SELECT {k}, n < 30 OR NOT (p2 * 1e9 <= s2 OR n * p2 * p2 * p2 >= 25 * big * p3 * p3) AS few
            FROM (SELECT {k}, count(*) AS n, sum(sum(d * d)) OVER () AS p2, sum(sum(d * d * d)) OVER () AS p3, sum(count(*)) OVER () AS big,
                         sum(sum(x * x)) OVER () AS s2
                  FROM (SELECT {k}, CAST({t} AS DOUBLE) AS x, {t} - avg({t}) OVER (PARTITION BY {k}) AS d FROM {rel} WHERE {t} <> 0) GROUP BY {k})"""
        for t in totals)
    return f"SELECT {k}, bool_or(few) AS few, count(*) AS judged FROM ({per}) GROUP BY {k}"


# revenue, orders and buyers by month and in the totals row, from half of the customers: each scaled by 2, its variance
# (1 - 0.5) / 0.5^2 = 2 times the sum over the sampled customers of their own total in the row squared; aov from the
# sample as it is (a ratio), spend read whole (ad spend has no customer)
BY_MONTH = f"""
WITH o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, amount FROM orders
           WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {SAMPLED.format(t='80000000')}),
     e AS (SELECT m, customer_id, sum(amount) AS a, count(*) AS n FROM o GROUP BY 1, 2),
     t AS (SELECT customer_id, sum(amount) AS a, count(*) AS n FROM o GROUP BY 1),
     c AS (SELECT m, sum(a) AS a, sum(n) AS n, count(*) AS b, sum(a * a) AS a2, sum(n * n) AS n2, FALSE AS total FROM e GROUP BY 1
           UNION ALL SELECT NULL, sum(a), sum(n), count(*), sum(a * a), sum(n * n), TRUE FROM t),
     s AS (SELECT CAST(date_trunc('month', day) AS DATE) AS m, sum(cost) AS cost, FALSE AS total FROM ad_spend
           WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1
           UNION ALL SELECT NULL, sum(cost), TRUE FROM ad_spend WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'),
     et AS (SELECT m, customer_id, a, n, 1 AS b, FALSE AS total FROM e UNION ALL SELECT NULL, customer_id, a, n, 1, TRUE FROM t),
     f AS ({few_sql("et", ["m", "total"], ["a", "n", "b"])})
SELECT c.m, 2 * c.a, 2.0 * c.n, 2.0 * c.b, c.a / c.n, s.cost,
       2 * c.a - {Z} * sqrt(2 * c.a2), 2 * c.a + {Z} * sqrt(2 * c.a2),
       2 * c.n - {Z} * sqrt(2 * c.n2), 2 * c.n + {Z} * sqrt(2 * c.n2),
       2 * c.b - {Z} * sqrt(2 * c.b), 2 * c.b + {Z} * sqrt(2 * c.b),
       NULL, NULL, s.cost, s.cost, f.few, c.total
FROM c JOIN s ON c.m IS NOT DISTINCT FROM s.m AND c.total = s.total JOIN f ON f.m IS NOT DISTINCT FROM c.m AND f.total = c.total
ORDER BY c.total, c.m"""


def test_sums_and_counts_scaled_with_intervals_from_the_customers_totals(check):
    """The same customers on every database (md5 written by each), every row of each; their rows add up in the row, and
    the interval reads each customer's total there, not the rows: a customer with three orders weighs as one."""
    check({"measures": ["revenue", "orders", "buyers", "aov", "spend"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"],
           "as_of": "2026-04-30", "sample": 0.5, "totals": True}, BY_MONTH, notes=1)


def test_columns_and_note():
    """Two columns after each measure, low and high; the note says which measures are scaled, with an interval or
    without, which are read as they are, which in full; a measure a sample cannot estimate is empty, with a note."""
    measures = ["revenue", "new_customers", "buyers@last(7, day)", "aov", "median_order", "campaigns_per_customer", "spend", "campaigns_used"]
    c = shop_engine("duckdb").compile({"measures": measures, "by": ["month"], "as_of": "2026-04-30", "sample": 0.25})
    assert c.columns == ("month", *measures, *(f"{m}__{end}" for m in measures for end in ("low", "high")), "is_few_sampled")
    assert [n.code for n in c.notes] == ["SAMPLED", "NOT_ESTIMATED"]
    assert c.notes[0] == ("an estimate from a sample of 25 % of the entities (customers: those whose key's md5 falls in the first 0.25 of its range, "
                          "each with all of its rows; rows without an entity, or of one customers does not have, are left out); "
                          "revenue, new_customers: scaled by 1 / 0.25, with a 95 % interval from the entities' own totals (columns __low, __high); "
                          "buyers@last(7, day): scaled by 1 / 0.25, no interval (a window, a state, a funnel's step or a nested measure: "
                          "`intervals: true` gives one); aov, median_order, campaigns_per_customer: read from the sample as it is, not scaled, "
                          "no interval (an average, a ratio, a quantile, a minimum or a maximum: `intervals: true` gives one to an average and "
                          "a ratio); spend: read in full, exact (no entity to sample); is_few_sampled: true in a row where one of revenue, "
                          "new_customers has fewer than 30 sampled entities with a total other than 0 in its cell, or fewer than 25 g1^2 of them "
                          "(Cochran's rule, g1 the skewness of their totals pooled over the answer's rows): its interval may hold the truth far less "
                          "often than 95 %")
    noisy = shop_engine("duckdb").compile({"measures": measures, "by": ["month"], "as_of": "2026-04-30", "sample": 0.25, "intervals": True})
    assert "no interval" not in noisy.notes[1] and "buyers@last(7, day): scaled by 1 / 0.25;" in noisy.notes[1], noisy.notes    # NOISE says which
    assert c.notes[1].startswith("campaigns_used: empty, a sample of entities cannot estimate it")


def test_the_intervals_hold_the_whole_answer(con):
    """Against the answer from every customer: revenue and buyers by week, from half of them, fall within their 95 %
    intervals in most weeks (the data is fixed: this is a property of these numbers, checked once). A week holds about
    20 of the 400 customers: with so few, the normal interval holds the truth less often than 95 % (in a simulation of
    200 samples of the same data, 77 %); `sample: 1` reads every row and gives the exact answer, its intervals of no width."""
    engine = Engine.from_file(MODEL, con=con)
    request = {"measures": ["revenue", "buyers"], "by": ["week"], "as_of": "2026-04-30"}
    exact = {r[0]: r[1:] for r in engine.run(request).rows}
    answer = engine.run({**request, "sample": 0.5})
    rows = answer.rows
    assert [c["role"] for c in answer.to_dict()["columns"]] == ["key", "measure", "measure", *["interval"] * 4, "few_sampled"]
    inside = [lo <= exact[w][j] <= hi for w, *v in rows for j, (lo, hi) in enumerate([(v[2], v[3]), (v[4], v[5])])]
    assert len(inside) > 30 and sum(inside) / len(inside) >= 0.8, sum(inside) / len(inside)
    assert all(v[3] > v[2] for _, *v in rows if v[0])        # a week with revenue has an interval of some width
    whole = engine.run({**request, "sample": 1}).rows
    assert [w for w, *_ in whole] == list(exact)
    assert [x for _, *v in whole for x in v[:2]] == pytest.approx([float(x) for v in exact.values() for x in v])
    assert all(v[2] == v[3] == v[0] for _, *v in whole)


def test_a_dimension_from_a_measure_is_counted_from_every_row(con):
    """A customer's orders in its first 7 days puts the customer in a group: counted on all of its rows, as without a
    sample (a sampled customer has all of its rows anyway); the buyers of each group are then scaled."""
    engine = Engine.from_file(MODEL, con=con)
    request = {"measures": ["buyers"], "by": ["orders_d7"], "as_of": "2026-04-30"}
    want = con.execute(f"""WITH d AS (SELECT o.customer_id, count(*) AS n FROM orders o JOIN customers c USING (customer_id)
                                      WHERE o.order_date < c.first_order_date + 7 GROUP BY 1)
                           SELECT coalesce(d.n, 0), 2.0 * count(DISTINCT o.customer_id) FROM orders o LEFT JOIN d USING (customer_id)
                           WHERE o.{SAMPLED.format(t='80000000')} GROUP BY 1 ORDER BY 1""").fetchall()
    got = engine.run({**request, "sample": 0.5}).rows
    assert [r[0] for r in got] == [r[0] for r in want] and [r[1] for r in got] == pytest.approx([float(r[1]) for r in want])


def test_a_forecast_and_a_projection_read_the_scaled_values(con):
    """A calculation over the rows reads its measures as the sample gives them: forecast(orders) before the first month
    as_of does not complete, and projected(buyers) in a cell lived, are the scaled values; neither has an interval, and
    the note says what they are. The intervals come after the measures, before the flags is_forecast and is_estimate; in
    a cell of is_estimate the measures are empty, and so are their intervals. (The differential test checks the values.)"""
    engine = Engine.from_file(MODEL, con=con)
    fc = engine.run({"measures": ["orders", "fc"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-10",
                     "formulas": {"fc": "forecast(orders, 2, linear)"}, "sample": 0.5})
    assert [(c["name"], c["role"]) for c in fc.to_dict()["columns"]] == [
        ("month", "key"), ("orders", "measure"), ("fc", "measure"), ("orders__low", "interval"), ("orders__high", "interval"),
        ("fc__low", "interval"), ("fc__high", "interval"), ("is_few_sampled", "few_sampled"), ("is_forecast", "forecast")]
    assert [r[-1] for r in fc.rows] == [False, False, False, True, True]
    assert all(r[2] == r[1] for r in fc.rows if not r[-1]) and all(r[5] is None and r[6] is None for r in fc.rows)
    assert "fc: calculated over the answer's rows" in next(n for n in fc.notes if n.code == "SAMPLED")
    pj = engine.run({"measures": ["buyers", "p"], "by": ["cohort_month", "life_week"], "as_of": "2026-03-20", "formulas": {"p": "projected(buyers)"},
                     "sample": 0.5})
    assert [c["role"] for c in pj.to_dict()["columns"]][-6:] == ["interval"] * 4 + ["few_sampled", "estimate"]
    assert all(r[3] == r[2] and r[4] is not None for r in pj.rows if not r[-1])
    assert any(r[-1] for r in pj.rows) and all(r[2] is None and r[3] is not None and r[4] is None and r[5] is None for r in pj.rows if r[-1])


def test_a_guard_reads_the_sample_as_it_is(check):
    """arppu is empty where fewer than 20 customers bought, counted in the sample as it is, not in the estimate
    (Amplitude marks a low sample by the users sampled): in January 16 sampled customers of FR bought, 32 once scaled,
    so FR's arppu is empty there; DE's 20 show it. A ratio: read from the sample, no interval."""
    check({"measures": ["arppu"], "by": ["month", "country"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30", "sample": 0.5},
          f"""WITH o AS (SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m, c.country, o.customer_id, o.amount
                         FROM orders o JOIN customers c USING (customer_id)
                         WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' AND o.{SAMPLED.format(t='80000000')})
              SELECT m, country, CASE WHEN count(DISTINCT customer_id) >= 20 THEN sum(amount) / count(DISTINCT customer_id) END, NULL, NULL, NULL
              FROM o GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""", notes=2)


def test_a_measure_without_an_estimate_keeps_its_rows(check):
    """The campaigns used cannot be estimated from a sample of customers: empty, but in the rows the sample has orders
    in (DE and FR in these three days), as any measure's rows; not an answer without rows."""
    check({"measures": ["campaigns_used"], "by": ["country"], "period": ["2026-01-02", "2026-01-04"], "as_of": "2026-04-30", "sample": 0.5},
          f"""SELECT DISTINCT c.country, NULL, NULL, NULL, NULL FROM orders o JOIN customers c USING (customer_id)
              WHERE o.order_date BETWEEN DATE '2026-01-02' AND DATE '2026-01-04' AND o.{SAMPLED.format(t='80000000')} ORDER BY 1 NULLS LAST""",
          notes=2)


def test_a_nested_measure_over_a_formula_per_a_dimension_reads_the_scaled_inner_answer():
    """Per week within each month: aov of each week (a ratio, as the sample gives it) and twice the revenue of each week
    (a sum: scaled by 1 / 0.5 in the inner answer), then their minimum and maximum; no interval (nested). On DuckDB (the
    model has two more measures); the differential test checks such measures on every database."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"twice": {"expr": "revenue * 2"}, "top_week": {"agg": "max", "of": "twice", "per": "week"},
                        "low_aov_week": {"agg": "min", "of": "aov", "per": "week"}}
    want = f"""WITH o AS (SELECT * FROM orders WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {SAMPLED.format(t='80000000')}),
                    w AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, date_trunc('week', order_date) AS w,
                                 sum(amount) / count(*) AS aov, 2 * 2 * sum(amount) AS d FROM o GROUP BY 1, 2)
               SELECT m, max(d), min(aov), NULL, NULL, NULL, NULL, NULL FROM w GROUP BY 1 ORDER BY 1"""
    request = {"measures": ["top_week", "low_aov_week"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "sample": 0.5}
    import duckdb
    from conftest import DATA
    con = duckdb.connect()
    con.execute(DATA)
    rows = Engine(build(raw), con=con).run(request).rows
    expected = con.execute(want).fetchall()
    assert len(rows) == len(expected) == 3
    for g, w in zip(rows, expected):
        assert g[0] == w[0] and list(g[1:3]) == pytest.approx(list(w[1:3]), rel=1e-9) and g[3:] == w[3:]


def test_a_measure_read_on_its_starts_has_an_interval(check):
    """Subscriptions started, by month: a count of the customers' rows, scaled, with an interval from each customer's
    own count in the month (a customer with two subscriptions started weighs as one with two)."""
    check({"measures": ["new_subscriptions"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "sample": 0.5},
          f"""WITH e AS (SELECT CAST(date_trunc('month', started_on) AS DATE) AS m, customer_id, count(*) AS n FROM subscriptions
                         WHERE started_on BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {SAMPLED.format(t='80000000')} GROUP BY 1, 2)
              SELECT e.m, 2.0 * sum(n), 2 * sum(n) - {Z} * sqrt(2 * sum(n * n)), 2 * sum(n) + {Z} * sqrt(2 * sum(n * n)), any_value(f.few)
              FROM e JOIN ({few_sql("e", ["m"], ["n"])}) f USING (m) GROUP BY 1 ORDER BY 1""",
          notes=1)


def test_sample_1_leaves_out_the_rows_without_an_entity():
    """`sample: 1` is the sample of every entity: as any fraction, it leaves out an order of a guest and one of a
    customer the table does not have (SEMANTICS 12), so that the answer does not jump between 0.99 and 1."""
    import duckdb
    from conftest import DATA
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("""INSERT INTO orders VALUES (90001, NULL, 1, DATE '2026-02-03', 120.0, 'completed', NULL, 'EUR', NULL),
                                             (90002, 9001, 2, DATE '2026-02-04', 80.0, 'completed', NULL, 'EUR', NULL)""")
    engine = Engine.from_file(MODEL, con=con)
    request = {"measures": ["orders", "revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
    want = con.execute("""SELECT CAST(date_trunc('month', order_date) AS DATE), count(*), sum(amount) FROM orders
                          WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND customer_id IN (SELECT customer_id FROM customers)
                          GROUP BY 1 ORDER BY 1""").fetchall()
    for f in (1, 0.999999):
        got = [r[:3] for r in engine.run({**request, "sample": f}).rows]
        assert [r[0] for r in got] == [r[0] for r in want]
        assert [x for r in got for x in r[1:]] == pytest.approx([float(x) for r in want for x in r[1:]], rel=1e-5)
    assert engine.run(request).rows[1][1] == want[1][1] + 2        # without a sample: every order


@pytest.mark.parametrize("value", [0, -0.1, 1.5, "0.1", True, [0.1]])
def test_the_fraction_is_above_0_and_at_most_1(value):
    with pytest.raises(QueryError, match="sample: expected the fraction of the entities"):
        shop_engine("duckdb").compile({"measures": ["revenue"], "sample": value})


def test_a_model_without_an_entity_has_nothing_to_sample():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    plain = build({"name": "spend", "tables": {"ad_spend": {}}, "facts": {"spend": raw["facts"]["spend"] | {"joins": {}}},
                   "measures": {"spend": raw["measures"]["spend"]}})
    with pytest.raises(QueryError, match="sample: a sample is of entities"):
        Engine(plain).compile({"measures": ["spend"], "sample": 0.5})


def test_a_sampled_request_reads_no_rollup():
    """A rollup holds every customer: a sampled request reads the rows."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["rollups"] = {"daily": {"measures": ["revenue"], "dimensions": ["channel"]}}
    engine = Engine(build(raw), rollups={"daily": "2026-04-30"})
    request = {"measures": ["revenue"], "by": ["month"], "as_of": "2026-04-30"}
    assert engine.compile(request).rollups and "daily" in engine.compile(request).sql
    c = engine.compile({**request, "sample": 0.5})
    assert not c.rollups and "daily" not in c.sql


def _with_entity_values(dialect: str = "duckdb") -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["orders_placed"] = {"fact": "orders", "agg": "count_distinct", "expr": "order_id", "one_entity_per_value": True,
                                        "description": "orders, each of one customer"}
    raw["measures"]["orders_any"] = {"fact": "orders", "agg": "count_distinct", "expr": "order_id"}
    return Engine(build(raw), dialect=dialect)


def test_a_distinct_count_of_the_entities_own_values_is_scaled_as_a_count(con, backend):
    """`one_entity_per_value: true`: each order belongs to one customer, so the distinct orders add up over the customers: from
    half of them, scaled by 2, its variance (1 - 0.5) / 0.5^2 times the sum of each sampled customer's distinct orders
    squared, as a count's. The same count without the key is empty (NOT_ESTIMATED): campaigns would not add up."""
    engine = _with_entity_values(backend.name)
    c = engine.compile({"measures": ["orders_placed", "orders_any"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
                        "sample": 0.5})
    got = backend.query(c.sql) if backend.name != "duckdb" else con.execute(c.sql).fetchall()
    want = con.execute(f"""
        WITH e AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, count(DISTINCT order_id) AS n FROM orders
                   WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {SAMPLED.format(t='80000000')} GROUP BY 1, 2)
        SELECT m, 2.0 * sum(n), NULL, 2.0 * sum(n) - {Z} * sqrt(2 * sum(n * n)), 2.0 * sum(n) + {Z} * sqrt(2 * sum(n * n)), NULL, NULL
        FROM e GROUP BY 1 ORDER BY 1""").fetchall()
    assert len(got) == len(want) == 3
    for g, w in zip(got, want, strict=True):
        assert g[0] == w[0] and g[2] is None and g[5] is None and g[6] is None, g
        assert [float(x) for x in (g[1], g[3], g[4])] == pytest.approx([float(w[1]), float(w[3]), float(w[4])], rel=1e-9)
    assert [n.code for n in c.notes] == ["SAMPLED", "NOT_ESTIMATED"] and "orders_placed: scaled by 1 / 0.5, with a 95 % interval" in c.notes[0]


def test_entity_values_with_intervals_reads_each_customers_distinct_values(con):
    """With `intervals`, each customer's distinct orders in the row is its draw, as a count's rows: the interval of the
    distinct count is that of the count of orders (each order is one row here)."""
    engine = _with_entity_values()
    request = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": True}
    a = engine.run({**request, "measures": ["orders_placed"]}, con).rows
    b = engine.run({**request, "measures": ["orders"]}, con).rows
    assert [x for r in a for x in r[1:]] == pytest.approx([x for r in b for x in r[1:]]) and all(r[2] is not None for r in a)


@pytest.mark.parametrize("measure, message", [
    ({"fact": "orders", "agg": "count", "one_entity_per_value": True}, "one_entity_per_value marks a count_distinct"),
    ({"fact": "orders", "agg": "count_distinct", "expr": "customer_id", "one_entity_per_value": True}, "the entity itself adds up over the entities already"),
    ({"fact": "spend", "agg": "count_distinct", "expr": "campaign_id", "one_entity_per_value": True}, "spend has no entity"),
    ({"fact": "orders", "agg": "count_distinct", "expr": "order_id", "one_entity_per_value": "yes"}, "one_entity_per_value is true or false"),
])
def test_entity_values_is_checked_when_the_model_is_loaded(measure, message):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["x"] = measure
    with pytest.raises(ModelError, match=message):
        build(raw)


def _few_by_hand(con, fraction: float, measures: list[str]) -> dict:
    """is_few_sampled by week, by hand in Python: the sampled customers (md5 of the key in Python), each one's revenue,
    orders and 1 (a buyer) per week, then Cochran's rule on each measure's totals other than 0, the skewness pooled over
    the weeks (each week's moments about its own mean)."""
    import datetime as dt
    import hashlib
    t = f"{round(fraction * 16 ** 8):08x}"
    sampled = {c for (c,) in con.execute("SELECT customer_id FROM customers").fetchall() if hashlib.md5(str(c).encode()).hexdigest()[:8] < t}
    totals: dict = {}
    for c, day, amount in con.execute("SELECT customer_id, order_date, amount FROM orders WHERE order_date <= DATE '2026-04-30'").fetchall():
        if c in sampled:
            cell = totals.setdefault(day - dt.timedelta(days=day.weekday()), {}).setdefault(c, {"revenue": 0.0, "orders": 0, "buyers": 1})
            cell["revenue"] += float(amount)
            cell["orders"] += 1

    def pooled(m: str) -> float:          # g1^2 of the totals, their moments about each week's mean summed over the weeks
        p2 = p3 = big = squares = 0.0
        for by_c in totals.values():
            xs = [e[m] for e in by_c.values() if e[m] != 0]
            mean = sum(xs) / len(xs)
            p2, p3 = p2 + sum((x - mean) ** 2 for x in xs), p3 + sum((x - mean) ** 3 for x in xs)
            big, squares = big + len(xs), squares + sum(x * x for x in xs)
        return 0.0 if p2 <= 1e-9 * squares else (p3 / big) ** 2 / (p2 / big) ** 3
    g = {m: pooled(m) for m in measures}
    return {w: any((n := sum(1 for e in by_c.values() if e[m] != 0)) < 30 or n < 25 * g[m] for m in measures) for w, by_c in totals.items()}


def test_the_flag_of_cells_with_few_sampled_entities(con):
    """is_few_sampled, after the intervals: true where a measure's week holds fewer than 30 sampled customers, or fewer
    than 25 g1^2 (Cochran's rule, g1 the skewness of the customers' totals pooled over the weeks), checked against
    Python by hand. Revenue is skewed (one customer in 53 spends 40 times more): weeks with enough buyers and orders
    are flagged for it alone."""
    engine = Engine.from_file(MODEL, con=con)
    request = {"by": ["week"], "as_of": "2026-04-30", "sample": 0.5}
    for measures in (["revenue", "orders", "buyers"], ["orders", "buyers"]):
        answer = engine.run({**request, "measures": measures})
        assert answer.columns[-1] == "is_few_sampled" and answer.to_dict()["columns"][-1]["role"] == "few_sampled"
        want = _few_by_hand(con, 0.5, measures)
        got = {r[0]: r[-1] for r in answer.rows}
        assert got == {w: want.get(w, True) for w in got}, [(w, got[w], want.get(w)) for w in got if got[w] != want.get(w, True)]
        if measures[0] == "revenue":
            with_revenue = got
    assert sum(with_revenue.values()) > sum(got.values()) and not all(got.values())       # revenue's skewness flags weeks of their own
    whole = engine.run({**request, "measures": ["revenue"], "sample": 1})
    assert [r[-1] for r in whole.rows] == [False] * len(whole.rows)            # every customer read: exact
    assert "is_few_sampled: false (every entity is read" in whole.notes[0]


def test_the_flag_is_empty_without_a_measure_it_can_judge():
    """No measure with the sample's own interval (a ratio, a window), or the bootstrap's intervals: empty (`intervals` by
    the delta method: tests/test_noise_few.py)."""
    engine = shop_engine("duckdb")
    for request, says in (({"measures": ["aov", "buyers@last(7, day)"]}, "no measure has the sample's own interval"),
                          ({"measures": ["revenue"], "intervals": {"bootstrap": 20}}, "the bootstrap's intervals are its replicates' order statistics")):
        c = engine.compile({**request, "by": ["month"], "as_of": "2026-04-30", "sample": 0.25})
        assert c.columns[-1] == "is_few_sampled" and 'CAST(NULL AS BOOLEAN) AS "is_few_sampled"' in c.sql
        assert f"is_few_sampled: empty ({says}" in next(n for n in c.notes if n.code == "SAMPLED")


def test_the_flag_in_total_rows_and_its_name_is_taken():
    """Each total row is its own statement, with its own cells' flag; a formula cannot be named after the column."""
    c = shop_engine("duckdb").compile({"measures": ["orders"], "by": ["country"], "as_of": "2026-04-30", "sample": 0.5, "totals": True})
    assert c.columns == ("country", "orders", "orders__low", "orders__high", "is_few_sampled", "is_total")
    assert c.sql.count('AS "is_few_sampled"') >= 2
    with pytest.raises(QueryError, match="is_few_sampled"):
        shop_engine("duckdb").compile({"measures": ["is_few_sampled"], "formulas": {"is_few_sampled": "orders * 2"}, "as_of": "2026-04-30", "sample": 0.5})


def test_the_flag_is_true_in_a_total_without_a_value(con):
    """The total of the rows shown is empty for a measure that lifts `period`, and for one by some of the keys: no sampled entity stands in that cell, so it is
    flagged as every empty cell is, though each row above has over 60 sampled buyers. Values by hand, over every day up to as_of."""
    ref = "orders@ignore(period)"
    rows = Engine.from_file(MODEL, con=con).run({"measures": [ref], "by": ["country"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30", "sample": 0.5,
                                                 "sort": [ref, "desc"], "limit": 2, "totals": "shown"}).rows
    hand = con.execute("""SELECT c.country, 2 * count(*), count(DISTINCT o.customer_id) FROM orders o JOIN customers c USING (customer_id)
                          WHERE o.order_date <= DATE '2026-04-30' AND md5(c.customer_id::VARCHAR)[1:8] < '80000000' GROUP BY 1 ORDER BY 2 DESC LIMIT 2""").fetchall()
    assert min(n for _, _, n in hand) > 60
    assert [(r[0], r[1], *r[-2:]) for r in rows] == [*((c, n, False, False) for c, n, _ in hand), (None, None, True, True)]


def test_having_on_a_measure_the_sample_cannot_estimate_is_said():
    """The condition on campaigns (a distinct count of other values) keeps no row of the sample: the note names it though the
    answer does not show it; one the sample estimates has no such note."""
    engine = shop_engine("duckdb")
    asked = {"measures": ["revenue"], "by": ["month"], "as_of": "2026-04-30", "sample": 0.25}
    [note] = [n for n in engine.compile({**asked, "having": {"campaigns_used": {"gt": 0}, "orders": {"gt": 0}}}).notes if n.code == "NOT_ESTIMATED"]
    assert "having: campaigns_used: empty in every row" in str(note)
    assert "NOT_ESTIMATED" not in [n.code for n in engine.compile({**asked, "having": {"orders": {"gt": 0}}}).notes]
