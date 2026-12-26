"""A measure's value read through a dimension (`amount * {usd_rate}`, `{review_score}` on order items), and currency
conversion at the row's date: the engine against SQL written by hand on the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known, said

from maratus import Engine, ModelError, build

AS_OF = "2026-05-01"
# each order with the rate of its currency in force on its day: the latest rate on or before it (none: NULL)
RATED = """r AS (SELECT o.*, x.usd_per_unit AS rate FROM orders o ASOF LEFT JOIN fx_rates x ON x.currency = o.currency AND o.order_date >= x.day)"""


def test_a_rate_is_read_at_the_date_of_each_row(check, con):
    got = check({"measures": ["revenue", "revenue_usd"], "by": ["currency", "month"], "as_of": AS_OF},
                f"""WITH {RATED}
                SELECT currency, CAST(date_trunc('month', order_date) AS DATE), sum(amount), sum(amount * rate) FROM r GROUP BY 1, 2
                ORDER BY 1, 2""", notes=1)
    assert [r[3] for r in got if r[0] == "GBP"] == [None] * 5         # no rate at all: empty, not 0
    # the data tells the rate of the row's day from the latest rate and from the rate of the month's first day
    latest = dict(con.execute("""SELECT CAST(date_trunc('month', o.order_date) AS DATE), sum(o.amount * x.usd_per_unit) FROM orders o
                                 JOIN (SELECT * FROM fx_rates WHERE currency = 'EUR' ORDER BY day DESC LIMIT 1) x USING (currency)
                                 GROUP BY 1""").fetchall())
    first = dict(con.execute("""SELECT CAST(date_trunc('month', o.order_date) AS DATE), sum(o.amount * x.usd_per_unit) FROM orders o
                                ASOF JOIN fx_rates x ON x.currency = o.currency AND CAST(date_trunc('month', o.order_date) AS DATE) >= x.day
                                WHERE o.currency = 'EUR' AND o.order_date >= DATE '2026-02-01' GROUP BY 1""").fetchall())
    eur = {r[1]: r[3] for r in got if r[0] == "EUR"}
    assert all(abs(eur[m] - latest[m]) > 1 for m in latest) and all(abs(eur[m] - first[m]) > 1 for m in first)


def test_a_row_without_a_rate_has_no_value(check):
    # EUR has its first rate on 5 January: its orders of 1-4 January are empty, a day without orders is 0
    got = check({"measures": ["orders", "revenue_usd"], "by": ["day"], "filters": {"currency": "EUR"}, "period": ["2026-01-01", "2026-01-08"],
                 "as_of": AS_OF},
                f"""WITH {RATED}, d AS (SELECT CAST(x AS DATE) AS day FROM range(DATE '2026-01-01', DATE '2026-01-09', INTERVAL 1 DAY) t(x))
                SELECT d.day, count(r.order_id), CASE WHEN count(r.order_id) = 0 THEN 0 ELSE sum(r.amount * r.rate) END
                FROM d LEFT JOIN r ON r.order_date = d.day AND r.currency = 'EUR' GROUP BY 1 ORDER BY 1""", notes=1)
    assert any(r[1] and r[2] is None for r in got) and any(r[2] for r in got)


def test_a_value_read_through_a_dimension_in_every_kind_of_context(check):
    # a filter of the request on the currency, a trim (the top customer of each week by revenue), a window, a share
    check({"measures": ["revenue_usd@no_top1", "revenue_usd@last(7, day)", "revenue_usd@share(paid)"], "by": ["week"],
           "period": ["2026-02-02", "2026-02-22"], "filters": {"currency": ["EUR", "USD"]}, "as_of": AS_OF},
          f"""WITH {RATED}, c AS (SELECT r.*, CASE WHEN g.channel = 'paid' THEN 1 ELSE 0 END AS paid FROM r JOIN campaigns g USING (campaign_id)
                                   WHERE currency IN ('EUR', 'USD')),
               w AS (SELECT CAST(date_trunc('week', order_date) AS DATE) AS wk, customer_id, sum(amount) AS s FROM c
                     WHERE order_date BETWEEN DATE '2026-02-02' AND DATE '2026-02-22' GROUP BY 1, 2),
               top AS (SELECT wk, customer_id FROM (SELECT *, row_number() OVER (PARTITION BY wk ORDER BY s DESC, customer_id) AS n FROM w
                       WHERE s IS NOT NULL) WHERE n = 1),
               k AS (SELECT DISTINCT wk FROM w)
          SELECT k.wk,
                 (SELECT sum(amount * rate) FROM c WHERE CAST(date_trunc('week', order_date) AS DATE) = k.wk
                    AND customer_id NOT IN (SELECT customer_id FROM top WHERE top.wk = k.wk)),
                 (SELECT sum(amount * rate) FROM c WHERE order_date BETWEEN k.wk AND k.wk + 6),
                 (SELECT sum(amount * rate * paid) / nullif(sum(amount * rate), 0) FROM c WHERE CAST(date_trunc('week', order_date) AS DATE) = k.wk)
          FROM k ORDER BY 1""", notes=2)


def _model(**extra):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for section, items in extra.items():
        raw.setdefault(section, {}).update(items)
    return build(raw)


GRAIN = {"dimensions": {"campaign": {"table": "campaigns", "expr": "campaign_id"},
                        "campaign_budget": {"table": "campaigns", "expr": "campaign_id * 100"}},
         "measures": {"budget_on_orders": {"fact": "orders", "agg": "sum", "expr": "{campaign_budget}"},
                      "order_budget": {"fact": "orders", "agg": "max", "expr": "{campaign_budget}"},
                      "budget": {"agg": "sum", "of": "order_budget", "per": "campaign"},
                      "budget_avg": {"agg": "avg", "of": "order_budget", "per": "campaign"}}}


def test_a_value_of_a_coarser_table_counts_once_per_row_or_once_per_its_row(con):
    """A campaign's budget read on its orders: a sum counts it once per order; a nested measure per campaign counts each
    campaign once in each row of the answer, as Cube's deduplication by primary key does. Campaigns are a lookup table
    (no fact is on them): reading their attributes is what they are for, so no note."""
    engine = Engine(_model(**GRAIN), con=con)
    got = engine.run({"measures": ["budget_on_orders", "budget", "budget_avg"], "by": ["month"], "as_of": AS_OF})
    want = known(con, AS_OF).execute("""
        WITH o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, c.campaign_id * 100 AS b, c.campaign_id
                   FROM orders JOIN campaigns c USING (campaign_id))
        SELECT m, sum(b), (SELECT sum(b) FROM (SELECT DISTINCT campaign_id, b FROM o x WHERE x.m = o.m)),
               (SELECT avg(b) FROM (SELECT DISTINCT campaign_id, b FROM o x WHERE x.m = o.m)) FROM o GROUP BY m ORDER BY m""").fetchall()
    assert [tuple(r) for r in got.rows] == [tuple(pytest.approx(v) for v in r) for r in want]
    assert got.notes == ()
    assert len(want) == 5 and all(r[1] > 10 * r[2] for r in want[:4])     # the data tells one from the other (May: the one day up to as_of)


def _through(backend, model, query: dict, reference: str, con) -> tuple:
    """The engine's rows on the backend == the hand-written rows in DuckDB; the compiled query, for its notes."""
    c = Engine(model, dialect=backend.name).compile(query)
    got, want = backend.query(c.sql), known(con, query.get("as_of")).execute(reference).fetchall()
    assert len(got) == len(want) and got
    for g, w in zip(got, want):
        assert [pytest.approx(v, rel=1e-9) if isinstance(v, float) else v for v in g] == list(w), (g, w)
    return c, want


