"""What the endpoint computes from the rows of an answer: the range and the count of a key, WHERE, GROUP BY and expressions over an inner SELECT, WITH, and
the first rows of an order asked of the engine. The till of five sales is counted by hand; each SELECT over an inner one is also asked of DuckDB, with the
inner SELECT's rows as they are."""
from __future__ import annotations

import datetime as dt
import json

import duckdb
import pytest

from maratus import Engine

psycopg = pytest.importorskip("psycopg")

from maratus.pgwire import start

TILL = """
name: till
facts:
  sales: {table: sales, date: day}
dimensions:
  country: {table: sales, expr: country}
  shop: {table: sales, expr: shop}
measures:
  revenue: {fact: sales, agg: sum, expr: amount}
  receipts: {fact: sales, agg: count}
  people: {fact: sales, agg: count_distinct, expr: person}
"""
# Ann buys in both shops of DE; the sale of FR has no amount, one sale has no country; the last one is after the day the endpoint answers as of.
SALES = """CREATE TABLE sales AS SELECT * FROM (VALUES
  (DATE '2026-01-30', 'DE', 'north', 'ann', 100), (DATE '2026-02-02', 'DE', 'south', 'ann', 50), (DATE '2026-02-10', 'FR', 'north', 'bob', NULL),
  (DATE '2026-03-05', NULL, 'north', 'cid', 8), (DATE '2026-03-07', 'US', 'south', 'dan', 7), (DATE '2026-05-01', 'PT', 'south', 'eve', 900)
) t(day, country, shop, person, amount)"""


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(SALES)
    c.execute("CREATE VIEW known AS SELECT * FROM sales WHERE day <= '2026-03-31'")
    return c


@pytest.fixture(scope="module")
def pg(con):
    running = start(Engine.from_text(TILL, con=con), defaults={"as_of": "2026-03-31"})
    with psycopg.connect(host="127.0.0.1", port=running.port, dbname="till", user="x", autocommit=True) as c:
        c.said = []
        c.add_notice_handler(lambda d: c.said.append(d.message_primary))
        yield c
    running.stop()


def rows(pg, sql, params=None):
    pg.said.clear()
    return pg.execute(sql, params).fetchall()


# ------------------------------------------------------------------------------------------------------------ keys counted, their range

def test_the_range_of_a_date_slicer_and_the_number_of_values(pg):
    assert rows(pg, "SELECT MIN(day), MAX(day) FROM till") == [(dt.date(2026, 1, 30), dt.date(2026, 3, 7))]      # not 1 May: after the day of the answers
    assert any(m.startswith("KEYS_WITH_ROWS") and "revenue" in m for m in pg.said)
    assert rows(pg, 'select min("rows"."day") as "a0", max("rows"."month") as "a1" from (select "day", "month" from "public"."till" "$Table") "rows"') == [
        (dt.date(2026, 1, 30), dt.date(2026, 3, 1))]
    assert rows(pg, "SELECT COUNT(DISTINCT country) AS n FROM till") == [(3,)]                                   # the sale without a country is none
    assert rows(pg, "SELECT COUNT(DISTINCT country) + MAX(CASE WHEN country IS NULL THEN 1 ELSE 0 END) FROM till") == [(4,)]      # Power BI's: the blank is one
    assert rows(pg, "SELECT COUNT(DISTINCT country), MIN(day) FROM till WHERE shop = %s AND day >= '2026-02-01'", ("south",)) == [(2, dt.date(2026, 2, 2))]
    assert rows(pg, "SELECT MIN(day), COUNT(DISTINCT day) FROM till WHERE shop = 'west'") == [(None, 0)]
    pg.execute("SET as_of = '2026-02-05'")
    assert rows(pg, "SELECT MAX(day), COUNT(DISTINCT country) FROM till") == [(dt.date(2026, 2, 2), 1)]
    pg.execute("RESET as_of")


def test_the_range_of_each_group(pg):
    got = rows(pg, "SELECT country, MIN(day), COUNT(DISTINCT shop) AS n FROM till GROUP BY country ORDER BY n DESC, 1")
    assert got == [("DE", dt.date(2026, 1, 30), 2), ("FR", dt.date(2026, 2, 10), 1), ("US", dt.date(2026, 3, 7), 1), (None, dt.date(2026, 3, 5), 1)]
    got = rows(pg, "SELECT date_trunc('month', day) AS m, MAX(day) FROM till GROUP BY 1 HAVING COUNT(DISTINCT day) > 1 ORDER BY m")
    assert got == [(dt.date(2026, 2, 1), dt.date(2026, 2, 10)), (dt.date(2026, 3, 1), dt.date(2026, 3, 7))]


