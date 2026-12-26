"""The statements on the DuckDB installed, whichever version (docs/databases.md): a condition over an expression keeps the rows it keeps over the same expression computed
first, in a table. DuckDB 1.4 and 1.5 simplify a comparison of date_trunc with a day, and wrongly: these fail there without
DuckDB.of_version. The rows: 400 days in turn, each with an hour of its own, and one without a day."""
from __future__ import annotations

import duckdb
import pytest
from conftest import MODEL

from maratus import Engine, ModelError, build
from maratus.dialect import dialect

DAYS = ("DATE '2026-04-28'", "DATE '2026-04-01'", "DATE '2026-04-27'", "DATE '2026-01-01'", "TIMESTAMP '2026-04-28 10:00:00'")
# inside every period; the first of a month and a quarter; a Monday; the first of a year; a time
OPERATORS = ("{} < {}", "{} <= {}", "{} > {}", "{} >= {}", "{} = {}", "{} <> {}", "{} IS DISTINCT FROM {}", "{} IN ({}, DATE '2026-02-01')", "{} NOT IN ({}, DATE '2026-02-01')",
             "{} BETWEEN {} AND DATE '2026-07-01'")
AROUND = ("{}", "NOT ({})", "r.n IS NULL OR {}")
# what the engine writes of a day, a time and an instant, and what a model's author does
OF_A_DAY = [*(f"date_trunc('{u}', {{}})" for u in ("day", "week", "month", "quarter", "year")), *(f"CAST(date_trunc('{u}', {{}}) AS DATE)" for u in ("week", "month", "quarter", "year")),
            "last_day({})", "CAST({} AS DATE)", "CAST({} + INTERVAL 1 MONTH AS DATE)", "CAST(date_trunc('month', {} + INTERVAL 1 MONTH) AS DATE)", "CAST(date_trunc('month', {}) - INTERVAL 1 DAY AS DATE)",
            "date_trunc('hour', CAST({} AS TIMESTAMP))", "date_trunc('week', CAST(date_trunc('month', {}) AS DATE) + INTERVAL 4 DAY)",
            "date_trunc('month', CASE WHEN date_trunc('week', {0}) <> DATE '2026-04-28' THEN {0} END)"]
OF_A_NUMBER = [f"date_diff('{u}', DATE '2026-01-05', {{}})" for u in ("day", "week", "month", "quarter", "year")]


@pytest.fixture(scope="module")
def days():
    con = duckdb.connect()
    con.execute("""SET TimeZone = 'Europe/Berlin'; CREATE TABLE r AS SELECT i AS n, DATE '2025-11-01' + i::INTEGER AS d, DATE '2025-11-01' + i::INTEGER + to_minutes((i * 37) % 1440) AS t,
                   CAST(DATE '2025-11-01' + i::INTEGER + to_minutes((i * 37) % 1440) AS TIMESTAMPTZ) AS z FROM range(400) s(i) UNION ALL SELECT 999, NULL, NULL, NULL""")
    return con


def _ours(con: duckdb.DuckDBPyConnection):
    return dialect("duckdb").of_version(str(con.execute("SELECT version()").fetchone()[0]))


@pytest.mark.parametrize("column", ["r.d", "r.t", "r.z"])
def test_a_condition_keeps_the_rows_it_keeps_over_the_value_computed_first(days, column):
    d, wrong = _ours(days), []
    for made, values in ((OF_A_DAY, DAYS), (OF_A_NUMBER, ("0", "3", "16"))):
        for x in (m.format(column) for m in made):
            asked = [w.format(o.format(x, v)) for v in values for o in OPERATORS for w in AROUND if made is OF_A_DAY or "DATE" not in o]
            over = [a.replace(x, "r.v") for a in asked]
            got = [days.execute(d.finish(f"SELECT count(*) AS c, sum(r.n) AS s FROM r AS r WHERE {a}")).fetchone() for a in asked]
            days.execute(f"CREATE OR REPLACE TABLE computed AS SELECT r.n, {x} AS v FROM r AS r")
            want = [days.execute(f"SELECT count(*), sum(r.n) FROM computed AS r WHERE {a}").fetchone() for a in over]
            wrong += [f"{a}: {g}, not {w}" for a, g, w in zip(asked, got, want, strict=True) if g != w]
    assert not wrong, "\n".join([f"{len(wrong)} wrong on DuckDB {duckdb.__version__}", *wrong[:12]])


