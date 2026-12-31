"""DuckDB's functions in a model's own SQL on every database (dialect_functions.py): the value DuckDB gives, written here by hand, over the texts that tell the
plausible wrong ones apart: a second match (only the first is replaced without 'g'), a text shorter than the part asked, a part past the last one, '12.5' as a
whole number, an empty text (0 to SQL Server), a text that is no date, a day a shorter month has not, spaces at the end."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import pytest

from maratus import Engine, QueryError, build
from maratus.dialect import dialect

OTHERS = ["postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]
T, D = dt.datetime, dt.date
# expression over the one row of mf_row -> its value
VALUES = {
    # texts
    "regexp_replace(s, 'X', '-')": "a-bXc", "regexp_replace(s, 'X', '-', 'g')": "a-b-c", "regexp_replace(s, '(X)b', '<\\1>', 'g')": "a<X>Xc", "regexp_replace(s, 'Z', '-')": "aXbXc",
    "right(s, 2)": "Xc", "right(s, 9)": "aXbXc", "left(s, 2)": "aX", "split_part(s, 'X', 1)": "a", "split_part(s, 'X', 3)": "c", "length(padded)": 4,
    "lpad(short, 4, '0')": "0007", "lpad(s, 4, '0')": "aXbX", "rpad(short, 4, '0')": "7000", "lpad(short, 4, 'ab')": "aba7",
    # numbers and dates of a text
    "try_cast(half AS INTEGER)": 13, "try_cast(nothing AS INTEGER)": None, "try_cast(s AS DOUBLE)": None, "try_cast(half AS DOUBLE)": 12.5, "try_cast(s AS DATE)": None,
    "try_cast(iso AS DATE)": D(2024, 2, 29), "try_cast(clock AS DATE)": D(2024, 2, 29),
    "CAST(strptime(month6, '%Y%m') AS DATE)": D(2026, 9, 1), "CAST(try_strptime(spaced, '%Y %m %d') AS DATE)": D(2026, 9, 15), "try_strptime(s, '%Y%m%d')": None,
    "CAST(coalesce(try_strptime(spaced, '%Y%m%d'), try_strptime(spaced, '%Y %m %d')) AS DATE)": D(2026, 9, 15),
    "CAST(try_strptime(one, '%Y %m %d') AS DATE)": D(2018, 2, 1), "CAST(strptime(one, '%Y %m %d') AS DATE)": D(2018, 2, 1), "CAST(try_strptime(replace(one, ' ', '-'), '%Y-%m-%d') AS DATE)": D(2018, 2, 1),
    "CAST(try_strptime('2/1/2018', '%m/%d/%Y') AS DATE)": D(2018, 2, 1), "try_strptime(one, '%Y-%m-%d')": None, "try_strptime('2018-2-1 9:05', '%Y-%m-%d %H:%M')": T(2018, 2, 1, 9, 5), "try_strptime('2018 2 01 7', '%Y %m %d')": None,
    "month(try_strptime(july, '%B'))": 7, "month(try_strptime(apr, '%b'))": 4, "month(try_strptime(s, '%B'))": None, "year(strptime(july, '%B'))": 1900,
    "strptime(clock, '%Y-%m-%d %H:%M:%S')": T(2024, 2, 29, 23, 30),
    # dates and times
    "make_date(y, 7, 1)": D(2026, 7, 1), "make_date(y - 2, 2, 29)": D(2024, 2, 29), "make_date(1969, 12, 31)": D(1969, 12, 31),
    "d + to_minutes(n)": T(2024, 1, 31, 1, 30), "d + to_hours(n)": T(2024, 2, 3, 18), "t - to_seconds(n)": T(2024, 2, 29, 23, 28, 30), "TIMESTAMP '2001-01-01' + to_seconds(n)": T(2001, 1, 1, 0, 1, 30),
    "date_sub('month', d, t)": 1, "date_sub('month', d, CAST(t AS DATE))": 1, "date_sub('month', d, DATE '2024-02-28')": 0, "date_sub('month', t, d)": -1,
    "date_sub('year', DATE '2000-03-01', CAST(t AS DATE))": 23, "date_sub('year', DATE '2000-02-29', CAST(t AS DATE))": 24, "date_sub('quarter', d, DATE '2024-07-31')": 2,
    # 90 minutes after midnight in New York is 06:30 in London, 09:30 the next moment in Moscow (UTC+3) three hours on
    "CAST(timezone('Europe/London', timezone('America/New_York', d + to_minutes(n))) AS TIMESTAMP)": T(2024, 1, 31, 6, 30),
    "CAST(timezone('Europe/Moscow', timezone('America/New_York', d + to_minutes(n)) + to_minutes(180)) AS TIMESTAMP)": T(2024, 1, 31, 12, 30)}


@pytest.fixture(scope="module")
def row(con, backend):
    con.execute("""CREATE OR REPLACE TABLE mf_row AS SELECT 'aXbXc' AS s, 'ab  ' AS padded, '7' AS short, '12.5' AS half, '' AS nothing, '2024-02-29' AS iso, '2024-02-29 23:30:00' AS clock,
        '202609' AS month6, '2026 09 15' AS spaced, '2018 2 01' AS one, 'July' AS july, 'APR' AS apr, 2026 AS y, 90 AS n, DATE '2024-01-31' AS d, TIMESTAMP '2024-02-29 23:30:00' AS t""")
    backend.load(["mf_row"])
    yield
    con.execute("DROP TABLE mf_row")


def _plain(v: object) -> object:
    v = float(v) if isinstance(v, Decimal | float) else v
    return v.replace(tzinfo=None) if isinstance(v, dt.datetime) else dt.datetime(v.year, v.month, v.day) if isinstance(v, dt.date) else v


def _spoken(backend):
    """The dialect as an engine takes it on this server: PostgreSQL by its version."""
    return dialect(backend.name).of_version(str(backend.other.con.info.server_version // 10_000)) if backend.name == "postgres" else dialect(backend.name)


def test_a_function_gives_duckdbs_value(row, backend):
    wrong = []
    for said, value in VALUES.items():
        try:
            got = backend.query(_spoken(backend).finish(f"SELECT {said} AS v FROM mf_row"))[0][0]
        except Exception as e:      # noqa: BLE001 — whatever the database's client raises: every one is named
            if backend.name == "mssql" and SINCE_2025 in str(e):
                continue
            wrong.append(f"{said}: {str(e)[:300]}")
            continue
        if _plain(got) != _plain(value):
            wrong.append(f"{said}: {got!r}, not {value!r}")
    assert not wrong, "\n".join([f"{len(wrong)} of {len(VALUES)} wrong", *wrong])


# ---- every function people write, over rows that tell a plausible wrong value apart ------------------------------------

TEXTS = [("aXbXc", "X", " x "), ("Äpfel", "ä", "--a--"), ("", "a", ""), (None, "a", None), ("a", None, "b"), ("100%_ok", "%", "ab  "), ("abc", "c", "-"), ("ABC", "abc", "a b")]
NUMBERS = [(7, 2, 2.5, 2.0, "2.50"), (-7, 2, -2.5, 2.0, "-2.50"), (7, -2, 0.5, -0.3, "0.05"), (-7, -2, -1.5, -2.0, "-0.05"), (0, 5, 0.0, 1.5, "0.00"), (6, 3, 1234567.891, 10.0, "99.99"),
           (None, 1, None, 1.0, None), (1, None, 1.0, None, "1.00"), (40000, 40000, 100.0, 8.0, "100.00")]
CASTS = ["12.5", "-2.5", "7", " 7 ", "007", "1e3", "", None, "abc", "99999999999", "2024-02-29", "2024-02-30", "2024-02-29 23:30:00", "true", "1,000", "+5", "-0"]
TIMES = [("2024-01-31", "2024-02-29 23:30:05"), ("2024-02-29", "2024-02-29 00:00:00"), ("1969-12-31", "1969-07-20 20:17:40"), ("2026-12-31", "2027-01-01 12:00:00"), (None, None)]
OF_TEXTS = [
    "substr(s, 1, 2)", "substr(s, 2)", "substr(s, 0)", "substr(s, 0, 3)", "substr(s, -2)", "substr(s, -2, 1)", "substr(s, -9, 3)", "substring(s, 2, 3)", "substr(s, 9)", "left(s, 2)", "left(s, 0)", "left(s, 9)",
    "right(s, 2)", "right(s, 0)", "right(s, 9)", "strpos(s, 'X')", "instr(s, 'X')", "position('X' IN s)", "strpos(s, p)", "split_part(s, 'X', 1)", "split_part(s, 'X', 2)", "split_part(s, 'X', 9)",
    "regexp_matches(s, 'x')", "regexp_matches(s, 'x', 'i')", "regexp_matches(s, '^a.*c$')", "regexp_extract(s, 'X(.)', 1)", "regexp_extract(s, '[a-z]+')", "regexp_replace(s, '[a-z]', '-')",
    "regexp_replace(s, '[a-z]', '-', 'g')", "regexp_replace(s, 'x', '-', 'gi')", "regexp_replace(s, '(X)b', '<\\1>')", "replace(s, 'X', '')", "replace(s, 'X', '--')", "trim(q)", "ltrim(q)", "rtrim(q)",
    "trim(q, '-')", "ltrim(q, '-')", "rtrim(q, '-')", "lpad(s, 4, '0')", "rpad(s, 4, '*')", "lpad(s, 7, 'ab')", "upper(s)", "lower(s)", "length(s)", "length(q)", "s || p", "s || '-' || p", "concat(s, p)",
    "concat(s, '-', p)", "concat_ws('-', s, p)", "s LIKE '%X%'", "s LIKE 'a%'", "s LIKE '100!%%' ESCAPE '!'", "s LIKE '%!_ok' ESCAPE '!'", "s ILIKE 'ab%'", "s NOT LIKE 'a%'", "contains(s, 'X')", "contains(s, '%')",
    "starts_with(s, 'a')", "starts_with(s, '1')", "ends_with(s, 'c')", "reverse(s)", "repeat(s, 2)", "coalesce(s, 'none')", "nullif(s, 'a')", "nullif(s, '')", "s = ''", "s IS NULL", "s = 'abc'", "greatest(s, 'b')", "least(s, p)",
    "CASE WHEN s LIKE 'a%' THEN 'starts' END", "CASE s WHEN 'a' THEN 1 WHEN 'abc' THEN 2 END", "s IN ('a', 'abc')", "s NOT IN ('a', 'abc')", "coalesce(length(s), 0)",
    "coalesce(s, '') <> 'abc'", "coalesce(s, '') = coalesce(p, '')", "lower(coalesce(s, '')) LIKE '%b%'", "NOT (lower(coalesce(s, '')) LIKE '%b%')", "s <> ''", "s IN ('', 'abc')", "coalesce(s, '') NOT IN ('abc')",
    "coalesce(s, '') = ''"]
OF_NUMBERS = [
    "round(x)", "round(x, 1)", "round(x, -2)", "round(m, 1)", "round(m)", "trunc(x)", "trunc(m)", "floor(x)", "ceil(x)", "ceiling(m)", "floor(m)", "a % b", "mod(a, b)", "x % y", "a // b", "a / b", "a / 2", "x / y", "m / 3", "m * m",
    "a * 1.5", "a * b", "-a // 2", "a + m", "a - b", "abs(a)", "abs(x)", "sign(x)", "sign(a)", "power(x, 2)", "pow(2, a % 10)", "x ** 2", "sqrt(abs(x))", "exp(y / 10)", "ln(abs(x) + 1)", "log(abs(x) + 1)", "log10(abs(x) + 1)", "log2(abs(x) + 1)",
    "greatest(a, b)", "least(a, b)", "greatest(x, y, 0)", "least(a, 3)", "nullif(a, 0)", "a / nullif(b - 2, 0)", "coalesce(a, b, 0)", "coalesce(x, 0)", "CASE WHEN a > 0 THEN 1.0 ELSE 0 END", "CASE WHEN a > 0 THEN a END",
    "CAST(m AS INTEGER)", "CAST(a AS DOUBLE) / 4", "a::DOUBLE", "CAST(a AS VARCHAR)", "CAST(m AS VARCHAR)", "CAST(a > 0 AS INTEGER)", "CAST(x AS DECIMAL(18, 1))", "a BETWEEN 0 AND 6", "a > b",
    "a & 3", "CAST(a AS VARCHAR) || '/' || CAST(b AS VARCHAR)", "concat(a, '/', b)", "a || '/' || b", "a = 7 AND b IS NULL", "a > 0 OR b IS NULL", "a IS DISTINCT FROM b", "isnan(x)", "CAST(round(x) AS INTEGER)", "try_cast(m AS INTEGER)"]
# not here, by docs/databases.md: a double exactly between two whole numbers cast to an integer (to the even one in DuckDB), `//` of doubles (in DuckDB 2 their
# quotient whole), a time or a double cast to a text (each database's own way of writing them)
OF_CASTS = [f"try_cast(c AS {t})" for t in ("INTEGER", "BIGINT", "DOUBLE", "DATE", "TIMESTAMP", "DECIMAL(18, 2)", "BOOLEAN")] + ["coalesce(try_cast(c AS INTEGER), -1)", "try_cast(trim(c) AS INTEGER)"]
OF_TIMES = [
    "d + 1", "d - 1", "DATE '2026-01-01' - 7", "d - DATE '2024-01-01'", "CAST(t AS DATE) - d", "d + INTERVAL 1 MONTH", "d - INTERVAL 1 MONTH", "d + INTERVAL 1 DAY", "d + INTERVAL 36 HOUR", "d + INTERVAL 1 YEAR", "t + INTERVAL 1 MONTH", "t + INTERVAL 90 MINUTE",
    "t - INTERVAL 5 SECOND", "t + INTERVAL '2 days'", "d + to_days(2)", "d + to_months(1)", "d + to_hours(36)", "t + to_seconds(90)", "CAST(t AS DATE)", "CAST(d AS TIMESTAMP)", "CAST(substr(CAST(d AS VARCHAR), 1, 8) || '01' AS DATE)", "CAST(strftime(d, '%Y-%m-%d') || ' 10:20:30' AS TIMESTAMP)",
    "concat(try_cast(substr(CAST(d AS VARCHAR), 1, 10) AS DATE), '')",
    "concat(t, '|', d) = concat(t, '|', d)", "d = CAST(t AS DATE)", "t > d", "d <= t",
    "greatest(d, DATE '2024-02-01')", "coalesce(d, DATE '2024-02-01')", "make_date(year(d), month(d), 1)", "make_timestamp(2024, 2, 29, 23, 30, 5.0)", "strftime(t, '%Y-%m')", "strftime(d, '%d.%m.%Y')", "strftime(t, '%H:%M:%S')",
    "strftime(d, '%Y%m%d')", "strftime(d, '%B')", "strftime(d, '%b')", "strftime(d, '%A')", "strftime(d, '%a')", "strftime(d, '%j')", "strftime(d, '%y')", "strftime(d, '%-d/%-m')", "strftime(t, '%I %p')", "CAST(d AS VARCHAR)", "d::VARCHAR",
    "strptime(CAST(d AS VARCHAR), '%Y-%m-%d')", "strptime(strftime(t, '%d/%m/%Y %H:%M'), '%d/%m/%Y %H:%M')", "d BETWEEN DATE '2024-01-31' AND DATE '2024-02-29'", "CASE WHEN d > DATE '2024-02-01' THEN d END"]
# the type of a column is not known when a request is compiled: a day plus a bare number or an interval of hours stops the statement here
# (docs/databases.md: write to_days, to_hours)
OTHERWISE = {*((name, said) for name in ("trino", "mssql") for said in ("d + 1", "d - 1", "d + INTERVAL 36 HOUR")),
             *(("mssql", said) for said in ("CAST(t AS DATE) - d", "x % y")), ("postgres", "x % y"), ("pg_duckdb", "x % y"),
             *(("pg_duckdb", f"try_cast(c AS {t})") for t in ("DATE", "TIMESTAMP"))}       # a text of the right form that is no day: 30 February
SINCE_2025 = "is not a recognized built-in function name"       # SQL Server has regular expressions since 2025: an error before
# by docs/databases.md: Oracle keeps '' as NULL, so a text that is '' in DuckDB is no text there, and `||` passes over a NULL; a decimal cast to a text loses its last zeros (on ClickHouse too)
LAST_ZEROS = {"CAST(m AS VARCHAR)"}
TABLES = {"mf_texts": OF_TEXTS, "mf_numbers": OF_NUMBERS, "mf_casts": OF_CASTS, "mf_times": OF_TIMES}


@pytest.fixture(scope="module")
def tables(con, backend):
    def lit(v: object) -> str:
        return "NULL" if v is None else "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(v)

    def make(name: str, columns: str, rows: list[tuple[object, ...]]) -> None:
        values = ", ".join(f"({i}, {', '.join(map(lit, r))})" for i, r in enumerate(rows))
        con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT n, {columns} FROM (VALUES {values}) v(n, c1, c2, c3, c4, c5)".replace(
            ", c1, c2, c3, c4, c5)", "".join(f", c{k + 1}" for k in range(len(rows[0]))) + ")"))
    make("mf_texts", "CAST(c1 AS VARCHAR) AS s, CAST(c2 AS VARCHAR) AS p, CAST(c3 AS VARCHAR) AS q", TEXTS)
    make("mf_numbers", "CAST(c1 AS INTEGER) AS a, CAST(c2 AS INTEGER) AS b, CAST(c3 AS DOUBLE) AS x, CAST(c4 AS DOUBLE) AS y, CAST(c5 AS DECIMAL(18, 2)) AS m", NUMBERS)
    make("mf_casts", "CAST(c1 AS VARCHAR) AS c", [(c,) for c in CASTS])
    make("mf_times", "CAST(c1 AS DATE) AS d, CAST(c2 AS TIMESTAMP) AS t", TIMES)
    backend.load(list(TABLES))
    yield
    for name in TABLES:
        con.execute(f"DROP TABLE {name}")


@pytest.mark.parametrize("table", TABLES)
def test_every_function_gives_duckdbs_value_or_is_refused(tables, con, backend, table):
    """What a database gives is DuckDB's value on every row, or the expression is refused by name when it is compiled."""
    wrong, refused = [], []
    for said in TABLES[table]:
        if backend.name in ("oracle", "clickhouse") and said in LAST_ZEROS:
            continue
        if (backend.name, said) in OTHERWISE:
            with pytest.raises(Exception):      # noqa: B017 — an error of the client's own, never another value
                backend.query(dialect(backend.name).finish(f"SELECT {said} AS v FROM {table}"))
            continue
        want = con.execute(f"SELECT {said}, n FROM {table} ORDER BY n").fetchall()
        try:
            sql = _spoken(backend).finish(f"SELECT {said} AS v, n FROM {table} ORDER BY n")
        except QueryError:
            refused.append(said)
            continue
        try:
            got = backend.query(sql)
        except Exception as e:      # noqa: BLE001 — whatever the database's client raises
            if not (backend.name == "mssql" and SINCE_2025 in str(e) and "regexp" in said):
                wrong.append(f"{said}: {str(e)[:220]}")
            continue
        odd = [f"row {n}: {a!r}, not {b!r}" for (a, n), (b, _) in zip(got, want, strict=True) if not _same(a, None if backend.name == "oracle" and b == "" else b) and not (backend.name == "oracle" and _of_no_text(table, said, n))]
        if odd:
            wrong.append(f"{said}: {'; '.join(odd[:3])}")
    assert not wrong, "\n".join([f"{len(wrong)} of {len(TABLES[table])} wrong, {len(refused)} refused {refused}", *wrong])


