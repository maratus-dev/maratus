"""Joins through several tables, bridges (many-to-many) and dimensions of a state through joins, against SQL by hand.

The shop's data tells the right answer from the plausible wrong ones: an agency runs campaigns of both channels and the
agency of an order's campaign differs from the agency of the campaign that brought the customer; product 1 is in two
categories of one department, product 5 is in one category written twice, product 4 in none; some customers are in
several segments, some in one twice, some in none.
"""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, QueryError, build

AS_OF = "2026-06-30"

# the categories of an event's product, each once: (product_id, category, department)
CATEGORIES = """(SELECT DISTINCT pc.product_id, c.category, c.department FROM product_categories pc
                 LEFT JOIN categories c ON c.category_id = pc.category_id)"""


def test_a_dimension_two_joins_away(check):
    check({"measures": ["revenue", "orders"], "by": ["agency"], "as_of": AS_OF},
          """SELECT a.agency, sum(o.amount), count(*) FROM orders o
             LEFT JOIN campaigns c ON c.campaign_id = o.campaign_id LEFT JOIN agencies a ON a.agency_id = c.agency_id
             GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_dimension_behind_the_entity_and_behind_a_role(check):
    """Orders reach the agency that brought the customer in three joins (order -> customer -> campaign -> agency), spend
    in two (its campaign -> agency), the cohort size in two."""
    check({"measures": ["revenue", "spend", "new_customers", "cac"], "by": ["acq_agency"], "as_of": AS_OF},
          """WITH acq AS (SELECT cu.customer_id, a.agency FROM customers cu LEFT JOIN campaigns c ON c.campaign_id = cu.acq_campaign_id
                          LEFT JOIN agencies a ON a.agency_id = c.agency_id),
                  r AS (SELECT acq.agency, sum(o.amount) AS v FROM orders o LEFT JOIN acq ON acq.customer_id = o.customer_id GROUP BY 1),
                  s AS (SELECT a.agency, sum(s.cost) AS v FROM ad_spend s LEFT JOIN campaigns c ON c.campaign_id = s.campaign_id
                        LEFT JOIN agencies a ON a.agency_id = c.agency_id GROUP BY 1),
                  n AS (SELECT agency, count(*) AS v FROM acq GROUP BY 1),
                  k AS (SELECT agency FROM r UNION SELECT agency FROM s UNION SELECT agency FROM n)
             SELECT k.agency, coalesce(r.v, 0), coalesce(s.v, 0), coalesce(n.v, 0), coalesce(s.v, 0) / nullif(coalesce(n.v, 0), 0)
             FROM k LEFT JOIN r ON r.agency IS NOT DISTINCT FROM k.agency LEFT JOIN s ON s.agency IS NOT DISTINCT FROM k.agency
             LEFT JOIN n ON n.agency IS NOT DISTINCT FROM k.agency ORDER BY 1 NULLS LAST""")


def test_a_dimension_of_a_state_through_the_interval_facts_joins(check):
    """Orders by the tier of the plan in force at the time: two plans share a tier; with the latest started of the rows
    in force, as plan_then."""
    check({"measures": ["revenue", "orders"], "by": ["tier_then"], "as_of": AS_OF},
          """SELECT (SELECT p.tier FROM subscriptions s JOIN plans p ON p.plan = s.plan
                     WHERE s.customer_id = o.customer_id AND s.started_on <= o.order_date AND (s.ended_on IS NULL OR s.ended_on > o.order_date)
                     ORDER BY s.started_on DESC, s.plan DESC LIMIT 1) AS t, sum(o.amount), count(*)
             FROM orders o GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_bridge_counts_a_row_once_in_each_of_its_values_and_once_in_the_total(check):
    """Carts by category: an event of a product in two categories is in both rows, once (a pair written twice counts
    once); an event of a product in none, or of no product, is in the empty row; the total counts each event once."""
    got = check({"measures": ["carts", "carts@total(category)"], "by": ["category"], "as_of": AS_OF, "totals": True},
                f"""WITH e AS (SELECT * FROM events WHERE event_type = 'cart'),
                         k AS (SELECT DISTINCT c.category FROM e LEFT JOIN {CATEGORIES} c ON c.product_id = e.product_id)
                    SELECT k.category,
                           (SELECT count(*) FROM e WHERE EXISTS (SELECT 1 FROM {CATEGORIES} c WHERE c.product_id = e.product_id
                                                                  AND c.category IS NOT DISTINCT FROM k.category)
                                                      OR (k.category IS NULL AND NOT EXISTS (SELECT 1 FROM product_categories pc
                                                                                             WHERE pc.product_id = e.product_id))),
                           (SELECT count(*) FROM e), false
                    FROM k
                    UNION ALL SELECT NULL, (SELECT count(*) FROM e), (SELECT count(*) FROM e), true
                    ORDER BY 4, 1 NULLS LAST""", notes=1)
    assert sum(r[1] for r in got if not r[-1]) > got[-1][1]          # the rows add up to more than the total


def test_a_filter_through_a_bridge_keeps_a_row_once(check):
    """An event of a product in toys and in gifts passes a filter on both once."""
    check({"measures": ["carts"], "by": ["month"], "filters": {"category": ["toys", "gifts"]}, "as_of": AS_OF},
          f"""SELECT CAST(date_trunc('month', e.event_time) AS DATE), count(*) FROM events e
              WHERE e.event_type = 'cart' AND e.product_id IN (SELECT product_id FROM {CATEGORIES} c WHERE c.category IN ('toys', 'gifts'))
              GROUP BY 1 ORDER BY 1""")


def test_a_filter_and_a_breakdown_on_the_same_bridge_read_the_same_row(check):
    """By department, filtered to gifts: a product in gifts (kids) and books (culture) is counted in kids only, as a
    filter on the bridged table cuts its rows (DAX); a product in toys and gifts, both kids, once."""
    check({"measures": ["carts"], "by": ["department"], "filters": {"category": ["gifts"]}, "as_of": AS_OF},
          f"""SELECT c.department, count(*) FROM events e JOIN (SELECT DISTINCT product_id, department FROM {CATEGORIES} c
                                                                  WHERE c.category = 'gifts') c ON c.product_id = e.product_id
              WHERE e.event_type = 'cart' GROUP BY 1 ORDER BY 1""", notes=1)


def test_a_bridge_behind_the_entity(check):
    """Revenue, buyers and cohort size by segment: a customer in two segments is in both, in one twice once; customers
    in none are in the empty row. A filter `not` keeps a customer with another segment, as DAX's bridge does."""
    segs = "(SELECT DISTINCT customer_id, segment FROM customer_segments)"
    check({"measures": ["revenue", "buyers", "new_customers"], "by": ["segment"], "as_of": AS_OF},
          f"""WITH o AS (SELECT o.*, s.segment FROM orders o LEFT JOIN {segs} s ON s.customer_id = o.customer_id),
                   n AS (SELECT s.segment, count(*) AS v FROM customers cu LEFT JOIN {segs} s ON s.customer_id = cu.customer_id GROUP BY 1)
              SELECT o.segment, sum(o.amount), count(DISTINCT o.customer_id), n.v FROM o LEFT JOIN n ON n.segment IS NOT DISTINCT FROM o.segment
              GROUP BY o.segment, n.v ORDER BY 1 NULLS LAST""", notes=1)
    check({"measures": ["revenue"], "filters": {"segment": {"not": ["vip"]}}, "as_of": AS_OF},
          f"""SELECT sum(amount) FROM orders o WHERE o.customer_id IN (SELECT customer_id FROM {segs} WHERE segment <> 'vip')
                 OR o.customer_id NOT IN (SELECT customer_id FROM customer_segments)""")


def test_two_bridges_at_once(check):
    """Carts by category and segment: every pair of a category of the product and a segment of the customer, once."""
    segs = "(SELECT DISTINCT customer_id, segment FROM customer_segments)"
    check({"measures": ["carts"], "by": ["category", "segment"], "as_of": AS_OF, "filters": {"segment": {"empty": False}}},
          f"""SELECT c.category, s.segment, count(*) FROM events e LEFT JOIN (SELECT DISTINCT product_id, category FROM {CATEGORIES} x) c
              ON c.product_id = e.product_id JOIN {segs} s ON s.customer_id = e.customer_id
              WHERE e.event_type = 'cart' GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2""", notes=2)


SEGS = "(SELECT DISTINCT customer_id, segment FROM customer_segments)"
# subscriptions held at the end of a day (ended_on is the first day it no longer holds)
HELD = "s.started_on <= DATE '{0}' AND (s.ended_on IS NULL OR s.ended_on > DATE '{0}')"


def test_a_state_by_a_dimension_through_a_bridge(check):
    """Subscribers and MRR by segment at the end of March: a subscription of a customer in two segments is in both rows,
    once (one written twice: once); in the totals row once. The subscriptions that end in March, and those started, the
    same way. The rows add up to more than the total."""
    got = check({"measures": ["subscribers", "mrr", "ended_subscriptions", "new_subscriptions"], "by": ["segment"], "as_of": AS_OF,
                 "period": ["2026-03-01", "2026-03-31"], "totals": True},
                f"""WITH s AS (SELECT s.*, g.segment FROM subscriptions s LEFT JOIN {SEGS} g ON g.customer_id = s.customer_id),
                         k AS (SELECT DISTINCT segment FROM s)
                    SELECT k.segment,
                           (SELECT count(DISTINCT customer_id) FROM s WHERE s.segment IS NOT DISTINCT FROM k.segment AND {HELD.format('2026-03-31')}),
                           (SELECT sum(mrr) FROM s WHERE s.segment IS NOT DISTINCT FROM k.segment AND {HELD.format('2026-03-31')}),
                           (SELECT count(*) FROM s WHERE s.segment IS NOT DISTINCT FROM k.segment AND s.ended_on BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                           (SELECT count(*) FROM s WHERE s.segment IS NOT DISTINCT FROM k.segment AND s.started_on BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                           false
                    FROM k
                    UNION ALL
                    SELECT NULL, (SELECT count(DISTINCT customer_id) FROM subscriptions s WHERE {HELD.format('2026-03-31')}),
                           (SELECT sum(mrr) FROM subscriptions s WHERE {HELD.format('2026-03-31')}),
                           (SELECT count(*) FROM subscriptions WHERE ended_on BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                           (SELECT count(*) FROM subscriptions WHERE started_on BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'), true
                    ORDER BY 6, 1 NULLS LAST""", notes=2)
    assert sum(r[2] for r in got if not r[-1]) > got[-1][2]


def test_a_state_by_month_filtered_through_a_bridge(check):
    """Subscription-days and the subscribers of each month's last day, of vip customers: read on the rows of the customers
    in vip, once each (a customer in vip twice, once)."""
    vip = "customer_id IN (SELECT customer_id FROM customer_segments WHERE segment = 'vip')"
    check({"measures": ["subscribers", "subscription_days"], "by": ["month"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"],
           "filters": {"segment": ["vip"]}},
          f"""WITH m AS (SELECT CAST(d AS DATE) AS m, CAST(d + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE) AS e
                         FROM range(DATE '2026-01-01', DATE '2026-04-01', INTERVAL 1 MONTH) t(d)),
                  s AS (SELECT * FROM subscriptions WHERE {vip}),
                  days AS (SELECT CAST(d AS DATE) AS d FROM range(DATE '2026-01-01', DATE '2026-04-01', INTERVAL 1 DAY) t(d))
             SELECT m.m, (SELECT count(DISTINCT customer_id) FROM s WHERE s.started_on <= m.e AND (s.ended_on IS NULL OR s.ended_on > m.e)),
                    (SELECT count(*) FROM s JOIN days ON days.d BETWEEN m.m AND m.e
                     WHERE s.started_on <= days.d AND (s.ended_on IS NULL OR s.ended_on > days.d))
             FROM m ORDER BY 1""")


# the funnel `purchase` by hand: per customer, every view whose day has passed by as_of is a start; from it, the earliest
# cart at or after it, the earliest purchase at or after that, within a day; a customer's best starts reach the furthest
# step, the earliest of those (several at one time: all of them)
FUNNEL = """WITH e AS (SELECT customer_id AS c, event_time AS t, event_type AS ty, product_id AS p FROM events
                     WHERE customer_id IS NOT NULL AND event_time IS NOT NULL AND event_time < TIMESTAMP '2026-07-01 00:00:00'),
              s AS (SELECT c, t, p, (SELECT min(x.t) FROM e x WHERE x.c = e.c AND x.ty = 'cart' AND x.t >= e.t) AS t2 FROM e
                    WHERE ty = 'view' AND t + INTERVAL 1 DAY <= TIMESTAMP '2026-07-01 00:00:00'),
              l AS (SELECT c, t, p, 1 + CASE WHEN t2 <= t + INTERVAL 1 DAY THEN 1 ELSE 0 END
                                      + CASE WHEN (SELECT min(x.t) FROM e x WHERE x.c = s.c AND x.ty = 'purchase' AND x.t >= s.t2) <= t + INTERVAL 1 DAY
                                             THEN 1 ELSE 0 END AS level FROM s),
              best AS (SELECT * FROM l QUALIFY rank() OVER (PARTITION BY c ORDER BY level DESC, t) = 1)"""


def test_a_funnel_by_a_dimension_through_a_bridge(check):
    """A customer's best start viewed a product in toys and gifts: the customer is in both rows, once, and once in the
    totals row."""
    check({"measures": ["purchase.viewed", "purchase.carted", "purchase.bought"], "by": ["category"], "as_of": AS_OF, "totals": True},
          f"""{FUNNEL},
                   cats AS (SELECT DISTINCT b.c, b.level, x.category FROM best b LEFT JOIN {CATEGORIES} x ON x.product_id = b.p)
              SELECT category, count(*), count(*) FILTER (WHERE level >= 2), count(*) FILTER (WHERE level >= 3), false FROM cats GROUP BY 1
              UNION ALL
              SELECT NULL, count(DISTINCT c), count(DISTINCT c) FILTER (WHERE level >= 2), count(DISTINCT c) FILTER (WHERE level >= 3), true FROM best
              ORDER BY 5, 1 NULLS LAST""", notes=1)


def test_a_filter_every_value_of_which_passes(check):
    """`not: [vip]` keeps a customer who is vip and in the newsletter (another of the values passes); with `every`, only
    the customers none of whose segments is vip, those in no segment too (Mixpanel's "all in list"). By segment, each
    segment of the customers kept."""
    not_vip = "o.customer_id NOT IN (SELECT customer_id FROM customer_segments WHERE segment = 'vip')"
    check({"measures": ["revenue", "orders"], "filters": {"segment": {"not": ["vip"], "every": True}}, "as_of": AS_OF},
          f"SELECT sum(amount), count(*) FROM orders o WHERE {not_vip}")
    check({"measures": ["revenue", "subscribers"], "by": ["segment"], "filters": {"segment": {"not": ["vip"], "every": True}}, "as_of": AS_OF,
           "period": ["2026-01-01", "2026-03-31"]},
          f"""WITH o AS (SELECT o.*, g.segment FROM orders o LEFT JOIN {SEGS} g ON g.customer_id = o.customer_id
                         WHERE {not_vip} AND o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'),
                   s AS (SELECT s.*, g.segment FROM subscriptions s LEFT JOIN {SEGS} g ON g.customer_id = s.customer_id
                         WHERE {not_vip.replace('o.', 's.')} AND {HELD.format('2026-03-31')}),
                   k AS (SELECT segment FROM o UNION SELECT segment FROM s)
              SELECT k.segment, (SELECT sum(amount) FROM o WHERE o.segment IS NOT DISTINCT FROM k.segment),
                     (SELECT count(DISTINCT customer_id) FROM s WHERE s.segment IS NOT DISTINCT FROM k.segment)
              FROM k ORDER BY 1 NULLS LAST""", notes=2)
    # every value in vip or the newsletter: a customer in b2b too is left out; one in no segment has an empty value, which is neither
    check({"measures": ["buyers"], "filters": {"segment": {"in": ["vip", "newsletter"], "every": True}}, "as_of": AS_OF},
          """SELECT count(DISTINCT customer_id) FROM orders o WHERE customer_id IN (SELECT customer_id FROM customer_segments)
             AND customer_id NOT IN (SELECT customer_id FROM customer_segments WHERE segment NOT IN ('vip', 'newsletter'))""")


def test_every_is_checked(engine):
    with pytest.raises(QueryError, match="every expects true or false"):
        engine.compile({"measures": ["revenue"], "filters": {"segment": {"not": ["vip"], "every": "yes"}}})
    with pytest.raises(QueryError, match="give `in`, `not`, `between` or `empty` too"):
        engine.compile({"measures": ["revenue"], "filters": {"segment": {"every": True}}})
    with pytest.raises(QueryError, match="every is for a filter of a dimension"):
        engine.compile({"measures": ["revenue"], "having": {"revenue": {"between": [1, None], "every": True}}})
    # on a dimension with one value per row it is the plain filter
    a = engine.compile({"measures": ["revenue"], "filters": {"country": {"not": ["DE"], "every": True}}, "as_of": AS_OF}).sql
    assert a == engine.compile({"measures": ["revenue"], "filters": {"country": {"not": ["DE"]}}, "as_of": AS_OF}).sql


def test_a_dimension_through_another_role_of_its_table(check):
    """`acq_campaigns__channel`: the channel, written once on campaigns, read on the campaign that brought the customer
    (MetricFlow's entity path): as acq_channel, a dimension the model writes for that role; a filter on the agency of
    that campaign (acq_agencies__agency) the same way."""
    acq = """(SELECT cu.customer_id, c.channel, a.agency FROM customers cu LEFT JOIN campaigns c ON c.campaign_id = cu.acq_campaign_id
               LEFT JOIN agencies a ON a.agency_id = c.agency_id)"""
    check({"measures": ["revenue", "spend"], "by": ["acq_campaigns__channel"], "filters": {"acq_agencies__agency": ["Northwind"]}, "as_of": AS_OF},
          f"""WITH r AS (SELECT acq.channel, sum(o.amount) AS v FROM orders o JOIN {acq} acq ON acq.customer_id = o.customer_id
                         WHERE acq.agency = 'Northwind' GROUP BY 1),
                   s AS (SELECT c.channel, sum(s.cost) AS v FROM ad_spend s JOIN campaigns c ON c.campaign_id = s.campaign_id
                         JOIN agencies a ON a.agency_id = c.agency_id WHERE a.agency = 'Northwind' GROUP BY 1),
                   k AS (SELECT channel FROM r UNION SELECT channel FROM s)
              SELECT k.channel, coalesce(r.v, 0), coalesce(s.v, 0) FROM k LEFT JOIN r ON r.channel = k.channel LEFT JOIN s ON s.channel = k.channel
              ORDER BY 1""")


def test_a_path_names_a_role_of_the_dimensions_table(engine):
    with pytest.raises(QueryError, match=r"customers__channel: channel is a dimension of campaigns, and customers is another table.*acq_campaigns__channel"):
        engine.compile({"measures": ["revenue"], "by": ["customers__channel"]})
    with pytest.raises(QueryError, match="orders_d7 is a measure counted per entity"):
        engine.compile({"measures": ["revenue"], "filters": {"customers__orders_d7": [1]}})
    with pytest.raises(QueryError, match="unknown dimension 'nowhere__channel'"):
        engine.compile({"measures": ["revenue"], "by": ["nowhere__channel"]})
    assert "acq_campaigns__channel" in engine.request_schema()["properties"]["by"]["items"]["anyOf"][0]["enum"]
    assert "`acq_campaigns__channel`" in engine.describe()


SHARE = {"dimensions": {"acq_campaign": {"table": "acq_campaigns", "expr": "campaign_id"}},
         "measures": {"spend_by_country": {"expr": "spend@total(country)@ignore(country) * new_customers / nullif(new_customers@total(country)@ignore(country), 0)"},
                      "campaign_spend": {"agg": "sum", "of": "spend_by_country", "per": "acq_campaign"}}}


def test_a_cost_shared_per_a_key_the_answer_does_not_have(con, backend):
    """Each campaign's spend shared over the countries of the customers that campaign brought, then summed per country (a
    nested measure over the formula of the sharing, per the campaign): a country brought by cheap campaigns gets less
    than its share of all customers would give it; the countries add up to the spend."""
    raw = _raw()
    for section, items in SHARE.items():
        raw[section].update(items)
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["campaign_spend", "spend_by_country"], "by": ["country"], "as_of": AS_OF, "totals": True}
    got = backend.query(engine.compile(q).sql)
    want = con.execute("""
        WITH s AS (SELECT campaign_id, sum(cost) AS v FROM ad_spend GROUP BY 1),
             n AS (SELECT acq_campaign_id AS c, country, count(*) AS v FROM customers GROUP BY 1, 2),
             t AS (SELECT c, sum(v) AS v FROM n GROUP BY 1),
             per AS (SELECT n.country, sum(s.v * n.v / t.v) AS v FROM n JOIN t ON t.c = n.c JOIN s ON s.campaign_id = n.c GROUP BY 1),
             flat AS (SELECT country, (SELECT sum(cost) FROM ad_spend) * count(*) / (SELECT count(*) FROM customers) AS v FROM customers GROUP BY 1)
        SELECT per.country, per.v, flat.v, false FROM per JOIN flat ON flat.country IS NOT DISTINCT FROM per.country
        UNION ALL SELECT NULL, (SELECT sum(cost) FROM ad_spend), (SELECT sum(cost) FROM ad_spend), true
        ORDER BY 4, 1 NULLS LAST""").fetchall()
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0] and g[1] == pytest.approx(w[1], rel=1e-9) and g[2] == pytest.approx(w[2], rel=1e-9), (g, w)
    assert any(abs(g[1] - g[2]) > 1 for g in got[:-1])           # sharing per campaign is not sharing the total


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