def test_the_conditions_of_a_model_and_a_filter_outside_its_subquery(days):
    """By hand: 1 November to 28 April are 179 days, 1 to 30 April 30; of the 400 days 393 are not in the week of 27 April, and the row without a day is in neither."""
    model = build({"facts": {"r": {"table": "r", "date": "d"}}, "dimensions": {"month_start": {"table": "r", "expr": "date_trunc('month', d)", "type": "date"}},
                   "measures": {"held": {"fact": "r", "agg": "count"}, "to_april": {"fact": "r", "agg": "count", "where": "date_trunc('day', d) <= DATE '2026-04-28'"},
                                "other_weeks": {"fact": "r", "agg": "count", "where": "date_trunc('week', d) <> DATE '2026-04-27'"},
                                "no_such_week": {"fact": "r", "agg": "count", "where": "NOT (date_trunc('week', d) = DATE '2026-04-28')"}}})
    engine = Engine(model, con=days, check_keys=False)
    assert engine.run({"measures": ["to_april", "other_weeks", "no_such_week"], "as_of": "2027-01-31"}).rows == ((179, 393, 400),)
    assert engine.run({"measures": ["held"], "filters": {"month_start": {"between": ["2026-04-01", "2026-04-28"]}}, "as_of": "2027-01-31"}).rows == ((30,),)


def test_the_version_is_read_from_the_connection_and_the_newest_is_written_as_before(days):
    old, new = dialect("duckdb").of_version("v1.5.6"), dialect("duckdb").of_version("v2.0.1")
    sql = "SELECT date_trunc('month', r.d) AS m FROM r AS r"
    assert old.finish(sql) == "SELECT COALESCE(DATE_TRUNC('MONTH', r.d), r.d) AS m FROM r AS r" and new.finish(sql) == sql
    assert dialect("duckdb").of_version(None).finish(sql) == sql and dialect("trino").of_version("1.5.6").truncs_apart is False
    engine = Engine(build({"facts": {"r": {"table": "r", "date": "d"}}, "measures": {"held": {"fact": "r", "agg": "count"}}}), con=days, check_keys=False)
    assert engine.dialect.truncs_apart == (int(duckdb.__version__.split(".")[0]) < 2)


class Old:
    """A connection of DuckDB 1.4: it says its version."""

    def cursor(self):
        return self

    def execute(self, sql):
        assert sql == "SELECT version()"
        return self

    def fetchone(self):
        return ("v1.4.5",)


def test_a_connection_of_1_4_is_refused():
    model = build({"facts": {"r": {"table": "r", "date": "d"}}, "measures": {"held": {"fact": "r", "agg": "count"}}})
    with pytest.raises(ModelError, match="DuckDB 1.4.5 is not supported, take 1.5 or later"):
        Engine(model, con=Old())


def test_a_union_beside_a_recursive_cte_keeps_each_row_once(days):
    """What 1.4 gets wrong (four rows): the keys of a request's parts are such a UNION, and a forecast's fit is recursive."""
    assert days.execute("WITH RECURSIVE k AS (SELECT x FROM range(2) a(x) UNION SELECT x FROM range(2) b(x)) SELECT count(*) FROM k").fetchone() == (2,)


def test_distinct_counts_are_exact_before_2_0(days):
    """`approximate` on DuckDB 1.4 and 1.5: approx_count_distinct was a tenth off at the median there and up to a half (2.0: 2 %), past the columns of its error.
    By hand: 200 pairs of the 400 days, and the row without a day a pair of its own (999 // 2)."""
    model = build({"facts": {"r": {"table": "r", "date": "d"}}, "measures": {"pairs": {"fact": "r", "agg": "count_distinct", "expr": "n // 2"}}})
    answer = Engine(model, con=days, dialect=dialect("duckdb").of_version("1.5.6"), check_keys=False).run({"measures": ["pairs"], "approximate": True, "as_of": "2027-01-31"})
    assert answer.rows == ((201, 201, 201),) and answer.columns == ("pairs", "pairs__low", "pairs__high")
    assert [n for n in answer.notes if n.code == "APPROXIMATE"] == ["pairs: counted exactly: DuckDB before 2.0 estimates a distinct count a tenth off, up to a half"]


def test_a_file_of_a_newer_duckdb_is_one_line(monkeypatch, capsys):
    """DuckDB 1.5.6 and a file of 2.0.1: its words, then what to do."""
    from maratus.__main__ import main

    def connect(*_: object, **__: object) -> None:
        raise duckdb.IOException("IO Error: Trying to read a database file with version number 69, but we can only read versions between 64 and 68.\nThe database file was created "
                                 "with a newer version of DuckDB.")
    monkeypatch.setattr(duckdb, "connect", connect)
    assert main(["check", str(MODEL), "newer.duckdb"]) == 2
    (line,) = capsys.readouterr().err.splitlines()
    assert "version number 69" in line and f"a newer DuckDB than the one installed ({duckdb.__version__})" in line