def _of_no_text(table: str, said: str, n: int) -> bool:
    if table == "mf_texts":
        return "" in TEXTS[n] or said in ("s = ''", "s <> ''", "s IN ('', 'abc')") and None in TEXTS[n]
    return table == "mf_casts" and CASTS[n] == ""


def _same(a: object, b: object) -> bool:
    a, b = _plain(a), _plain(b)
    if isinstance(a, bool | int | float) and isinstance(b, bool | int | float):
        return float(a) == pytest.approx(float(b), rel=1e-12, abs=1e-12, nan_ok=True)
    return a == b


@pytest.mark.parametrize("name", ["mssql", "trino", "oracle"])
def test_a_format_with_no_translation_is_refused_by_name(name):
    with pytest.raises(QueryError, match="by a written format of %Y, %m, %d"):
        dialect(name).finish("SELECT try_strptime(x, '%A %d') FROM r")
    with pytest.raises(QueryError, match="by a written format"):
        dialect(name).finish("SELECT try_strptime(x, f) FROM r")
    # SQL Server's CONVERT has no number for a month's name beside a year: `STR_TO_TIME`, which it does not have, came out
    for form in ("%b %Y", "%d %B %Y"):
        if name == "mssql":
            with pytest.raises(QueryError, match=re.escape(f"(x, '{form}') in the model's SQL is not translated from DuckDB's to mssql")):
                dialect(name).finish(f"SELECT strptime(x, '{form}') FROM r")
        else:
            assert "STR_TO_TIME" not in dialect(name).finish(f"SELECT strptime(x, '{form}') FROM r")
    assert "STR_TO_TIME" not in "".join(dialect("mssql").finish(f"SELECT strptime(x, '{form}') FROM r") for form in ("%Y%m", "%d.%m.%Y", "%m/%d/%Y %H:%M", "%B", "%Y%m%d"))