@pytest.mark.parametrize("change, message", [
    # a table reached in two ways: the order's campaign's agency, and directly
    (lambda r: r["facts"]["orders"]["joins"].update(agencies="campaign_id"), "table agencies is reached both orders -> agencies and orders -> campaigns -> agencies"),
    # a circle: campaigns -> agencies -> campaigns
    (lambda r: r["tables"]["agencies"].update(joins={"campaigns": "agency_id"}), "circle"),
    (lambda r: r["tables"].update(lone={"key": "a", "joins": {"lone2": "b"}}, lone2={"key": "b", "joins": {"lone": "a"}}), "go round in a circle"),
    (lambda r: r["tables"]["categories"].update(bridge="category_id"), "`key` .* or `bridge` .*, not both"),
    (lambda r: r["tables"]["customers"].update(joins={"agencies": "x"}), "in `entity.joins`, not in `tables`"),
    (lambda r: r["tables"]["campaigns"].update(joins={"nowhere": "x"}), "joins table nowhere, which has no key"),
    (lambda r: r["dimensions"].update(cat_then={"fact": "subscriptions", "table": "customer_segments", "expr": "segment"}), "through the bridge"),
    (lambda r: r["funnels"]["product_purchase"].update(hold="category"), "funnel product_purchase: category has several values"),
    (lambda r: r["dimensions"].update(toy_carts={"measure": "carts@toys"}) or r["modifiers"].update(toys={"filters": {"category": ["toys"]}}),
     "dimension toy_carts: category has several values"),
    (lambda r: r["facts"]["orders"]["joins"].update(campaigns="order_id") or r["tables"].update(orders={"joins": {"campaigns": "campaign_id"}}),
     "joins campaigns by order_id, while its table orders joins it by campaign_id"),
    # a value of a row read through a bridge: several values, not one
    (lambda r: r["measures"].update(vip_amount={"fact": "orders", "agg": "sum", "expr": "CASE WHEN {segment} = 'vip' THEN amount END"}),
     "measure vip_amount: expr reads {segment}, which has several values per row of orders"),
    # a state per a value of a dimension the state's rows reach through a bridge; or that a fact reading it reaches so
    (lambda r: r["dimensions"].update(mrr_by_segment={"fact": "subscriptions", "expr": "mrr", "per": "segment"}),
     "per: subscriptions reaches segment through a bridge"),
    (lambda r: r["facts"]["orders"]["joins"].pop("currencies") and r["tables"].update(
        orders={"joins": {"order_currencies": "order_id"}}, order_currencies={"bridge": "order_id", "joins": {"currencies": "currency"}}),
     r"measure revenue_usd: expr reads {usd_rate}, and orders has no link to it"),
])
def test_joins_are_checked_at_load(change, message):
    raw = _raw()
    change(raw)
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_check_reads_the_joins_of_tables_and_takes_a_bridge_as_several_rows(con):
    from maratus import Engine
    report = Engine.from_file(MODEL, con=con).check()
    assert report.ok, str(report)                                   # product_categories and customer_segments repeat their keys
    raw = _raw()
    raw["tables"]["campaigns"]["joins"] = {"agencies": "agency_idx"}
    report = Engine(build(raw), con=con).check()
    assert any("column agency_idx, read by table campaigns: joins.agencies" in p for p in report.problems), str(report)
    con.execute("CREATE OR REPLACE TABLE campaigns_x AS SELECT * REPLACE (CASE WHEN campaign_id = 1 THEN 42 ELSE agency_id END AS agency_id) FROM campaigns")
    report = Engine.from_file(MODEL, con=con, tables={"campaigns": "campaigns_x"}).check()
    assert any(n.startswith("table campaigns: 1 rows have a agency_id with no row in agencies") for n in report.notes), str(report)