# --------------------------------------------------------------------------------------------------------------- the first rows of an order

@pytest.mark.parametrize("order, want", [
    ("2 DESC", [("FR", None), ("DE", 150)]),                       # PostgreSQL: the empty value first when descending
    ("2 DESC NULLS LAST", [("DE", 150), (None, 8)]),
    ("2", [("US", 7), (None, 8)]),
    ("2 NULLS FIRST", [("FR", None), ("US", 7)]),
])
def test_a_top_n_is_asked_of_the_engine(pg, order, want):
    sql = f"SELECT country, SUM(revenue) FROM till GROUP BY 1 ORDER BY {order} LIMIT 2"
    assert rows(pg, sql) == want
    assert json.loads(rows(pg, "EXPLAIN " + sql)[0][0].removeprefix("request: "))["limit"] == 2
    wrapped = f"SELECT t.c, t.r FROM (SELECT country AS c, SUM(revenue) AS r FROM till GROUP BY 1) t ORDER BY {order} LIMIT 1 OFFSET 1"
    assert rows(pg, wrapped) == want[1:]
    assert json.loads(rows(pg, "EXPLAIN " + wrapped)[0][0].removeprefix("request: "))["limit"] == 2


def test_a_cut_that_the_engine_would_make_otherwise_is_made_here(pg):
    """DISTINCT counts rows after the cut of the engine; a key first in the order may be sorted by other rules in the database."""
    for sql, want in (("SELECT DISTINCT SUM(receipts) FROM till GROUP BY country ORDER BY 1 LIMIT 2", [(1,), (2,)]),
                      ("SELECT country, SUM(receipts) FROM till GROUP BY 1 ORDER BY country DESC LIMIT 2", [(None, 1), ("US", 1)])):
        assert rows(pg, sql) == want
        assert "limit" not in json.loads(rows(pg, "EXPLAIN " + sql)[0][0].removeprefix("request: "))


def test_the_reason_of_a_refusal_is_of_the_request_as_written(pg):
    with pytest.raises(psycopg.Error, match="CONFLICT: revenue@share") as e:
        pg.execute('SELECT country, MEASURE("revenue@share") FROM till GROUP BY 1 ORDER BY 2 DESC LIMIT 2')
    assert "pgwire" not in str(e.value)


# ------------------------------------------------------------------------------------------------------------------- over an inner SELECT

INNER = "SELECT country AS c, shop AS s, SUM(revenue) AS r, SUM(receipts) AS n FROM till GROUP BY 1, 2"
BY_HAND = "(SELECT country AS c, shop AS s, sum(amount)::BIGINT AS r, count(*) AS n FROM known GROUP BY 1, 2)"


@pytest.mark.parametrize("sql", [
    "SELECT * FROM {t} t",
    "SELECT c, r FROM {t} t WHERE NOT r IS NULL",
    "SELECT c, r FROM {t} t WHERE r > 7 OR c = 'FR'",
    "SELECT c, r FROM {t} t WHERE NOT (r > 7)",
    "SELECT c, r FROM {t} t WHERE c <> 'DE'",
    "SELECT c, r FROM {t} t WHERE c NOT IN ('DE', 'US')",
    "SELECT c, r FROM {t} t WHERE r NOT IN (7, NULL)",
    "SELECT c, r FROM {t} t WHERE r NOT BETWEEN 8 AND 100",
    "SELECT c, SUM(r), SUM(n), COUNT(r), COUNT(*), MIN(s), MAX(r) FROM {t} t GROUP BY c",
    "SELECT s, COUNT(DISTINCT c), COUNT(DISTINCT n) FROM {t} t GROUP BY s HAVING SUM(n) > 1",
    "SELECT SUM(r), MIN(c), COUNT(*) FROM {t} t WHERE c = 'nowhere'",
    "SELECT CASE WHEN c = 'DE' THEN 'home' ELSE 'abroad' END AS w, SUM(r) FROM {t} t GROUP BY 1",
    "SELECT CASE s WHEN 'north' THEN 1 WHEN 'south' THEN 2 END, COALESCE(r, 0) - n, NULLIF(n, 1), -r FROM {t} t",
    "SELECT c, r * 1.0 / n FROM {t} t",
    "SELECT DISTINCT n FROM {t} t",
    "SELECT SUM(m) FROM (SELECT c, MAX(r) AS m FROM {t} t GROUP BY c) u",
])
def test_an_outer_select_is_sqls_own(pg, con, sql):
    """The rows of DuckDB, the inner SELECT written by hand over the sales known on the day; whole numbers divided are left to the next test."""
    got = rows(pg, sql.format(t=f"({INNER})"))
    want = con.execute(sql.format(t=BY_HAND)).fetchall()
    assert sorted(got, key=repr) == sorted((tuple(int(v) if hasattr(v, "is_integer") and float(v).is_integer() and not isinstance(v, float) else v for v in r) for r in want), key=repr)
    assert got or "NULL)" in sql                       # NOT IN a list with NULL is true of no row


