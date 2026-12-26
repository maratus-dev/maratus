"""A model's SQL is DuckDB's, translated for the other databases: what sqlglot leaves as it is and they do not have, or
translates wrongly, is rewritten by the dialect. Found by the PostgreSQL bench (`bench/postgres.py`): a bank's outstanding
loan principal adds `to_months(...)` to a date ("function to_months(bigint) does not exist"), Online Retail's revenue by
hour reads `hour(invoiced_at)` ("function hour(timestamp) does not exist"), and its weekday, `strftime(invoiced_at,
'%u %a')`, was "1 Sun" where DuckDB says "7 Sun". Compared with SQL written by hand on the raw tables, on every database."""
from __future__ import annotations

import copy

import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, build

RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["measures"].update({
    # orders within a month (a calendar month: 31 January + 1 month is 28 February) and 10 days of the customer's first
    "orders_first_month": {"fact": "orders", "agg": "count", "where": "{order_date} < {first_order_date} + to_months(1)"},
    "orders_first_10_days": {"fact": "orders", "agg": "count", "where": "{order_date} < {first_order_date} + to_days(10)"},
    "orders_first_2_weeks": {"fact": "orders", "agg": "count", "where": "{order_date} < {first_order_date} + to_weeks(2)"},
    "orders_first_year": {"fact": "orders", "agg": "count", "where": "{order_date} < {first_order_date} + to_years(1)"},
})
RAW["dimensions"].update({"order_date": {"table": "orders", "expr": "order_date"},
                          "first_order_date": {"table": "customers", "expr": "first_order_date"},
                          "event_hour": {"table": "events", "expr": "hour(event_time)"},
                          "event_minute": {"table": "events", "expr": "minute(event_time) + second(event_time) / 100"},
                          "event_weekday": {"table": "events", "expr": "strftime(event_time, '%u %a')"},
                          "event_day": {"table": "events", "expr": "isodow(event_time) * 1000 + dayofyear(event_time)"},
                          "event_week": {"table": "events", "expr": "quarter(event_time) * 100 + week(event_time)"},
                          "event_names": {"table": "events", "expr": "dayname(event_time) || ' ' || monthname(event_time)"},
                          # a key both empty and '' (PostgreSQL joins keys as text and whether each is empty: Dialect.hash_same)
                          "blank_country": {"table": "customers", "expr": "CASE WHEN country = 'DE' THEN '' ELSE country END"}})
MODELED = build(RAW)


