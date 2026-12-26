"""Nested measures over a formula or per a calendar grain, and dimensions from any measure: the engine against SQL
written by hand on the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, build

M = "CAST(date_trunc('month', {}) AS DATE)"
AS_OF = "2026-03-20"


def engine_with(dimensions: dict | None = None, measures: dict | None = None) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"] |= dimensions or {}
    raw["measures"] |= measures or {}
    return Engine(build(raw))


def rows_equal(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert g == tuple(pytest.approx(v, rel=1e-9, abs=1e-9) if isinstance(v, float) else v for v in w), (g, w)


# per customer: revenue / orders, by the month of the orders
EACH = f"SELECT {M.format('order_date')} AS m, customer_id, sum(amount) / count(*) AS r FROM orders GROUP BY 1, 2"


def test_a_nested_measure_over_a_formula_computes_the_formula_per_customer(check, con):
    """median_aov: each customer's revenue and orders of the month, then their ratio, then the median over customers; not the
    ratio of the medians, and avg_aov (an average of ratios) is not aov (a ratio of sums)."""
    got = check({"measures": ["median_aov", "avg_aov", "aov"], "by": ["month"]},
                f"""WITH c AS ({EACH}), a AS (SELECT {M.format('order_date')} AS m, sum(amount) / count(*) AS r FROM orders GROUP BY 1)
                    SELECT c.m, quantile_cont(c.r, 0.5), avg(c.r), any_value(a.r) FROM c JOIN a USING (m) GROUP BY 1 ORDER BY 1""")
    medians = con.execute(f"""SELECT quantile_cont(s, 0.5) / quantile_cont(n, 0.5) FROM (SELECT {M.format('order_date')} m, customer_id,
                                     sum(amount) s, count(*) n FROM orders GROUP BY 1, 2) GROUP BY m ORDER BY m""").fetchall()
    assert all(r[1] != pytest.approx(w[0]) for r, w in zip(got, medians))      # the data tells a median of ratios from a ratio of medians
    assert all(r[2] != pytest.approx(r[3]) for r in got)                       # ... and an average of ratios from a ratio of sums


def test_a_nested_formula_over_two_facts_takes_the_context(check):
    """avg of arpu@D30 per customer: revenue of the first 30 days over the cohort size of one (the anchor fact), a customer
    with no order in those days counting 0; by acquisition channel, only cohorts that lived 30 days."""
    check({"measures": ["avg_aov@D30@acq_paid", "new_customers@D30@acq_paid"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""WITH c AS (SELECT cu.customer_id, cu.first_order_date f FROM customers cu JOIN campaigns ca ON ca.campaign_id = cu.acq_campaign_id
                         WHERE ca.channel = 'paid' AND cu.first_order_date <= DATE '{AS_OF}' - 29),
                  r AS (SELECT c.customer_id, {M.format('c.f')} m, sum(o.amount) / count(*) v FROM c JOIN orders o USING (customer_id)
                        WHERE o.order_date - c.f < 30 GROUP BY 1, 2)
             SELECT {M.format('c.f')} m, (SELECT avg(v) FROM r WHERE r.m = {M.format('c.f')}), count(*) FROM c GROUP BY 1 ORDER BY 1""", notes=1)


def test_a_trim_ranks_customers_in_the_row_of_the_answer_not_in_a_group(check, con):
    """median_aov@no_whales by cohort month: whales are the customers above the 99th percentile of revenue in their cohort
    month, as for any measure; ranked within a group of one customer, nobody would be left out."""
    score = f"SELECT {M.format('cu.first_order_date')} m, o.customer_id, sum(o.amount) s FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1, 2"
    got = check({"measures": ["median_aov@no_whales", "median_aov"], "by": ["cohort_month"]},
                f"""WITH s AS ({score}), q AS (SELECT m, quantile_cont(s, 0.99) h FROM s GROUP BY 1),
                         c AS (SELECT {M.format('cu.first_order_date')} m, o.customer_id, sum(amount) / count(*) r
                               FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1, 2)
                    SELECT c.m, quantile_cont(c.r, 0.5) FILTER (WHERE s.s <= q.h), quantile_cont(c.r, 0.5)
                    FROM c JOIN s USING (m, customer_id) JOIN q USING (m) GROUP BY 1 ORDER BY 1""", notes=1)
    assert any(r[1] != pytest.approx(r[2]) for r in got)


