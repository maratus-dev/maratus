"""The PostgreSQL endpoint: a client (psycopg, as BI tools' drivers do) connects, reads the catalog and asks SELECTs that
become requests. Every answer is compared with SQL written by hand against the raw tables."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import MODEL, known

from maratus import Engine

psycopg = pytest.importorskip("psycopg")

from maratus.pgwire import model_table, start
from maratus.pgwire.pgtypes import BY_NAME, binary_out, read_parameter

AS_OF = "2026-03-31"
# The shop's orders with the customer's country and the order's channel, as the model joins them (by hand).
ORDERS = ("FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id "
          "LEFT JOIN campaigns k ON k.campaign_id = o.campaign_id")


@pytest.fixture(scope="module")
def table(con):
    return model_table(Engine.from_file(MODEL, con=con))


@pytest.fixture(scope="module")
def server(con, table):
    running = start(Engine.from_file(MODEL, con=con), defaults={"as_of": AS_OF}, table=table)
    yield running
    running.stop()


@pytest.fixture()
def pg(server):
    c = psycopg.connect(f"host=127.0.0.1 port={server.port} dbname=shop user=analyst", autocommit=True)
    yield c
    c.close()


def rows(pg, sql, params=None, binary=False, client=False):
    cur = psycopg.ClientCursor(pg) if client else pg.cursor(binary=binary)
    cur.execute(sql, params)
    return [tuple(float(v) if isinstance(v, float) else v for v in r) for r in cur.fetchall()]


def same(got, want):
    assert len(got) == len(want), (got, want)
    for g, w in zip(got, want):
        assert len(g) == len(w), (g, w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def by_hand(con, sql):
    """The rows of SQL written by hand over the tables as they stood on AS_OF, the day the endpoint answers as of."""
    return [tuple(float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, (int, bool)) else v for v in r)
            for r in known(con, AS_OF).execute(sql).fetchall()]


# ---------------------------------------------------------------------------------------------------- what a tool reads first

def test_the_model_is_one_table_whose_columns_are_its_keys_and_measures(pg, table):
    tables = rows(pg, "SELECT table_schema, table_name, table_type FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")
    assert tables == [("public", "shop", "BASE TABLE")]
    cols = dict(rows(pg, "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'shop' ORDER BY ordinal_position"))
    assert len(cols) == len(table.columns)
    assert (cols["country"], cols["month"], cols["revenue"], cols["orders"], cols["arpu"]) == ("text", "date", "double precision", "bigint", "double precision")
    assert cols["purchase.viewed"] == "bigint" and cols["life_week"] == "integer"


def test_what_a_driver_asks_when_it_connects(pg):
    assert rows(pg, "SELECT version()")[0][0].startswith("PostgreSQL 14")
    assert rows(pg, "SELECT current_database(), current_user, current_schema()") == [("shop", "analyst", "public")]
    assert rows(pg, "SELECT current_setting('server_version_num')") == [("140000",)]
    assert rows(pg, "SHOW transaction isolation level") == [("read committed",)]
    pg.execute("SET extra_float_digits = 3")
    assert rows(pg, "SHOW extra_float_digits") == [("3",)]
    assert [d.name for d in pg.execute("SELECT 1, version()").description] == ["?column?", "version"]


NPGSQL_TYPES = """
SELECT ns.nspname, typ_and_elem_type.*,
   CASE
       WHEN typtype IN ('b', 'e', 'p') THEN 0
       WHEN typtype = 'r' THEN 1
       WHEN typtype = 'c' THEN 2
       WHEN typtype = 'd' AND elemtyptype <> 'a' THEN 3
       WHEN typtype = 'a' THEN 4
       WHEN typtype = 'd' AND elemtyptype = 'a' THEN 5
    END AS ord
