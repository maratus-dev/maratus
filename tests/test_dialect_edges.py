"""Where a database reads the same statement otherwise than DuckDB, on data the shop does not have: a DECIMAL column, a
BIGINT sum past 2^63, infinities, a date dimension filtered by ISO text, text beyond ASCII on SQL Server outside a UTF-8
collation, text order, a value with braces behind a cell. Found by a review (9 Dec 2026); each compared with
SQL written by hand on every database."""
from __future__ import annotations

import datetime as dt
import math

import pytest
import yaml

from maratus import Engine, ModelError, QueryError, build
from maratus.drill import compile_rows

MODEL = """
name: edges
tables:
  users: {key: user_id}
entity: {table: users, key: user_id, anchor: first_date}
facts:
  ev: {table: ev, date: d, entity: user_id}
  fl: {table: fl, date: d}
  nn: {table: nn, date: d}
dimensions:
  g: {table: ev}
  city: {table: ev}
  day_of: {table: ev, expr: d, type: date}
  fg: {table: fl, expr: g}
  ng: {table: nn, expr: g}
measures:
  amount: {fact: ev, agg: sum, expr: amount}
  n: {fact: ev, agg: count}
  big: {fact: ev, agg: sum, expr: big}
  aov: {expr: "amount / nullif(n, 0)"}
  aov_cents: {expr: "round(amount / nullif(n, 0), 2)"}
  per_100: {expr: "100 * amount / nullif(n, 0)"}
  x: {fact: fl, agg: sum, expr: x}
  med_x: {fact: fl, agg: median, expr: x}
  min_x: {fact: fl, agg: min, expr: x}
  max_y: {fact: nn, agg: max, expr: y}
  min_y: {fact: nn, agg: min, expr: y}
"""
# ev: a DECIMAL(18, 2) amount whose averages are not whole cents; a BIGINT whose sum in 'big' is 1.8 * 10^19 (past 2^63);
# cities whose order differs by bytes and by language (capitals, an accent, an underscore)
DATA = """
CREATE OR REPLACE TABLE dx_users AS SELECT 1 AS user_id, DATE '2026-01-01' AS first_date;
CREATE OR REPLACE TABLE dx_ev (id INTEGER, user_id INTEGER, d DATE, g VARCHAR, city VARCHAR, amount DECIMAL(18,2), big BIGINT);
INSERT INTO dx_ev VALUES
  (1, 1, DATE '2026-01-10', 'third', 'berlin', 1.00, 1), (2, 1, DATE '2026-01-11', 'third', 'Zagreb', 0.50, 1),
  (3, 1, DATE '2026-01-12', 'third', 'Ämmer', 0.50, 1), (4, 1, DATE '2026-01-12', 'seventh', 'amsterdam', 0.10, 1),
  (5, 1, DATE '2026-01-13', 'seventh', '_x', 0.60, 1), (6, 1, DATE '2026-01-14', 'seventh', 'Berlin', 0.05, 1),
  (7, 1, DATE '2026-01-15', 'seventh', 'berlin', 0.00, 1), (8, 1, DATE '2026-01-16', 'big', 'Zagreb', 1.00, 9000000000000000000),
  (9, 1, DATE '2026-01-17', 'big', 'Zagreb', 1.00, 9000000000000000000);
CREATE OR REPLACE TABLE dx_fl (d DATE, g VARCHAR, x DOUBLE);
INSERT INTO dx_fl VALUES (DATE '2026-01-10', 'ninf', '-Infinity'), (DATE '2026-01-10', 'low', '-Infinity'), (DATE '2026-01-10', 'low', 1.0),
  (DATE '2026-01-10', 'high', 1.0), (DATE '2026-01-10', 'high', 'Infinity'), (DATE '2026-01-10', 'plain', 1.0), (DATE '2026-01-10', 'plain', 2.5),
  (DATE '2026-01-10', 'plain', 4.0);
CREATE OR REPLACE TABLE dx_nn (d DATE, g VARCHAR, y DOUBLE);
INSERT INTO dx_nn VALUES (DATE '2026-01-10', 'one', 1.0), (DATE '2026-01-10', 'one', 'NaN'), (DATE '2026-01-10', 'one', 2.0),
  (DATE '2026-01-10', 'all', 'NaN'), (DATE '2026-01-10', 'all', 'NaN'), (DATE '2026-01-10', 'empty', 'NaN'), (DATE '2026-01-10', 'empty', NULL),
  (DATE '2026-01-10', 'none', 1.0), (DATE '2026-01-10', 'none', 3.0), (DATE '2026-01-10', 'inf', 'Infinity'), (DATE '2026-01-10', 'inf', 'NaN');
"""
P = {"period": ["2026-01-01", "2026-12-31"], "as_of": "2026-12-31"}


