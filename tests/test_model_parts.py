"""Parts of dates in a model's SQL, which is DuckDB's: every unit in every way of writing it gives DuckDB's value on every database, or is refused by
name (docs/design/date-parts.md, "In a model's own SQL"). DuckDB itself is the reference, asked on the same rows. The rows tell the plausible wrong
values apart: the ISO week and year against the calendar's (29 December 2025, 1 January 2027), a week from Sunday against one from Monday, a whole
second against one with its fraction, a time before 1970, a day in a leap year, a night the clocks move (a time without a zone has no such night)."""
from __future__ import annotations

import datetime as dt
import re

import pytest
import sqlglot
import yaml
from conftest import MODEL

from maratus import Engine, QueryError, build
from maratus.dialect import dialect
from maratus.dialect_parts import ALIASES, PARTS_OF_PARTS, UNITS

OTHERS = ["postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]
ROWS = [("2025-12-29 13:45:07.123456", "2027-01-01 00:00:00"), ("2027-01-01 00:00:00", "2025-12-29 13:45:07.123456"),
        ("2025-12-28 23:59:59.999999", "2025-12-29 00:00:00"),                      # Sunday, Monday: a day, no week
        ("2024-02-29 08:05:09.000001", "2024-01-31 09:00:00"), ("2023-12-31 23:00:00", "2024-01-27 22:59:59.5"),      # 27 days are 3 weeks, not 4
        ("1960-01-05 01:02:03.4995", "1970-01-01 00:00:00.0005"), ("2026-03-28 12:00:00", "2026-03-29 12:00:00"),
        ("2000-12-31 10:00:00", "2001-01-01 09:59:59.9995"), ("2026-10-25 00:30:00", "2026-10-25 03:30:00"), (None, "2026-01-01 00:00:00")]
FUNCTIONS = {"year": ["year"], "quarter": ["quarter"], "month": ["month"], "week": ["week", "weekofyear"], "day": ["day", "dayofmonth"], "hour": ["hour"],
             "minute": ["minute"], "second": ["second"], "millisecond": ["millisecond"], "microsecond": ["microsecond"], "decade": ["decade"],
             "century": ["century"], "millennium": ["millennium"], "dow": ["dayofweek", "weekday"], "isodow": ["isodow"], "doy": ["dayofyear"],
             "isoyear": ["isoyear"], "yearweek": ["yearweek"], "epoch": ["epoch"], "julian": ["julian"]}
ALONE = ["nanosecond", "epoch_us", "epoch_ns", "dayname", "monthname", "last_day"]                       # no name of date_part
STEPS = sorted(UNITS)
SHORT = ["hour", "minute", "second", "millisecond", "microsecond"]


@pytest.fixture(scope="module")
def times(con, backend):
    """mp_times: a day, a time and an instant, each beside another; instants are read by the clock of a session, so only what no clock changes is asked."""
    values = ", ".join("(" + ", ".join([str(i), *("NULL" if v is None else f"TIMESTAMP '{v}'" for v in r)]) + ")" for i, r in enumerate(ROWS))
    con.execute(f"""CREATE OR REPLACE TABLE mp_times AS SELECT n, CAST(a AS DATE) AS d, CAST(b AS DATE) AS d2, a AS t, b AS t2,
                    timezone('UTC', a) AS z, timezone('UTC', b) AS z2, CAST(epoch_us(a) // 1000 AS BIGINT) AS ms FROM (VALUES {values}) v(n, a, b)""")
    backend.load(["mp_times"])
    yield
    con.execute("DROP TABLE mp_times")


def _plain(v: object) -> object:
    if isinstance(v, dt.datetime):          # PostgreSQL truncates a day to an instant, shown in the session's zone; Trino, Oracle to a day
        return v.replace(tzinfo=None)
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    return pytest.approx(float(v), rel=1e-15, abs=1e-9) if isinstance(v, float) and not v.is_integer() else v


def _same(con, backend, exprs: list[str]) -> None:
    def ask(some: list[str], run) -> list[tuple]:
        return run(f"SELECT {', '.join(f'{e} AS c{i}' for i, e in enumerate(some))}, n FROM mp_times ORDER BY n")

    def there(some: list[str]) -> list[tuple]:
        return ask(some, lambda sql: backend.query(dialect(backend.name).finish(sql)))
    want = ask(exprs, lambda sql: con.execute(sql).fetchall())
    wrong: list[str] = []
    try:
        got = there(exprs)
    except Exception:                       # noqa: BLE001 — whatever the database's client raises: one of them stops the statement: each alone, to name it
        got = []
        for e in exprs:
            try:
                there([e])
            except Exception as x:          # noqa: BLE001
                wrong.append(f"{e}: {str(x)[:200]}")
    for i, e in enumerate(exprs if got else []):
        wrong += [f"{e} of row {ROWS[r]}: {got[r][i]!r}, DuckDB {want[r][i]!r}" for r in range(len(want)) if _plain(got[r][i]) != _plain(want[r][i])][:2]
    assert not wrong, "\n".join([f"{len(wrong)} wrong", *wrong[:40]])


@pytest.mark.parametrize("column", ["d", "t", "CAST(t AS TIMESTAMP)"])
def test_every_part_in_every_way(times, con, backend, column):
    ways = [w for u in STEPS for w in (f"date_part('{u}', {column})", f"extract({u} FROM {column})", *(f"{f}({column})" for f in FUNCTIONS[u]))]
    _same(con, backend, [*ways, *(f"{f}({column})" for f in ALONE), f"datepart('WEEK', {column})"])


def test_every_other_name_of_a_part(times, con, backend):
    _same(con, backend, [f"date_part('{a}', t)" for a in ALIASES])


def test_the_seconds_of_an_instant(times, con, backend):
    """An instant's seconds since 1970 are the same on every clock; the day it is on is not, and is not asked. Nor what DuckDB counts of two instants by
    the session's calendar (`z - z2`, date_diff by hours: 2 of the 3 hours around the hour that comes twice)."""
    _same(con, backend, [f"{f}(z)" for f in ("epoch", "epoch_us", "epoch_ns")] + ["date_part('epoch', z)", "epoch_ms(CAST(z AS TIMESTAMPTZ))"]
          + [f"date_diff('{u}', z, z2)" for u in SHORT[1:]] + [f"date_sub('{u}', z, z2)" for u in SHORT])


@pytest.mark.parametrize("column", ["d", "t"])
def test_every_start_of_a_period(times, con, backend, column):
    units = [*STEPS, "weeks", "mon", "hrs"]
    _same(con, backend, [f"date_trunc('{u}', {column})" for u in units] + [f"datetrunc('week', {column})", f"epoch(date_trunc('month', {column}))",
                                                                           f"hour(date_trunc('hour', {column}))"])


@pytest.mark.parametrize(("a", "b"), [("d", "d2"), ("t", "t2"), ("d", "t2")])
def test_every_difference(times, con, backend, a, b):
    """date_diff counts the starts between (weeks: whole ones of days), date_sub the whole units that passed."""
    _same(con, backend, [f"date_diff('{u}', {a}, {b})" for u in (*STEPS, "mins", "weeks")] + [f"datediff('week', {b}, {a})"]
          + [f"{f}('{u}', {a}, {b})" for f in ("date_sub", "datesub") for u in (*SHORT, "day", "week", "secs")])


def test_the_parts_of_a_length_of_time(times, con, backend):
    """t - t2 is a length of time in DuckDB, whose hours are those beside its days."""
    _same(con, backend, [w for u in (*SHORT, "epoch") for w in (f"{u}(t - t2)" if u != "epoch" else "epoch((t - t2))", f"extract({u} FROM t2 - t)")])


def test_epoch_ms_of_a_number_and_of_a_time(times, con, backend):
    _same(con, backend, ["epoch_ms(CAST(ms AS BIGINT))", "epoch_ms(CAST(t AS TIMESTAMP))", "epoch_ms(CAST(d AS DATE))", "epoch_ms(ms * 1)"])


def test_whole_months(times, con, backend):
    """date_sub by months and longer: whole ones that passed, by the clock too, from the earlier of the two, whose day a shorter month cuts (31 January to 29
    February is a month)."""
    _same(con, backend, [f"date_sub('{u}', {x}, {y})" for u in ("month", "quarter", "year", "decade") for a, b in (("t", "t2"), ("d", "d2")) for x, y in ((a, b), (b, a))])


# the functions of each database the texts may use, from its documentation: a name that is not here went through as DuckDB's
KNOWN = {
    "postgres": "date_part date_trunc extract floor trunc div to_char age cast round power", "pg_duckdb": "date_part date_trunc extract floor trunc epoch_ms epoch_us strftime age cast round",
    "clickhouse": """DateTime64 toDateTime64 toTimeZone addSeconds timeZoneOffset toUnixTimestamp64Micro toFloat64 positiveModulo extract cast nullable toHour toMinute toSecond toISOWeek
        toISOYear toQuarter toDayOfWeek toDayOfYear toDayOfMonth dateTrunc dateDiff date_diff dateName toDate32 addDays addMonths sign floor abs position toTypeName
        toIntervalYear toIntervalMonth toIntervalWeek fromUnixTimestamp64Milli""",
    "mssql": "datepart datediff datediff_big dateadd datetrunc year choose eomonth cast sign floor abs option round numeric",
    "trino": """extract week year_of_week day_of_week day_of_year hour minute second millisecond substr cast to_unixtime if typeof with_timezone round element_at month
        last_day_of_month date_trunc date_diff coalesce truncate from_unixtime timestamp floor""",
    "oracle": "extract trunc to_char to_number to_date to_timestamp cast mod round floor add_months numtodsinterval last_day number greatest least"}


@pytest.mark.parametrize("name", OTHERS)
def test_nothing_goes_through_unknown(name):
    """Compiled only, so that a database that is not up is asked too: each function in the statement is one the database has."""
    for x in ("x", "CAST(x AS TIMESTAMP)", "CAST(x AS DATE)"):
        written = [f"date_part('{u}', {x})" for u in (*UNITS, *ALIASES)] + [f"extract({u} FROM {x})" for u in UNITS] + [f"date_trunc('{u}', {x})" for u in UNITS]
        written += [f"{f}({x})" for f in (*ALONE, *(f for fs in FUNCTIONS.values() for f in fs))] + [f"date_diff('{u}', {x}, y)" for u in UNITS]
        written += [f"date_sub('{u}', {x}, y)" for u in (*SHORT, "day", "week", "month", "year")] + [f"epoch({x} - y)", f"hour({x} - y)", "epoch_ms(CAST(x AS BIGINT))"]
        for w in written:
            sql = re.sub(r"'[^']*'", "''", dialect(name).finish(f"SELECT {w} AS v FROM r"))
            unknown = {f.lower() for f in re.findall(r"([A-Za-z_]\w*)\(", sql)} - {f.lower() for f in KNOWN[name].split()}
            assert not unknown, (w, sql)


@pytest.mark.parametrize("name", OTHERS)
@pytest.mark.parametrize(("written", "words"), [
    ("date_part(['year', 'month'], x)", "written out, one in a call"), ("date_part(u, x)", "written out, one in a call"), ("era(x)", "every year since 1"),
    ("extract(timezone_hour FROM x)", "`zoned`"), ("date_part('fortnight', x)", "no part of a date called 'fortnight'"), ("date_trunc('era', x)", "every year since 1"),
    ("date_sub('isoyear', x, y)", "count them in years"), ("epoch_ms(x)", r"epoch_ms\(CAST\(x AS TIMESTAMP\)\) for a time")])
def test_what_is_not_written_is_refused_by_name(name, written, words):
    with pytest.raises(QueryError, match=words) as e:
        dialect(name).finish(f"SELECT {written} FROM r")
    assert str(e.value).lower().startswith(written[:written.index("(") + 1])


def test_duckdbs_own_sql_stays():
    for w in ("date_part('hrs', x)", "epoch_ms(x)", "date_sub('month', x, y)", "extract('week' FROM x)"):
        assert dialect("duckdb").finish(f"SELECT {w}") == f"SELECT {w}"


def test_the_names_are_duckdbs(con):
    """Every other name in the table is one DuckDB knows, of the same unit; what follows from other parts is DuckDB's number too."""
    at = "TIMESTAMP '2031-10-26 13:45:07.123456'"
    for other, unit in ALIASES.items():
        assert con.execute(f"SELECT date_part('{other}', {at}), date_trunc('{other}', {at})").fetchone() == \
               con.execute(f"SELECT date_part('{unit}', {at}), date_trunc('{unit}', {at})").fetchone(), other
    for part, text in PARTS_OF_PARTS.items():
        name = FUNCTIONS.get(part, [part])[0]
        for t in ("1960-01-05 01:02:03.4995", "2000-12-31 23:59:59.999999", "2027-01-01 00:00:00"):
            assert con.execute(f"SELECT {name}(x) = {text.replace('{x}', 'x')} FROM (SELECT TIMESTAMP '{t}' AS x)").fetchone() == (True,), (part, t)


def test_a_models_parts_are_translated_in_its_statement(backend, con):
    """In a model: a dimension by the ISO week, a condition on the minute, a measure of the seconds between; and a part no database has, refused at compiling."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"] |= {"iso_week": {"table": "events", "expr": "extract(isoyear FROM event_time) * 100 + date_part('week', event_time)"},
                          "era_of": {"table": "events", "expr": "era(event_time)"}}
    raw["measures"]["early"] = {"fact": "events", "agg": "count", "where": "date_part('minute', event_time) < 30 AND datepart('isodow', event_time) > 5"}
    engine = Engine(build(raw), dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["early"], "by": ["iso_week"], "as_of": "2026-05-01"}).sql)
    want = con.execute("""SELECT yearweek(event_time), count(*) FILTER (WHERE minute(event_time) < 30 AND isodow(event_time) IN (6, 7)) FROM events
                          GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(int(k), int(v)) for k, v in got] == want and len({v for _, v in want}) > 3
    if backend.name != "duckdb":
        with pytest.raises(QueryError, match=r"(?i)era\(.*event_time\) in the model's SQL is not translated"):
            engine.compile({"measures": ["early"], "by": ["era_of"], "as_of": "2026-05-01"})


