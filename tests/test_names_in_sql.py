"""What a name in a statement means where two things have it: SQL says the column of the query's own table before an alias of the
same SELECT (in HAVING and ORDER BY the alias first, as DuckDB does), the nearest table before another, and `k0` for the column `a.k0` of a join. ClickHouse reads each otherwise (its
dialect writes the names apart). The statements are run as the dialect writes them; the answers are counted by hand."""
from __future__ import annotations

import pytest
import sqlglot

from maratus import Engine, build
from maratus.dialect import dialect

T = "(SELECT 1 AS k, 1 AS a, 10 AS s UNION ALL SELECT 1 AS k, 3 AS a, 20 AS s UNION ALL SELECT 2 AS k, 5 AS a, 40 AS s)"
CASES = {
    # b of the column a (1, 3, 5), not of the new a (2, 4, 6); the row where the column is 3
    "an alias beside its column": (f"SELECT a + 1 AS a, a * 2 AS b FROM {T} AS t ORDER BY b", [(2, 2), (4, 6), (6, 10)]),
    "an alias in WHERE": (f"SELECT a + 1 AS a FROM {T} AS t WHERE a = 3", [(4,)]),
    # HAVING and ORDER BY read the new value: the groups' sums 4 and 5, the greatest first; -1, -3 and -5 in this order
    "an alias in HAVING": (f"SELECT k, sum(a) AS a FROM {T} AS t GROUP BY k HAVING a > 3 ORDER BY a DESC", [(2, 5), (1, 4)]),
    "an alias in ORDER BY": (f"SELECT -a AS a FROM {T} AS t ORDER BY a", [(-5,), (-3,), (-1,)]),
    # the same over a join, where the name does not say whose column it is: the rows where a is 3 and 5, by the new a; the groups by the new sum
    "an alias over a join": (f"SELECT -a AS a, a * 2 AS b FROM {T} AS t JOIN (SELECT 1 AS j, 0 AS z) AS u ON u.j > 0 WHERE a > 1 ORDER BY a", [(-5, 10), (-3, 6)]),
    "a sum over a join": (f"SELECT k, sum(a) AS a FROM {T} AS t JOIN (SELECT 1 AS j) AS u ON u.j > 0 WHERE a > 1 GROUP BY k HAVING a > 2 ORDER BY a DESC", [(2, 5), (1, 3)]),
    # the greatest a of a group beside a sum over its rows of s - a: 9 + 17, 35
    "an aggregate named as its column": (f"SELECT k, max(a) AS a, sum(s - a) AS d FROM {T} AS t GROUP BY k ORDER BY k", [(1, 3, 26), (2, 5, 35)]),
    # both sides have a k
    "a column both sides of a join have": (f"SELECT e.k AS k, count(*) AS n FROM (SELECT x.k, y.a FROM {T} AS x JOIN {T} AS y ON y.k = x.k) AS e GROUP BY e.k ORDER BY k",
                                           [(1, 4), (2, 1)]),
    # a column __t around a query whose table is __t
    "a table named as a column": (f"""WITH f AS (SELECT __t.k, __t.a, max(__t.a) OVER (PARTITION BY __t.k) AS m FROM (SELECT * FROM {T} AS q) AS __t)
                                      SELECT u.__t AS __t, sum(u.n) AS n FROM (SELECT r.k AS __t, r.m AS n FROM f AS r UNION ALL SELECT r.k AS __t, -1 AS n FROM f AS r) AS u
                                      GROUP BY u.__t ORDER BY 1""", [(1, 4), (2, 4)]),
}


@pytest.mark.parametrize("name", CASES)
def test_a_name_means_what_sql_says(backend, name):
    sql, want = CASES[name]
    if "HAVING a" in sql and backend.name not in ("duckdb", "clickhouse"):
        pytest.skip("only DuckDB and ClickHouse read an alias in HAVING")
    assert [tuple(r) for r in backend.query(dialect(backend.name).finish(sqlglot.parse_one(sql, read="duckdb")))] == want


