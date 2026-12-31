"""What a query's SQL does that is easily missed (drafts/missed.py), counted by hand on five orders.

Orders 1 and 2 are of customer 1 (DE), 3 of customer 2 (FR), 4 of a customer 9 the table has not, 5 of nobody; amounts 10, 10, 20, 40, 5; tips on
1 and 4 only. So a LEFT JOIN of the customers keeps two orders that WHERE country = 'DE' leaves out, count(tip) is 2 and not 5, and a DISTINCT
takes one of the two orders of 10 for the other: 75 for 85.
"""
from __future__ import annotations

import duckdb
import pytest
from conftest import MODEL

from maratus import Engine, QueryError, build
from maratus.drafts import draft
from maratus.drafts.missed import easily_missed
from maratus.drafts.tables import Tables

TO_CUSTOMERS = "SELECT sum(amount) FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id"


@pytest.fixture(scope="module")
def few():
    con = duckdb.connect()
    con.execute("""CREATE TABLE customers AS SELECT * FROM (VALUES (1, 'DE', 7), (2, 'FR', 7), (3, NULL, 8)) t(customer_id, country, region_id);
        CREATE TABLE regions AS SELECT * FROM (VALUES (7, 'EU')) t(region_id, region);
        CREATE TABLE orders AS SELECT *, DATE '2026-01-05' + order_id AS day FROM (VALUES (1, 1, 10, 1), (2, 1, 10, NULL), (3, 2, 20, NULL), (4, 9, 40, 2), (5, NULL, 5, NULL)) t(order_id, customer_id, amount, tip);
        CREATE TABLE items AS SELECT * FROM (VALUES (1, 'a'), (1, 'b'), (2, 'a')) t(order_id, product)""")
    return con


@pytest.mark.parametrize(("sql", "said"), [
    (f"{TO_CUSTOMERS} WHERE c.country = 'DE'", "LEFT JOIN customers keeps 2 rows without a match, and WHERE c.country = 'DE' leaves out every one of them: it counts as an INNER JOIN"),
    (f"{TO_CUSTOMERS} WHERE country = 'DE' AND amount > 5", "keeps 1 row without a match, and WHERE country = 'DE' leaves out"),
    (f"{TO_CUSTOMERS} JOIN regions r ON r.region_id = c.region_id", "keeps 2 rows without a match, and the INNER JOIN regions after it, on a column of customers, leaves out"),
    ("SELECT count(tip) FROM orders", "count(tip) counts the 2 rows of 5 that have tip"),
    ("SELECT count(tip) FILTER (WHERE amount >= 20) FROM orders", "count(tip) counts the 1 row of 2 that have tip"),
    ("WITH big AS (SELECT * FROM orders WHERE amount > 5) SELECT count(tip) FROM big", "count(tip) counts the 2 rows of 4 that have tip"),
    ("WITH orders AS (SELECT customer_id, count(tip) AS n FROM orders GROUP BY 1) SELECT sum(n) FROM orders", "count(tip) counts the 2 rows of 5 that have tip"),   # inside, the table
    ("SELECT country, count(*) FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id GROUP BY 1", "count(*) counts as one each 1 row for which LEFT JOIN orders finds none; count(o.customer_id)"),
    ("SELECT sum(DISTINCT amount) FROM orders", "sum(DISTINCT amount) takes each different value once: 1 of 5 values are left out"),
    ("SELECT sum(amount) FROM (SELECT DISTINCT customer_id, amount FROM orders) x", "SELECT DISTINCT customer_id, amount takes out 1 of 5 rows, each the same as another, before the sum over it: rows of their own that look alike"),
    ("WITH x AS (SELECT DISTINCT o.order_id, amount FROM orders o JOIN items i ON i.order_id = o.order_id) SELECT sum(amount) FROM x", "takes out 1 of 3 rows, each the same as another, before the sum over it: a join may repeat them"),
])
def test_what_is_easily_missed_is_said_with_its_rows(few, sql, said):
    found = easily_missed(sql, Tables(few))
    assert len(found) == 1 and said in found[0], found


