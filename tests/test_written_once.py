"""The rows a statement reads several times are written once for DuckDB (docs/design/written-once.md): the same answer from one reading. The
numbers of the requests are counted by hand from the six rows of DATA.

    A   5 January 10    3 February 20   20 February 5       months 10 and 25
    B   9 January 40    1 March 1                           months 40 and 1
    C   2 February 8                                        one month, 8"""
from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from maratus import Engine, build
from maratus import written_once as once
from maratus.dialect import DIALECTS
from maratus.sqltree import Text, duckdb_text
from maratus.written_once import written_once

DATA = """
CREATE TABLE sales AS SELECT * FROM (VALUES (1, 'A', DATE '2026-01-05', 10), (2, 'A', DATE '2026-02-03', 20), (3, 'A', DATE '2026-02-20', 5),
                                            (4, 'B', DATE '2026-01-09', 40), (5, 'B', DATE '2026-03-01', 1), (6, 'C', DATE '2026-02-02', 8)) v(id, buyer, day, amount);
CREATE TABLE visits AS SELECT * FROM (VALUES ('A', DATE '2026-01-01'), ('C', DATE '2026-01-02'), ('C', DATE '2026-01-03')) v(buyer, day)"""
MODEL = {"tables": {"buyers": {"groups": {"of": "sales", "per": "buyer", "columns": {"first_amount": {"agg": "first", "expr": "amount"}}}, "key": "buyer"}},
         "facts": {"sales": {"table": "sales", "date": "day", "joins": {"buyers": "buyer"}}, "visits": {"table": "visits", "date": "day", "joins": {"buyers": "buyer"}}},
         "parameters": {"floor": {"default": 0, "values": [0, 8, 20]}},
         "dimensions": {"buyer": {"facts": {"sales": "buyer", "visits": "buyer"}}, "first_amount": {"table": "buyers"}, "size": {"table": "sales", "expr": "amount"}},
         "measures": {"amount": {"fact": "sales", "agg": "sum", "expr": "amount"}, "visits": {"fact": "visits", "agg": "count"},
                      "large": {"fact": "sales", "agg": "count", "where": "amount >= {floor}"},
                      "good": {"expr": "CASE WHEN amount > 15 THEN 1 END"},
                      "best_month": {"agg": "max", "of": "amount", "per": "month"}, "worst_month": {"agg": "min", "of": "amount", "per": "month"},
                      "good_months": {"agg": "count", "of": "good", "per": "month"}},
         "modifiers": {"small": {"where": "{size} < 20"}}}
AS_OF = "2026-03-31"


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


def ask(con, **request) -> tuple[list[tuple], str]:
    """The rows, and the statement they came from."""
    answer = Engine(build(MODEL), con=con).run({"as_of": AS_OF, **request})
    return [tuple(r) for r in answer.rows], answer.sql


def reads(sql: str, table: str = "sales") -> int:
    return sql.count(f"FROM {table} AS {table}")


def test_nested_measures_over_the_same_groups_read_the_fact_once(con):
    rows, sql = ask(con, measures=["amount", "best_month", "worst_month", "good_months"], by=["buyer"])
    assert rows == [("A", 35, 25, 10, 1), ("B", 41, 40, 1, 1), ("C", 8, 8, 8, 0)]
    assert reads(sql) == 1


def test_a_condition_of_one_of_them_stays_its_own(con):
    # below 20: A has 10 and 5, B has 1, C has 8. Were the groups taken for the same, best_month@small would be 25, 40, 8
    rows, sql = ask(con, measures=["best_month", "best_month@small"], by=["buyer"])
    assert rows == [("A", 25, 10), ("B", 40, 1), ("C", 8, 8)]
    assert reads(sql) == 1


def test_a_shifted_period_is_another_reading(con):
    rows, _ = ask(con, measures=["best_month", "best_month@shift(-1, month)"], by=["buyer"], period=["2026-02-01", "2026-02-28"])
    assert rows == [("A", 25, 10), ("B", None, 40), ("C", 8, None)]


def test_the_values_of_a_parameter_read_the_fact_once(con):
    rows, sql = ask(con, measures=["large", "amount"], by=["floor"])
    assert rows == [(0, 6, 84), (8, 4, 84), (20, 2, 84)]
    assert reads(sql) == 1


def test_a_table_of_groups_two_facts_join_is_made_once(con):
    rows, sql = ask(con, measures=["amount", "visits"], by=["first_amount"])
    assert rows == [(8, 8, 2), (10, 35, 1), (40, 41, 0)]
    assert sql.count("GROUP BY __b.buyer") == 1


