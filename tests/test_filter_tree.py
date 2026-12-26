"""`or` and `and` in a request's `filters`: conditions over several dimensions, compared with SQL written by hand."""
from __future__ import annotations

import pytest

from maratus import QueryError

AS_OF = "2026-03-20"
M = "CAST(date_trunc('month', {}) AS DATE)"
ORDERS = """orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id"""
# (a German refund) or (a French order of a paid campaign) or (a customer without a country)
OR3 = {"or": [{"country": "DE", "status": "refunded"}, {"country": ["FR"], "channel": "paid"}, {"country": {"empty": True}}]}
OR3_SQL = "((cu.country = 'DE' AND o.status = 'refunded') OR (cu.country = 'FR' AND ca.channel = 'paid') OR cu.country IS NULL)"


def test_or_over_dimensions_of_three_tables_with_totals(check):
    """The order's status, its campaign's channel and its customer's country in one condition: a row passes when one
    of the parts holds; with a filter of the request too (all must hold), and in the totals row."""
    check({"measures": ["revenue", "orders", "buyers"], "by": ["channel"], "filters": {"status": {"not": ["x"]}, **OR3}, "totals": True},
          f"""SELECT * FROM (SELECT ca.channel, sum(o.amount), count(*), count(DISTINCT o.customer_id), false t FROM {ORDERS} WHERE {OR3_SQL} GROUP BY 1
                             UNION ALL SELECT NULL, sum(o.amount), count(*), count(DISTINCT o.customer_id), true FROM {ORDERS} WHERE {OR3_SQL})
              ORDER BY t, 1 NULLS LAST""")