def test_with_dates_parameters_and_whole_division(pg):
    got = rows(pg, "WITH m AS (SELECT month, SUM(revenue) AS r FROM till GROUP BY 1), big AS (SELECT * FROM m WHERE r > %s) "
                   "SELECT month, r / 2, r / 2.0 FROM big b WHERE month < '2026-03-01' ORDER BY month DESC", (10,))
    assert got == [(dt.date(2026, 2, 1), 25, 25.0), (dt.date(2026, 1, 1), 50, 50.0)]
    assert rows(pg, "SELECT (0 - n) / 4 FROM (SELECT SUM(receipts) AS n FROM till) t") == [(-1,)]      # -5 / 4 is -1, towards zero
    pg.said.clear()
    assert rows(pg, "SELECT SUM(p) FROM (SELECT shop, COUNT(DISTINCT people) AS p FROM till GROUP BY 1) t") == [(5,)]       # Ann in both shops
    assert any(m.startswith("NOT_ADDITIVE") for m in pg.said)
    assert rows(pg, "SELECT COUNT(DISTINCT people) FROM till") == [(4,)]


@pytest.mark.parametrize("sql, code, text", [
    ("SELECT COUNT(DISTINCT country), SUM(revenue) FROM till", "0A000", "beside the measure"),
    ("SELECT COUNT(country) FROM till", "0A000", "no rows to count"),
    ("SELECT COUNT(*) FROM (SELECT country, receipts FROM till LIMIT 3) t", "0A000", "each value of its keys once"),
    ("SELECT SUM(receipts) FROM (SELECT country, receipts FROM till LIMIT 3) t", "42803", "without a GROUP BY"),
    ("SELECT COUNT(DISTINCT people) FROM (SELECT country, people FROM till LIMIT 3) t", "42803", "without a GROUP BY"),
    ("SELECT c FROM (SELECT country AS c, SUM(revenue) AS r FROM till GROUP BY 1) t GROUP BY r", "42803", "must appear in the GROUP BY"),
    ("SELECT r / 0 FROM (SELECT SUM(revenue) AS r FROM till) t", "22012", "division by zero"),
    ("SELECT r FROM (SELECT SUM(revenue) AS r FROM till) t WHERE r > 'ten'", "22P02", "is not a"),
    ("SELECT m FROM (SELECT month AS m, SUM(revenue) AS r FROM till GROUP BY 1) t WHERE m > 5", "42883", "a date is not compared"),
    ("SELECT UPPER(c) FROM (SELECT country AS c, SUM(revenue) AS r FROM till GROUP BY 1) t", "0A000", "not supported over a SELECT"),
    ("SELECT c, SUM(r) OVER () FROM (SELECT country AS c, SUM(revenue) AS r FROM till GROUP BY 1) t", "0A000", "window functions"),
    ("WITH RECURSIVE t AS (SELECT country FROM till GROUP BY 1) SELECT * FROM t", "0A000", "RECURSIVE"),
    ("WITH t(a) AS (SELECT country FROM till GROUP BY 1) SELECT a FROM t", "0A000", "new names for the columns"),
])
def test_what_is_not_computed_is_refused(pg, sql, code, text):
    with pytest.raises(psycopg.Error, match=text) as e:
        pg.execute(sql)
    assert e.value.sqlstate == code


def test_the_columns_are_described_before_the_values_are_bound(pg):
    from psycopg import generators

    def call(send, *given):
        send(*given)
        return pg.wait(generators.execute(pg.pgconn))[0]
    sql = "SELECT s, AVG(r) AS a, COUNT(*) FROM (SELECT shop AS s, country, SUM(revenue) AS r FROM till GROUP BY 1, 2) t WHERE r > $1 GROUP BY 1 LIMIT $2"
    assert call(pg.pgconn.send_prepare, b"over", sql.encode(), None).status == psycopg.pq.ExecStatus.COMMAND_OK
    d = call(pg.pgconn.send_describe_prepared, b"over")
    assert [d.fname(i) for i in range(d.nfields)] == [b"s", b"a", b"count"] and d.nparams == 2
    assert rows(pg, sql.replace("$1", "%s").replace("$2", "%s"), (7, 5)) == [("north", 54, 2), ("south", 50, 1)]