def test_intervals_of_duckdb_in_a_model(backend, con):
    query = {"measures": ["orders_first_month", "orders_first_10_days", "orders_first_2_weeks", "orders_first_year"], "by": ["month"],
             "as_of": "2026-05-01"}
    got = backend.query(Engine(MODELED, dialect=backend.name).compile(query).sql)
    want = known(con, "2026-05-01").execute("""SELECT CAST(date_trunc('month', o.order_date) AS DATE),
                                 count(*) FILTER (WHERE o.order_date < c.first_order_date + INTERVAL 1 MONTH),
                                 count(*) FILTER (WHERE o.order_date < c.first_order_date + 10),
                                 count(*) FILTER (WHERE o.order_date < c.first_order_date + 14),
                                 count(*) FILTER (WHERE o.order_date < c.first_order_date + INTERVAL 1 YEAR)
                          FROM orders o JOIN customers c USING (customer_id) GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == [tuple(r) for r in want] and len(want) > 1
    assert {r[1] for r in want} != {r[2] for r in want}, "the data must tell a month from 10 days"


@pytest.mark.parametrize("name", ["postgres", "clickhouse", "mssql", "trino", "oracle"])
def test_intervals_are_rewritten(name):
    sql = Engine(MODELED, dialect=name).compile({"measures": ["orders_first_month"], "as_of": "2026-05-01"}).sql
    assert "to_months" not in sql.lower()


@pytest.mark.parametrize("key", ["event_hour", "event_minute", "event_weekday", "event_day", "event_week", "event_names"])
def test_parts_of_dates_and_times_of_duckdb_in_a_model(backend, con, key):
    """Events by hour, by minute and second, by weekday (1 Mon .. 7 Sun), by ISO day of the week and of the year, by
    quarter and ISO week (week 1 of 2026 starts on 29 December 2025), by the names of the day and the month."""
    expr = RAW["dimensions"][key]["expr"]
    got = backend.query(Engine(MODELED, dialect=backend.name).compile({"measures": ["carts"], "by": [key], "as_of": "2026-05-01"}).sql)
    want = con.execute(f"SELECT {expr}, count(*) FILTER (WHERE event_type = 'cart') FROM events GROUP BY 1 ORDER BY 1").fetchall()
    assert [(float(k) if not isinstance(k, str) else k, n) for k, n in got] == [(float(k) if not isinstance(k, str) else k, n) for k, n in want]
    assert len(want) > 2


def test_an_empty_key_and_an_empty_text_stay_apart(backend, con):
    """The parts of two facts are joined on their keys, empty equal to empty: a key that is NULL and one that is ''
    are two rows, each with its own numbers. Except on Oracle, where '' is NULL: one row of both (docs/design/oracle.md)."""
    got = backend.query(Engine(MODELED, dialect=backend.name).compile({"measures": ["revenue", "carts"], "by": ["blank_country"],
                                                                      "as_of": "2026-05-01"}).sql)
    blank = "NULL" if backend.name == "oracle" else "''"
    want = known(con, "2026-05-01").execute(f"""WITH c AS (SELECT customer_id, CASE WHEN country = 'DE' THEN {blank} ELSE country END AS k FROM customers),
                               o AS (SELECT k, sum(amount) AS revenue FROM orders JOIN c USING (customer_id) GROUP BY k),
                               e AS (SELECT k, count(*) FILTER (WHERE event_type = 'cart') AS carts FROM events LEFT JOIN c USING (customer_id) GROUP BY k)
                          SELECT k, sum(revenue), sum(carts) FROM (SELECT k, revenue, 0 AS carts FROM o UNION ALL SELECT k, NULL, carts FROM e)
                          GROUP BY k ORDER BY k NULLS LAST""").fetchall()
    assert {r[0] for r in want} == ({None, "FR", "US"} if backend.name == "oracle" else {None, "", "FR", "US"})
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0] and float(g[1]) == pytest.approx(float(w[1])) and g[2] == w[2], (g, w)


def test_oracle_writes_a_retail_month_little_longer_than_duckdb():
    """Oracle's hard parse grows faster than the statement (days of subscriptions by retail month: 13 s at 105 000
    characters; docs/design/oracle.md). A cast to DATE of a day is not written (TRUNC of a TRUNC), and a month's shift
    under a year's TRUNC is ADD_MONTHS alone, not the LEAST that keeps DuckDB's day of the month: 63 000 characters
    (203 000 without), 7.5 s, against DuckDB's 46 000 (greatest without its empty values writes a value twice)."""
    request = {"measures": ["subscription_days"], "by": ["retail_month"], "as_of": "2026-06-30", "min_group": False}
    duck, oracle = (len(Engine.from_file(MODEL, dialect=d).compile(request).sql) for d in ("duckdb", "oracle"))
    assert oracle < 1.5 * duck


def test_oracle_computes_a_repeated_expression_once():
    """By a step of life and a cohort's retail month, the retail period's start is copied into its end and the cohort's
    CASE into both. The retail month's start writes its date three times (Dialect.trunc): 8 100 characters in DuckDB's
    SQL (15 600 for DuckDB before 2.0, DuckDB.of_version), 46 800 when it compared the week with the month starts.
    Oracle still reads each repeated expression from an inline view around the source (_factored): 5 000 (the differential test's 200 000 characters took past 70 s to
    parse; docs/design/oracle.md, Speed). The rows are the differential test's to check."""
    request = {"measures": ["orders"], "by": ["life_month", "cohort_retail_month"], "as_of": "2026-04-30"}
    duck, oracle = (Engine.from_file(MODEL, dialect=d).compile(request).sql for d in ("duckdb", "oracle"))
    assert len(duck) < 16_000 and len(oracle) < 8_000 and '"__x0"' in oracle