def test_and_of_ors(check):
    """`and` of two `or`s (demographics OR'd, AND addresses OR'd), not the same as one `or` of all."""
    filters = {"and": [{"or": [{"country": "DE"}, {"status": "refunded"}]}, {"or": [{"channel": "paid"}, {"country": "FR"}]}]}
    check({"measures": ["revenue", "orders"], "by": ["country"], "filters": filters},
          f"""SELECT cu.country, sum(o.amount), count(*) FROM {ORDERS}
              WHERE (cu.country = 'DE' OR o.status = 'refunded') AND (ca.channel = 'paid' OR cu.country = 'FR') GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_every_entry_of_a_mapping_holds_beside_or_and_and(check):
    """`filters` is one mapping: a dimension, `or` and `and` side by side all hold, inside a part of an `or` too. Any entry
    left out, or read as one more choice of the `or`, gives other rows."""
    check({"measures": ["revenue", "orders"], "by": ["country"],
           "filters": {"channel": "paid", "or": [{"country": "DE"}, {"country": "FR", "or": [{"status": "refunded"}, {"acq_channel": "organic"}]}], "and": [{"status": {"not": ["x"]}}, {"acq_channel": {"not": ["paid"]}}]}},
          f"""SELECT cu.country, sum(o.amount), count(*) FROM {ORDERS} LEFT JOIN campaigns aq ON aq.campaign_id = cu.acq_campaign_id
              WHERE ca.channel = 'paid' AND (cu.country = 'DE' OR (cu.country = 'FR' AND (o.status = 'refunded' OR aq.channel = 'organic')))
                    AND (aq.channel IS NULL OR aq.channel <> 'paid')
              GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_ignore_takes_out_the_parts_on_its_dimensions(check):
    """`@ignore(country)` reads the condition without its parts on the country, as DAX's REMOVEFILTERS of one column of
    a filter over several: (DE and refunded) or (FR and paid) becomes refunded or paid; `@ignore(status)` gives DE or
    (FR and paid). The rows are those of the measure without @ignore."""
    filters = {"or": [{"country": "DE", "status": "refunded"}, {"country": "FR", "channel": "paid"}]}
    full = "((cu.country = 'DE' AND o.status = 'refunded') OR (cu.country = 'FR' AND ca.channel = 'paid'))"
    check({"measures": ["revenue", "revenue@ignore(country)", "revenue@ignore(status)", "orders@ignore(country, channel)"], "by": ["country"], "filters": filters},
          f"""SELECT cu.country, sum(o.amount) FILTER (WHERE {full}),
                     sum(o.amount) FILTER (WHERE o.status = 'refunded' OR ca.channel = 'paid'),
                     sum(o.amount) FILTER (WHERE cu.country = 'DE' OR (cu.country = 'FR' AND ca.channel = 'paid')),
                     count(*)
              FROM {ORDERS} GROUP BY 1 HAVING count(*) FILTER (WHERE {full}) > 0 ORDER BY 1""")


def test_or_through_a_bridge_counts_a_row_where_one_of_its_values_passes(check):
    """An event of a product in several categories passes where one of the rows met through the bridge passes: by
    category, a French event of a toy is counted under toys only; a German one under each of its categories."""
    check({"measures": ["carts"], "by": ["category"], "filters": {"or": [{"category": "toys"}, {"country": "DE"}]}, "totals": True},
          """WITH r AS (SELECT e.event_id, c.category, (c.category = 'toys' OR cu.country = 'DE') AS ok
                        FROM events e LEFT JOIN customers cu USING (customer_id) LEFT JOIN product_categories pc ON pc.product_id = e.product_id
                        LEFT JOIN categories c ON c.category_id = pc.category_id WHERE e.event_type = 'cart')
             SELECT * FROM (SELECT category, count(DISTINCT event_id), false t FROM r WHERE ok GROUP BY 1
                            UNION ALL SELECT NULL, count(DISTINCT event_id), true FROM r WHERE ok)
             ORDER BY t, 1 NULLS LAST""", notes=1)


def test_a_life_window_and_a_nested_measure_under_or(check):
    """The cohort's first week by the customer's country or acquisition channel, and the median order of a customer."""
    acq = "campaigns aq ON aq.campaign_id = cu.acq_campaign_id"
    check({"measures": ["revenue@D7", "new_customers@D7"], "by": ["cohort_month"], "as_of": AS_OF,
           "filters": {"or": [{"country": "DE"}, {"acq_channel": "paid", "country": {"not": "FR"}}]}},
          f"""WITH c AS (SELECT cu.* FROM customers cu LEFT JOIN {acq}
                         WHERE first_order_date <= DATE '{AS_OF}' - 6 AND (cu.country = 'DE' OR (aq.channel = 'paid' AND (cu.country IS NULL OR cu.country <> 'FR')))),
                   r AS (SELECT {M.format('c.first_order_date')} m, sum(amount) v FROM orders o JOIN c USING (customer_id)
                         WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 7 GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM c GROUP BY 1)
              SELECT m, coalesce(r.v, 0), n.v FROM n LEFT JOIN r USING (m) ORDER BY 1""", notes=1)
    # @ignore(status): an `or` with a part on the status cuts nothing, also in the inner statement of a nested measure
    check({"measures": ["median_aov", "median_aov@ignore(status)"], "by": ["country"], "filters": {"or": [{"status": "refunded"}, {"channel": "paid"}]}},
          f"""WITH per AS (SELECT cu.country, o.customer_id, avg(o.amount) a, avg(o.amount) FILTER (WHERE o.status = 'refunded' OR ca.channel = 'paid') b
                           FROM {ORDERS} GROUP BY 1, 2)
              SELECT country, median(b), median(a) FROM per GROUP BY 1 HAVING count(b) > 0 ORDER BY 1 NULLS LAST""")


def test_the_values_are_literals(con, engine):
    c = engine.compile({"measures": ["revenue"], "filters": {"or": [{"country": "D'E; DROP TABLE orders --"}, {"status": "x"}]}})
    assert "'D''E; DROP TABLE orders --'" in c.sql
    assert con.execute(c.sql).fetchall() == [(0,)]
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == 5000


@pytest.mark.parametrize("filters, message", [
    ([{"country": "DE"}], "expected a mapping"),
    ({"or": [{}, {"country": "DE"}]}, r"filters.or\[0\]: expected a mapping"),
    ({"or": []}, "non-empty list"),
    ({"or": {"country": "DE"}}, "non-empty list"),
    ({"or": [{"country": "DE"}], "and": []}, r"filters.and: expected a non-empty list"),
    ({"or": [{"countyr": "DE"}]}, r"filters.or\[0\]: unknown dimension 'countyr'; did you mean country"),
    ({"and": [{"country": {"between": ["US", "DE"]}}]}, r"filters.and\[0\].country: between: the low end"),
    ({"country": None}, "a value must be"),
    ({"and": [{"month": [1]}]}, r"filters.and\[0\]: month says when, and stands beside `or` and `and`"),
])
def test_a_bad_condition_is_refused(engine, filters, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], "filters": filters})