@pytest.mark.parametrize("name", OTHERS)
def test_no_function_of_duckdbs_alone_goes_through(name):
    alone = ["to_minutes", "to_seconds", "to_hours", "date_from_parts", "date_sub", *(("try_strptime", "split_part") if name != "pg_duckdb" else ())]
    for said in VALUES:
        sql = dialect(name).finish(f"SELECT {said} AS v FROM mf_row").lower()
        assert not [f for f in alone if f"{f}(" in sql and not (f == "split_part" and name in ("postgres", "trino"))], (said, sql)


def test_a_statement_sql_server_has_no_plan_for_runs_without_its_hints():
    """Error 8622: the hints are taken out of the joins, not out of a text, and any other error stands."""
    sql = "SELECT 'LEFT HASH JOIN' AS s FROM a AS a LEFT HASH JOIN b AS b ON a.k = b.k INNER HASH JOIN c AS c ON c.k = a.k"
    d = dialect("mssql")
    assert d.unhinted(sql, Exception("(8622, b'Query processor could not produce a query plan')")) == (
        "SELECT 'LEFT HASH JOIN' AS s FROM a AS a LEFT JOIN b AS b ON a.k = b.k INNER JOIN c AS c ON c.k = a.k")
    assert d.unhinted(sql, Exception("(156, b'Incorrect syntax')")) is None and dialect("oracle").unhinted(sql, Exception("8622")) is None


