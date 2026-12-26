"""`intervals`: each measure's interval from the customers' own totals, on every database (docs/design/noise.md).

The reference queries below sum each customer's totals per row by hand, then write each variance in its textbook form:
a total's sum of the customers' squared totals, a ratio's sum of squared residuals (a - R b)^2 over B^2 (not the
engine's expanded cross moments), a difference's sum of the customers' squared differences."""
from __future__ import annotations

import math
import random
import statistics
from fractions import Fraction

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, shop_engine

from maratus import Engine, QueryError, build
from maratus.builder.noise_kinds import level_z

Z = 1.959963984540054
SPAN = "order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"

# by month and in the totals row: revenue A, orders N, buyers B, arppu A / B (shown where B >= 20, the model's guard),
# aov A / N, spend exact, median_order without an interval
BY_MONTH = f"""
WITH o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, amount FROM orders WHERE {SPAN}),
     e AS (SELECT m, customer_id, sum(amount) AS a, count(*) AS n, FALSE AS total FROM o GROUP BY 1, 2
           UNION ALL SELECT NULL, customer_id, sum(amount), count(*), TRUE FROM o GROUP BY 2),
     c AS (SELECT total, m, sum(a) AS a, sum(n) AS n, count(*) AS b FROM e GROUP BY 1, 2),
     v AS (SELECT c.total, c.m, c.a, c.n, c.b, sum(e.a * e.a) AS va, sum(e.n * e.n) AS vn,
                  sum((e.a - c.a / c.b) * (e.a - c.a / c.b)) / (c.b * c.b) AS vr, sum((e.a - c.a / c.n * e.n) * (e.a - c.a / c.n * e.n)) / (c.n * c.n) AS vo
           FROM e JOIN c ON e.total = c.total AND e.m IS NOT DISTINCT FROM c.m GROUP BY 1, 2, 3, 4, 5),
     s AS (SELECT CAST(date_trunc('month', day) AS DATE) AS m, sum(cost) AS cost, FALSE AS total FROM ad_spend
           WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1
           UNION ALL SELECT NULL, sum(cost), TRUE FROM ad_spend WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'),
     md AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, median(amount) AS md, FALSE AS total FROM orders WHERE {SPAN} GROUP BY 1
            UNION ALL SELECT NULL, median(amount), TRUE FROM orders WHERE {SPAN})
SELECT v.m, v.a, v.n, v.b, CASE WHEN v.b >= 20 THEN v.a / v.b END, v.a / v.n, s.cost, md.md,
       v.a - {Z} * sqrt(v.va), v.a + {Z} * sqrt(v.va), v.n - {Z} * sqrt(v.vn), v.n + {Z} * sqrt(v.vn),
       v.b - {Z} * sqrt(v.b), v.b + {Z} * sqrt(v.b),
       CASE WHEN v.b >= 20 THEN v.a / v.b - {Z} * sqrt(v.vr) END, CASE WHEN v.b >= 20 THEN v.a / v.b + {Z} * sqrt(v.vr) END,
       v.a / v.n - {Z} * sqrt(v.vo), v.a / v.n + {Z} * sqrt(v.vo), s.cost, s.cost, NULL, NULL, v.total
FROM v JOIN s ON v.total = s.total AND v.m IS NOT DISTINCT FROM s.m JOIN md ON v.total = md.total AND v.m IS NOT DISTINCT FROM md.m
ORDER BY v.total, v.m"""


def test_totals_counts_ratios_from_the_customers_totals(check):
    """A customer with three orders in a month is one draw there: revenue's variance is the sum of the customers'
    squared revenue, orders' of their squared counts, buyers' their number (a Poisson count); arppu and aov are ratios
    of two of them, their variance the customers' squared residuals (the delta method with the covariance); spend has
    no customer (exact); a median has no interval. The totals row reads each customer's whole total."""
    check({"measures": ["revenue", "orders", "buyers", "arppu", "aov", "spend", "median_order"], "by": ["month"],
           "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": True, "totals": True}, BY_MONTH, notes=2)


def test_a_change_against_the_month_before_counts_the_customers_on_both_sides(check):
    """revenue@delta(-1, month): each customer's revenue this month minus last month (0 where absent), squared
    and summed: a customer who bought in both months counts their difference, not both totals. @relative_change, (A - B) / B:
    the residuals a - (A / B) b over B."""
    check({"measures": ["revenue@delta(-1, month)", "revenue@relative_change(-1, month)"], "by": ["month"],
           "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-04-30", "intervals": True},
          f"""WITH o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, amount FROM orders),
                   now AS (SELECT m, customer_id, sum(amount) AS a FROM o WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-01' GROUP BY 1, 2),
                   was AS (SELECT CAST(m + INTERVAL 1 MONTH AS DATE) AS m, customer_id, sum(amount) AS b FROM o
                           WHERE m BETWEEN DATE '2026-01-01' AND DATE '2026-03-01' GROUP BY 1, 2),
                   e AS (SELECT coalesce(now.m, was.m) AS m, coalesce(a, 0) AS a, coalesce(b, 0) AS b FROM now FULL JOIN was USING (m, customer_id)),
                   c AS (SELECT m, sum(a) AS a, sum(b) AS b FROM e GROUP BY 1),
                   v AS (SELECT c.m, c.a, c.b, sum((e.a - e.b) * (e.a - e.b)) AS vd, sum((e.a - c.a / c.b * e.b) * (e.a - c.a / c.b * e.b)) / (c.b * c.b) AS vc
                         FROM e JOIN c USING (m) GROUP BY 1, 2, 3)
              SELECT m, a - b, (a - b) / b, a - b - {Z} * sqrt(vd), a - b + {Z} * sqrt(vd), (a - b) / b - {Z} * sqrt(vc), (a - b) / b + {Z} * sqrt(vc)
              FROM v ORDER BY m""", notes=1)