def test_a_value_of_another_facts_table_repeats_and_says_so(backend, con):
    """A customer's row is the row of a fact (new customers): a value of it read on the customer's orders counts once per
    order, and the answer says so; a nested measure per entity counts each customer once."""
    model = _model(dimensions={"customer_score": {"table": "customers", "expr": "customer_id % 7"}},
                   measures={"score_on_orders": {"fact": "orders", "agg": "avg", "expr": "{customer_score}"},
                             "score_max": {"fact": "orders", "agg": "max", "expr": "{customer_score}"},
                             "score_each": {"agg": "avg", "of": "score_max", "per": "entity"}})
    c, want = _through(backend, model, {"measures": ["score_on_orders", "score_each"], "by": ["channel"], "as_of": AS_OF}, """
        WITH r AS (SELECT g.channel, o.customer_id, o.customer_id % 7 AS v FROM orders o LEFT JOIN campaigns g USING (campaign_id))
        SELECT channel, avg(v), (SELECT avg(v) FROM (SELECT DISTINCT customer_id, v FROM r x WHERE x.channel IS NOT DISTINCT FROM r.channel))
        FROM r GROUP BY 1 ORDER BY 1 NULLS LAST""", con)
    assert [n.code for n in said(c.notes, backend)] == ["VALUE_REPEATED"]
    assert c.notes[0].startswith("score_on_orders: reads {customer_score}, a value of a row of customers, on every row of orders")
    assert any(abs(r[1] - r[2]) > 0.01 for r in want)            # the data tells once per order from once per customer