FROM (
    SELECT
        typ.oid, typ.typnamespace, typ.typname, typ.typtype, typ.typrelid, typ.typnotnull, typ.relkind,
        elemtyp.oid AS elemtypoid, elemtyp.typname AS elemtypname, elemcls.relkind AS elemrelkind,
        CASE WHEN elemproc.proname='array_recv' THEN 'a' ELSE elemtyp.typtype END AS elemtyptype
    FROM (
        SELECT typ.oid, typnamespace, typname, typrelid, typnotnull, relkind, typelem AS elemoid,
            CASE WHEN proc.proname='array_recv' THEN 'a' ELSE typ.typtype END AS typtype,
            CASE
                WHEN proc.proname='array_recv' THEN typ.typelem
                WHEN typ.typtype='r' THEN rngsubtype
                WHEN typ.typtype='d' THEN typ.typbasetype
            END AS elemtypoid
        FROM pg_type AS typ
        LEFT JOIN pg_class AS cls ON (cls.oid = typ.typrelid)
        LEFT JOIN pg_proc AS proc ON proc.oid = typ.typreceive
        LEFT JOIN pg_range ON (pg_range.rngtypid = typ.oid)
    ) AS typ
    LEFT JOIN pg_type AS elemtyp ON elemtyp.oid = elemtypoid
    LEFT JOIN pg_class AS elemcls ON (elemcls.oid = elemtyp.typrelid)
    LEFT JOIN pg_proc AS elemproc ON elemproc.oid = elemtyp.typreceive
) AS typ_and_elem_type
JOIN pg_namespace AS ns ON (ns.oid = typnamespace)
WHERE
    typtype IN ('b', 'r', 'e', 'd') OR
    (typtype = 'c' AND relkind='c') OR
    (typtype = 'p' AND typname IN ('record', 'void')) OR
    (typtype = 'a' AND (
        elemtyptype IN ('b', 'r', 'e', 'd') OR
        (elemtyptype = 'p' AND elemtypname IN ('record', 'void')) OR
        (elemtyptype = 'c' AND elemrelkind='c')
    ))
ORDER BY ord"""

NPGSQL_COLUMNS = """
SELECT table_catalog, table_schema, table_name, column_name, ordinal_position, column_default, is_nullable,
  CASE WHEN udt_schema is NULL THEN udt_name ELSE format_type(typ.oid, NULL) END AS data_type,
  character_maximum_length, character_octet_length, numeric_precision, numeric_precision_radix, numeric_scale, datetime_precision
FROM information_schema.columns
JOIN pg_namespace AS ns ON ns.nspname = udt_schema
JOIN pg_type AS typ ON typnamespace = ns.oid AND typname = udt_name
WHERE table_schema = %s AND table_name = %s
ORDER BY ordinal_position"""

PSQL_TABLES = """
SELECT n.nspname as "Schema", c.relname as "Name",
  CASE c.relkind WHEN 'r' THEN 'table' WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view' END as "Type",
  pg_catalog.pg_get_userbyid(c.relowner) as "Owner"
FROM pg_catalog.pg_class c LEFT JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','p','v','m','S','f','') AND n.nspname <> 'pg_catalog' AND n.nspname !~ '^pg_toast'
  AND n.nspname <> 'information_schema' AND pg_catalog.pg_table_is_visible(c.oid)