def test_a_part_inside_a_part_is_written_too():
    sql = dialect("mssql").finish(sqlglot.parse_one("SELECT date_diff('week', date_trunc('week', x), date_trunc('day', y)) + hour(x + to_hours(week(y))) FROM r", read="duckdb"))
    assert "ISO_WEEK, x" in sql and "ISO_WEEK, y" in sql and "WEEK(" not in sql


@pytest.mark.parametrize(("name", "written", "sql"), [      # as each database's documentation has it: compiled only, for a machine without the databases
    ("mssql", "extract(week FROM x)", "DATEPART(ISO_WEEK, x)"), ("mssql", "date_trunc('week', x)", "DATETRUNC(ISO_WEEK, x)"),
    ("mssql", "hour(a - b)", "((CAST(CAST(DATEDIFF_BIG(MICROSECOND, b, a) AS FLOAT) / 3600000000 AS BIGINT)) % 24)"),
    ("mssql", "last_day(x)", "EOMONTH(x)"), ("oracle", "last_day(x)", "TRUNC(LAST_DAY(x))"), ("oracle", "date_part('hrs', x)", "TO_NUMBER(TO_CHAR(x, 'HH24'))"),
    ("oracle", "microsecond(x)", "TO_NUMBER(TO_CHAR(CAST(x AS TIMESTAMP), 'SSFF6'))"), ("oracle", "yearweek(x)", "TO_NUMBER(TO_CHAR(x, 'IYYYIW'))"),
    ("trino", "date_part('minute', x)", "MINUTE(x)"), ("trino", "isoyear(x)", "YEAR_OF_WEEK(x)"), ("trino", "epoch(CAST(x AS TIMESTAMP))", "TO_UNIXTIME(WITH_TIMEZONE(CAST(x AS TIMESTAMP(6)), 'UTC'))"),
    ("postgres", "second(x)", "CAST(TRUNC(DATE_PART('second', x)) AS BIGINT)"), ("postgres", "dayname(x)", "TO_CHAR(x, 'FMDay')"),
    ("postgres", "date_diff('week', a, b)", "(DIV((CAST(b AS DATE) - CAST(a AS DATE)), 7))"), ("pg_duckdb", "dayname(x)", "STRFTIME(x, '%A')"),
    ("clickhouse", "weekofyear(x)", "toISOWeek(x)"), ("clickhouse", "date_part('hour', x)", "toHour(toDateTime64(x, 6))")])
def test_a_part_written_out_in_words(name, written, sql):
    assert dialect(name).finish(f"SELECT {written} FROM r").startswith(f"SELECT {sql} FROM r")
