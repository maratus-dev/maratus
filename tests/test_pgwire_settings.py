"""The settings of a connection to the PostgreSQL endpoint: the day its answers are as of, and what is not a setting. The numbers are counted by hand:
100 on 10 March, 50 on 11 March and 7 on 20 March; as of 10 March the revenue is 100, as of 11 March 150, as of the server's day, 31 March, 157."""
from __future__ import annotations

import duckdb
import pytest

from maratus import Engine

psycopg = pytest.importorskip("psycopg")

from maratus.pgwire import start

SHOP = """
name: till
facts:
  sales: {table: sales, date: day}
dimensions:
  country: {table: sales, expr: country}
measures:
  revenue: {fact: sales, agg: sum, expr: amount}
"""
REVENUE = "SELECT SUM(revenue) FROM till"


@pytest.fixture(scope="module")
def server():
    con = duckdb.connect()
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-03-10', 'DE', 100), (DATE '2026-03-11', 'FR', 50), (DATE '2026-03-20', 'FR', 7)) t(day, country, amount)")
    running = start(Engine.from_text(SHOP, con=con), defaults={"as_of": "2026-03-31"})
    yield running
    running.stop()


def connect(server, **more):
    return psycopg.connect(host="127.0.0.1", port=server.port, dbname="till", user="analyst", autocommit=True, **more)


@pytest.fixture()
def pg(server):
    with connect(server) as c:
        yield c


def one(pg, sql, params=None, **how):
    return pg.execute(sql, params, **how).fetchone()[0]


def test_every_answer_of_the_session_is_as_of_the_day_it_set(pg, server):
    assert one(pg, REVENUE) == 157 and one(pg, "SHOW as_of") == "2026-03-31"
    pg.execute("SET as_of = '2026-03-10'")
    assert one(pg, REVENUE) == 100 and one(pg, "SHOW as_of") == "2026-03-10"
    assert pg.execute("SELECT country, SUM(revenue) FROM till GROUP BY 1").fetchall() == [("DE", 100)]
    assert one(pg, "SELECT r FROM (SELECT SUM(revenue) AS r FROM till) t LIMIT 1") == 100
    assert '"as_of": "2026-03-10"' in one(pg, f"EXPLAIN {REVENUE}")
    assert pg.execute("SELECT current_setting('as_of'), setting FROM pg_settings WHERE name = 'as_of'").fetchone() == ("2026-03-10", "2026-03-10")
    with connect(server) as other:                      # another report's connection keeps the server's day
        assert one(other, REVENUE) == 157


@pytest.mark.parametrize("sql", ["SET semantic.as_of TO '2026-03-10'", "SET SESSION \"as_of\" = '2026-03-10'", "set As_Of=2026-03-10", "SELECT set_config('as_of', '2026-03-10', false)"])
def test_the_ways_to_write_it(pg, sql):
    pg.execute(sql)
    assert one(pg, REVENUE) == 100 and one(pg, "SHOW semantic.as_of") == "2026-03-10"


@pytest.mark.parametrize("sql", ["RESET as_of", "RESET ALL", "DISCARD ALL", "SET as_of = DEFAULT", "SET semantic.as_of TO DEFAULT"])
def test_the_servers_day_comes_back(pg, sql):
    pg.execute("SET as_of = '2026-03-10'")
    pg.execute(sql)
    assert one(pg, REVENUE) == 157 and one(pg, "SHOW as_of") == "2026-03-31"


def test_a_prepared_statement_is_answered_as_of_the_day_in_force_when_it_runs(pg):
    sql = "SELECT SUM(revenue) FROM till WHERE country = %s"
    assert one(pg, sql, ("FR",), prepare=True) == 57
    pg.execute("SET as_of = '2026-03-11'")
    assert one(pg, sql, ("FR",), prepare=True) == 50
    from psycopg import generators

    def call(send, *given):                             # libpq's own calls, through psycopg's wait loop
        send(*given)
        return pg.wait(generators.execute(pg.pgconn))[0]
    call(pg.pgconn.send_prepare, b"later", b"SET as_of = '2026-03-10'", None)
    call(pg.pgconn.send_describe_prepared, b"later")    # described, not run
    assert one(pg, REVENUE) == 150
    call(pg.pgconn.send_query_prepared, b"later", [])
    assert one(pg, REVENUE) == 100