def test_total_rows_over_nested_measures(con):
    rows, sql = ask(con, measures=["best_month", "worst_month"], by=["buyer"], totals=True)
    # all buyers: January 50, February 33, March 1
    assert rows == [("A", 25, 10, False), ("B", 40, 1, False), ("C", 8, 8, False), (None, 50, 1, True)]
    assert reads(sql) == 1


def test_only_duckdb_gets_it():
    """The other databases plan a CTE read in several places in their own ways: not measured, written as before."""
    for dialect, d in DIALECTS.items():
        assert d.writes_once == (dialect == "duckdb")
    request = {"measures": ["best_month", "worst_month"], "by": ["buyer"], "as_of": AS_OF}
    assert [reads(Engine(build(MODEL), dialect=x).compile(request).sql) for x in ("duckdb", "postgres")] == [1, 2]


X = "(VALUES (1, 'a'), (2, 'b'), (3, 'a')) v(n, w)"
CASES = {
    "equal, one of them outside": ((f"WITH f_x AS (SELECT v.n AS n FROM {X}) SELECT (SELECT max(n) FROM f_x) AS a, s.b FROM (WITH f_x AS (SELECT v.n AS n FROM {X}) "
                                   "SELECT min(n) AS b FROM f_x) AS s"), 1),
    "of other columns": ((f"SELECT p.a, q.b FROM (WITH f_x AS (SELECT v.n AS n FROM {X}) SELECT max(n) AS a FROM f_x) AS p CROSS JOIN "
                         f"(WITH f_x AS (SELECT v.w AS w FROM {X}) SELECT max(w) AS b FROM f_x) AS q"), 1),
    "one name, two columns": ((f"SELECT p.a, q.b FROM (WITH f_x AS (SELECT v.n AS n FROM {X}) SELECT max(n) AS a FROM f_x) AS p CROSS JOIN "
                              f"(WITH f_x AS (SELECT v.n * 10 AS n FROM {X}) SELECT max(n) AS b FROM f_x) AS q"), 2),
    "written alike over other rows": ((f"SELECT p.a, q.b FROM (WITH f_x AS (SELECT v.n AS n FROM {X}), p0 AS (SELECT max(n) AS m FROM f_x) SELECT m AS a FROM p0) AS p CROSS JOIN "
                                      f"(WITH f_x AS (SELECT v.n AS n FROM {X} WHERE v.n < 3), p0 AS (SELECT max(n) AS m FROM f_x) SELECT m AS b FROM p0) AS q"), 2),
    "read whole": ((f"SELECT * FROM (WITH f_x AS (SELECT v.n AS n FROM {X}) SELECT * FROM f_x) AS p CROSS JOIN "
                   f"(WITH f_x AS (SELECT v.w AS w FROM {X}) SELECT * FROM f_x) AS q ORDER BY 1, 2"), 2),
    "a name the outer statement has for other rows": ((f"WITH g AS (SELECT 7 AS n) SELECT p.a, q.b, g.n FROM g CROSS JOIN (WITH g AS (SELECT v.n AS n FROM {X}) SELECT max(g.n) AS a FROM g) AS p "
                                                      f"CROSS JOIN (WITH g AS (SELECT v.n AS n FROM {X}) SELECT min(g.n) AS b FROM g) AS q"), 1),
    "of an outer one a nested statement hides": ((f"WITH g AS (SELECT 7 AS n), p0 AS (SELECT n FROM g) SELECT p0.n, q.b FROM p0 CROSS JOIN "
                                                 f"(WITH g AS (SELECT v.n AS n FROM {X}), p0 AS (SELECT n FROM g) SELECT sum(p0.n) AS b FROM p0) AS q"), 1),
    "in an expression of a row": (("SELECT o.n, (WITH y AS (SELECT o.n AS m) SELECT m FROM y) AS a, (WITH y AS (SELECT o.n AS m) SELECT m FROM y) AS b "
                                  f"FROM (SELECT n FROM {X}) AS o ORDER BY 1"), 1),
    "two equal ones of one WITH, over rows another statement reads otherwise": ((      # the CTE both read has one copy: it moves with them (23 Dec 2026)
        f"SELECT p.a, q.b FROM (WITH f_x AS (SELECT v.n AS n FROM {X}), x0 AS (SELECT max(n) AS m FROM f_x), x1 AS (SELECT min(n) AS m FROM f_x) SELECT x0.m - x1.m AS a FROM x0, x1) AS p "
        f"CROSS JOIN (WITH f_x AS (SELECT v.n AS n FROM {X} WHERE v.n < 3), x0 AS (SELECT sum(n) AS m FROM f_x), x1 AS (SELECT sum(n) AS m FROM f_x) SELECT x0.m * x1.m AS b FROM x0, x1) AS q"), 2),
    "that reads itself": (("SELECT p.a, q.b FROM (WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 3) SELECT max(n) AS a FROM r) AS p CROSS JOIN "
                          "(WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 3) SELECT min(n) AS b FROM r) AS q"), 0),
}