def test_a_distinct_count_of_a_subquery_keeps_its_distinct():
    sql = dialect("mssql").finish("SELECT count(DISTINCT (SELECT o.x FROM o WHERE o.k = t.k LIMIT 1)) AS n FROM t AS t")
    assert "COUNT_BIG(DISTINCT t.__sq0)" in sql and ", DISTINCT" not in sql


def test_a_name_both_sides_of_a_join_have_is_one_name_on_clickhouse():
    """`t.*` beside a joined subquery with a column of the same name shows it as `t.k` there, and the statement around found no `k`."""
    sql = dialect("clickhouse").finish("SELECT max(q.k) AS m FROM (SELECT t.*, f.v AS v FROM t AS t LEFT JOIN (SELECT o.k AS k, count(*) AS v FROM o AS o GROUP BY o.k) AS f ON f.k = t.k) AS q")
    assert "SELECT o.k AS __f_k" in sql and "f.__f_v AS v" in sql and "ON f.__f_k = t.k" in sql


def test_a_table_named_as_a_measure_is_told_apart_on_clickhouse():
    """A measure `views` of the table `views`: the alias of the table was read as the column of the answer, in a subquery of a CTE ("Correlated subqueries ...")."""
    sql = dialect("clickhouse").finish("WITH f AS (SELECT views.k AS k FROM (SELECT views.* FROM views AS views) AS views) SELECT count(*) AS views FROM f AS f")
    assert "AS views)" not in sql and "FROM views AS views__" in sql and "COUNT(*) AS views" in sql