def test_a_share_of_a_filter_counts_the_covariance_of_the_part_and_the_whole(check):
    """revenue@share(paid) is paid revenue over all revenue, by the same keys: each customer's paid revenue p and revenue
    a, the residuals p - S a over A. At 90 % (z = 1.644854)."""
    z = level_z(0.9)
    check({"measures": ["paid_share"], "by": ["country"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": 0.9},
          f"""WITH e AS (SELECT c.country, o.customer_id, sum(o.amount) AS a, coalesce(sum(o.amount) FILTER (WHERE k.channel = 'paid'), 0) AS p
                         FROM orders o JOIN customers c USING (customer_id) LEFT JOIN campaigns k USING (campaign_id) WHERE o.{SPAN} GROUP BY 1, 2),
                   s AS (SELECT country, sum(p) / sum(a) AS share, sum(a) AS a FROM e GROUP BY 1),
                   v AS (SELECT s.country, s.share, sum((e.p - s.share * e.a) * (e.p - s.share * e.a)) / (s.a * s.a) AS v
                             FROM e JOIN s ON e.country IS NOT DISTINCT FROM s.country GROUP BY 1, 2, s.a)
              SELECT country, share, share - {z} * sqrt(v), share + {z} * sqrt(v) FROM v ORDER BY 1 NULLS LAST""", notes=1)


def test_oracle_gives_the_same_rows_on_every_hard_parse(con, backend):
    """Oracle AI Database 26ai pushed one reader's filter into the rows of a CTE read twice (dialect_oracle_plans._unpushed),
    in some hard parses and not others, a different statement going wrong in each run: the totals by month took the
    rows without a customer (`customer_id IS NULL`) for every row (revenue 0), paid_share the paid filter for the whole
    too (1.0 in every country), the bootstrap's revenue 0. Each statement here is parsed afresh (a comment of its own)
    and its first columns compared with the rows by hand (docs/design/oracle.md, Wrong answers)."""
    tries = 30 if backend.name == "oracle" else 1
    engine = shop_engine(backend.name)
    span = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
    share = f"""SELECT c.country, sum(o.amount) FILTER (WHERE k.channel = 'paid') / sum(o.amount) FROM orders o LEFT JOIN customers c USING (customer_id)
                LEFT JOIN campaigns k USING (campaign_id) WHERE o.{SPAN} GROUP BY 1 ORDER BY 1 NULLS LAST"""
    sampled = "customer_id IN (SELECT customer_id FROM customers WHERE substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) < '80000000')"
    month = "CAST(date_trunc('month', order_date) AS DATE)"
    cases = [  # (request, the rows by hand, how many columns of the answer they give)
        ({"measures": ["paid_share"], "by": ["country"]}, share, 2),
        ({"measures": ["paid_share"], "by": ["country"], "intervals": 0.9}, share, 2),
        ({"measures": ["revenue", "orders", "buyers", "arppu", "aov", "spend", "median_order"], "by": ["month"], "intervals": True, "totals": True},
         BY_MONTH, 23),
        ({"measures": ["revenue", "buyers"], "by": ["month"], "sample": 0.5, "intervals": True},
         f"SELECT {month}, 2 * sum(amount), 2.0 * count(DISTINCT customer_id) FROM orders WHERE {SPAN} AND {sampled} GROUP BY 1 ORDER BY 1", 3),
        ({"measures": ["revenue", "arppu", "g"], "by": ["month"], "formulas": {"g": "greatest(revenue, spend)"}, "intervals": {"bootstrap": 20}},
         f"""WITH o AS (SELECT {month} AS m, sum(amount) AS r, count(DISTINCT customer_id) AS b FROM orders WHERE {SPAN} GROUP BY 1),
                  s AS (SELECT CAST(date_trunc('month', day) AS DATE) AS m, sum(cost) AS c FROM ad_spend
                        WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1)
             SELECT o.m, o.r, CASE WHEN o.b >= 20 THEN o.r / o.b END, greatest(o.r, s.c) FROM o LEFT JOIN s USING (m) ORDER BY 1""", 4)]
    wrong = []
    for request, reference, width in cases:
        sql, want = engine.compile({**request, **span}).sql, con.execute(reference).fetchall()
        assert len(want) > 2 and len(want[0]) == width
        for n in range(tries):
            got = backend.query(sql.replace("SELECT", f"SELECT /* parse {n} */", 1))
            same = len(got) == len(want) and all(
                all(x == pytest.approx(y, rel=1e-9, abs=1e-9) if isinstance(x, (int, float)) and isinstance(y, (int, float)) else x == y
                    for x, y in zip(g[:width], w)) for g, w in zip(got, want))
            if not same:
                wrong.append((request["measures"], n, got[:1]))
    assert not wrong, f"{len(wrong)} of {len(cases) * tries} hard parses gave other rows: {wrong[:3]}"


def test_a_sample_and_intervals_give_one_interval_with_both_errors(check):
    """With `sample: 0.5` the interval is of the process, the sample's error in it: the sampled customers' squared
    totals over f^2 = 0.25 (the sample's own error (1 - f) / f^2 plus the process's 1 / f, times the sum). is_few_sampled
    by Cochran's rule on the customers' totals (a buyer's 1 has no skewness: 30 of them are enough), the revenue's
    skewness pooled over the months (tests/test_noise_few.py has the rule's other shapes)."""
    sampled = "customer_id IN (SELECT customer_id FROM customers WHERE substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) < '80000000')"
    check({"measures": ["revenue", "buyers"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "sample": 0.5,
           "intervals": True},
          f"""WITH e AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, sum(amount) AS a FROM orders
                         WHERE {SPAN} AND {sampled} GROUP BY 1, 2),
                   c AS (SELECT m, sum(a) AS s1, sum(a * a) AS s2, sum(a * a * a) AS s3, count(*) AS n FROM e GROUP BY 1),
                   p AS (SELECT *, sum(s2 - s1 * s1 / n) OVER () AS p2, sum(s3 - 3 * s1 * s2 / n + 2 * s1 * s1 * s1 / (n * n)) OVER () AS p3,
                                sum(n) OVER () AS big, sum(s2) OVER () AS sq FROM c)
              SELECT m, 2 * s1, 2.0 * n, 2 * s1 - {Z} * sqrt(4 * s2), 2 * s1 + {Z} * sqrt(4 * s2),
                     2.0 * n - {Z} * sqrt(4.0 * n), 2.0 * n + {Z} * sqrt(4.0 * n),
                     NOT (n >= 30 AND (p2 * 1e9 <= sq OR n * p2 * p2 * p2 >= 25 * big * p3 * p3))
              FROM p ORDER BY 1""", notes=2)


def _model(**measures) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= measures
    return raw


def test_an_average_is_the_ratio_of_its_values_sum_and_count(con, backend):
    """An `avg` measure is S / N over its rows: per customer the sum of the amounts s and their number n, the residuals
    s - R n over N, as aov's; next to it a formula over it (twice the average: twice the interval's half-width)."""
    engine = Engine(build(_model(avg_order={"fact": "orders", "agg": "avg", "expr": "amount"})), dialect=backend.name)
    c = engine.compile({"measures": ["avg_order", "f"], "by": ["country"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
                        "formulas": {"f": "2 * avg_order"}, "intervals": True})
    got = backend.query(c.sql)
    want = con.execute(f"""WITH e AS (SELECT c.country, o.customer_id, sum(o.amount) AS s, count(*) AS n FROM orders o JOIN customers c USING (customer_id)
                                     WHERE o.{SPAN} GROUP BY 1, 2),
                               r AS (SELECT country, sum(s) / sum(n) AS r, sum(n) AS n FROM e GROUP BY 1),
                               v AS (SELECT r.country, r.r, sqrt(sum((e.s - r.r * e.n) * (e.s - r.r * e.n))) / r.n AS sd
                                     FROM e JOIN r ON e.country IS NOT DISTINCT FROM r.country GROUP BY 1, 2, r.n)
                           SELECT country, r, 2 * r, r - {Z} * sd, r + {Z} * sd, 2 * r - 2 * {Z} * sd, 2 * r + 2 * {Z} * sd FROM v ORDER BY 1 NULLS LAST""").fetchall()
    assert len(got) == len(want) == 4
    for g, w in zip(got, want):
        assert g[0] == w[0] and list(g[1:]) == pytest.approx(list(w[1:]), rel=1e-9)
    note = next(n for n in c.notes if n.code == "NOISE")
    assert "clusters: customers" in note
    assert ("avg_order, f: an average over rows that repeat customers; the interval clusters their rows by customers, "
            "and the dependence within another dimension (a product) is not counted") in note


def test_the_clusters_note_names_the_entity_and_the_dependence_left_out(con):
    """The NOISE note names what the interval is clustered by (the entity); a measure that is an average over rows that
    repeat it says that the dependence within another dimension (a product) is not counted. A sum has no such caveat."""
    engine = Engine.from_file(MODEL, con=con)
    base = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": True}
    sum_note = next(n for n in engine.compile({**base, "measures": ["revenue"]}).notes if n.code == "NOISE")
    assert "clusters: customers" in sum_note and "another dimension" not in sum_note


def test_a_guest_order_is_a_draw_of_its_own():
    """Orders without a customer: each one a unit (its amount squared), not one unit for all of them; an order of a
    customer the table does not have is that customer's (a key to group by)."""
    import duckdb
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("""INSERT INTO orders VALUES (90001, NULL, 1, DATE '2026-02-03', 120.0, 'completed', NULL, 'EUR', NULL),
                                             (90002, NULL, 2, DATE '2026-02-04', 80.0, 'completed', NULL, 'EUR', NULL),
                                             (90003, 9001, 2, DATE '2026-02-04', 50.0, 'completed', NULL, 'EUR', NULL),
                                             (90004, 9001, 2, DATE '2026-02-05', 30.0, 'completed', NULL, 'EUR', NULL)""")
    got = Engine.from_file(MODEL, con=con).run({"measures": ["revenue", "orders"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30",
                                                "intervals": True}).rows[0]
    a, n, va, vn = con.execute("""WITH e AS (SELECT customer_id, sum(amount) AS a, count(*) AS n FROM orders
                                             WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND customer_id IS NOT NULL GROUP BY 1
                                             UNION ALL SELECT NULL, amount, 1 FROM orders
                                             WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND customer_id IS NULL)
                                  SELECT sum(a), sum(n), sum(a * a), sum(n * n) FROM e""").fetchone()
    assert list(got) == pytest.approx([a, n, a - Z * math.sqrt(va), a + Z * math.sqrt(va), n - Z * math.sqrt(vn), n + Z * math.sqrt(vn)], rel=1e-9)


def test_columns_roles_and_notes(con):
    """Two columns after each measure; their role in the JSON is `interval`; the note lists the measures by what their
    interval is. A comparison whose interval holds 0 in some rows gets WITHIN_NOISE from the rows (engine.run)."""
    engine = Engine.from_file(MODEL, con=con)
    measures = ["revenue", "aov", "spend", "median_order", "buyers@last(7, day)", "revenue@total", "greatest_f"]     # revenue@total: one since step 6, a window since step 7
    c = engine.compile({"measures": measures, "by": ["month"], "as_of": "2026-04-30", "intervals": True,
                        "formulas": {"greatest_f": "greatest(revenue, spend)"}})
    assert c.columns == ("month", *measures, *(f"{m}__{end}" for m in measures for end in ("low", "high")))
    assert [n.code for n in c.notes] == ["NOISE"]
    assert c.notes[0] == ("95 % intervals (columns __low, __high) from the entities' own totals: each of customers one draw, its total in the row "
                          "(however many rows one has, it is one draw); clusters: customers; a measure of several instances by the delta method, with their covariance; "
                          # the engine's data profile finds no order amount below 0: revenue is never negative, and aov = revenue / orders
                          "revenue, aov, buyers@last(7, day), revenue@total: never negative, the low bound kept at 0 (where the normal interval passes "
                          "it, it is clipped there: approximate in those rows; note INTERVAL_CLIPPED); "
                          "revenue, aov, buyers@last(7, day), revenue@total: with an interval; spend: exact (no entity: its value in both columns); "
                          "median_order: no interval (a quantile or a standard deviation; the bootstrap gives one: `intervals: {bootstrap: 200}`); "
                          "greatest_f: no interval (its formula holds greatest, whose slope is not taken)")
    request = {"measures": ["revenue@delta(-1, month)", "orders"], "by": ["month"], "period": ["2026-02-01", "2026-04-30"],
               "as_of": "2026-04-30", "intervals": True}
    r = engine.run(request)
    assert [x["role"] for x in r.to_dict()["columns"]] == ["key", "measure", "measure", *["interval"] * 4]
    held = sum(1 for row in r.rows if row[3] <= 0 <= row[4])
    assert 0 < held < len(r.rows)
    assert r.notes[-1] == (f"revenue@delta(-1, month): its 95 % interval holds 0 in {held} of {len(r.rows)} rows: there the change "
                           f"is within the noise of the entities' own totals, not a rise or a fall")
    assert r.notes[-1].code == "WITHIN_NOISE"


@pytest.mark.parametrize("value", [0.4, 1, 1.5, "0.9", [0.9], 0])
def test_the_level_is_true_or_a_number_from_half_to_almost_one(value):
    with pytest.raises(QueryError, match="intervals: expected true"):
        shop_engine("duckdb").compile({"measures": ["revenue"], "intervals": value})


def test_false_is_no_intervals():
    c = shop_engine("duckdb").compile({"measures": ["revenue"], "intervals": False, "as_of": "2026-04-30"})
    assert c.columns == ("revenue",) and not c.notes


def test_the_values_are_those_without_intervals(con):
    """The parts' values do not change: the answer's measures are the same with and without intervals."""
    engine = Engine.from_file(MODEL, con=con)
    request = {"measures": ["revenue", "arpu@D7", "aov@completed", "retention"], "by": ["month", "country"], "as_of": "2026-04-30", "totals": True}
    plain = engine.run(request).rows
    noisy = engine.run({**request, "intervals": True}).rows
    assert [r[:2] + r[-1:] for r in noisy] == [r[:2] + r[-1:] for r in plain]
    for n, w in zip(noisy, plain):      # a sum in another order: the last bits
        assert [v is None for v in n[2:6]] == [v is None for v in w[2:6]]
        assert [v for v in n[2:6] if v is not None] == pytest.approx([v for v in w[2:6] if v is not None], rel=1e-12)


COVERAGE_MODEL = {
    "name": "coverage", "tables": {"customers": {"key": "customer_id"}},
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer_id"}},
    "dimensions": {"run": {"table": "customers", "expr": "run"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "buyers": {"fact": "orders", "agg": "count_distinct", "expr": "customer_id"},
                 "orders": {"fact": "orders", "agg": "count"}, "arppu": {"expr": "revenue / nullif(buyers, 0)"},
                 "avg_order": {"fact": "orders", "agg": "avg", "expr": "amount"}},
}


def _poisson(rng: random.Random, mean: float) -> int:
    k, p, u = 0, math.exp(-mean), rng.random()
    s = p
    while u > s:
        k += 1
        p *= mean / k
        s += p
    return k


def _simulated():
    """400 runs (a dimension of the customers), each a Poisson(200) number of customers, each with 1 + Poisson(1)
    orders of exponential amounts (mean 50), from a fixed seed."""
    import duckdb
    rng = random.Random(20261213)
    runs, customers, orders = [], [], []
    for run in range(400):
        for _ in range(_poisson(rng, 200)):
            c = len(customers) + 1
            customers.append(c)
            runs.append(run)
            for _ in range(1 + _poisson(rng, 1)):
                orders.append((c, rng.expovariate(1 / 50)))
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [customers, runs])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS amount, DATE '2026-01-05' AS day",
                [[c for c, _ in orders], [a for _, a in orders]])
    return con


def test_about_95_percent_of_the_intervals_hold_the_truth():
    """A simulation (_simulated): the expected revenue of a run is 200 * 2 * 50 = 20 000, its buyers 200, the revenue
    per buyer 100 and per order 50. One request by run gives 400 intervals of each; about 95 % must hold the expected
    value (a binomial count of 400 at 0.95 is within 0.92 and 0.98 with a probability above 0.999)."""
    con = _simulated()
    rows = Engine(build(COVERAGE_MODEL), con=con).run({"measures": ["revenue", "buyers", "arppu", "avg_order"], "by": ["run"], "as_of": "2026-01-31",
                                                       "intervals": True}).rows
    assert len(rows) == 400
    for j, truth in enumerate([20_000, 200, 100, 50]):
        held = sum(1 for r in rows if r[5 + 2 * j] <= truth <= r[6 + 2 * j]) / len(rows)
        assert 0.92 <= held <= 0.98, (j, held)


P = 2 ** 31 - 1
POISSON = [math.floor(P * sum(math.exp(-1) / math.factorial(i) for i in range(k + 1))) for k in range(10)]


def weights(key: str, replicates: int) -> list[int]:
    """A unit's Poisson(1) weight in each replicate, by hand: two numbers from its md5, u = (a + r b) mod P, the
    distribution function's thresholds at or below u."""
    import hashlib
    h = hashlib.md5(key.encode()).hexdigest()
    a, b = int(h[:8], 16) % P, int(h[8:16], 16) % P
    return [sum(1 for t in POISSON if (a + r * b) % P >= t) for r in range(1, replicates + 1)]


def centred(whole: dict, drawn: list[dict], agg: str) -> list[float]:
    """The sum or the average of the groups' values in each replicate (docs/design/noise.md, step 24), `whole` a group's own value,
    `drawn` the values of the groups drawn in a replicate: a group drawn in c of the R replicates counts R / c times, its
    values moved so that their mean is its own value; one without a value of its own counts in none."""
    of = {g: [d[g] for d in drawn if g in d] for g in whole}
    out = []
    for d in drawn:
        there = [(len(drawn) / len(of[g]), x - sum(of[g]) / len(of[g]) + whole[g]) for g, x in d.items() if g in whole]
        out.append(sum(k * x for k, x in there) / (sum(k for k, _ in there) if agg == "avg" else 1))
    return out


def order_statistics(values: list[float], level: float) -> tuple[float, float]:
    """The replicates' values at the ranks ceil(n (1 - level) / 2) and n + 1 minus it (1-based)."""
    v = sorted(values)
    k = max(1, math.ceil(len(v) * (1 - Fraction(str(level))) / 2))
    return v[k - 1], v[len(v) - k]


def test_the_poisson_bootstrap_by_hand(con, backend):
    """200 replicates: each customer weighted in each by a Poisson(1) count from the md5 of its key (as text) and the
    replicate's number; revenue, arppu (its guard reads the answer's buyers) and a formula without a slope
    (greatest(revenue, spend): spend is exact) per replicate, the 2.5 % and 97.5 % order statistics. Computed here in
    Python from the orders; every database must pick the same replicates."""
    engine = shop_engine(backend.name)
    request = {"measures": ["revenue", "arppu", "g"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
               "formulas": {"g": "greatest(revenue, spend)"}, "intervals": {"bootstrap": 200}}
    got = backend.query(engine.compile(request).sql)
    per: dict = {}
    for m, c, a in con.execute(f"SELECT CAST(date_trunc('month', order_date) AS DATE), customer_id, sum(amount) FROM orders WHERE {SPAN} GROUP BY 1, 2").fetchall():
        per.setdefault(m, {})[c] = a
    spend = dict(con.execute("SELECT CAST(date_trunc('month', day) AS DATE), sum(cost) FROM ad_spend "
                             "WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1").fetchall())
    assert [r[0] for r in got] == sorted(per)
    for row in got:
        m, cs = row[0], per[row[0]]
        w = {c: weights(str(c), 200) for c in cs}
        rev = [sum(w[c][r] * a for c, a in cs.items()) for r in range(200)]
        buy = [sum(w[c][r] for c in cs) for r in range(200)]
        want = [*order_statistics(rev, 0.95), *(order_statistics([x / b for x, b in zip(rev, buy) if b], 0.95) if len(cs) >= 20 else (None, None)),
                *order_statistics([max(x, spend[m]) for x in rev], 0.95)]
        assert list(row[4:]) == pytest.approx(want, rel=1e-9), m


def test_the_bootstrap_of_a_state_whose_data_start_is_read(con, backend):
    """A state read on one day is empty before the data start, a query of its own inside the measure's value: its column
    is that query's, not the answer row's (22 Dec 2026: the database refused `g.lo`). The open tickets of a day by hand."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["open_tickets"], "as_of": "2026-02-11", "intervals": {"bootstrap": 200}}).sql)
    per = dict(con.execute("SELECT customer_id, count(*) FROM tickets WHERE CAST(opened_at AS DATE) <= DATE '2026-02-11' "
                           "AND (closed_at IS NULL OR CAST(closed_at AS DATE) > DATE '2026-02-11') GROUP BY 1").fetchall())
    drawn = {c: weights(str(c), 200) for c in per}
    want = order_statistics([sum(drawn[c][r] * n for c, n in per.items()) for r in range(200)], 0.95)
    assert list(got[0]) == pytest.approx([sum(per.values()), *want])


def test_the_bootstrap_of_a_comparison_read_from_its_rows(con, backend):
    """A spread of two months in one measure: two instances read from their rows, each with a CTE of its own (22 Dec
    2026: both were `bw0`). Each replicate repeats a customer's orders as often as it draws the customer."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["order_spread@delta(-1, month)"], "period": ["2026-03-01", "2026-03-31"],
                                                           "as_of": "2026-04-30", "intervals": {"bootstrap": 100}}).sql)
    months = [con.execute(f"SELECT customer_id, amount FROM orders WHERE date_trunc('month', order_date) = DATE '{m}'").fetchall()
              for m in ("2026-03-01", "2026-02-01")]
    drawn = {c: weights(str(c), 100) for rows in months for c, _ in rows if c is not None}
    assert all(c is not None for rows in months for c, _ in rows)

    def spread(rows, r=None):
        return statistics.stdev([float(x) for c, x in rows for _ in range(1 if r is None else drawn[c][r])])
    want = order_statistics([spread(months[0], r) - spread(months[1], r) for r in range(100)], 0.95)
    assert list(got[0]) == pytest.approx([spread(months[0]) - spread(months[1]), *want], rel=1e-6)


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 50}])
def test_a_dormant_row_has_no_interval_of_a_total(con, backend, intervals):
    """No order is a dormant customer's: the value is empty, and so are its ends (22 Dec 2026: the bootstrap gave 0 and 0)."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["revenue", "aov"], "by": ["month", "lifecycle_month"], "intervals": intervals,
                                                           "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30",
                                                           "filters": {"lifecycle_month": ["returning", "dormant"]}}).sql)
    assert {r[1] for r in got} == {"returning", "dormant"}
    for r in got:
        assert [x is None for x in r[2:8]] == [r[1] == "dormant"] * 6, r


def test_the_bootstrap_holds_the_truth_about_as_often_as_its_level():
    """The simulation above with 100 replicates: the bootstrap's intervals of revenue and of the revenue per buyer hold
    the expected value in about 95 % of the 400 runs, as the delta method's do."""
    con = _simulated()
    rows = Engine(build(COVERAGE_MODEL), con=con).run({"measures": ["revenue", "arppu"], "by": ["run"], "as_of": "2026-01-31",
                                                       "intervals": {"bootstrap": 100}}).rows
    for j, truth in enumerate([20_000, 100]):
        held = sum(1 for r in rows if r[3 + 2 * j] <= truth <= r[4 + 2 * j]) / len(rows)
        assert 0.92 <= held <= 0.98, (j, held)