ORDER BY 1,2"""


def test_the_catalog_queries_of_npgsql_and_psql(pg):
    """Npgsql (Power BI's driver) loads every type when it connects, in text and binary; psql lists tables."""
    types = {r[3]: r for r in rows(pg, NPGSQL_TYPES)}
    assert {"int4", "int8", "text", "float8", "date", "timestamp", "numeric", "bool", "_int4", "_text", "record"} <= set(types)
    assert types["_int4"][4] == "a" and types["_int4"][8] == 23 and types["int4"][-1] == 0 and types["_int4"][-1] == 4
    assert "shop" not in types                         # a table's row type is not a free-standing composite
    assert rows(pg, NPGSQL_TYPES, binary=True) == rows(pg, NPGSQL_TYPES)
    cols = rows(pg, NPGSQL_COLUMNS, ("public", "shop"), binary=True)
    assert cols[0][3:8] == ("channel", 1, None, "YES", "text") and len(cols) > 100
    assert rows(pg, PSQL_TABLES) == [("public", "shop", "table", "analyst")]
    assert rows(pg, "SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a WHERE a.attrelid = 'public.shop'::regclass "
                    "AND a.attname IN ('revenue', 'day') ORDER BY a.attnum") == [("day", "date"), ("revenue", "double precision")]
    assert rows(pg, "SELECT col_description('shop'::regclass, 1)") == [("channel of the order or of the ad",)]


# ---------------------------------------------------------------------------------------------------- a SELECT becomes a request

def test_group_by_becomes_a_request_and_where_its_conditions(pg, con):
    """Measures in MEASURE() or their own aggregate, a filter on the order's channel, the customer's country as the key."""
    got = rows(pg, "SELECT country, MEASURE(revenue) AS revenue, SUM(orders), COUNT(DISTINCT buyers) FROM shop WHERE channel = %s "
                   "GROUP BY 1 ORDER BY 2 DESC", ("paid",))
    want = by_hand(con, f"SELECT c.country, sum(o.amount), count(*), count(DISTINCT o.customer_id) {ORDERS} WHERE k.channel = 'paid' "
                        "GROUP BY 1 ORDER BY 2 DESC NULLS FIRST")
    same(got, want)
    assert any(r[0] is None for r in got)               # the orders of customers without a country are a row of their own


def test_sql_three_valued_logic_is_kept(pg, con):
    """country <> 'DE' leaves out the customers without a country, as SQL does (a request's `not` alone keeps them);
    OR ... IS NULL brings them back."""
    got = rows(pg, "SELECT channel, SUM(revenue) FROM shop WHERE country <> 'DE' GROUP BY channel ORDER BY channel")
    same(got, by_hand(con, f"SELECT k.channel, sum(o.amount) {ORDERS} WHERE c.country <> 'DE' GROUP BY 1 ORDER BY 1 NULLS LAST"))
    got = rows(pg, "SELECT SUM(revenue) FROM shop WHERE NOT (country = 'DE' OR country = 'FR') OR country IS NULL")
    same(got, by_hand(con, f"SELECT sum(o.amount) {ORDERS} WHERE c.country NOT IN ('DE', 'FR') OR c.country IS NULL"))
    got = rows(pg, "SELECT SUM(revenue) FROM shop WHERE country IN ('DE', 'FR') AND status LIKE 'ref%' AND channel IS NOT NULL")
    same(got, by_hand(con, f"SELECT sum(o.amount) {ORDERS} WHERE c.country IN ('DE', 'FR') AND o.status LIKE 'ref%' AND k.channel IS NOT NULL"))


def test_like_and_ilike(pg, con):
    """% at the ends of a text, as written or whatever the case; after the escape a wildcard is a letter; what no filter says is refused with the reason."""
    for cond in ("o.status LIKE '%fun%'", "o.status LIKE '%ed'", "o.status ILIKE '%FUN%'", "o.status LIKE '%FUN%'", "o.status ILIKE 'Ref%'", "o.status ILIKE 'REFUNDED'", "o.status LIKE 'refunded'", "c.country LIKE '%'",
                 "o.status LIKE '%\\%%'", "o.status LIKE '%!_%' ESCAPE '!'"):
        got = rows(pg, f"SELECT SUM(orders), COUNT(DISTINCT buyers) FROM shop WHERE {cond.split('.', 1)[1]}")
        want = by_hand(con, f"SELECT count(*), count(DISTINCT o.customer_id) {ORDERS} WHERE {cond}" + (" ESCAPE '\\'" if "\\" in cond else ""))
        assert [tuple(int(v or 0) for v in r) for r in got] == [tuple(int(v) for v in r) for r in want], cond
    for cond, said in (("status LIKE 'r%d'", "no % inside"), ("status LIKE 'pai_'", "any one letter"), ("status NOT LIKE '%x%'", "NOT LIKE is not supported")):
        with pytest.raises(Exception, match=said):
            rows(pg, f"SELECT SUM(orders) FROM shop WHERE {cond}")


def test_dates_of_calendar_keys_become_the_period(pg, con):
    """day >= ... AND day < ... is the period; month = ... a whole month; a month key by itself or date_trunc of the day."""
    got = rows(pg, "SELECT month, SUM(revenue) FROM shop WHERE day >= '2026-02-10' AND day < DATE '2026-03-05' GROUP BY month ORDER BY 1")
    want = by_hand(con, "SELECT date_trunc('month', order_date)::DATE, sum(amount) FROM orders "
                        "WHERE order_date >= DATE '2026-02-10' AND order_date < DATE '2026-03-05' GROUP BY 1 ORDER BY 1")
    same(got, want)
    assert len(got) == 2
    got = rows(pg, "SELECT date_trunc('month', day) AS m, MEASURE(orders) FROM shop WHERE month BETWEEN %s AND %s GROUP BY 1 ORDER BY 1",
               (dt.date(2026, 2, 1), dt.date(2026, 3, 1)))
    same(got, by_hand(con, "SELECT date_trunc('month', order_date)::DATE, count(*) FROM orders WHERE order_date BETWEEN '2026-02-01' AND "
                           "'2026-03-31' GROUP BY 1 ORDER BY 1"))
    got = rows(pg, "SELECT SUM(revenue) FROM shop WHERE month > '2026-02-15'")      # a month after the 15th of February: March on
    same(got, by_hand(con, "SELECT sum(amount) FROM orders WHERE order_date >= '2026-03-01'"))
    assert got[0][0] > 0
    assert rows(pg, "SELECT SUM(revenue) FROM shop WHERE day > '2026-03-01' AND day < '2026-02-01'") == []


def test_power_bi_wraps_its_queries_and_imports_columns(pg, con):
    """DirectQuery: a SELECT over a SELECT with aliases; import: columns chosen without GROUP BY, grouped by the keys."""
    got = rows(pg, """select "rows"."country" as "country", sum("rows"."revenue") as "a0"
from (select "_"."country", "_"."revenue" from "public"."shop" "_" where ("_"."channel" = 'paid' and "_"."channel" is not null)) "rows"
group by "country" order by "country" limit 1000001""")
    same(got, by_hand(con, f"SELECT c.country, sum(o.amount) {ORDERS} WHERE k.channel = 'paid' GROUP BY 1 ORDER BY 1 NULLS LAST"))
    got = rows(pg, 'select "_"."status", "_"."orders" from "public"."shop" "_"')
    same(sorted(got), sorted(by_hand(con, "SELECT status, count(*) FROM orders GROUP BY 1")))
    got = rows(pg, 'select "t"."c", "t"."r" from (select country as c, measure(revenue) as r from shop group by 1) "t" order by "r" desc limit 2')
    same(got, by_hand(con, f"SELECT c.country, sum(o.amount) {ORDERS} GROUP BY 1 ORDER BY 2 DESC LIMIT 2"))


def test_formulas_having_order_limit(pg, con):
    got = rows(pg, "SELECT country, SUM(revenue) / SUM(orders) AS aov, MEASURE(aov) FROM shop GROUP BY 1 "
                   "HAVING SUM(orders) >= 300 ORDER BY aov DESC LIMIT 2 OFFSET 1")
    want = by_hand(con, f"SELECT c.country, sum(o.amount) / count(*), sum(o.amount) / count(*) {ORDERS} GROUP BY 1 HAVING count(*) >= 300 "
                        "ORDER BY 2 DESC LIMIT 2 OFFSET 1")
    same(got, want)


def test_the_ways_to_cut_the_rows(pg):
    sql = "SELECT country, SUM(revenue) FROM shop GROUP BY 1 ORDER BY 2 DESC"
    every = rows(pg, sql)
    assert len(every) == 4 and rows(pg, sql + " LIMIT ALL") == every == rows(pg, sql + " LIMIT NULL OFFSET 0")
    assert rows(pg, sql + " FETCH FIRST 2 ROWS ONLY") == every[:2] == rows(pg, sql + " LIMIT 2")
    assert rows(pg, sql + " OFFSET 1 FETCH NEXT ROW ONLY") == every[1:2]


def test_a_reference_with_modifiers_and_notes_as_notices(pg, con):
    """MEASURE("revenue@paid") takes a modifier of the model; a measure without a link to the key comes with a notice."""
    got = rows(pg, 'SELECT MEASURE("revenue@paid") FROM shop')
    same(got, by_hand(con, f"SELECT sum(o.amount) {ORDERS} WHERE k.channel = 'paid'"))
    seen = []
    pg.add_notice_handler(lambda d: seen.append(d.message_primary))
    got = rows(pg, "SELECT country, MEASURE(spend) FROM shop GROUP BY 1")
    assert all(r[1] is None for r in got) and any(m.startswith("NO_LINK:") for m in seen)


def test_values_of_a_dimension_for_a_slicer(pg, con):
    got = rows(pg, "SELECT country FROM shop GROUP BY country ORDER BY 1")
    same(got, by_hand(con, "SELECT DISTINCT country FROM customers WHERE country IS NOT NULL ORDER BY 1"))
    got = rows(pg, "SELECT DISTINCT month FROM shop WHERE day < '2026-03-01' ORDER BY 1")
    same(got, by_hand(con, "SELECT DISTINCT date_trunc('month', order_date)::DATE FROM orders WHERE order_date < '2026-03-01' ORDER BY 1"))


def test_binary_and_text_formats_and_both_protocols(pg, con):
    """Npgsql reads every column in binary; libpq in text; the simple protocol with literals gives the same rows."""
    sql = "SELECT month, country, MEASURE(revenue), MEASURE(orders), MEASURE(aov) FROM shop WHERE month = '2026-02-01' GROUP BY 1, 2 ORDER BY 2"
    text = rows(pg, sql)
    assert rows(pg, sql, binary=True) == text == rows(pg, sql, client=True)
    assert isinstance(text[0][0], dt.date) and isinstance(text[0][3], int) and isinstance(text[0][2], float)
    for name, value, back in [("numeric", Decimal("-12.0450"), -12.045), ("numeric", Decimal("0.001"), 0.001), ("numeric", Decimal(100000), 100000),
                              ("float8", 1.5, 1.5), ("date", dt.date(2026, 2, 1), dt.date(2026, 2, 1)), ("int8", 7, 7)]:
        assert read_parameter(BY_NAME[name].oid, True, binary_out(BY_NAME[name], value)) == back      # numeric's base-10000 digits


def test_prepared_statements_and_their_description(pg):
    """A named statement prepared once, described before it is bound (its columns without running it), run again."""
    sql = "SELECT country, MEASURE(revenue) AS r FROM shop WHERE channel = $1 GROUP BY 1 ORDER BY r DESC LIMIT $2"
    from psycopg import generators

    def call(send):                                     # libpq's own calls, through psycopg's wait loop
        send()
        return pg.wait(generators.execute(pg.pgconn))[0]
    assert call(lambda: pg.pgconn.send_prepare(b"top", sql.encode(), None)).status == psycopg.pq.ExecStatus.COMMAND_OK
    d = call(lambda: pg.pgconn.send_describe_prepared(b"top"))
    assert (d.nparams, d.nfields, d.fname(0), d.fname(1), d.ftype(1)) == (2, 2, b"country", b"r", BY_NAME["float8"].oid)
    want = rows(pg, sql.replace("$1", "'paid'").replace("$2", "2"))
    for _ in range(3):
        assert rows(pg, sql.replace("$1", "%s").replace("$2", "%s"), ("paid", 2)) == want
    cur = pg.cursor()
    for _ in range(7):                                  # psycopg prepares a statement it runs often
        cur.execute("SELECT MEASURE(orders) FROM shop WHERE country = %s", ("DE",), prepare=True)
    assert cur.fetchall() == rows(pg, "SELECT MEASURE(orders) FROM shop WHERE country = 'DE'")


def test_transactions_and_errors_keep_the_connection(server):
    c = psycopg.connect(f"host=127.0.0.1 port={server.port} dbname=shop user=x")       # not autocommit: BEGIN before each
    with pytest.raises(psycopg.errors.UndefinedColumn, match='column "revnue" does not exist.*\n.*did you mean "revenue"'):
        c.execute("SELECT SUM(revnue) FROM shop")
    with pytest.raises(psycopg.errors.InFailedSqlTransaction):
        c.execute("SELECT 1")
    c.rollback()
    assert c.execute("SELECT SUM(orders) FROM shop").fetchone() is not None
    c.close()


@pytest.mark.parametrize("sql, code, text", [
    ("SELECT SUM(buyers) FROM shop", "42803", "buyers is a distinct count"),
    ("SELECT AVG(revenue) FROM shop", "42803", "revenue is a sum"),
    ("SELECT * FROM shop", "0A000", "SELECT \\* would break every measure down"),
    ("SELECT country, MEASURE(revenue) FROM shop", "42803", 'column "country" must appear in the GROUP BY'),
    ("SELECT SUM(revenue) FROM shop WHERE revenue > 5", "42803", "a condition on a measure goes in HAVING"),
    ("SELECT COUNT(*) FROM shop", "0A000", "no rows to count"),
    ("SELECT MEASURE(\"revenue@whales\") FROM shop", "42703", "UNKNOWN_MODIFIER"),
    ("SELECT SUM(revenue) FROM shop s JOIN shop t ON true", "0A000", "joins"),
    ("SELECT SUM(revenue) FROM orders", "42P01", 'relation "orders" does not exist'),
    ("DELETE FROM shop", "25006", "only reads"),
    ("SELECT SUM(revenue) FROM shop WHERE day <> '2026-01-01'", "0A000", "one range of dates"),
    ("SELECT SUM(revenue) FROM shop, pg_class", "0A000", "not both"),
    # clauses that were read past: a sample asked for and all of it counted, a row per country asked for and two given
    ("SELECT SUM(revenue) FROM shop TABLESAMPLE SYSTEM (10)", "0A000", "TABLESAMPLE is not supported"),
    ("SELECT DISTINCT ON (country) country, channel, SUM(revenue) FROM shop GROUP BY 1, 2", "0A000", "DISTINCT ON is not supported"),
    ("SELECT SUM(DISTINCT revenue) FROM shop", "42803", "DISTINCT inside this aggregate"),
    ("SELECT SUM(revenue) FROM shop WHERE day BETWEEN SYMMETRIC '2026-03-01' AND '2026-02-01'", "0A000", "BETWEEN SYMMETRIC is not supported"),
    ("SELECT date_trunc('month', day, 'Asia/Tokyo'), SUM(revenue) FROM shop GROUP BY 1", "0A000", "a time zone in date_trunc"),
    ("SELECT country, spend FROM shop AS s(spend, country)", "0A000", "new names for the columns"),
    ("SELECT month::int, SUM(revenue) FROM shop GROUP BY 1", "0A000", "is not a column of the model's table"),
    ("SELECT country, SUM(revenue) FROM shop GROUP BY 1 ORDER BY 2 DESC FETCH FIRST 1 ROWS WITH TIES", "0A000", "no WITH TIES"),
])
def test_what_is_refused_says_why(pg, sql, code, text):
    with pytest.raises(psycopg.Error, match=text) as e:
        pg.execute(sql)
    assert e.value.sqlstate == code


def test_password_user_and_address(con, table):
    engine = Engine.from_file(MODEL, con=con)
    with pytest.raises(ValueError, match="allow_remote"):
        start(engine, host="0.0.0.0", table=table)
    with pytest.raises(ValueError, match="password"):
        start(engine, host="0.0.0.0", allow_remote=True, table=table)
    running = start(engine, password="s3cret", user="bi", table=table)
    try:
        dsn = f"host=127.0.0.1 port={running.port} dbname=shop"
        with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
            psycopg.connect(dsn + " user=bi password=wrong")
        with pytest.raises(psycopg.OperationalError, match='password authentication failed for user "other"'):     # not told apart
            psycopg.connect(dsn + " user=other password=s3cret")
        with psycopg.connect(dsn + " user=bi password=s3cret") as c:
            assert c.execute("SELECT 1").fetchone() == (1,)
    finally:
        running.stop()


def test_the_command_refuses_another_address_without_the_flag():
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-m", "maratus", "serve", str(MODEL), "--host", "0.0.0.0"], capture_output=True, text=True, check=False,
                          cwd=root, env={"PYTHONPATH": str(root / "src"), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}, timeout=120)
    assert done.returncode == 2 and "--allow-remote" in done.stderr


def test_the_endpoint_over_every_database(con, backend, table):
    """The same SELECT through the endpoint over an engine on each database (its rows typed as DuckDB's)."""
    other = backend.other
    target = None if other is None else getattr(other, "client", None) or other.con
    engine = Engine.from_file(MODEL, con=con) if other is None else Engine.from_file(MODEL, con=target, dialect=backend.name)
    running = start(engine, defaults={"as_of": AS_OF}, table=table)
    try:
        with psycopg.connect(f"host=127.0.0.1 port={running.port} dbname=shop user=x", autocommit=True) as c:
            got = rows(c, "SELECT channel, MEASURE(revenue), MEASURE(buyers) FROM shop WHERE country IN ('DE', 'US') AND day >= '2026-02-01' "
                          "GROUP BY 1 ORDER BY 1")
    finally:
        running.stop()
    same(got, by_hand(con, f"SELECT k.channel, sum(o.amount), count(DISTINCT o.customer_id) {ORDERS} WHERE c.country IN ('DE', 'US') "
                           "AND o.order_date >= '2026-02-01' GROUP BY 1 ORDER BY 1 NULLS LAST"))