SHARED = {"spend_shared": "spend@total(country)@ignore(country) * new_customers / nullif(new_customers@total(country)@ignore(country), 0)"}


def test_a_cost_without_an_entity_shared_by_a_driver(check):
    """Ad spend has no country; shared over the countries of the customers it brought, in each month, in proportion to
    the new customers (SQLBI's budget allocation): the countries of a month add up to its spend, also under a filter."""
    check({"measures": ["spend_shared"], "by": ["month", "country"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF,
           "formulas": SHARED, "totals": True},
          """WITH s AS (SELECT CAST(date_trunc('month', day) AS DATE) AS m, sum(cost) AS v FROM ad_spend
                        WHERE day BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1),
                  n AS (SELECT CAST(date_trunc('month', first_order_date) AS DATE) AS m, country, count(*) AS v FROM customers
                        WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1, 2)
             SELECT n.m, n.country, s.v * n.v / sum(n.v) OVER (PARTITION BY n.m), false FROM n JOIN s ON s.m = n.m
             UNION ALL SELECT NULL, NULL, (SELECT sum(v) FROM s), true
             ORDER BY 4, 1, 2 NULLS LAST""")
    check({"measures": ["spend_shared"], "by": ["country"], "filters": {"country": ["DE"]}, "as_of": AS_OF, "formulas": SHARED},
          """SELECT 'DE', (SELECT sum(cost) FROM ad_spend) * count(*) FILTER (WHERE country = 'DE') / count(*) FROM customers""")