def test_the_bootstrap_takes_20_to_1000_replicates():
    with pytest.raises(QueryError, match="`replicates` is now `bootstrap`"):
        shop_engine("duckdb").compile({"measures": ["revenue"], "intervals": {"replic" + "ates": 100}})
    for bad in (10, 1001, 200.5, True, "200"):
        with pytest.raises(QueryError, match="intervals.bootstrap: a whole number from 20 to 1000"):
            shop_engine("duckdb").compile({"measures": ["revenue"], "intervals": {"bootstrap": bad}})
    with pytest.raises(QueryError, match="intervals: unknown key 'method'"):
        shop_engine("duckdb").compile({"measures": ["revenue"], "intervals": {"method": "bootstrap"}})


def test_the_bootstrap_note_and_what_it_leaves_without_an_interval(con):
    """Any formula of the row's own values has an interval (greatest too); a calculation over the rows of the answer
    (running) is computed again per replicate (step 8), a window over dates has one (step 7)."""
    engine = Engine.from_file(MODEL, con=con)
    measures = ["revenue", "spend", "greatest_f", "rr", "buyers@last(7, day)"]
    r = engine.run({"measures": measures, "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
                    "intervals": {"level": 0.9, "bootstrap": 50}, "formulas": {"greatest_f": "greatest(revenue, spend)", "rr": "running(revenue)"}})
    assert [n.code for n in r.notes] == ["NOISE"]
    assert r.notes[0] == ("90 % intervals (columns __low, __high) from the entities' own totals: each of customers one draw, its total in the row "
                          "(however many rows one has, it is one draw); clusters: customers; by the Poisson bootstrap: 50 replicates, each entity weighted by a Poisson(1) "
                          "count drawn from its key's hash and the replicate, the interval between the replicates' 5 % and 95 % order statistics; "
                          "revenue, greatest_f, rr, buyers@last(7, day): with an interval; spend: exact (no entity: its value in both columns)")
    for row in r.rows:
        revenue, spend, greatest_f, rr = row[1:5]
        low = dict(zip(measures, row[6::2]))
        high = dict(zip(measures, row[7::2]))
        assert low["revenue"] < revenue < high["revenue"] and low["spend"] == high["spend"] == spend
        assert low["greatest_f"] < greatest_f < high["greatest_f"]
        assert low["rr"] < rr < high["rr"]