def test_a_nested_measure_per_day_averages_the_days_with_rows(check, con):
    """daily_revenue: the revenue of each day, then the average over the days of the month that have orders; a quiet day
    is not counted, as DAX's AVERAGEX skips a blank day and Cube's multi-stage measure has no group for it."""
    got = check({"measures": ["daily_revenue@refunded@de", "revenue@refunded@de", "daily_revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"]},
                f"""WITH d AS (SELECT o.order_date d, sum(amount) FILTER (WHERE status = 'refunded' AND cu.country = 'DE') r, sum(amount) a
                               FROM orders o JOIN customers cu USING (customer_id) WHERE o.order_date <= DATE '2026-03-31' GROUP BY 1)
                    SELECT {M.format('d')} m, avg(r), coalesce(sum(r), 0), avg(a) FROM d GROUP BY 1 ORDER BY 1""")
    days = con.execute("SELECT count(*) FROM range(DATE '2026-01-01', DATE '2026-04-01', INTERVAL 1 DAY)").fetchone()[0]
    assert sum(r[2] for r in got) / days != pytest.approx(sum(r[1] for r in got) / len(got))   # quiet days are left out


def test_a_nested_measure_with_all_gives_its_value_to_every_row(check):
    """median_aov@total(country) by month and country: the median customer of the month, in every country's row."""
    check({"measures": ["median_aov@total(country)", "revenue"], "by": ["month", "country"], "period": ["2026-01-01", "2026-02-28"]},
          f"""WITH c AS ({EACH}), a AS (SELECT m, quantile_cont(r, 0.5) v FROM c GROUP BY 1)
              SELECT {M.format('order_date')} m, cu.country, any_value(a.v), sum(amount) FROM orders o JOIN customers cu USING (customer_id)
              JOIN a ON a.m = {M.format('order_date')} WHERE order_date <= DATE '2026-02-28' GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""")


def test_a_nested_formula_is_explained(engine):
    """(With a window over dates: tests/test_nested_contexts.py; refused until 11 Dec 2026.)"""
    assert engine.explain("median_aov@paid").splitlines()[1] == (
        "  median_aov@paid: median over every entity with rows of (revenue@paid / NULLIF(orders@paid, 0)), counted per entity")
    assert engine.compile({"measures": ["median_aov@last(7, day)"], "by": ["week"]}).sql
    daily = next(x for x in engine.catalog()["measures"] if x["name"] == "daily_revenue")
    assert daily["per"] == "day" and "country" in daily["dimensions"]


# --- dimensions from any measure

PER_CUSTOMER = f"""SELECT cu.customer_id, cu.first_order_date f,
                          CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN
                               (SELECT sum(amount) / count(*) FROM orders o WHERE o.customer_id = cu.customer_id AND o.order_date <= DATE '{AS_OF}') END v
                   FROM customers cu"""