@pytest.mark.parametrize("sql", [
    f"{TO_CUSTOMERS} WHERE amount > 5", f"{TO_CUSTOMERS} WHERE c.country = 'DE' OR c.country IS NULL", f"{TO_CUSTOMERS} WHERE c.customer_id IS NULL",      # a match is not needed
    f"{TO_CUSTOMERS} AND c.country = 'DE'", f"{TO_CUSTOMERS} WHERE c.country = 'DE' AND amount = 10 AND o.customer_id = 1",                                 # no row without a match is there
    "SELECT count(order_id) FROM orders", "SELECT count(1), count(*) FROM orders", "SELECT count(*), count(tip) FROM orders", "SELECT count(CASE WHEN tip > 0 THEN 1 END) FROM orders",
    "SELECT country, count(o.order_id) FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id GROUP BY 1",
    "SELECT avg(DISTINCT order_id) FROM orders", "SELECT count(*) FROM (SELECT DISTINCT customer_id FROM orders) x",
    "WITH orders AS (SELECT * FROM orders WHERE tip > 0) SELECT count(tip) FROM orders",                         # the view's name hides the table's
    "SELECT count(tip) FROM orders, customers", "SELECT count(tip) FROM orders WHERE amount > 'x'", "SELECT count(tip) FROM 'orders.csv'",                  # not run, or fails: nothing is said
    "SELECT count(tip) FROM orders WHERE getenv('HOME') = 'x'", "DROP TABLE orders",
])
def test_nothing_is_said_where_no_row_is_concerned(few, sql):
    assert easily_missed(sql, Tables(few)) == ()


def test_a_draft_names_them_with_the_queries_it_reads_and_does_not(few):
    d = draft([{"query": q} for q in ("SELECT count(tip) AS tipped FROM orders", "SELECT count(1) AS n FROM orders", "SELECT sum(DISTINCT amount) AS a FROM orders", "SELECT count(tip) AS tipped FROM orders WHERE day > '2026-01-01'")], few)
    assert [(text.split(" ")[0], ns) for text, ns in d.missed] == [("count(tip)", (1, 4)), ("sum(DISTINCT", (3,))]
    report = d.report()
    assert "- queries 1, 4: count(tip) counts the 2 rows of 5 that have tip" in report and "- query 3: sum(DISTINCT amount) takes" in report
    assert d.ok and d.model["measures"]["n"] == {"fact": "orders", "agg": "count"}                    # count(1) counts the rows, as count(*)


def test_count_of_a_column_against_the_models_count_of_the_rows(con):
    """The part between the two is the orders without a tip; the model's `orders` counts rows, and no measure of it counts tips."""
    engine = Engine.from_file(MODEL, con=con)
    every, tips = con.execute("SELECT count(*), count(tip) FROM orders WHERE order_date <= '2026-04-01'").fetchone()
    assert 0 < tips < every
    result = engine.difference_sql("SELECT count(tip) FROM orders WHERE order_date <= '2026-04-01'", {"measures": ["orders"], "as_of": "2026-04-01"})
    assert result.rows[0][-1] == tips and result.rows[-1][-1] == every
    assert result.rows[1][1:] == ("the query -> its reading: the query counts the rows that have tip, orders every row", every - tips)
    assert any("easily missed in the query: count(tip) counts the" in n for n in result.notes)
    assert engine.read_sql("SELECT count(1) FROM orders").request["measures"] == ["orders"]
    with pytest.raises(QueryError, match=r"is not read: sum\(DISTINCT \.\.\.\).*Easily missed in it: sum\(DISTINCT amount\) takes each different value once"):
        engine.read_sql("SELECT sum(DISTINCT amount) FROM orders")


@pytest.mark.parametrize(("measure", "sql", "gaps"), [
    ({"agg": "count", "expr": "order_id"}, "SELECT count(*) FROM orders", ()),                  # every order has its number: the same count
    ({"agg": "count", "expr": "tip"}, "SELECT count(*) FROM orders", ("the query counts every row, n those that have tip",)),
    ({"agg": "count"}, "SELECT count(order_id) FROM orders", ()),
    ({"agg": "count", "where": "tip IS NOT NULL"}, "SELECT count(tip) FROM orders", ()),
])
def test_a_count_is_read_as_the_count_the_model_has(few, measure, sql, gaps):
    model = build({"name": "m", "tables": {"orders": {"key": "order_id"}}, "facts": {"orders": {"date": "day"}}, "measures": {"n": {"fact": "orders", **measure}}})
    reading = Engine(model, con=few).read_sql(sql, as_of="2026-02-01")
    assert reading.request["measures"] == ["n"] and reading.gaps == gaps