def _quantile(values: list[float], q: float) -> float | None:
    """PERCENTILE_CONT of a list (each value as often as it is in it)."""
    v = sorted(values)
    if not v:
        return None
    h = q * (len(v) - 1)
    lo = math.floor(h)
    return v[lo] + (h - lo) * (v[min(lo + 1, len(v) - 1)] - v[lo])


@pytest.mark.parametrize(("replicates", "level", "rank"), [(40, 0.95, 1), (80, 0.95, 2), (200, 0.95, 5), (100, 0.99, 1), (200, 0.99, 1), (400, 0.99, 2), (100, 0.9, 5), (30, 0.95, 1)])
def test_a_rank_that_is_a_whole_number(replicates, level, rank):
    """n (1 - L) / 2 is a whole number, or just over one: 200 * 0.05 / 2 = 5, in floats 5.000000000000004, whose ceil is 6. Four people who paid 1,
    10, 100 and 1000: of 40 replicates the lowest are 0, 1, 3 and the highest 3002, 3011, 3031, so the 95 % interval is 0 to 3031, not 1 to 3011."""
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT i AS customer_id, DATE '2026-01-01' AS first_day, 0 AS run FROM range(4) r(i)")
    con.execute("CREATE TABLE orders AS SELECT customer_id, first_day AS day, 10 ** customer_id AS amount FROM customers")
    request = {"measures": ["revenue"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-01-31", "intervals": {"bootstrap": replicates, "level": level}}
    (_, lo, hi), = Engine(build(COVERAGE_MODEL), con=con).run(request).rows
    w = [weights(str(c), replicates) for c in range(4)]
    paid = sorted(sum(10 ** c * w[c][r] for c in range(4)) for r in range(replicates))
    assert (lo, hi) == (paid[rank - 1], paid[-rank]) == order_statistics(paid, level)
    if replicates == 40:
        assert (paid[:3], paid[-3:], lo, hi) == ([0, 1, 3], [3002, 3011, 3031], 0, 3031)


def test_the_bootstrap_reads_a_median_from_the_rows(con, backend):
    """A median has no slope: in each replicate every order counts as often as its customer's weight (the median of the
    orders repeated so, PERCENTILE_CONT), then the order statistics; by hand in Python."""
    request = {"measures": ["median_order"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-30",
               "intervals": {"bootstrap": 100, "level": 0.9}}
    got = backend.query(shop_engine(backend.name).compile(request).sql)
    per: dict = {}
    for m, c, a in con.execute("SELECT CAST(date_trunc('month', order_date) AS DATE), customer_id, amount FROM orders "
                                  "WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'").fetchall():
        per.setdefault(m, []).append((c, a))
    assert [r[0] for r in got] == sorted(per)
    for row in got:
        rows = per[row[0]]
        w = {c: weights(str(c), 100) for c in {c for c, _ in rows}}
        med = [_quantile([a for c, a in rows for _ in range(w[c][r])], 0.5) for r in range(100)]
        assert list(row[2:]) == pytest.approx(order_statistics(med, 0.9), rel=1e-9), row[0]


# shrunk(x, n) by hand: per partition the pooled rate mu, the weighted spread S = sum n (x / n - mu)^2, the moment
# estimate of the intraclass correlation rho (Kleinman's), the prior Beta(a, b) with a + b = 1 / rho - 1, and the
# posterior mean (x + a) / (n + a + b) of each group
SHRUNK = """
     p AS (SELECT {part}, sum(x) / sum(n) AS mu, sum(n) AS nn, sum(n * n) AS q, count(*) AS k FROM g WHERE n > 0 GROUP BY {part}),
     r AS (SELECT {part}, p.mu, (sum(g.n * (g.x / g.n - p.mu) * (g.x / g.n - p.mu)) / (p.mu * (1 - p.mu)) - (p.k - 1))
                              / (p.nn - p.q / p.nn - (p.k - 1)) AS rho
           FROM g JOIN p USING ({part}) WHERE g.n > 0 GROUP BY {part}, p.mu, p.nn, p.q, p.k),
     s AS (SELECT g.*, CASE WHEN g.n > 0 THEN (g.x + r.mu * (1 / r.rho - 1)) / (g.n + 1 / r.rho - 1) END AS shrunk FROM g LEFT JOIN r USING ({part}))"""


def test_a_rate_shrunk_towards_the_rate_of_the_rows_beside_it(check):
    """shrunk(refunds, orders) by month and agency: each agency's refund rate pulled towards the month's, by the
    beta-binomial model with its prior from the method of moments (rho between 0 and 1 here: 0.17-0.20); in the totals
    row empty, with a note."""
    rows = check({"measures": ["orders@refunded", "orders", "s"], "by": ["month", "agency"], "period": ["2026-01-01", "2026-03-31"],
                  "as_of": "2026-04-30", "totals": True, "formulas": {"s": "shrunk(orders@refunded, orders)"}},
                 f"""WITH g AS (SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m, a.agency, CAST(count(*) FILTER (WHERE o.status = 'refunded') AS DOUBLE) AS x,
                                       CAST(count(*) AS DOUBLE) AS n
                                FROM orders o LEFT JOIN campaigns c ON c.campaign_id = o.campaign_id LEFT JOIN agencies a ON a.agency_id = c.agency_id
                                WHERE o.{SPAN} GROUP BY 1, 2), {SHRUNK.format(part="m")}
                     SELECT m, agency, x, n, shrunk, FALSE FROM s
                     UNION ALL SELECT NULL, NULL, sum(x), sum(n), NULL, TRUE FROM g ORDER BY 6, 1, 2 NULLS LAST""", notes=1)
    assert all(abs(r[4] - r[2] / r[3]) > 1e-6 for r in rows[:-1])        # every agency moved


def test_a_small_group_is_pulled_more_than_a_large_one(check):
    """By day, every day a group of its own (`by` without another key: every row): a day of 8 orders goes to the
    quarter's rate, a day without orders is empty."""
    rows = check({"measures": ["orders@refunded", "orders", "s"], "by": ["day"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
                  "formulas": {"s": "shrunk(orders@refunded, orders)"}},
                 f"""WITH d AS (SELECT CAST(range AS DATE) AS day FROM range(DATE '2026-01-01', DATE '2026-04-01', INTERVAL 1 DAY)),
                          g AS (SELECT d.day, 1 AS one, CAST(count(o.order_id) FILTER (WHERE o.status = 'refunded') AS DOUBLE) AS x, CAST(count(o.order_id) AS DOUBLE) AS n
                                FROM d LEFT JOIN orders o ON o.order_date = d.day GROUP BY 1), {SHRUNK.format(part="one")}
                     SELECT day, x, n, shrunk FROM s ORDER BY 1""")
    assert rows[0][2] == 0 and rows[0][3] is None


def test_shrunk_takes_n_and_keys_of_by():
    engine = shop_engine("duckdb")
    with pytest.raises(QueryError, match="'channel' is not allowed"):
        engine.compile({"measures": ["s"], "by": ["channel"], "formulas": {"s": "shrunk(orders@refunded, channel)"}})
    with pytest.raises(QueryError, match="country is not a key of `by`"):
        engine.compile({"measures": ["s"], "by": ["channel"], "formulas": {"s": "shrunk(orders@refunded, orders, country)"}})
    with pytest.raises(QueryError, match="shrunk\\(x, n\\): x and n are measures"):
        engine.compile({"measures": ["s"], "by": ["month"], "formulas": {"s": "shrunk(running(orders@refunded), orders)"}})