def test_sql_server_hashes_the_sampled_keys_once():
    """A sample's cut is a semi-join of the fact to the sampled keys (`IN (SELECT __k ...)`). SQL Server ran it as a
    nested loop with the md5 of every customer computed again for each row of the fact (56 s for a request of the
    differential test); it is a hash join from the keys, each once (_sample_joined): 0.1 s."""
    request = {"measures": ["orders", "revenue"], "by": ["country"], "as_of": "2026-04-30", "sample": 0.5}
    sql = Engine.from_file(MODEL, dialect="mssql").compile(request).sql
    assert "IN (SELECT __k" not in sql and "FROM (SELECT DISTINCT __k AS __k FROM __l0_0 AS __s) AS __s INNER HASH JOIN orders" in sql


def test_sql_server_computes_a_trim_once_by_a_dimension_from_a_trimmed_measure():
    """By a dimension from a trimmed measure, DuckDB's SQL reads the entities the trim leaves out by an IN in a CASE of
    each customer's row, and a trim per group of the answer's keys joins its edges on IS NOT DISTINCT FROM. SQL Server
    ran both as nested loops that computed the trim again for each customer and each group (a request of the
    differential test past the statement timeout; 3.4 s): the entities are hash joined once (_cases_joined) and the
    edges are windows over the scores (_edges_as_windows). The rows are the differential test's to check."""
    raw = copy.deepcopy(RAW)
    raw["dimensions"]["kept_orders"] = {"measure": "orders@no_whales"}
    request = {"measures": ["revenue@no_whales"], "by": ["kept_orders", "country"], "as_of": "2026-04-30"}
    sql = Engine(build(raw), dialect="mssql").compile(request).sql
    assert "IN (SELECT __entity" not in sql and "LEFT HASH JOIN (SELECT DISTINCT __entity AS __v FROM x0_2 AS x0) AS __in0 ON __in0.__v = __a.__k" in sql
    assert "IS NOT DISTINCT FROM q." not in sql and "OVER (PARTITION BY a.k0, a.k1) AS __qh" in sql


def test_trino_computes_a_repeated_expression_once():
    """As on Oracle (above): by a step of life and a cohort's retail month. The differential test's request of 118 000
    characters failed with QUERY_EXCEEDED_COMPILER_LIMIT, and Trino read each repeated expression from an inline view
    (_factored): 30 000, planned in 1.6 s instead of 5.6 s. With the retail month's start written short, the
    statement stays under the size that view starts at."""
    request = {"measures": ["orders"], "by": ["life_month", "cohort_retail_month"], "as_of": "2026-04-30"}
    trino = Engine.from_file(MODEL, dialect="trino").compile(request).sql
    assert len(trino) < 12_000

def test_a_computed_number_of_months_is_added_as_months():
    """`CAST(day + to_months(n) AS DATE)` in a model's SQL: n intervals of a month, which Trino adds to the date; it was written as a
    number of days (`DATE_ADD('DAY', n * INTERVAL '1' MONTH, day)`, an error there). A plain number is still days."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"due": {"fact": "orders", "agg": "max", "expr": "CAST(order_date + to_months(customer_id) AS DATE)"},
                        "late": {"fact": "orders", "agg": "max", "expr": "CAST(order_date + 3 AS DATE)"}}
    sql = {m: Engine(build(raw), dialect="trino").compile({"measures": [m], "as_of": "2026-04-30"}).sql for m in ("due", "late")}
    assert "* INTERVAL '1' MONTH" in sql["due"] and "DATE_ADD('DAY', ((" not in sql["due"] and "DATE_ADD('DAY', 3" in sql["late"]