def test_empty_texts_and_times_in_keys_are_written_for_oracle():
    """'' is NULL there: a condition with it held for no row, and a time in a key lost its hours to the session's format."""
    def said(x: str) -> str:
        return dialect("oracle").finish(f"SELECT {x} AS v FROM t")
    assert "NOT x IS NULL" in said("x <> ''") and "COALESCE(x, CHR(1)) <> 'done'" in said("coalesce(x, '') <> 'done'")
    assert "JSON_ARRAY(at RETURNING" in said("concat(who, at)") and "who IS NULL OR at IS NULL" not in said("concat(who, at)")
    assert said("who || at").count("IS NULL") == 2


def test_the_start_of_a_day_is_on_the_clock_of_the_column_beside_it_on_clickhouse():
    """date_trunc('day', t) = t of a state's end: the start is on the clock the column shows, so the column beside it is too (12 days of tickets too many in January, on
    a server outside UTC)."""
    sql = dialect("clickhouse").finish("SELECT date_trunc('day', r.t) = r.t AS whole, sum(r.n) AS n FROM r AS r GROUP BY 1")
    clock = "addSeconds(toTimeZone(toDateTime64(r.t, 6), 'UTC'), timeZoneOffset(toDateTime64(r.t, 6)))"
    assert f"dateTrunc('DAY', {clock}) = {clock}" in sql
    assert "'Variant(Int64, UInt64)', 'Nullable(Int64)'" in sql         # a UInt64 beside its negative, summed


