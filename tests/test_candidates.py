"""`candidates: {sample, keep}`: the largest groups chosen on a sample of the entities, then counted exactly.

The reference queries choose the groups by hand on the customers of the same hash and count them over every row. At a
sixteenth of the customers the sample ranks the products otherwise than the whole does (2, 1, 3 where the whole has 5,
2, 4), so an answer read off the sample, or one that counts every product, has other rows."""
from __future__ import annotations

import re

import pytest
import yaml
from conftest import MODEL, shop_engine
from test_sampling import SAMPLED

from maratus import Engine, QueryError, build
from maratus.errors import Conflict

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql")
SIXTEENTH = SAMPLED.format(t="10000000")
TOP = {"measures": ["carts", "cart_value"], "by": ["product"], "sort": ["carts", "desc"], "limit": 2, "candidates": {"sample": 0.0625, "keep": 3},
       "as_of": "2026-04-30"}


def test_chosen_on_the_sample_and_counted_exactly(check):
    """The three products with the most carts of the sampled customers; the two of them with the most carts of everyone."""
    got = check({**TOP, "measures": ["carts", "revenue"]}, f"""
WITH chosen AS (SELECT product_id FROM events WHERE event_type = 'cart' AND {SIXTEENTH} GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 3)
SELECT product_id, count(*), NULL FROM events WHERE event_type = 'cart' AND product_id IN (FROM chosen) GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 2""",
                notes=["NO_LINK", "CANDIDATES"])
    assert [r[0] for r in got] == [2, 1]           # the whole's are 5 and 2


def test_the_row_without_a_value_is_a_candidate_too(check):
    """Orders without a campaign have no agency: their row is counted as any other; a trim's threshold is each agency's own
    and `buyers` a distinct count, exact though a sample could not add it up over the agencies."""
    check({"measures": ["revenue", "buyers", "revenue@core"], "by": ["agency"], "sort": ["revenue", "desc"], "limit": 3,
           "candidates": {"sample": 0.5}, "as_of": "2026-04-30"}, """
WITH o AS (SELECT o.*, agency FROM orders o LEFT JOIN campaigns USING (campaign_id) LEFT JOIN agencies USING (agency_id)),
     e AS (SELECT agency, customer_id, sum(amount) AS s FROM o GROUP BY ALL),
     k AS (SELECT agency, customer_id FROM (SELECT *, quantile_cont(CAST(s AS DOUBLE), 0.95) OVER w AS top, quantile_cont(CAST(s AS DOUBLE), 0.05) OVER w AS low
                                            FROM e WINDOW w AS (PARTITION BY agency)) WHERE s BETWEEN low AND top)
SELECT agency, sum(amount), count(DISTINCT customer_id),
       sum(amount) FILTER (EXISTS (FROM k WHERE k.agency IS NOT DISTINCT FROM o.agency AND k.customer_id = o.customer_id))
FROM o GROUP BY 1 ORDER BY 2 DESC""", notes=["NOT_RANKED", "CANDIDATES"])


def test_the_filters_hold_in_both_reads(check):
    """A period, a filter and a having-free request: the sample is chosen among the same rows as the exact answer counts."""
    where = "event_type = 'cart' AND CAST(event_time AS DATE) BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' AND customer_id IN (SELECT customer_id FROM customers WHERE country = 'DE')"
    check({**TOP, "measures": ["carts"], "period": ["2026-03-01", "2026-03-31"], "filters": {"country": "DE"}, "candidates": {"sample": 0.25, "keep": 2}, "limit": 1}, f"""
WITH chosen AS (SELECT product_id FROM events WHERE {where} AND {SAMPLED.format(t='40000000')} GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 2)
SELECT product_id, count(*) FROM events WHERE {where} AND product_id IN (FROM chosen) GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1""", notes=["CANDIDATES"])