RAW = {"name": "names", "tables": {
           "nm_people": {"key": "id"},
           # a table given by SQL that writes its new columns over the old names, and keeps its rows by the old ones
           "netto": {"key": "id", "sql": "SELECT id, person, day, upper(channel) AS channel, amount - 1 AS amount, amount * 2 AS doubled FROM {nm_orders} WHERE amount > 10 AND channel <> 'ads'"}},
       "entity": {"table": "nm_people", "key": "id", "anchor": "joined"},
       "facts": {"orders": {"table": "nm_orders", "date": "day", "entity": "person"}, "netto": {"table": "netto", "date": "day", "entity": "person"}},
       # a dimension and a measure named as columns of the table, neither of them that column
       "dimensions": {"channel": {"table": "nm_orders", "expr": "CASE WHEN channel = 'ads' THEN 'paid' ELSE 'free' END"}},
       "measures": {"amount": {"fact": "orders", "agg": "sum", "expr": "amount * 10"}, "orders": {"fact": "orders", "agg": "count", "where": "amount > 10"},
                    "net": {"fact": "netto", "agg": "sum", "expr": "amount"}, "doubled": {"fact": "netto", "agg": "sum", "expr": "doubled"}}}


@pytest.fixture(scope="module")
def named(con, backend):
    con.execute("CREATE OR REPLACE TABLE nm_people AS SELECT 1 AS id, DATE '2026-03-01' AS joined")
    con.execute("CREATE OR REPLACE TABLE nm_orders AS SELECT * FROM (VALUES (1, 1, DATE '2026-03-01', 'ads', 11), (2, 1, DATE '2026-03-02', 'shop', 10), "
                "(3, 1, DATE '2026-03-03', 'shop', 11), (4, 1, DATE '2026-03-04', 'mail', 30)) o(id, person, day, channel, amount)")
    engine = Engine(build(RAW), backend.load(["nm_people", "nm_orders"]), dialect=backend.name)
    return lambda q: [tuple(r) for r in backend.query(engine.compile({**q, "as_of": "2026-03-31"}).sql)]


def test_a_dimension_and_a_measure_named_as_columns(named):
    """The free orders are 2, 3 and 4 (ten times 10 + 11 + 30), those over 10 of them 3 and 4; kept by the dimension's value and by the measure's."""
    q = {"measures": ["amount", "orders"], "by": ["channel"]}
    assert named(q) == [("free", 510, 2), ("paid", 110, 1)]
    assert named({**q, "filters": {"channel": ["free"]}}) == [("free", 510, 2)] == named({**q, "having": {"amount": {"gt": 200}}})
    assert named({**q, "sort": ["amount", "asc"]}) == [("paid", 110, 1), ("free", 510, 2)]


def test_a_table_given_by_sql_that_writes_over_its_names(named):
    """Of the orders over 10 not by ads (3 and 4) the amounts less 1, 10 + 29, and twice the amounts, 22 + 60: not twice the new ones, and
    order 3, whose new amount is 10, is kept."""
    assert named({"measures": ["net", "doubled"]}) == [(39, 82)]


def test_no_select_has_two_columns_of_one_name():
    """The seconds of a union stood twice in the rows of `others` over a bridge: PostgreSQL calls the name ambiguous, DuckDB takes the first."""
    from test_differential import DIFF_MODEL
    q = {"measures": ["orders", "ticket_hours", "covered_hours", "longest_stretch"], "by": ["segment", "plan_then"], "as_of": "2026-04-30",
         "period": ["2026-02-01", "2026-04-15"], "sort": ["orders", "desc"], "limit": 1, "others": True}
    tree = sqlglot.parse_one(Engine(DIFF_MODEL, dialect="postgres").compile(q).sql, read="postgres")
    for select in tree.find_all(sqlglot.exp.Select):
        names = [e.alias_or_name for e in select.expressions if e.alias_or_name not in ("", "*")]
        assert len(names) == len(set(names)), select.sql("postgres")[:300]