def test_a_state_that_ends_at_a_midnight_is_not_held_that_day(con, backend):
    """Tickets by the days they were open, counted by hand. A: 5 January 10:00 to the 7th 00:00, two days (the 5th and the 6th). B: the 10th 09:00 to 17:00, one. C: the 30th
    to 2 February 00:00, two in January and one in February. D: from 27 February, open still: the 27th and the 28th. January 5, February 3; with the day of the midnight
    held too 6 and 4, as on ClickHouse over a DateTime in the zone of a server outside UTC (25 Dec 2026)."""
    con.execute("""CREATE OR REPLACE TABLE mf_tickets AS SELECT id, CAST(a AS TIMESTAMP) AS opened, CAST(b AS TIMESTAMP) AS closed FROM (VALUES
        (1, '2026-01-05 10:00:00', '2026-01-07 00:00:00'), (2, '2026-01-10 09:00:00', '2026-01-10 17:00:00'), (3, '2026-01-30 12:00:00', '2026-02-02 00:00:00'),
        (4, '2026-02-27 08:00:00', NULL)) v(id, a, b)""")
    backend.load(["mf_tickets"])
    if backend.name == "clickhouse":        # as people make them there: a DateTime without a zone is in the server's
        do = backend.other.client.command
        do("CREATE OR REPLACE TABLE mf_tickets2 ENGINE = MergeTree ORDER BY id AS SELECT id, CAST(toString(toDateTime(opened, 'UTC')) AS DateTime) AS opened, "
           "CAST(toString(toDateTime(closed, 'UTC')) AS Nullable(DateTime)) AS closed FROM mf_tickets")
        do("EXCHANGE TABLES mf_tickets AND mf_tickets2")
        do("DROP TABLE mf_tickets2")
    model = build({"facts": {"tickets": {"table": "mf_tickets", "from": "opened", "to": "closed"}}, "measures": {"days_open": {"fact": "tickets", "agg": "count", "read": "each_day"}}})
    try:
        sql = Engine(model, dialect=backend.name).compile({"measures": ["days_open"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-02-28"}).sql
        assert [(str(m)[:7], int(n)) for m, n in backend.query(sql)] == [("2026-01", 5), ("2026-02", 3)]
    finally:
        con.execute("DROP TABLE mf_tickets")