def test_a_stored_sample_chooses_and_a_rollup_answers(con):
    """The groups found in the stored sample's rows, the values from a rollup where one holds them: the numbers of the
    request without either."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    engine = Engine(build({**raw, "samples": {"tenth": {"fraction": 0.1}}, "rollups": {"by_agency": {"dimensions": ["agency"], "measures": ["revenue", "orders"]}}}), con=con)
    names = [*engine.model.samples["tenth"].tables, "by_agency"]
    ask = {"measures": ["revenue", "orders"], "by": ["agency"], "sort": ["revenue", "desc"], "limit": 2, "as_of": "2026-04-30"}
    want = engine.run(ask).rows
    try:
        for n in names:
            con.execute(f"CREATE TABLE {n} AS {engine.rollup_sql(n, '2026-04-30')}")
        got = engine.run({**ask, "candidates": {"sample": "tenth"}})
    finally:
        for n in names:
            con.execute(f"DROP TABLE IF EXISTS {n}")
    assert "FROM tenth_orders" in got.sql and "FROM by_agency" in got.sql
    assert [r[0] for r in got.rows] == [r[0] for r in want] and [r[1:] for r in got.rows] == [pytest.approx(r[1:]) for r in want]


def test_one_statement_on_every_database():
    """The groups are found once, in a CTE the exact part reads; no interval is computed for values nobody is shown."""
    for d in DIALECTS:
        c = shop_engine(d).compile(TOP)
        assert c.columns == ("product", "carts", "cart_value")
        assert len(re.findall(r"__candidates\w*\W+AS (?:MATERIALIZED )?\(SELECT", c.sql)) == 1, d
        assert "SQRT" not in c.sql.upper(), d
        said = next(n for n in c.notes if n.code == "CANDIDATES")
        assert "at most 3 values were counted" in said and "a sample of 6.25 % of the entities" in said


@pytest.mark.parametrize("change, message", [
    ({"candidates": 0.05}, "candidates: expected"),
    ({"candidates": {"sample": 0.05, "size": 3}}, "candidates: expected"),
    ({"candidates": {"sample": None}}, "none is asked for"),
    ({"candidates": {"sample": 0.05, "keep": 1}}, "candidates.keep: expected a whole number from `limit` (2)"),
    ({"candidates": {"sample": {"error": 0.05}}}, "candidates.sample: name a fraction"),
    ({"by": ["month"]}, "among the values of one dimension"),
    ({"by": ["product", "country"]}, "among the values of one dimension"),
    ({"sort": ["carts", "asc"]}, "finds the largest groups"),
    ({"sort": ["product", "desc"]}, "finds the largest groups"),
    ({"limit": None}, "finds the largest groups"),
    ({"totals": True}, "candidates, totals"),
    ({"having": {"carts": {"gt": 3}}}, "candidates, having"),
    ({"sample": 0.5}, "candidates, sample: the values shown are exact"),
    ({"measures": ["carts", "carts@total(product)"]}, "@share read the other groups too"),
    ({"measures": ["carts", "r"], "formulas": {"r": "rank(carts)"}}, "calculated over the rows of every group"),
    ({"measures": ["revenue"], "sort": ["revenue", "desc"]}, "revenue is empty by product"),
    ({"by": ["category"]}, "several values of category"),
    ({"measures": ["campaigns_used"], "by": ["agency"], "sort": ["campaigns_used", "desc"]}, "cannot be estimated from a sample"),
])
def test_refused(change, message):
    body = {k: v for k, v in {**TOP, **change}.items() if v is not None}
    with pytest.raises(QueryError, match=re.escape(message)):
        shop_engine("duckdb").compile(body)


def test_refused_where_small_groups_are_merged():
    engine = Engine(build({**yaml.safe_load(MODEL.read_text(encoding="utf-8")), "min_group": "buyers >= 30"}))
    with pytest.raises(Conflict, match="merges small groups into one row"):
        engine.compile(TOP)
    assert engine.compile({**TOP, "min_group": False}).columns == ("product", "carts", "cart_value")


def test_operators_refuse_it():
    engine = shop_engine("duckdb")
    with pytest.raises(QueryError, match="candidates"):
        engine.difference(TOP, {**TOP, "as_of": "2026-03-31"})