@pytest.fixture(scope="module")
def edges(con, backend):
    """(backend, engine) over the tables above, copied into the backend under the prefix dx_."""
    con.execute(DATA)
    tables = backend.load(["users", "ev"], prefix="dx_")
    if backend.name != "mssql":         # SQL Server's FLOAT holds no infinity and no NaN
        tables |= backend.load(["fl", "nn"], prefix="dx_")
    return backend, Engine(build(yaml.safe_load(MODEL)), tables or {t: f"dx_{t}" for t in ("users", "ev", "fl", "nn")}, dialect=backend.name)


def same(got: list[tuple], want: list[tuple]) -> None:
    key = lambda r: tuple((v is None, "" if v is None else v) for v in r)
    got, want = sorted(got, key=key), sorted(want, key=key)
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        for a, b in zip(g, w, strict=True):
            if isinstance(b, float) and math.isnan(b):
                assert isinstance(a, float) and math.isnan(a), (g, w)
            elif isinstance(b, (int, float)) and not isinstance(b, bool):
                assert a == pytest.approx(b, rel=1e-12, abs=1e-12), (g, w)
            else:
                assert a == b, (g, w)


def test_a_ratio_of_decimal_sums_keeps_its_digits(edges, con):
    """amount / n of a DECIMAL(18, 2) sum is a DOUBLE in DuckDB (2.00 / 3 = 0.6667): ClickHouse divided a Decimal in its
    own scale, 0.66, in the rows and the total row, and round(..., 2) of it was 0.66, not 0.67."""
    backend, engine = edges
    got = backend.query(engine.compile({"measures": ["amount", "n", "aov", "aov_cents", "per_100"], "by": ["g"], "totals": True,
                                        "filters": {"g": ["third", "seventh"]}, **P}).sql)
    want = con.execute("""SELECT g, CAST(sum(amount) AS DOUBLE), count(*), sum(amount) / count(*), round(sum(amount) / count(*), 2),
                                 100 * sum(amount) / count(*), GROUPING(g) = 1
                          FROM dx_ev WHERE g IN ('third', 'seventh') GROUP BY GROUPING SETS ((g), ())""").fetchall()
    assert ("third", 2.0, 3, pytest.approx(2 / 3), 0.67, pytest.approx(200 / 3), False) in want
    same([tuple(float(v) if isinstance(v, int) and not isinstance(v, bool) else v for v in r) for r in got],
         [tuple(float(v) if isinstance(v, int) and not isinstance(v, bool) else v for v in r) for r in want])


def test_a_bigint_sum_past_two_to_the_63rd_is_exact_or_refused(edges, con):
    """The sum of two BIGINTs of 9 * 10^18 is 1.8 * 10^19, past BIGINT: DuckDB sums a BIGINT as a HUGEINT, PostgreSQL as a
    numeric, Oracle as a NUMBER; ClickHouse summed it in an Int64 and wrapped to -446744073709551616 without a word (now
    as a Decimal(38, 0)). SQL Server and Trino refuse it (arithmetic overflow): a clear error, not a number."""
    backend, engine = edges
    sql = engine.compile({"measures": ["big", "n"], "by": ["g"], "filters": {"g": ["big", "third"]}, **P}).sql
    want = con.execute("SELECT g, sum(big), count(*) FROM dx_ev WHERE g IN ('big', 'third') GROUP BY g").fetchall()
    assert ("big", 18_000_000_000_000_000_000, 2) in want
    if backend.name in ("mssql", "trino"):
        with pytest.raises(Exception, match="(?i)overflow"):
            backend.query(sql)
        return
    same([(g, float(s), n) for g, s, n in backend.query(sql)], [(g, float(s), n) for g, s, n in want])


