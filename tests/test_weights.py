"""A bridge with weights (`bridge: {column, weight}`, docs/design/joins.md, decision 3): additive measures are
multiplied by each row's share and the members add up to the total; non-additive measures are refused; the data profile
checks that the weights of each key add up to 1. Hand-written SQL over the raw tables on DuckDB, and every dialect
compiled."""
from __future__ import annotations

from decimal import Decimal

import duckdb
import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, QueryError, build
from maratus import data_profile as dp

AS_OF = "2026-06-30"
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")

SHARES = "(SELECT customer_id, region_id, sum(share) AS s FROM wcustomer_regions GROUP BY 1, 2)"


def _raw() -> dict:
    """The shop with a weighted bridge on the customer: each customer's share of each region (some in two, one twice,
    some in none)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["tables"]["wregions"] = {"key": "region_id"}
    raw["tables"]["wcustomer_regions"] = {"bridge": {"column": "customer_id", "weight": "share"}, "joins": {"wregions": "region_id"}}
    raw["entity"]["joins"]["wcustomer_regions"] = "customer_id"
    raw["dimensions"]["wregion"] = {"table": "wregions", "expr": "region"}
    raw["modifiers"].update({
        "north": {"filters": {"wregion": ["North"]}},
        "north_every": {"filters": {"wregion": {"in": ["North"], "every": True}}},
    })
    raw["measures"].update({
        "avg_order": {"fact": "orders", "agg": "avg", "expr": "amount"},
        "min_order": {"fact": "orders", "agg": "min", "expr": "amount"},
        "max_order": {"fact": "orders", "agg": "max", "expr": "amount"},
        "north_revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{wregion} = 'North'"},
        "north_buyers": {"fact": "orders", "agg": "count_distinct", "expr": "customer_id", "where": "{wregion} = 'North'"},
        "north_median": {"fact": "orders", "agg": "median", "expr": "amount", "where": "{wregion} = 'North'"},
        "north_p90": {"fact": "orders", "agg": "quantile(0.9)", "expr": "amount", "where": "{wregion} = 'North'"},
        "north_min": {"fact": "orders", "agg": "min", "expr": "amount", "where": "{wregion} = 'North'"},
        "north_max": {"fact": "orders", "agg": "max", "expr": "amount", "where": "{wregion} = 'North'"},
        "north_avg": {"fact": "orders", "agg": "avg", "expr": "amount", "where": "{wregion} = 'North'"},
        "north_spread": {"fact": "orders", "agg": "stddev", "expr": "amount", "where": "{wregion} = 'North'"},
    })
    return raw


@pytest.fixture(scope="module", autouse=True)
def regions_data(con):
    con.execute("CREATE OR REPLACE TABLE wregions AS SELECT * FROM (VALUES (1, 'North'), (2, 'South'), (3, 'East')) t(region_id, region)")
    con.execute("""CREATE OR REPLACE TABLE wcustomer_regions AS
        SELECT customer_id, 1 AS region_id, 0.7 AS share FROM customers WHERE customer_id % 5 = 1
        UNION ALL SELECT customer_id, 2, 0.3 FROM customers WHERE customer_id % 5 = 1
        UNION ALL SELECT customer_id, 1, 0.25 FROM customers WHERE customer_id % 5 = 2
        UNION ALL SELECT customer_id, 2, 0.75 FROM customers WHERE customer_id % 5 = 2
        UNION ALL SELECT customer_id, 3, 1.0 FROM customers WHERE customer_id % 5 = 3
        UNION ALL SELECT customer_id, 1, 0.4 FROM customers WHERE customer_id % 5 = 4
        UNION ALL SELECT customer_id, 1, 0.6 FROM customers WHERE customer_id % 5 = 4""")


@pytest.fixture(scope="module")
def weighted(con):
    return Engine(build(_raw()), con=con)


def _approx(got, want):
    def num(v):
        return float(v) if isinstance(v, Decimal) else v
    assert len(got) == len(want)
    for g, w in zip(got, want):
        g, w = tuple(map(num, g)), tuple(map(num, w))
        assert len(g) == len(w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def test_additive_measures_are_split_by_their_share_and_add_up_to_the_total(con, weighted):
    """Revenue, orders and AOV by the weighted region: a customer in two regions gives each its share, a region written
    twice gives the sum of its shares, a customer in no region is in the empty row with weight 1; the total row counts
    every order once. The note ALLOCATED says so, and MANY_VALUES is not said."""
    sql = weighted.compile({"measures": ["revenue", "orders", "aov"], "by": ["wregion"], "totals": True, "as_of": AS_OF}).sql
    got = con.execute(sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id FROM orders o WHERE o.order_date <= DATE '{AS_OF}'),
            x AS (SELECT r.region, o.amount * s.s AS amount, s.s AS n
                  FROM o JOIN shares s ON s.customer_id = o.customer_id JOIN wregions r ON r.region_id = s.region_id
                  UNION ALL
                  SELECT NULL, o.amount, 1.0 FROM o WHERE NOT EXISTS (SELECT 1 FROM wcustomer_regions x WHERE x.customer_id = o.customer_id))
        SELECT region, sum(amount), sum(n), CASE WHEN sum(n) = 0 THEN NULL ELSE sum(amount) / sum(n) END, false FROM x GROUP BY 1
        UNION ALL
        SELECT NULL, sum(o.amount), count(*), sum(o.amount) / count(*), true FROM o
        ORDER BY 5, 1 NULLS LAST""").fetchall()
    _approx(got, want)
    assert sum(r[1] for r in got if not r[-1]) == pytest.approx(got[-1][1], rel=1e-9)
    assert sum(r[2] for r in got if not r[-1]) == pytest.approx(got[-1][2], rel=1e-9)
    assert [r[0] for r in got] == ["East", "North", "South", None, None]
    notes = [n for n in weighted.compile({"measures": ["revenue", "orders"], "by": ["wregion"], "as_of": AS_OF}).notes]
    assert [n.code for n in notes] == ["ALLOCATED"], notes
    assert "wcustomer_regions" in str(notes[0])