def test_a_dimension_from_a_formula_per_customer_in_bins(check):
    """customer_aov = aov per customer as of 20 March, in bins by their lower edge: 0, 50, 100, 200; a customer who came
    after as_of has no value."""
    bin_ = "CASE WHEN v >= 200 THEN 200 WHEN v >= 100 THEN 100 WHEN v >= 50 THEN 50 WHEN v >= 0 THEN 0 END"
    check({"measures": ["new_customers", "revenue"], "by": ["customer_aov"], "as_of": AS_OF},
          f"""WITH c AS (SELECT customer_id, f, {bin_} b FROM ({PER_CUSTOMER}))
              SELECT c.b, count(DISTINCT c.customer_id), sum(o.amount) FROM c JOIN orders o USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    check({"measures": ["revenue"], "by": ["month"], "filters": {"customer_aov": {"between": [100, None]}}, "as_of": AS_OF},
          f"""SELECT {M.format('o.order_date')}, sum(o.amount) FROM orders o JOIN ({PER_CUSTOMER}) c USING (customer_id) WHERE c.v >= 100
              GROUP BY 1 ORDER BY 1""")


def engine_on(backend, dimensions: dict, tables: dict | None = None, measures: dict | None = None) -> Engine:
    """The shop's model with more dimensions (and measures), writing SQL for the backend."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"] |= dimensions
    raw["measures"] |= measures or {}
    return Engine(build(raw), tables, dialect=backend.name)


def test_a_dimension_from_a_trimmed_and_a_shifted_measure(backend, con):
    """kept = orders@no_whales per customer: whales (by revenue) are ranked over every customer (no breakdown), and a whale
    is left out of the measure: empty, as DAX's CALCULATE gives BLANK for a row its filters leave out (not 0, the value of
    a customer kept without orders); before = orders@shift(-1, month): the rows a month before as_of, a customer as it was.
    Counts, so that the keys do not depend on the last bit of a sum computed twice."""
    engine = engine_on(backend, {"kept": {"measure": "orders@no_whales"}, "before": {"measure": "orders@shift(-1, month)"}})
    got = backend.query(engine.sql({"measures": ["new_customers", "revenue"], "by": ["kept", "before"], "as_of": AS_OF, "fill": False}))
    want = known(con, AS_OF).execute(f"""
        WITH s AS (SELECT customer_id, sum(amount) s, count(*) n FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1),
             w AS (SELECT customer_id FROM s WHERE s > (SELECT quantile_cont(s, 0.99) FROM s)),
             c AS (SELECT cu.customer_id, CASE WHEN cu.first_order_date <= DATE '{AS_OF}' AND w.customer_id IS NULL THEN coalesce(s.n, 0) END k,
                          CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN (SELECT count(*) FROM orders o
                               WHERE o.customer_id = cu.customer_id AND o.order_date + INTERVAL 1 MONTH <= DATE '{AS_OF}') END b
                   FROM customers cu LEFT JOIN s USING (customer_id) LEFT JOIN w USING (customer_id))
        SELECT c.k, c.b, count(DISTINCT c.customer_id), sum(o.amount) FROM c JOIN orders o USING (customer_id)
        GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2 NULLS LAST""").fetchall()
    rows_equal(got, want)
    assert any(r[0] is None and r[1] and r[1] > 0 for r in got)       # a whale: kept empty, though it had orders before


def test_a_measure_that_leaves_an_entity_out_is_empty_for_it(backend, con):
    """A base measure whose own conditions leave a customer out is empty for that customer, not 0: a trim (top), a filter on
    the customer's own dimensions (country, the channel that brought them), in a base measure and in a formula. A filter on
    the rows (the order's channel or status) leaves rows out, not the customer: 0 without such rows. Not lived: empty.
    Counts and bins, so that the keys do not depend on the last bit of a sum."""
    aov = {"bins": [0, 50, 100, 200]}
    engine = engine_on(backend, {"de_orders": {"measure": "orders@de"}, "de_aov": {"measure": "aov@de", **aov},
                                 "acq_orders": {"measure": "orders@acq_paid@refunded"}, "paid_orders": {"measure": "orders@paid"},
                                 "top_aov": {"measure": "aov@no_top1", **aov}})
    per = f"""SELECT cu.customer_id, cu.first_order_date <= DATE '{AS_OF}' AS old, cu.country = 'DE' AS de, ca.channel = 'paid' AS acq,
                     t.customer_id IS NOT NULL AS top, coalesce(s.s, 0) s, coalesce(s.n, 0) n, coalesce(s.nr, 0) nr, coalesce(s.np, 0) np
              FROM customers cu LEFT JOIN campaigns ca ON ca.campaign_id = cu.acq_campaign_id
              LEFT JOIN (SELECT o.customer_id, sum(o.amount) s, count(*) n, count(*) FILTER (WHERE o.status = 'refunded') nr,
                                count(*) FILTER (WHERE oc.channel = 'paid') np
                         FROM orders o JOIN campaigns oc ON oc.campaign_id = o.campaign_id WHERE o.order_date <= DATE '{AS_OF}' GROUP BY 1) s
                     USING (customer_id)
              LEFT JOIN (SELECT customer_id FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY sum(amount) DESC, customer_id LIMIT 1) t
                     USING (customer_id)
              WHERE cu.first_order_date <= DATE '{AS_OF}'"""           # a customer whose first order comes after as_of is not known yet
    bins = "CASE WHEN {0} >= 200 THEN 200 WHEN {0} >= 100 THEN 100 WHEN {0} >= 50 THEN 50 WHEN {0} >= 0 THEN 0 WHEN {0} < 0 THEN '-Infinity'::DOUBLE END"
    values = f"""SELECT customer_id, CASE WHEN old AND de THEN n END de_orders, {bins.format("CASE WHEN old AND de THEN s / nullif(n, 0) END")} de_aov,
                        CASE WHEN old AND acq THEN nr END acq_orders, CASE WHEN old THEN np END paid_orders,
                        {bins.format("CASE WHEN old AND NOT top THEN s / nullif(n, 0) END")} top_aov FROM ({per}) p"""
    for keys in (["de_orders", "acq_orders"], ["de_aov", "paid_orders"], ["top_aov"]):
        got = backend.query(engine.sql({"measures": ["new_customers"], "by": keys, "as_of": AS_OF, "fill": False}))
        cols = ", ".join(keys)
        want = con.execute(f"SELECT {cols}, count(*) FROM ({values}) v GROUP BY ALL ORDER BY {', '.join(f'{k} NULLS LAST' for k in keys)}").fetchall()
        rows_equal(got, want)
        if keys[0] == "de_orders":       # the data tells a customer left out (empty) from one kept without such rows (0)
            assert any(r[0] is None for r in got) and any(r[1] == 0 for r in got) and any(r[1] is None for r in got)
        if keys[0] == "de_aov":
            assert any(r[1] == 0 for r in got) and any(r[0] is None and r[1] for r in got)


def test_a_note_names_the_entities_a_dimension_from_a_measure_leaves_out():
    """Entities a dimension's measure leaves out have no value of it (the empty row, not 0): a note says so and why (a
    trim, a condition on the customer's own dimensions), wherever the dimension is read (a breakdown, a filter, a
    modifier's condition). A cap leaves nobody out, a condition on the rows leaves rows out: no note."""
    engine = engine_with({"de_orders": {"measure": "orders@de"}, "top_aov": {"measure": "aov@no_top1"}, "paid_orders": {"measure": "orders@paid"},
                          "capped_rev": {"measure": "revenue@capped"}, "acq_rev": {"measure": "revenue@acq_paid@no_whales"}})
    notes = lambda req: [(n.code, str(n)) for n in engine.compile({"as_of": AS_OF, **req}).notes if n.code == "LEFT_OUT"]
    assert notes({"measures": ["orders"], "by": ["de_orders", "top_aov"]}) == [
        ("LEFT_OUT", ("de_orders: the entities orders@de leaves out (the condition de) have no value of it, not 0: they are in its "
                      "empty row, and a filter reads them as empty")),
        ("LEFT_OUT", ("top_aov: the entities aov@no_top1 leaves out (the trim no_top1) have no value of it, not 0: they are in its "
                      "empty row, and a filter reads them as empty"))]
    assert [n for _, n in notes({"measures": ["orders"], "filters": {"acq_rev": {"between": [0, 100]}}})] == [
        ("acq_rev: the entities revenue@acq_paid@no_whales leaves out (the trim no_whales, the condition acq_paid) have no value of it, "
         "not 0: they are in its empty row, and a filter reads them as empty")]
    assert notes({"measures": ["orders"], "by": ["paid_orders", "capped_rev"]}) == []


def test_bins_put_a_value_below_the_first_edge_in_a_bin_of_its_own(backend, con):
    """bins: a value below the first edge is in the bin from minus infinity (Looker's tier "Below 50", its interval
    style "(-inf, 50)"), which sorts first; a customer with no value (too young, or no orders for an average) has no bin.
    A count binned from 0 stays a whole number; from 2, it has a bin below (0 or 1 order) and is a double."""
    engine = engine_on(backend, {"aov_from_50": {"measure": "aov@paid", "bins": [50, 100, 200]}, "orders_from_2": {"measure": "orders", "bins": [2, 5]},
                                 "orders_from_0": {"measure": "orders@paid", "bins": [0, 5]}})
    aov = f"""SELECT cu.customer_id, CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN (SELECT sum(amount) / nullif(count(*), 0) FROM orders o
                     JOIN campaigns ca USING (campaign_id) WHERE o.customer_id = cu.customer_id AND ca.channel = 'paid' AND o.order_date <= DATE '{AS_OF}') END v,
                     CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN (SELECT count(*) FROM orders o WHERE o.customer_id = cu.customer_id
                     AND o.order_date <= DATE '{AS_OF}') END n FROM customers cu WHERE cu.first_order_date <= DATE '{AS_OF}'"""
    bins = """CASE WHEN v >= 200 THEN 200 WHEN v >= 100 THEN 100 WHEN v >= 50 THEN 50 WHEN v < 50 THEN '-Infinity'::DOUBLE END,
              CASE WHEN n >= 5 THEN 5 WHEN n >= 2 THEN 2 WHEN n < 2 THEN '-Infinity'::DOUBLE END"""
    compiled = engine.compile({"measures": ["new_customers"], "by": ["aov_from_50", "orders_from_2"], "as_of": AS_OF, "fill": False})
    got = backend.query(compiled.sql)
    want = con.execute(f"SELECT {bins}, count(*) FROM ({aov}) GROUP BY ALL ORDER BY 1 NULLS LAST, 2 NULLS LAST").fetchall()
    rows_equal(got, want)
    assert got[0][0] == float("-inf") and any(r[0] is None for r in got) and any(r[1] == float("-inf") for r in got)
    answer = Engine(engine.model).run({"measures": ["new_customers"], "by": ["aov_from_50"], "as_of": AS_OF}, con=con).to_dict()
    assert answer["rows"][0][0] == "-Infinity" and answer["rows"][-1][0] is None and answer["columns"][0]["type"] == "number"
    counts = backend.query(engine.sql({"measures": ["new_customers"], "by": ["orders_from_0"], "as_of": AS_OF, "fill": False}))
    assert all(isinstance(r[0], int) for r in counts) and {r[0] for r in counts} == {0, 5}     # every customer known on as_of has a count


def test_rows_without_a_date_count_in_a_dimension_from_a_measure_as_in_an_answer(backend, con):
    """An order without a date is in the empty month of an answer without period; a dimension from a measure counts it too
    (only a date after as_of leaves a row out): per customer, base and formula, and per a value of another dimension.
    MetricFlow and DAX count such a row in a metric with no time constraint."""
    con.execute("""CREATE OR REPLACE TABLE ofd_orders AS SELECT * FROM orders UNION ALL
                   SELECT 9000 + customer_id, customer_id, 1, NULL, 1000.0 + customer_id, 'completed', NULL, 'EUR', NULL FROM customers WHERE customer_id % 7 = 0""")
    tables = backend.load(["orders"], prefix="ofd_")
    engine = engine_on(backend, {"n_orders": {"measure": "orders"}, "each_aov": {"measure": "aov", "bins": [0, 100, 300]},
                                 "status_orders": {"measure": "orders", "per": "status"}}, tables)
    month = "CAST(date_trunc('month', order_date) AS DATE)"
    got = backend.query(engine.sql({"measures": ["revenue"], "by": ["month"], "as_of": AS_OF}))
    rows_equal(got, con.execute(f"""SELECT {month}, sum(amount) FROM ofd_orders WHERE order_date IS NULL OR order_date <= DATE '{AS_OF}'
                                    GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall())
    assert got[-1][0] is None                                         # the orders without a date: the empty month
    per = f"""SELECT cu.customer_id, CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN (SELECT count(*) FROM ofd_orders o
                     WHERE o.customer_id = cu.customer_id AND (o.order_date IS NULL OR o.order_date <= DATE '{AS_OF}')) END n,
                     CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN (SELECT sum(amount) / count(*) FROM ofd_orders o
                     WHERE o.customer_id = cu.customer_id AND (o.order_date IS NULL OR o.order_date <= DATE '{AS_OF}')) END v FROM customers cu
              WHERE cu.first_order_date <= DATE '{AS_OF}'"""
    got = backend.query(engine.sql({"measures": ["new_customers"], "by": ["n_orders", "each_aov"], "as_of": AS_OF, "fill": False}))
    want = con.execute(f"""SELECT n, CASE WHEN v >= 300 THEN 300 WHEN v >= 100 THEN 100 WHEN v >= 0 THEN 0 WHEN v < 0 THEN '-Infinity'::DOUBLE END, count(*)
                           FROM ({per}) GROUP BY ALL ORDER BY 1 NULLS LAST, 2 NULLS LAST""").fetchall()
    rows_equal(got, want)
    got = backend.query(engine.sql({"measures": ["orders"], "by": ["status_orders"], "as_of": AS_OF}))
    want = con.execute(f"""WITH s AS (SELECT status, count(*) n FROM ofd_orders WHERE order_date IS NULL OR order_date <= DATE '{AS_OF}' GROUP BY 1)
                           SELECT s.n, count(*) FROM ofd_orders o JOIN s USING (status) WHERE o.order_date IS NULL OR o.order_date <= DATE '{AS_OF}'
                           GROUP BY 1 ORDER BY 1""").fetchall()
    rows_equal(got, want)


def test_a_dimension_from_a_nested_measure_and_per_a_visit(con):
    """median_d30 = median_aov@D30 per customer: the median over one customer of their own first 30 days' average order;
    visit_aov = aov per visit (a customer's orders of a day), in bins [0, 100). median_d30 is rounded to 6 places (it adds
    amounts): unrounded, two customers' 97.28 differed in the last bit (97.28000000000002) and made two rows."""
    engine = engine_with({"median_d30": {"measure": "median_aov@D30"}, "visit_aov": {"measure": "aov", "per": "visit", "bins": [0, 100]}})
    compiled = engine.compile({"measures": ["orders"], "by": ["median_d30"], "filters": {"visit_aov": [100]}, "as_of": AS_OF})
    got = con.execute(compiled.sql).fetchall()
    want = con.execute(f"""
        WITH d AS (SELECT cu.customer_id, CASE WHEN cu.first_order_date <= DATE '{AS_OF}' - 29 THEN
                          (SELECT round(sum(amount) / count(*), 6) FROM orders o WHERE o.customer_id = cu.customer_id AND o.order_date - cu.first_order_date < 30) END v
                   FROM customers cu),
             v AS (SELECT customer_id, order_date, sum(amount) / count(*) a FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1, 2)
        SELECT d.v, count(*) FROM orders o JOIN d USING (customer_id) JOIN v USING (customer_id, order_date) WHERE v.a >= 100
        GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    rows_equal(got, want)
    assert [n.code for n in compiled.notes] == ["YOUNG_ENTITIES"]      # the life window inside the nested measure counts


def test_a_dimension_from_any_measure_is_checked_when_the_model_is_loaded():
    for dims, why in [({"x": {"measure": "cac"}}, "spend counts spend, which has no entity"),
                      ({"x": {"measure": "revenue@last(7, day)"}}, "a window over dates needs a row"),
                      ({"x": {"measure": "aov@ignore(country)"}}, "no breakdown or filters"),
                      ({"x": {"measure": "aov@D7", "per": "visit"}}, "a value of visit has no anchor"),
                      ({"x": {"measure": "aov@repeat_d7"}}, "reads orders_d7, another dimension from a measure"),
                      ({"x": {"measure": "aov", "bins": [1, 1]}}, "ascending order")]:
        with pytest.raises(ModelError, match=why):
            engine_with(dims)


def test_a_nested_formula_reads_no_row_after_as_of(con):
    """handled = orders + refunds, averaged per customer by week, with `period` reaching past as_of: up to as_of a
    customer with orders and no refund in the week counts 0 refunds; no row dated after as_of is read (an order of 17
    March, a refund on 20 March of an order of 10 March), so a week that starts after as_of has no customer to average:
    no row without `fill`, an empty value in the row `fill` adds (until 16 Dec 2026 such a week had the customers whose
    orders came after as_of; found by the differential test, 10 Dec 2026: the reference evaluator counted 0 there)."""
    engine = engine_with(measures={"handled": {"expr": "orders + refunds"}, "handled_each": {"agg": "avg", "of": "handled", "per": "entity"}})
    request = {"measures": ["handled_each"], "by": ["week"], "period": ["2026-03-02", "2026-03-29"], "as_of": "2026-03-15", "fill": False}
    got = con.execute(engine.compile(request).sql).fetchall()
    week = "CAST(date_trunc('week', {}) AS DATE)"
    want = con.execute(f"""
        WITH o AS (SELECT {week.format('order_date')} w, customer_id, count(*) n FROM orders
                   WHERE order_date BETWEEN DATE '2026-03-02' AND DATE '2026-03-15' GROUP BY 1, 2),
             r AS (SELECT {week.format('refunded_on')} w, customer_id, count(*) n FROM orders
                   WHERE refunded_on BETWEEN DATE '2026-03-02' AND DATE '2026-03-15' AND order_date <= DATE '2026-03-15' GROUP BY 1, 2)
        SELECT w, avg(coalesce(o.n, 0) + coalesce(r.n, 0)) FROM o FULL JOIN r USING (w, customer_id) GROUP BY 1 ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert len(want) == 2 and con.execute("SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-03-16' AND DATE '2026-03-29'").fetchone()[0] > 0
    filled = con.execute(engine.compile({**request, "fill": True}).sql).fetchall()
    assert [str(r[0]) for r in filled] == ["2026-03-02", "2026-03-09", "2026-03-16", "2026-03-23"] and [r[1] for r in filled[2:]] == [None, None]
    rows_equal(filled[:2], want)


def test_a_nested_formula_without_rows_keeps_the_type_of_the_keys(con):
    """A nested measure over a formula whose inner statement has no rows (a filter on a dimension its facts do not reach) is
    empty in every row; the keys other measures give the rows keep their type (a number of orders in the visit, not
    text). Hand SQL: the median customer's average order by the orders of the visit (a customer's orders of one day)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["modifiers"]["basic"] = {"filters": {"plan": ["basic"]}}       # a plan of a subscription: orders have no link to it
    engine = Engine(build(raw))
    got = [tuple(r) for r in con.execute(engine.sql({"measures": ["median_aov", "median_aov@basic"], "by": ["visit_orders"], "as_of": AS_OF})).fetchall()]
    # the orders up to as_of, by the orders of their visit
    want = con.execute(f"""WITH v AS (SELECT o.*, count(*) OVER (PARTITION BY customer_id, order_date) AS n FROM orders o
                                      WHERE order_date <= DATE '{AS_OF}'),
                                c AS (SELECT n, customer_id, sum(amount) / count(*) AS r FROM v GROUP BY 1, 2)
                           SELECT n, quantile_cont(r, 0.5), CAST(NULL AS DOUBLE) FROM c GROUP BY 1 ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert all(isinstance(r[0], int) for r in got) and len(got) > 1


# --- a dimension from a measure that follows the request's period (period: request)

FEB = ("2026-02-01", "2026-02-28")


PERIOD_DIMS = {"orders_in_period": {"measure": "orders", "period": "request"},
               "month_before": {"measure": "orders@shift(-1, month)", "period": "request"},
               "country_buyers": {"measure": "buyers", "per": "country", "period": "request"}}


def rows_of(backend, con, engine: Engine, query: dict, reference: str) -> list[tuple]:
    """The engine's rows on the backend, equal to the reference's in DuckDB (as the `check` fixture, for a model of its own)."""
    got = backend.query(engine.sql(query))
    rows_equal(got, known(con, query.get("as_of")).execute(reference).fetchall())
    return got


def test_a_dimension_counts_the_rows_of_the_request_period(backend, con):
    """orders_in_period: each customer's orders in February, not up to as_of (Tableau's FIXED under a date filter in
    context); month_before = orders@shift(-1, month) per customer: the January orders (an inner statement by customer
    with the request's period; 28 February keeps 28-31 January); a customer without orders in those days has 0."""
    feb = f"o.order_date BETWEEN DATE '{FEB[0]}' AND DATE '{FEB[1]}'"
    engine = engine_on(backend, PERIOD_DIMS)
    got = rows_of(backend, con, engine, {"measures": ["buyers", "revenue"], "by": ["orders_in_period", "month_before"], "period": list(FEB), "as_of": AS_OF},
                  f"""WITH n AS (SELECT cu.customer_id, (SELECT count(*) FROM orders o WHERE o.customer_id = cu.customer_id AND {feb}) p,
                                        (SELECT count(*) FROM orders o WHERE o.customer_id = cu.customer_id
                                         AND o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31') b FROM customers cu)
                      SELECT n.p, n.b, count(DISTINCT o.customer_id), sum(o.amount) FROM orders o JOIN n USING (customer_id) WHERE {feb}
                      GROUP BY 1, 2 ORDER BY 1, 2""")
    ever = con.execute(f"""SELECT count(*) FROM (SELECT customer_id, count(*) FILTER (WHERE {feb.replace('o.', '')}) p, count(*) n FROM orders o
                           WHERE order_date <= DATE '{AS_OF}' GROUP BY 1) WHERE p > 0 AND p < n""").fetchone()[0]
    assert ever > 50 and any(r[1] == 0 for r in got) and any(r[1] > 0 for r in got)   # the period tells apart what up to as_of would merge


def test_a_dimension_per_value_follows_the_period_and_a_filter_reads_it(backend, con):
    """country_buyers: the buyers of each country in February; a filter on it keeps the orders of the countries with 75
    buyers or more in the period. Without a period it counts every row up to as_of, as `period: as_of` does."""
    feb = f"order_date BETWEEN DATE '{FEB[0]}' AND DATE '{FEB[1]}'"
    per = """SELECT cu.country, count(DISTINCT o.customer_id) b FROM orders o JOIN customers cu USING (customer_id) WHERE {} AND cu.country IS NOT NULL
              GROUP BY 1"""
    engine = engine_on(backend, PERIOD_DIMS)
    rows_of(backend, con, engine, {"measures": ["revenue"], "by": ["country"], "period": list(FEB), "as_of": AS_OF,
                                   "filters": {"country_buyers": {"between": [75, None]}}},
            f"""SELECT cu.country, sum(o.amount) FROM orders o JOIN customers cu USING (customer_id) JOIN ({per.format(feb)}) c USING (country)
                WHERE {feb} AND c.b >= 75 GROUP BY 1 ORDER BY 1""")
    rows_of(backend, con, engine, {"measures": ["orders"], "by": ["country_buyers"], "as_of": AS_OF},
            f"""SELECT c.b, count(*) FROM orders o JOIN customers cu USING (customer_id) LEFT JOIN ({per.format(f"order_date <= DATE '{AS_OF}'")}) c
                USING (country) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_dimension_of_the_request_period_is_checked_when_the_model_is_loaded():
    with pytest.raises(ModelError, match="a life window counts the days from each entity's anchor"):
        engine_with({"x": {"measure": "orders@D7", "period": "request"}})
    with pytest.raises(ModelError, match="period: expected as_of"):
        engine_with({"x": {"measure": "orders", "period": "month"}})


# --- per several keys

def test_a_nested_measure_per_several_keys_groups_their_combinations(check, con):
    """country_day_revenue: the revenue of each (country, day) with orders, then the average by month: not the average
    of a day over every country (daily_revenue), nor of a country over the month; an order of a customer without a
    country is in no group (a row without a value of one of the keys)."""
    got = check({"measures": ["country_day_revenue", "daily_revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
                f"""WITH g AS (SELECT cu.country, o.order_date d, sum(amount) r FROM orders o JOIN customers cu USING (customer_id)
                               WHERE o.order_date <= DATE '2026-03-31' GROUP BY 1, 2)
                    SELECT {M.format('d')} m, avg(r) FILTER (WHERE country IS NOT NULL), sum(r) / count(DISTINCT d) FROM g GROUP BY 1 ORDER BY 1""")
    assert all(r[1] < r[2] / 2 for r in got)
    check({"measures": ["country_day_revenue"], "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF},
          """SELECT country, avg(r) FROM (SELECT cu.country, o.order_date, sum(amount) r FROM orders o JOIN customers cu USING (customer_id)
                                         WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND cu.country IS NOT NULL GROUP BY 1, 2)
             GROUP BY 1 ORDER BY 1""")      # the empty country: no group, so no row
    # @total(country) over a key of `per`: the average over every (country, day) of February on each country's row, the
    # groups still broken down by country (a brand's month against the average month of its class)
    got = check({"measures": ["revenue", "country_day_revenue@total(country)"], "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF},
                """WITH g AS (SELECT cu.country, o.order_date, sum(amount) r FROM orders o LEFT JOIN customers cu USING (customer_id)
                               WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' GROUP BY 1, 2)
                   SELECT country, sum(r), (SELECT avg(r) FROM g WHERE country IS NOT NULL) FROM g GROUP BY 1 ORDER BY 1 NULLS LAST""")
    assert len({r[2] for r in got}) == 1 and got[0][2] < max(r[1] for r in got) / 10


def test_a_nested_measure_per_several_keys_is_checked_and_explained(engine):
    for per, why in [([], "`per` must be"), (["country", "country"], "country is named twice"), (["country", "nope"], "per nope: not entity"),
                     (["country", "plan"], "per plan: orders has no link to it")]:
        with pytest.raises(ModelError, match=why):
            engine_with(measures={"x": {"agg": "avg", "of": "revenue", "per": per}})
    item = next(x for x in engine.catalog()["measures"] if x["name"] == "country_day_revenue")
    assert item["per"] == ["country", "day"]
    assert "avg over every combination of country, day with rows of revenue" in engine.explain("country_day_revenue")


def test_a_nested_measure_over_another(backend, con):
    """Stages over stages (Cube's multi-stage measures, Tableau's nested LOD): best_country_day = the highest average
    daily revenue of a country in the month, its median share of a day (each country's average day over its revenue);
    the average over customers of their average day: each level grouped by its own `per` and the request's keys."""
    measures = {"country_daily": {"agg": "avg", "of": "revenue", "per": "day"}, "best_country_day": {"agg": "max", "of": "country_daily", "per": "country"},
                "daily_share": {"expr": "country_daily / revenue"}, "median_share": {"agg": "median", "of": "daily_share", "per": "country"},
                "customer_day": {"agg": "avg", "of": "country_daily", "per": "entity"}}
    engine = engine_on(backend, {}, measures=measures)
    q1 = "WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
    got = rows_of(backend, con, engine, {"measures": ["best_country_day", "median_share", "customer_day", "daily_revenue"], "by": ["month"],
                                         "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
                  f"""WITH g AS (SELECT cu.country, {M.format('o.order_date')} m, o.order_date d, sum(amount) r FROM orders o
                                 LEFT JOIN customers cu USING (customer_id) {q1} GROUP BY 1, 2, 3),
                           a AS (SELECT country, m, avg(r) v, avg(r) / sum(r) s FROM g WHERE country IS NOT NULL GROUP BY 1, 2),
                           e AS (SELECT o.customer_id, {M.format('o.order_date')} m, o.order_date d, sum(amount) r FROM orders o {q1} GROUP BY 1, 2, 3),
                           c AS (SELECT m, avg(v) v FROM (SELECT customer_id, m, avg(r) v FROM e WHERE customer_id IS NOT NULL GROUP BY 1, 2) GROUP BY 1)
                      SELECT a.m, max(a.v), median(a.s), any_value(c.v), (SELECT sum(r) / count(DISTINCT d) FROM g WHERE g.m = a.m)
                      FROM a JOIN c USING (m) GROUP BY 1 ORDER BY 1""")
    assert all(r[1] < r[4] for r in got) and all(r[3] < r[1] for r in got)