def test_a_median_of_infinities(edges, con):
    """A median over infinities as DuckDB's: minus infinity alone is minus infinity (Trino's quantile, written by the
    dialect as lo + f * (hi - lo), gave NaN there and between minus infinity and 1). PostgreSQL's and ClickHouse's own
    interpolation gives NaN between minus infinity and 1 (docs/databases.md: infinities)."""
    backend, engine = edges
    if backend.name == "mssql":
        pytest.skip("SQL Server's FLOAT holds no infinity")
    got = backend.query(engine.compile({"measures": ["x", "med_x", "min_x"], "by": ["fg"], **P}).sql)
    want = con.execute("SELECT g, sum(x), quantile_cont(x, 0.5), min(x) FROM dx_fl GROUP BY g").fetchall()
    assert ("ninf", -math.inf, -math.inf, -math.inf) in want and ("low", -math.inf, -math.inf, -math.inf) in want
    if backend.name in ("postgres", "clickhouse"):
        want = [(g, s, math.nan if g == "low" else m, low) for g, s, m, low in want]
    same(got, want)


def test_the_maximum_of_values_with_a_nan_is_nan(edges, con):
    """DuckDB orders a NaN above every number, as PostgreSQL does: the maximum of values with a NaN is NaN (above
    infinity too), and the minimum passes over a NaN unless every value is one. Trino's max passed over a NaN (1 and
    NaN gave 1, owner's decision of 11 Dec 2026: DuckDB's answer on every database)."""
    backend, engine = edges
    if backend.name == "mssql":
        pytest.skip("SQL Server's FLOAT holds no NaN")
    got = backend.query(engine.compile({"measures": ["max_y", "min_y"], "by": ["ng"], **P}).sql)
    want = con.execute("SELECT g, max(y), min(y) FROM dx_nn GROUP BY g").fetchall()
    assert {g: (math.isnan(a), b) for g, a, b in want if g in ("one", "none")} == {"one": (True, 1.0), "none": (False, 1.0)}
    same(got, want)


def test_a_date_dimension_filtered_by_iso_text(edges, con):
    """A dimension declared `type: date` filtered by text, as JSON writes a date: read as dates. Trino refused the text
    compared with a DATE (TYPE_MISMATCH), Oracle read it by the session's date format (ORA-01861)."""
    backend, engine = edges
    for spec, cond in (({"in": ["2026-01-12", "2026-01-16"]}, "d IN ('2026-01-12', '2026-01-16')"),
                       ({"between": ["2026-01-11", "2026-01-14"], "not": ["2026-01-13"]}, "d BETWEEN '2026-01-11' AND '2026-01-14' AND d <> '2026-01-13'"),
                       ({"gt": "2026-01-15"}, "d > '2026-01-15'")):
        got = backend.query(engine.compile({"measures": ["n"], "by": ["g"], "filters": {"day_of": spec}, **P}).sql)
        same(got, con.execute(f"SELECT g, count(*) FROM dx_ev WHERE {cond} GROUP BY g").fetchall())
    got = backend.query(engine.compile({"measures": ["n"], "filters": {"or": [{"day_of": "2026-01-10"}, {"g": "big"}]}, **P}).sql)
    assert got == [(3,)]