def test_a_total_without_the_weighted_dimension_counts_each_row_once(con, weighted):
    """No weighted dimension read: no weight, each order once, and no ALLOCATED note."""
    c = weighted.compile({"measures": ["revenue", "orders"], "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"SELECT sum(amount), count(*) FROM orders WHERE order_date <= DATE '{AS_OF}'").fetchall()
    _approx(got, want)
    assert "ALLOCATED" not in [n.code for n in c.notes]
    assert "__bw" not in c.sql
    c = weighted.compile({"measures": ["revenue", "revenue@total(wregion)"], "by": ["wregion"], "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    total = con.execute(f"SELECT sum(amount) FROM orders WHERE order_date <= DATE '{AS_OF}'").fetchone()[0]
    assert len(got) == 4 and all(r[2] == pytest.approx(total, rel=1e-9) for r in got)


def test_a_filter_on_the_weighted_dimension_keeps_only_the_share_of_the_values_it_keeps(con, weighted):
    """Filtered to North: each order counts North's share only (0.7, 0.25, 0.4 + 0.6), not the whole; a customer in no
    region fails the filter. The total row under the filter is the filtered North sum."""
    c = weighted.compile({"measures": ["revenue", "orders"], "by": ["wregion"], "filters": {"wregion": ["North"]}, "totals": True, "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id FROM orders o WHERE o.order_date <= DATE '{AS_OF}'),
            x AS (SELECT o.amount * s.s AS amount, s.s AS n
                  FROM o JOIN shares s ON s.customer_id = o.customer_id JOIN wregions r ON r.region_id = s.region_id
                  WHERE r.region = 'North')
        SELECT 'North', sum(amount), sum(n), false FROM x
        UNION ALL SELECT NULL, sum(amount), sum(n), true FROM x
        ORDER BY 4, 1 NULLS LAST""").fetchall()
    _approx(got, want)
    total = con.execute(f"SELECT sum(amount) FROM orders WHERE order_date <= DATE '{AS_OF}'").fetchone()[0]
    assert got[0][1] < total and got[1][1] == pytest.approx(got[0][1], rel=1e-9)
    # a filter on the weighted dimension with another breakdown reads only the passing rows of the bridge
    c = weighted.compile({"measures": ["revenue"], "by": ["country"], "filters": {"wregion": ["North"]}, "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES}
        SELECT cu.country, sum(o.amount * s.s) FROM orders o JOIN customers cu USING (customer_id)
        JOIN shares s ON s.customer_id = o.customer_id JOIN wregions r ON r.region_id = s.region_id
        WHERE o.order_date <= DATE '{AS_OF}' AND r.region = 'North' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    _approx(got, want)


def _north() -> str:
    """Revenue and orders of the orders whose customer has a North share, each by that share: hand SQL over the bridge."""
    return f"""WITH shares AS {SHARES}
        SELECT sum(o.amount * s.s), sum(s.s) FROM orders o JOIN shares s ON s.customer_id = o.customer_id
        JOIN wregions r ON r.region_id = s.region_id
        WHERE o.order_date <= DATE '{AS_OF}' AND r.region = 'North'"""


def _north_every() -> str:
    """Revenue and orders of the customers whose every bridge value is North (a customer in no bridge row is left out)."""
    return f"""WITH shares AS {SHARES},
            ok AS (SELECT s.customer_id FROM shares s JOIN wregions r ON r.region_id = s.region_id
                   GROUP BY 1 HAVING min(CASE WHEN r.region = 'North' THEN 1 ELSE 0 END) = 1)
        SELECT sum(o.amount * s.s), sum(s.s) FROM orders o JOIN shares s ON s.customer_id = o.customer_id
        JOIN ok ON ok.customer_id = s.customer_id WHERE o.order_date <= DATE '{AS_OF}'"""


def test_a_filter_only_on_the_weighted_dimension_is_allocated_and_noted(con, weighted):
    """A filter on wregion without it in `by` still reads the weighted bridge: only the North share is counted, the note
    ALLOCATED says so, and the same request as a filter modifier behaves the same."""
    c = weighted.compile({"measures": ["revenue", "orders"], "filters": {"wregion": ["North"]}, "as_of": AS_OF})
    want = known(con, AS_OF).execute(_north()).fetchall()
    _approx(con.execute(c.sql).fetchall(), want)
    assert [n.code for n in c.notes] == ["ALLOCATED"], c.notes
    for query in ({"measures": ["revenue@north", "orders@north"], "as_of": AS_OF},
                  {"measures": ["revenue", "orders"], "filters": {"and": [{"wregion": "North"}]}, "as_of": AS_OF}):
        got = weighted.compile(query)
        _approx(con.execute(got.sql).fetchall(), want)
        assert [n.code for n in got.notes] == ["ALLOCATED"], got.notes


def test_a_filter_on_the_weighted_dimension_with_another_breakdown_is_allocated_and_noted(con, weighted):
    """A filter on wregion by country (another dimension) weights each row by its share and carries ALLOCATED; the
    filter modifier gives the same rows and note."""
    query = {"measures": ["revenue", "orders"], "by": ["country"], "filters": {"wregion": ["North"]}, "as_of": AS_OF}
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES}
        SELECT cu.country, sum(o.amount * s.s), sum(s.s) FROM orders o JOIN customers cu USING (customer_id)
        JOIN shares s ON s.customer_id = o.customer_id JOIN wregions r ON r.region_id = s.region_id
        WHERE o.order_date <= DATE '{AS_OF}' AND r.region = 'North' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    for request in (query, {"measures": ["revenue@north", "orders@north"], "by": ["country"], "as_of": AS_OF}):
        c = weighted.compile(request)
        _approx(con.execute(c.sql).fetchall(), want)
        assert [n.code for n in c.notes] == ["ALLOCATED"], c.notes


def test_a_filter_with_every_on_the_weighted_dimension_is_allocated_and_noted(con, weighted):
    """`every: true` on a weighted dimension keeps rows whose every bridge value passes (the share they all pass with,
    weight 1), with ALLOCATED; the same through a filter modifier."""
    want = known(con, AS_OF).execute(_north_every()).fetchall()
    query = {"measures": ["revenue", "orders"], "filters": {"wregion": {"in": ["North"], "every": True}}, "as_of": AS_OF}
    for request in (query, {"measures": ["revenue@north_every", "orders@north_every"], "as_of": AS_OF}):
        c = weighted.compile(request)
        _approx(con.execute(c.sql).fetchall(), want)
        assert [n.code for n in c.notes] == ["ALLOCATED"], c.notes


def test_ignoring_the_filtered_weighted_dimension_uses_no_weight_and_has_no_note(con, weighted):
    """`@ignore(wregion)` drops the request's filter and reads no weighted bridge: the whole total, no weight, no note."""
    c = weighted.compile({"measures": ["revenue@ignore(wregion)"], "filters": {"wregion": ["North"]}, "as_of": AS_OF})
    want = known(con, AS_OF).execute(f"SELECT sum(amount) FROM orders WHERE order_date <= DATE '{AS_OF}'").fetchall()
    _approx(con.execute(c.sql).fetchall(), want)
    assert "ALLOCATED" not in [n.code for n in c.notes]
    assert "__bw" not in c.sql


def test_a_row_whose_key_has_no_members_is_in_the_empty_group_with_weight_one(con, weighted):
    """Customers in no region: the empty row counts their orders whole, and the rows still add up to the total."""
    c = weighted.compile({"measures": ["revenue", "orders"], "by": ["wregion"], "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id FROM orders o WHERE o.order_date <= DATE '{AS_OF}')
        SELECT NULL, sum(o.amount), count(*) FROM o WHERE NOT EXISTS (SELECT 1 FROM wcustomer_regions x WHERE x.customer_id = o.customer_id)""").fetchall()
    empty = [r for r in got if r[0] is None]
    _approx(empty, want)
    assert empty[0][1] > 0 and empty[0][2] > 0


@pytest.mark.parametrize("measure, said", [
    ("buyers", "count_distinct over the weighted bridge"),
    ("median_order", "median over the weighted bridge"),
    ("p90_order", "quantile\\(0.9\\) over the weighted bridge"),
    ("order_spread", "stddev over the weighted bridge"),
    ("avg_order", "avg over the weighted bridge"),
    ("min_order", "min over the weighted bridge"),
    ("max_order", "max over the weighted bridge"),
])
def test_non_additive_measures_are_refused_over_a_weighted_bridge(weighted, measure, said):
    with pytest.raises(QueryError, match=said):
        weighted.compile({"measures": [measure], "by": ["wregion"], "as_of": AS_OF})
    assert weighted.compile({"measures": [measure], "by": ["country"], "as_of": AS_OF}).sql          # without the weighted dimension


NORTH = "EXISTS (SELECT 1 FROM wcustomer_regions w JOIN wregions r ON r.region_id = w.region_id WHERE w.customer_id = o.customer_id AND r.region = 'North')"
NORTH_OR_SOUTH = ("EXISTS (SELECT 1 FROM wcustomer_regions w JOIN wregions r ON r.region_id = w.region_id "
                  "WHERE w.customer_id = o.customer_id AND r.region IN ('North', 'South'))")
NORTH_EVERY = """o.customer_id IN (SELECT w.customer_id FROM wcustomer_regions w JOIN wregions r ON r.region_id = w.region_id
                  GROUP BY 1 HAVING min(CASE WHEN r.region = 'North' THEN 1 ELSE 0 END) = 1)"""
WHOLE_AGGS = {
    "buyers": "count(DISTINCT o.customer_id)",
    "median_order": "median(o.amount)",
    "p90_order": "quantile_cont(CAST(o.amount AS DOUBLE), 0.9)",
    "min_order": "min(o.amount)",
    "max_order": "max(o.amount)",
}
CONDITIONS = [
    pytest.param({"filters": {"wregion": ["North"]}}, NORTH, "@north", id="filter"),
    pytest.param({"filters": {"and": [{"wregion": "North"}]}}, NORTH, None, id="and"),
    pytest.param({"filters": {"wregion": {"in": ["North"], "every": True}}}, NORTH_EVERY, "@north_every", id="every"),
]


@pytest.mark.parametrize("extra, condition, modifier", CONDITIONS)
@pytest.mark.parametrize("measure, agg", list(WHOLE_AGGS.items()))
def test_whole_aggregates_read_each_passing_row_once_without_weight(con, weighted, extra, condition, modifier, measure, agg):
    """A filter, alone or under `and`, or `every` on the weighted dimension (alone, with another breakdown, or as a filter modifier)
    leaves count_distinct, median, quantile, min and max answered over the rows that have at least one passing member,
    each row once, with no weight: the hand SQL has them, the note WHOLE_ROWS names the measure, filter and bridge, and
    the SQL carries no __bw."""
    want = known(con, AS_OF).execute(f"SELECT {agg} FROM orders o WHERE o.order_date <= DATE '{AS_OF}' AND {condition}").fetchall()
    requests = [{"measures": [measure], "as_of": AS_OF, **extra}]
    if modifier is not None:
        rest = {k: v for k, v in extra.items() if k != "filters"}
        requests.append({"measures": [measure + modifier], "as_of": AS_OF, **rest})
    for request in requests:
        c = weighted.compile(request)
        _approx(con.execute(c.sql).fetchall(), want)
        assert [n.code for n in c.notes] == ["WHOLE_ROWS"], c.notes
        text = str(c.notes[0])
        assert measure in text and "wregion" in text and "North" in text and "wcustomer_regions" in text
        assert "__bw" not in c.sql


@pytest.mark.parametrize("measure, agg", [
    ("campaigns_used", "count(DISTINCT o.campaign_id)"),
    ("buyers", "count(DISTINCT o.customer_id)"),
    ("median_order", "median(o.amount)"),
    ("p90_order", "quantile_cont(CAST(o.amount AS DOUBLE), 0.9)"),
    ("min_order", "min(o.amount)"),
    ("max_order", "max(o.amount)"),
])
def test_a_row_with_two_passing_members_is_counted_once_and_not_weighted(con, weighted, measure, agg):
    """With North and South both passing, a customer in both is counted once in its two distinct values (not twice, and
    not weighted); the hand SQL asks EXISTS over the bridge. `campaigns_used` tells a distinct count weighted by share
    (distinct campaign_id * share) from the whole one."""
    want = known(con, AS_OF).execute(f"SELECT {agg} FROM orders o WHERE o.order_date <= DATE '{AS_OF}' AND {NORTH_OR_SOUTH}").fetchall()
    c = weighted.compile({"measures": [measure], "filters": {"wregion": ["North", "South"]}, "as_of": AS_OF})
    _approx(con.execute(c.sql).fetchall(), want)
    assert [n.code for n in c.notes] == ["WHOLE_ROWS"], c.notes
    assert "North, South" in str(c.notes[0]) and "__bw" not in c.sql


@pytest.mark.parametrize("measure, agg", list(WHOLE_AGGS.items()))
def test_whole_aggregates_by_another_dimension_and_in_a_total_row(con, weighted, measure, agg):
    """The same whole reading by country with `totals`: each country gets its rows once, and the total row counts every
    passing row once, with no weight (hand SQL over the country of the customer)."""
    c = weighted.compile({"measures": ["buyers", "median_order", "p90_order", "min_order", "max_order"], "by": ["country"],
                          "filters": {"wregion": ["North"]}, "totals": True, "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH x AS (
            SELECT o.amount, o.customer_id, cu.country FROM orders o JOIN customers cu USING (customer_id)
            WHERE o.order_date <= DATE '{AS_OF}' AND {NORTH})
        SELECT country, count(DISTINCT customer_id), median(amount), quantile_cont(CAST(amount AS DOUBLE), 0.9), min(amount), max(amount), false
        FROM x GROUP BY 1
        UNION ALL SELECT NULL, count(DISTINCT customer_id), median(amount), quantile_cont(CAST(amount AS DOUBLE), 0.9), min(amount), max(amount), true
        FROM x ORDER BY 7, 1 NULLS LAST""").fetchall()
    _approx(got, want)
    assert [n.code for n in c.notes] == ["WHOLE_ROWS"], c.notes
    assert measure in str(c.notes[0]) and "wregion" in str(c.notes[0]) and "wcustomer_regions" in str(c.notes[0])
    total = got[-1]
    assert total[-1] is True and total[1] == 240
    assert sum(r[1] for r in got[:-1]) == total[1]


def test_whole_aggregates_through_the_measure_own_filter_and_all_five_together(con, weighted):
    """A measure's own `where` on the weighted dimension reads it only by filtering: each of the five whole aggregates is
    answered over the rows with a passing member once (the same numbers as North), with WHOLE_ROWS naming the measure
    and its own condition; `sum` in the same measure family stays weighted (ALLOCATED)."""
    want = known(con, AS_OF).execute(f"""SELECT count(DISTINCT o.customer_id), median(o.amount),
            quantile_cont(CAST(o.amount AS DOUBLE), 0.9), min(o.amount), max(o.amount)
        FROM orders o WHERE o.order_date <= DATE '{AS_OF}' AND {NORTH}""").fetchall()
    c = weighted.compile({"measures": ["north_buyers", "north_median", "north_p90", "north_min", "north_max"], "as_of": AS_OF})
    _approx(con.execute(c.sql).fetchall(), want)
    assert [n.code for n in c.notes] == ["WHOLE_ROWS"], c.notes
    text = str(c.notes[0])
    assert all(m in text for m in ("north_buyers", "north_median", "north_p90", "north_min", "north_max"))
    assert "wregion" in text and "North" in text and "wcustomer_regions" in text and "__bw" not in c.sql
    c = weighted.compile({"measures": ["north_revenue", "north_buyers"], "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    rev = known(con, AS_OF).execute(f"""WITH shares AS {SHARES}
        SELECT sum(o.amount * s.s) FROM orders o JOIN shares s ON s.customer_id = o.customer_id
        JOIN wregions r ON r.region_id = s.region_id WHERE o.order_date <= DATE '{AS_OF}' AND r.region = 'North'""").fetchone()
    _approx(got, [(rev[0], 240)])
    assert [n.code for n in c.notes] == ["ALLOCATED", "WHOLE_ROWS"], c.notes
    assert "__bw" in c.sql


def test_a_formula_mixes_a_weighted_sum_and_a_whole_count(con, weighted):
    """Revenue stays weighted by its share and buyers is read whole in one formula: revenue / buyers is the weighted
    North sum over the buyers with any North share. Both ALLOCATED and WHOLE_ROWS are said."""
    query = {"measures": ["revenue", "buyers", "rev_per_buyer"], "formulas": {"rev_per_buyer": "revenue / nullif(buyers, 0)"},
             "filters": {"wregion": ["North"]}, "as_of": AS_OF}
    c = weighted.compile(query)
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id FROM orders o WHERE o.order_date <= DATE '{AS_OF}'),
            rev AS (SELECT sum(o.amount * s.s) AS revenue FROM o JOIN shares s ON s.customer_id = o.customer_id
                    JOIN wregions r ON r.region_id = s.region_id WHERE r.region = 'North'),
            b AS (SELECT count(DISTINCT o.customer_id) AS buyers FROM orders o WHERE o.order_date <= DATE '{AS_OF}' AND {NORTH})
        SELECT rev.revenue, b.buyers, rev.revenue / nullif(b.buyers, 0) FROM rev, b""").fetchall()
    _approx(got, want)
    assert [n.code for n in c.notes] == ["ALLOCATED", "WHOLE_ROWS"], c.notes
    assert "buyers" in str(c.notes[1])


def test_whole_measures_by_another_dimension_with_having(con, weighted):
    """A breakdown by country of a weighted sum and a whole count: revenue adds up by shares, buyers is each passing
    customer once; `having` cuts the rows of the whole count."""
    query = {"measures": ["revenue", "buyers"], "by": ["country"], "filters": {"wregion": ["North"]},
             "having": {"buyers": {"gt": 70}}, "as_of": AS_OF}
    c = weighted.compile(query)
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id, cu.country, s.region_id, s.s FROM orders o JOIN customers cu USING (customer_id)
                  JOIN shares s ON s.customer_id = o.customer_id WHERE o.order_date <= DATE '{AS_OF}'),
            x AS (SELECT o.country, o.customer_id, o.amount * o.s AS amount FROM o JOIN wregions r ON r.region_id = o.region_id WHERE r.region = 'North')
        SELECT country, sum(amount), count(DISTINCT customer_id) FROM x GROUP BY 1 HAVING count(DISTINCT customer_id) > 70
        ORDER BY 1 NULLS LAST""").fetchall()
    _approx(got, want)
    assert [n.code for n in c.notes] == ["ALLOCATED", "WHOLE_ROWS"], c.notes
    assert [r[0] for r in got] == ["DE", "FR"]


@pytest.mark.parametrize("extra, modifier", [
    pytest.param({"filters": {"wregion": ["North"]}}, "@north", id="filter"),
    pytest.param({"by": ["country"], "filters": {"wregion": ["North"]}}, "@north", id="filter-other-by"),
    pytest.param({"filters": {"and": [{"wregion": "North"}]}}, None, id="and"),
    pytest.param({"filters": {"wregion": {"in": ["North"], "every": True}}}, "@north_every", id="every"),
])
@pytest.mark.parametrize("measure, said", [
    ("avg_order", r"avg over the weighted bridge wcustomer_regions is refused"),
    ("order_spread", r"stddev over the weighted bridge wcustomer_regions is refused"),
])
def test_avg_and_stddev_stay_refused_with_a_condition_on_the_weighted_dimension(weighted, extra, modifier, measure, said):
    """avg and stddev stay refused when the weighted dimension is only filtered, and the reason says to write a formula
    of a sum and a count, which are both weighted; the same through a filter modifier."""
    with pytest.raises(QueryError, match=said) as exc:
        weighted.compile({"measures": [measure], "as_of": AS_OF, **extra})
    assert "formula of a sum and a count, which are both weighted" in str(exc.value)
    if modifier is not None:
        rest = {k: v for k, v in extra.items() if k != "filters"}
        with pytest.raises(QueryError, match=said) as exc:
            weighted.compile({"measures": [measure + modifier], "as_of": AS_OF, **rest})
        assert "formula of a sum and a count, which are both weighted" in str(exc.value)


@pytest.mark.parametrize("measure, said", [
    ("north_avg", r"avg over the weighted bridge wcustomer_regions is refused"),
    ("north_spread", r"stddev over the weighted bridge wcustomer_regions is refused"),
])
def test_avg_and_stddev_stay_refused_in_a_measure_own_filter(weighted, measure, said):
    """avg and stddev over a weighted dimension read by the measure's own `where` are refused too, with the advice."""
    with pytest.raises(QueryError, match=said) as exc:
        weighted.compile({"measures": [measure], "as_of": AS_OF})
    assert "formula of a sum and a count, which are both weighted" in str(exc.value)


def test_whole_measures_and_weighted_sums_are_cut_inside_months_by_period_and_as_of(con, weighted):
    """L1 for the weighted bridge: a period whose ends are inside a month (5 to 25 February) and an as_of inside the same
    month cut both the weighted sum and the whole count to the same days; hand SQL on the orders of those days."""
    as_of, start, end = "2026-02-20", "2026-02-05", "2026-02-25"
    q = {"measures": ["revenue", "orders", "buyers"], "filters": {"wregion": ["North"]}, "period": [start, end], "as_of": as_of}
    c = weighted.compile(q)
    got = con.execute(c.sql).fetchall()
    want = known(con, as_of).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id FROM orders o WHERE o.order_date BETWEEN DATE '{start}' AND DATE '{end}' AND o.order_date <= DATE '{as_of}'),
            w AS (SELECT sum(o.amount * s.s) AS revenue, sum(s.s) AS orders FROM o JOIN shares s ON s.customer_id = o.customer_id
                  JOIN wregions r ON r.region_id = s.region_id WHERE r.region = 'North'),
            b AS (SELECT count(DISTINCT o.customer_id) AS buyers FROM orders o
                  WHERE o.order_date BETWEEN DATE '{start}' AND DATE '{end}' AND o.order_date <= DATE '{as_of}' AND {NORTH})
        SELECT w.revenue, w.orders, b.buyers FROM w, b""").fetchall()
    _approx(got, want)
    assert got[0][0] > 0 and got[0][1] > 0 and got[0][2] > 0
    assert [n.code for n in c.notes] == ["ALLOCATED", "WHOLE_ROWS"], c.notes


def test_a_total_row_of_a_whole_count_and_a_weighted_sum(con, weighted):
    """By another dimension with totals: the total row of buyers is the whole count, the total row of revenue is the
    weighted North sum (each order by its share); the rows add up to the total."""
    c = weighted.compile({"measures": ["revenue", "buyers"], "by": ["country"], "filters": {"wregion": ["North"]},
                          "totals": True, "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    total_rev = known(con, AS_OF).execute(f"""WITH shares AS {SHARES}
        SELECT sum(o.amount * s.s) FROM orders o JOIN shares s ON s.customer_id = o.customer_id
        JOIN wregions r ON r.region_id = s.region_id WHERE o.order_date <= DATE '{AS_OF}' AND r.region = 'North'""").fetchone()[0]
    total_buyers = known(con, AS_OF).execute(f"SELECT count(DISTINCT o.customer_id) FROM orders o WHERE o.order_date <= DATE '{AS_OF}' AND {NORTH}").fetchone()[0]
    assert got[-1][-1] is True
    assert got[-1][1] == pytest.approx(total_rev, rel=1e-9)
    assert got[-1][2] == total_buyers == 240
    assert sum(r[1] for r in got[:-1]) == pytest.approx(total_rev, rel=1e-9)
    assert sum(r[2] for r in got[:-1]) == total_buyers


def test_a_formula_of_allowed_measures_works(con, weighted):
    """A derived measure over sums and counts (aov) is the ratio of the weighted parts in each row."""
    c = weighted.compile({"measures": ["aov"], "by": ["wregion"], "as_of": AS_OF})
    got = con.execute(c.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH shares AS {SHARES},
            o AS (SELECT o.amount, o.customer_id FROM orders o WHERE o.order_date <= DATE '{AS_OF}'),
            x AS (SELECT r.region, o.amount * s.s AS amount, s.s AS n
                  FROM o JOIN shares s ON s.customer_id = o.customer_id JOIN wregions r ON r.region_id = s.region_id
                  UNION ALL SELECT NULL, o.amount, 1.0 FROM o WHERE NOT EXISTS (SELECT 1 FROM wcustomer_regions x WHERE x.customer_id = o.customer_id))
        SELECT region, sum(amount) / sum(n) FROM x GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    _approx(got, want)


def test_a_state_funnel_and_trim_are_refused_over_a_weighted_bridge(weighted):
    for q, said in [
        ({"measures": ["mrr"], "by": ["wregion"], "as_of": AS_OF}, "fact of intervals over the weighted bridge"),
        ({"measures": ["purchase.bought"], "by": ["wregion"], "as_of": AS_OF}, "funnel over the weighted bridge"),
        ({"measures": ["revenue@no_whales"], "by": ["wregion"], "as_of": AS_OF}, "trim or a cap over the weighted bridge"),
    ]:
        with pytest.raises(QueryError, match=said):
            weighted.compile(q)


def test_the_profile_checks_that_the_weights_of_each_key_add_up_to_one(con, weighted):
    """The weighted bridge of shop: every key's weights add up to 1; described by the profile."""
    p = weighted.profile
    assert p is not None
    assert p.weights == (("wcustomer_regions", 0),)
    assert any(u.kind == "weights" and u.subject == "wcustomer_regions" for u in p.unchecked) is False
    assert "weights: wcustomer_regions all 1" in dp.describe(p)


def test_the_profile_names_keys_whose_weights_do_not_add_up(  ):
    """A local weighted bridge: within 1e-6 passes (0.7 + 0.3000005), 0.8 and 1.000002 fail; the profile and check say
    which keys."""
    c = duckdb.connect()
    c.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 10), (2, DATE '2026-01-01', 20), "
              "(3, DATE '2026-01-01', 30), (4, DATE '2026-01-01', 40)) t(item_id, d, amount)")
    c.execute("CREATE TABLE regions AS SELECT * FROM (VALUES (1, 'A'), (2, 'B')) t(region_id, region)")
    c.execute("CREATE TABLE item_regions AS SELECT * FROM (VALUES (1, 1, 0.5), (1, 2, 0.3), (2, 1, 0.5), (2, 2, 0.5), "
              "(3, 1, 0.7), (3, 2, 0.3000005), (4, 1, 0.7), (4, 2, 0.300002)) t(item_id, region_id, share)")
    raw = {
        "name": "w",
        "tables": {
            "item_regions": {"bridge": {"column": "item_id", "weight": "share"}, "joins": {"regions": "region_id"}},
            "regions": {"key": "region_id"},
        },
        "facts": {"sales": {"table": "sales", "date": "d", "joins": {"item_regions": "item_id"}}},
        "dimensions": {"region": {"table": "regions"}},
        "measures": {"amount": {"fact": "sales", "agg": "sum", "expr": "amount"}},
    }
    engine = Engine(build(raw), con=c)
    p = engine.profile
    assert p is not None and p.weights == (("item_regions", 2),)
    assert "weights: item_regions 2 keys do not add up to 1 (within 1e-6)" in dp.describe(p)
    report = engine.check()
    assert any("table item_regions: the weights in share of 2 keys do not add up to 1" in x for x in report.problems), report


def test_the_weighted_bridge_keys_are_checked_at_load():
    raw = _raw()
    raw["tables"]["wcustomer_regions"] = {"bridge": {"weight": "share"}}
    with pytest.raises(ModelError, match="give `column`"):
        build(raw)
    raw = _raw()
    raw["tables"]["wcustomer_regions"] = {"bridge": {"column": "customer_id", "share": "share"}}
    with pytest.raises(ModelError, match="unknown key 'share'.*column, weight"):
        build(raw)
    raw = _raw()
    raw["tables"]["wcustomer_regions"] = {"bridge": {"column": "customer_id", "weight": 3}}
    with pytest.raises(ModelError, match="bridge: weight: expected a plain name"):
        build(raw)


def test_every_dialect_compiles_a_weighted_statement():
    raw = _raw()
    for name in DIALECTS:
        engine = Engine(build(raw), dialect=name)
        c = engine.compile({"measures": ["revenue", "orders", "aov"], "by": ["wregion"], "filters": {"wregion": ["North", "South"]},
                            "totals": True, "as_of": AS_OF})
        assert "__bw" in c.sql and ("sum(" in c.sql.lower() or "sumOrNull(" in c.sql)          # ClickHouse: NULL over nothing