def test_an_attribute_of_a_lookup_table_read_on_a_fact_has_no_note(backend, con):
    """A campaign's channel on its orders is a lookup, not a value that repeats: no fact is on campaigns."""
    model = _model(measures={"paid_orders": {"fact": "orders", "agg": "count", "expr": "CASE WHEN {channel} = 'paid' THEN 1 END"}})
    c, _ = _through(backend, model, {"measures": ["paid_orders", "orders"], "by": ["country"], "as_of": AS_OF}, """
        SELECT cu.country, count(*) FILTER (WHERE g.channel = 'paid'), count(*) FROM orders o JOIN customers cu USING (customer_id)
        LEFT JOIN campaigns g USING (campaign_id) GROUP BY 1 ORDER BY 1 NULLS LAST""", con)
    assert said(c.notes, backend) == ()


def test_a_value_of_a_measure_per_entity_read_on_its_rows(check, con):
    # orders in the first 7 days, a value per customer: averaged over orders (each customer once per order) and per customer
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"d7_on_orders": {"fact": "orders", "agg": "avg", "expr": "{orders_d7}"},
                        "d7_max": {"fact": "orders", "agg": "max", "expr": "{orders_d7}"},
                        "d7_each": {"agg": "avg", "of": "d7_max", "per": "entity"}}
    engine = Engine(build(raw), con=con)
    got = engine.run({"measures": ["d7_on_orders", "d7_each"], "by": ["channel"], "as_of": "2026-03-01"})
    want = known(con, "2026-03-01").execute("""
        WITH d AS (SELECT c.customer_id, CASE WHEN c.first_order_date <= DATE '2026-03-01' - 6
                          THEN (SELECT count(*) FROM orders o WHERE o.customer_id = c.customer_id AND o.order_date < c.first_order_date + 7) END AS v
                   FROM customers c),
             r AS (SELECT g.channel, o.customer_id, d.v FROM orders o JOIN campaigns g USING (campaign_id) JOIN d USING (customer_id))
        SELECT channel, avg(v), (SELECT avg(v) FROM (SELECT DISTINCT customer_id, v FROM r x WHERE x.channel = r.channel AND v IS NOT NULL))
        FROM r GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(r) for r in got.rows] == [tuple(pytest.approx(v) if isinstance(v, float) else v for v in r) for r in want]
    assert [n.code for n in got.notes] == ["YOUNG_ENTITIES", "VALUE_REPEATED"] and "nested measure per entity" in got.notes[1]
    assert all(abs(r[1] - r[2]) > 0.01 for r in want)


@pytest.mark.parametrize("extra, message", [
    ({"dimensions": {"r2": {"fact": "rates", "expr": "usd_per_unit", "per": "orders_d7"}}}, r"per: orders_d7 is not a dimension of a table"),
    ({"dimensions": {"r2": {"fact": "rates", "expr": "usd_per_unit", "per": "channel"}}}, r"per: rates has no link to channel"),
    ({"dimensions": {"r2": {"fact": "rates", "expr": "usd_per_unit"}}}, r"fact must be a fact of intervals with the entity .* or give `per`"),
    # a dimension from a measure whose value reads another one
    ({"dimensions": {"spent2": {"measure": "revenue"}, "usd_spent": {"measure": "x"}}, "measures": {"x": {"fact": "orders", "agg": "sum", "expr": "{spent2}"}}},
     r"usd_spent: measure: reads spent2, another dimension from a measure"),
])
def test_a_value_through_a_dimension_is_checked_when_the_model_is_loaded(extra, message):
    with pytest.raises(ModelError, match=message):
        _model(**extra)