def test_a_date_dimension_refuses_text_that_is_no_date():
    engine = Engine(build(yaml.safe_load(MODEL)))
    for bad in ("10.01.2026", "2026-02-30", "2026-01-10 05:00"):
        with pytest.raises(QueryError, match="a date is written YYYY-MM-DD"):
            engine.compile({"measures": ["n"], "filters": {"day_of": [bad]}, **P})
    with pytest.raises(QueryError, match="a date is written YYYY-MM-DD"):
        engine.compile({"measures": ["n"], "filters": {"and": [{"day_of": {"lt": "soon"}}]}, **P})
    assert engine.compile({"measures": ["n"], "filters": {"day_of": [dt.date(2026, 1, 10)]}, **P}).sql     # a date as it is
    raw = yaml.safe_load(MODEL)
    raw["dimensions"]["g"]["type"] = "text"
    with pytest.raises(ModelError, match="type is date"):
        build(raw)
    assert next(d for d in engine.catalog()["dimensions"] if d["name"] == "day_of")["type"] == "date"


def test_text_order_is_the_byte_order_of_the_test_databases(edges, con):
    """sort + limit, between and gt on a text key follow the database's collation: on these test databases (PostgreSQL
    in C.UTF-8, SQL Server's columns in a binary collation, Oracle's NLS_SORT BINARY) the order of bytes, as DuckDB's. A
    database with a linguistic collation ('Berlin' next to 'berlin', 'Ämmer' next to 'amsterdam') fails here: the other
    tests, the differential one too, assume byte order (docs/databases.md: text order)."""
    backend, engine = edges
    for request, cond, order in (({"sort": ["city", "asc"], "limit": 3}, "TRUE", "ORDER BY city LIMIT 3"),
                                 ({"sort": ["city", "desc"], "limit": 2}, "TRUE", "ORDER BY city DESC LIMIT 2"),
                                 ({"filters": {"city": {"between": ["a", "c"]}}}, "city BETWEEN 'a' AND 'c'", ""),
                                 ({"filters": {"city": {"gt": "Z"}}}, "city > 'Z'", "")):
        got = backend.query(engine.compile({"measures": ["n"], "by": ["city"], **request, **P}).sql)
        want = con.execute(f"SELECT city, count(*) FROM dx_ev WHERE {cond} GROUP BY city {order}").fetchall()
        assert [tuple(r) for r in got] == want if order else sorted(got) == sorted(want), (request, got, want)


def test_rows_of_a_cell_whose_value_holds_braces(edges, con):
    """A cell's value went through str.format after it was quoted: 'a{b}c' raised KeyError, '{}' IndexError. Its rows."""
    backend, engine = edges
    con.execute("CREATE OR REPLACE TABLE dx_brace AS SELECT * REPLACE (CASE g WHEN 'third' THEN 'a{b}c' WHEN 'seventh' THEN '{}' ELSE '{0!r:.1}' END AS g) FROM dx_ev")
    tables = backend.load(["brace"], prefix="dx_") or {"brace": "dx_brace"}
    braced = Engine(engine.model, {**engine.tables, "ev": tables["brace"]}, dialect=backend.name)
    for value in ("a{b}c", "{}", "{0!r:.1}"):
        c = compile_rows(braced.model, {"measures": ["amount"], "by": ["g"], **P}, {"g": value}, None, ("city",), 100, braced.tables, braced.dialect)
        want = con.execute("SELECT user_id, d, city, CAST(amount AS DOUBLE) FROM dx_brace WHERE g = ?", [value]).fetchall()
        same([tuple(float(v) if i == 3 else v for i, v in enumerate(r)) for r in backend.query(c.sql)], want)


def test_having_and_filters_refuse_odd_text_with_a_clear_error(engine):
    """A quote in a key of `having` raised FormulaError (not a QueryError); a NUL in a filter's text gave PostgreSQL and
    SQL Server a raw syntax error (PostgreSQL's text holds no NUL; SQL Server's clients end the statement there)."""
    for key in ("rev'enue", 'revenue"', 3):
        with pytest.raises(QueryError, match="having: unknown measure"):
            engine.compile({"measures": ["revenue"], "by": ["country"], "having": {key: {"gt": 1}}, "as_of": "2026-03-01"})
    for request in ({"filters": {"country": ["D\x00E"]}}, {"filters": {"country": {"starts_with": "D\x00"}}}, {"filters": {"and": [{"country": {"not": ["\x00"]}}]}}):
        with pytest.raises(QueryError, match="cannot hold the character NUL"):
            engine.compile({"measures": ["revenue"], "as_of": "2026-03-01", **request})