def test_set_local_and_a_transaction_undone(pg):
    pg.execute("SET as_of = '2026-03-11'")
    pg.execute("BEGIN")
    pg.execute("SET LOCAL as_of = '2026-03-10'")
    assert one(pg, REVENUE) == 100
    pg.execute("COMMIT")
    assert one(pg, REVENUE) == 150                       # SET LOCAL ends with its transaction
    pg.execute("BEGIN")
    pg.execute("SET as_of = '2026-03-10'")
    pg.execute("SAVEPOINT a")
    pg.execute("SET as_of = '2026-03-31'")
    pg.execute("ROLLBACK TO SAVEPOINT a")
    assert one(pg, REVENUE) == 100
    pg.execute("ROLLBACK")
    assert one(pg, REVENUE) == 150                       # SET of a transaction rolled back is undone, as in PostgreSQL
    pg.execute("BEGIN")
    pg.execute("SET as_of = '2026-03-10'")
    pg.execute("COMMIT")
    assert one(pg, REVENUE) == 100
    said = []
    pg.add_notice_handler(lambda d: said.append(d.message_primary))
    pg.execute("SET LOCAL as_of = '2026-03-31'")         # outside a transaction it sets nothing, and says so
    assert one(pg, REVENUE) == 100 and "SET LOCAL can only be used in transaction blocks" in said[0]


def test_statements_sent_together_are_one_transaction(pg):
    cur = pg.execute(f"SET LOCAL as_of = '2026-03-10'; {REVENUE}")
    cur.nextset()
    assert cur.fetchone() == (100,) and one(pg, REVENUE) == 157
    with pytest.raises(psycopg.Error):
        pg.execute("SET as_of = '2026-03-10'; SELECT SUM(nothing) FROM till")
    assert one(pg, REVENUE) == 157
    pg.execute("SET as_of = '2026-03-10'; SELECT 1")
    assert one(pg, REVENUE) == 100


def test_the_day_given_as_the_client_connects(server):
    with connect(server, options="-c as_of=2026-03-10") as c:
        assert one(c, REVENUE) == 100
        c.execute("SET as_of = '2026-03-11'")
        c.execute("DISCARD ALL")                         # back to what the connection started with
        assert one(c, REVENUE) == 100
    with connect(server, options="-c semantic.as_of=data --work-mem=4MB") as c:
        assert one(c, REVENUE) == 157 and one(c, "SHOW as_of") == "data"
    for options, text in (("-c as_of=tomorrow", 'invalid value for parameter "as_of"'), ("-c asof=2026-03-10", "unrecognized configuration parameter")):
        with pytest.raises(psycopg.OperationalError, match=text):
            connect(server, options=options)


@pytest.mark.parametrize("sql, code, text", [
    ("SET as_of = '2026-02-30'", "22023", 'invalid value for parameter "as_of": "2026-02-30"'),
    ("SET as_of = ''", "22023", "invalid value"),
    ("SET as_of = $1", "22023", "invalid value"),
    ("SELECT set_config('as_of', 'yesterday', false)", "22023", "invalid value"),
    ("SET as_off = '2026-03-10'", "42704", "unrecognized configuration parameter"),
    ("SET reports.as_of = '2026-03-10'", "42704", "SET as_of = "),
    ("SET min_group = 5", "42704", "min_group is not a setting of a connection"),
    ("SET semantic.period = 'last 1 month'", "42704", "period is not a setting of a connection"),
    ("SET app.tenant = '7'", "42704", "unrecognized configuration parameter"),
    ("RESET as_off", "42704", "unrecognized configuration parameter"),
    ("SET as_of '2026-03-10'", "42601", "SET name = value"),
    ("SET ROLE manager", "0A000", "every user of the endpoint reads the same rows"),
    ("SET standard_conforming_strings = off", "0A000", "always on"),
])
def test_a_setting_that_would_be_ignored_is_refused(pg, sql, code, text):
    with pytest.raises(psycopg.Error, match=text) as e:
        pg.execute(sql)
    assert e.value.sqlstate == code and one(pg, REVENUE) == 157 and one(pg, "SHOW as_of") == "2026-03-31"


def test_what_drivers_send_is_taken(pg):
    """Npgsql, JDBC, psqlODBC and libpq's tools send these as they connect; the zone, which PostgreSQL would count days in, says that it does not here."""
    for sql in ("SET extra_float_digits = 3", "SET DateStyle = 'ISO'", "SET client_encoding TO 'UTF8'", "SET application_name = 'Power BI'", "SET statement_timeout TO 0",
                "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY", "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ", "SET search_path = \"$user\", public",
                "SET standard_conforming_strings = on", "SET lc_monetary = 'C'", "SET jit = off", "SET ROLE NONE", "SET SESSION AUTHORIZATION analyst", "RESET SESSION AUTHORIZATION",
                "SET NAMES 'utf8'", "SET TIME ZONE 'UTC'", "RESET TIME ZONE", "DISCARD TEMP"):
        pg.execute(sql)
    said = []
    pg.add_notice_handler(lambda d: said.append(d.message_primary))
    pg.execute("SET TimeZone = 'Europe/Moscow'")
    assert said == ["TimeZone does not change an answer: the days are those of the model's zone, UTC"] and one(pg, REVENUE) == 157