SHOP = {"tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "born"},
        "facts": {"sales": {"table": "bought", "date": "day", "entity": "who"}}, "dimensions": {"land": {"table": "people"}},
        "measures": {"amount": {"fact": "sales", "agg": "sum", "expr": "amount"}}, "modifiers": {"no_top": {"trim": {"measure": "amount", "drop_largest": 1}}}}


def test_a_trimmed_measure_beside_its_total_with_a_total_row(con):
    """By hand: in land a 10 and 20, in b 100 and 1. Without the largest of each row 10 and 1; the total over the lands and the total row leave out the 100 alone: 31.
    In the statement of the total row the two rankings are equal and read one CTE: until 23 Dec 2026 they moved out without it, and the statement did not run."""
    con.execute("CREATE OR REPLACE TABLE people AS SELECT * FROM (VALUES (1, 'a'), (2, 'a'), (3, 'b'), (4, 'b')) p(id, land), (SELECT DATE '2026-01-01' AS born)")
    con.execute("CREATE OR REPLACE TABLE bought AS SELECT * FROM (VALUES (1, 10), (2, 20), (3, 100), (4, 1)) b(who, amount), (SELECT DATE '2026-01-02' AS day)")
    engine = Engine(build(SHOP), con=con)
    rows = engine.run({"measures": ["amount@no_top", "amount@no_top@total(land)"], "by": ["land"], "totals": True, "as_of": AS_OF}).rows
    assert [tuple(r) for r in rows] == [("a", 10, 31, False), ("b", 1, 31, False), (None, 31, 31, True)]


def _parts() -> exp.Expr:
    """Two inner statements with equal CTEs `x`, each reading by a text of the model the `y` of its own statement, which are not equal."""
    sql = "SELECT p.a, q.a AS b FROM (WITH y AS (SELECT 1 AS n), x AS (SELECT PLACE AS m) SELECT m AS a FROM x) AS p CROSS JOIN (WITH y AS (SELECT 2 AS n), x AS (SELECT PLACE AS m) SELECT m AS a FROM x) AS q"
    return sqlglot.parse_one(sql, read="duckdb").transform(lambda n: Text(this="(SELECT max(n) FROM y)") if isinstance(n, exp.Column) and n.name == "PLACE" else n)


def test_a_cte_a_text_of_the_model_reads_by_name_stays_with_what_reads_it(con):
    assert con.execute(duckdb_text(written_once(_parts()))).fetchall() == [(1, 2)]


def test_a_statement_that_fails_the_check_is_left_as_it_was_and_the_tests_see_it(monkeypatch):
    """The rule that a CTE moves with what it reads taken away: the names are looked up again, one is no CTE any more, and everything is put back."""
    sql, _ = CASES["two equal ones of one WITH, over rows another statement reads otherwise"]
    monkeypatch.setattr(once, "_with_what_they_read", lambda scopes, again: again)
    with pytest.raises(AssertionError, match="a name of this statement is another table"):
        written_once(sqlglot.parse_one(sql, read="duckdb"))
    monkeypatch.setattr(once, "STRICT", False)
    whole = sqlglot.parse_one(sql, read="duckdb")
    assert written_once(whole) == sqlglot.parse_one(sql, read="duckdb") and whole.sql("duckdb") == sqlglot.parse_one(sql, read="duckdb").sql("duckdb")


@pytest.mark.parametrize("case", CASES)
def test_the_rewritten_statement_has_the_same_rows(case, con):
    """`n`: how many times the rows of X are written after."""
    sql, n = CASES[case]
    tree = written_once(sqlglot.parse_one(sql, read="duckdb"))
    after = tree.sql("duckdb")
    assert con.execute(after).fetchall() == con.execute(sql).fetchall()
    assert len(list(tree.find_all(exp.Values))) == n