def test_sql_server_outside_a_utf8_collation_reads_text_beyond_ascii(backend, con):
    """SQL Server as it usually is: the server's default collation (SQL_Latin1_General_CP1_CI_AS), text in NVARCHAR. A
    plain literal is read in the database's code page, so Москва was ??????: the filter returned the row ??????, `not`
    kept Москва, 北京 matched nothing; a text cast to VARCHAR lost its letters too (a values search). Literals beyond ASCII
    are N'...', a cast to text NVARCHAR(MAX)."""
    if backend.name != "mssql":
        pytest.skip("SQL Server only")
    other = backend.other
    name = f"{other.database}_plain"
    admin = other.connect("master")
    admin.cursor().execute(f"IF DB_ID('{name}') IS NOT NULL DROP DATABASE [{name}]")
    admin.cursor().execute(f"CREATE DATABASE [{name}]")         # the server's collation
    db = other.connect(name)
    try:
        cur = db.cursor()
        cur.execute(f"SELECT CAST(DATABASEPROPERTYEX('{name}', 'Collation') AS VARCHAR(100))")
        assert "UTF8" not in cur.fetchall()[0][0]
        cities = ["Москва", "Казань", "München", "??????", "北京", "Łódź", "Lodz", "DE"]
        con.execute("CREATE OR REPLACE TABLE dx_cities AS SELECT * FROM (VALUES " + ", ".join(f"({i}, '{c}')" for i, c in enumerate(cities)) + ") AS t(id, city)")
        cur.execute("CREATE TABLE users (user_id INT, first_date DATE); INSERT INTO users VALUES (1, '2026-01-01')")
        cur.execute("CREATE TABLE ev (id INT, user_id INT, d DATE, city NVARCHAR(100))")
        cur.execute("INSERT INTO ev VALUES " + ", ".join(f"({i}, 1, '2026-01-10', N'{c}')" for i, c in enumerate(cities)))
        raw = yaml.safe_load(MODEL)
        raw["facts"].pop("fl")
        raw["dimensions"].pop("fg")
        raw["measures"] = {"n": {"fact": "ev", "agg": "count"}}
        engine = Engine(build(raw), con=db, dialect="mssql")
        for spec, cond in ((["Москва"], "city = 'Москва'"), (["北京", "Łódź"], "city IN ('北京', 'Łódź')"), ({"not": ["Москва", "??????"]}, "city NOT IN ('Москва', '??????')"),
                           ({"starts_with": "Каз"}, "starts_with(city, 'Каз')"), (["München"], "city = 'München'")):
            got = engine.run({"measures": ["n"], "by": ["city"], "filters": {"city": spec}, **P}).rows
            same(list(got), con.execute(f"SELECT city, count(*) FROM dx_cities WHERE {cond} GROUP BY city").fetchall())
        assert engine.values("city", "моск") == [("Москва", 1)]
    finally:
        db.close()
        admin.cursor().execute(f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [{name}]")
        admin.close()


def test_sql_server_reads_trailing_spaces_as_equal(backend):
    """SQL Server compares text with its trailing spaces cut (ANSI padding), even in a binary collation: 'DE ' and 'DE'
    are one value, one row of a breakdown and both kept by a filter on either. The database's rule (docs/databases.md: text order)."""
    if backend.name != "mssql":
        pytest.skip("SQL Server only")
    cur = backend.other.con.cursor()
    cur.execute("SELECT CASE WHEN CAST('DE ' AS VARCHAR(10)) COLLATE Latin1_General_100_BIN2_UTF8 = 'DE' THEN 1 ELSE 0 END")
    assert cur.fetchall() == [(1,)]
