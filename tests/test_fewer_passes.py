"""What DuckDB computes once and not for each row (docs/design/fewer-passes.md): a bound asked of the text a date is made of, a shift and a month asked of
the rows' own days, rows added up by day before a month is made of it, a fact read once for a total, the row before found in one sort."""
from __future__ import annotations

import datetime as dt
import itertools
import random

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from maratus import Engine, build
from maratus import sqltree as t
from maratus.dialect import dialect
from maratus.dialect_days_bounds import bound_of, least_of, of_days
from maratus.model.neighbours import ROW, with_previous
from maratus.row_order import marked_t, neighbours_t

DUCK = dialect("duckdb")
STAFF = {"facts": {"staff": {"table": "staff", "date": "last_day(strptime(month, '%Y%m')::DATE)", "grain": "month"}},
         "dimensions": {"unit": {"facts": {"staff": "unit"}}}, "measures": {"heads": {"fact": "staff", "agg": "sum", "expr": "heads"}}}
# January 2025 and 2026 and what lies between and around them; a row without a month; months of 31, 28 and 30 days for a shift that clamps
ROWS = [("202412", "a", 1), ("202501", "a", 2), ("202501", "b", 4), ("202502", "a", 8), ("202506", "b", 16), ("202512", "b", 32), ("202601", "a", 64), ("202602", "b", 128),
        ("202603", "a", 256), (None, "a", 512)]


@pytest.fixture()
def staff():
    con = duckdb.connect()
    con.execute("CREATE TABLE staff (month VARCHAR, unit VARCHAR, heads INTEGER)")
    con.executemany("INSERT INTO staff VALUES (?, ?, ?)", ROWS)
    return Engine(build(STAFF), con=con)


def scans(sql: str, table: str) -> int:
    return sum(x.name == table for x in sqlglot.parse_one(sql, read="duckdb").find_all(exp.Table))


def test_a_bound_on_a_date_of_text_is_one_on_the_text():
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT strftime(DATE '2025-01-01' + CAST(i AS INTEGER), '%Y%m%d') AS s FROM range(800) r(i) UNION ALL SELECT NULL")
    parsed = "strptime(s, '%Y%m%d')"
    for x in (f"{parsed}::DATE", f"last_day({parsed}::DATE)", f"last_day({parsed}::DATE + INTERVAL 3 MONTH)", f"CAST((last_day({parsed} + INTERVAL 1 YEAR)) AS DATE)"):
        for day in (dt.date(2025, 6, 30), dt.date(2025, 7, 1), dt.date(2025, 7, 15), dt.date(2026, 3, 1)):
            asked, bound = bound_of(x, day)
            assert t.duckdb_text(asked) == "STRPTIME(s, '%Y%m%d')"
            for op in (">=", "<"):
                new = f"coalesce(CAST({t.duckdb_text(asked)} {op} DATE '{bound}' AS INT), -1)"
                old = f"coalesce(CAST({x} {op} DATE '{day}' AS INT), -1)"
                assert con.execute(f"SELECT count(*) FROM t WHERE {new} <> {old}").fetchone() == (0,), (x, op, day)
        assert con.execute(f"SELECT ({t.duckdb_text(least_of(x))}) = min({x}) FROM t").fetchone() == (True,)


@pytest.mark.parametrize("x", ["d", "CAST(d AS DATE)", "last_day(d)", "strptime(s, '%Y%m')::DATE + INTERVAL 1 MONTH", "last_day(strptime(s, '%Y%m') + INTERVAL 40 DAY)",
                               "strptime(s, '%Y-%m-%d %z')::DATE", "coalesce(strptime(s, '%Y%m'), d)::DATE"])
def test_a_date_made_otherwise_is_asked_itself(x):
    asked, bound = bound_of(x, dt.date(2025, 7, 15))
    assert (t.duckdb_text(asked), bound) == (t.duckdb_text(x), dt.date(2025, 7, 15)) and not of_days(x)


def test_a_text_without_a_time_has_as_many_values_as_days():
    assert of_days("last_day(strptime(s, '%Y%m')::DATE)") and not of_days("strptime(s, '%Y-%m-%d %H:%M')::DATE")


def test_a_year_before_by_month(staff):
    """January to March 2026 and the same months a year before: 6, 8, nothing in March 2025."""
    r = staff.run({"measures": ["heads", "heads@shift(-1, year)"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"})
    assert r.rows == ((dt.date(2026, 1, 1), 64, 6), (dt.date(2026, 2, 1), 128, 8), (dt.date(2026, 3, 1), 256, 0))
    assert "__date0 BETWEEN CAST('2025-01-01' AS DATE) AND CAST('2025-03-31' AS DATE)" in r.sql


def test_a_text_that_is_no_date_still_stops_the_statement(staff):
    staff.con.execute("INSERT INTO staff VALUES ('2025-3', 'a', 1)")
    with pytest.raises(duckdb.Error, match="Could not parse string"):
        staff.run({"measures": ["heads"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"})


def test_the_rows_without_a_date_count_without_a_period(staff):
    """All of them but March 2026, after the last whole month by 30 March: 1 + 2 + ... + 128 and the 512 without a month."""
    assert staff.run({"measures": ["heads"], "as_of": "2026-03-30"}).rows == ((767,),)
    assert staff.run({"measures": ["heads"], "filters": {"month": ["2025-01", "2026-01"]}, "as_of": "2026-03-30"}).rows == ((70,),)       # none of those


@pytest.mark.parametrize(("filters", "want"), [
    ({"quarter": ["2025-Q1", "2026-Q1"]}, 2 + 4 + 8 + 64 + 128 + 256), ({"month": {"between": ["2025-02", "2025-12"]}}, 8 + 16 + 32), ({"month": {"gt": "2025-12"}}, 64 + 128 + 256),
    ({"year": {"lt": "2026"}}, 1 + 2 + 4 + 8 + 16 + 32), ({"month": {"not": ["2025-01"]}}, 1 + 8 + 16 + 32 + 64 + 128 + 256 + 512), ({"month": {"empty": True}}, 512)])
def test_a_filter_on_a_period(staff, filters, want):
    assert staff.run({"measures": ["heads"], "filters": filters, "as_of": "2026-04-30"}).rows == ((want,),)


def test_a_shift_at_the_ends_of_months():
    """A shift by a month takes 28 to 31 January to 28 February; asked of the rows' own days it is the same rows."""
    con = duckdb.connect()
    con.execute("CREATE TABLE sales AS SELECT DATE '2025-12-01' + CAST(i AS INTEGER) AS d, i AS n FROM range(150) r(i)")
    engine = Engine(build({"facts": {"sales": {"table": "sales", "date": "d"}}, "measures": {"n": {"fact": "sales", "agg": "count"}}}), con=con)
    days = [dt.date(2026, 2, 26), dt.date(2026, 2, 27), dt.date(2026, 2, 28), dt.date(2026, 3, 1), dt.date(2026, 3, 30), dt.date(2026, 3, 31)]
    for first, last in itertools.combinations_with_replacement(days, 2):
        for n in (1, 2, 3):
            want = con.execute(f"SELECT count(*) FROM sales WHERE CAST(d + INTERVAL {n} MONTH AS DATE) BETWEEN ? AND ?", [first, last]).fetchone()
            got = engine.run({"measures": [f"n@shift(-{n}, month)"], "period": [str(first), str(last)], "as_of": "2026-04-29"}).rows[0]
            assert (got[0] or 0,) == want, (first, last, n)


def test_rows_are_added_up_by_day_before_a_month_is_made(staff):
    sql = staff.sql({"measures": ["heads"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"})
    inner = next(s for s in sqlglot.parse_one(sql, read="duckdb").find_all(exp.Select) if any(e.alias == "__of_day" for e in s.expressions))
    assert [x.sql() for x in inner.args["group"].expressions] == ["__date"]
    by_unit = staff.sql({"measures": ["heads"], "by": ["month", "unit"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"})
    assert "__of_day" not in by_unit            # as many groups by day as rows, for all that is known


def test_a_distinct_count_is_not_added_up_by_day():
    """The buyer of 1 and 2 January is one buyer of January."""
    con = duckdb.connect()
    con.execute("CREATE TABLE o AS SELECT * FROM (VALUES (DATE '2026-01-01', 7), (DATE '2026-01-02', 7), (DATE '2026-01-02', 8)) v(d, buyer)")
    engine = Engine(build({"facts": {"o": {"table": "o", "date": "d"}}, "measures": {"buyers": {"fact": "o", "agg": "count_distinct", "expr": "buyer"}, "n": {"fact": "o", "agg": "count"},
                                                                                      "low": {"fact": "o", "agg": "min", "expr": "buyer"}}}), con=con)
    assert engine.run({"measures": ["buyers"], "by": ["month"], "as_of": "2026-01-31"}).rows == ((dt.date(2026, 1, 1), 2),)
    assert engine.run({"measures": ["n", "low"], "by": ["month"], "as_of": "2026-01-31"}).rows == ((dt.date(2026, 1, 1), 3, 7),)


def test_a_total_reads_the_fact_with_its_names_once():
    con = duckdb.connect()
    con.execute("CREATE TABLE staff AS SELECT * FROM (VALUES (DATE '2025-01-31', 1, 'Old name'), (DATE '2026-01-31', 1, 'State'), (DATE '2026-01-31', 2, 'Army')) v(d, code, name)")
    engine = Engine(build({"tables": {"units": {"groups": {"of": "staff", "per": "code", "columns": {"name": {"agg": "max", "expr": "name"}}}, "key": "code"}},
                           "facts": {"staff": {"table": "staff", "date": "d", "joins": {"units": "code"}}}, "dimensions": {"unit": {"table": "units", "expr": "name"}},
                           "measures": {"heads": {"fact": "staff", "agg": "count"}, "names": {"fact": "staff", "agg": "median", "expr": "code"}}}), con=con)
    r = engine.run({"measures": ["heads", "heads@shift(-1, year)", "names"], "by": ["unit"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-01-31", "totals": True})
    assert r.rows == (("Army", 1, 0, 2.0, False), ("State", 1, 1, 1.0, False), (None, 2, 1, 1.5, True))
    assert scans(r.sql, "staff") == 2           # the rows, and the names


def test_a_snapshot_taken_as_a_state():
    """Two units at three month ends, each row held to the next one: at the end of January a has 2 rows and b 1; at the end of the day before, December's 1 and 1."""
    con = duckdb.connect()
    con.execute("CREATE TABLE s AS SELECT * FROM (VALUES ('202512', 'a'), ('202512', 'b'), ('202601', 'a'), ('202601', 'a'), ('202601', 'b'), ('202602', 'a')) v(m, unit)")
    at = "last_day(strptime(m, '%Y%m')::DATE"
    engine = Engine(build({"facts": {"s": {"table": "s", "from": f"{at})", "to": f"{at} + INTERVAL 1 MONTH)"}}, "dimensions": {"unit": {"facts": {"s": "unit"}}},
                           "measures": {"closing": {"fact": "s", "agg": "count", "read": "closing"}, "opening": {"fact": "s", "agg": "count", "read": "opening"}}}), con=con)
    r = engine.run({"measures": ["opening", "closing"], "by": ["unit"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28", "totals": True})
    assert r.rows == (("a", 1, 2, False), ("b", 1, 1, False), (None, 2, 3, True))
    assert "_spans" in r.sql


@pytest.mark.parametrize("skip", [False, True])
def test_the_row_before_that_fits_in_one_sort(skip):
    """The same values as by the windows every database has, over rows drawn with equal moments, empty dates, keys and values."""
    raw = {"facts": {"e": {"table": "e", "date": "d", "ties": ["id"], "previous_per": ["k"],
                           "previous": {"was": {"expr": "v", "where": "ok"}, "was_id": {"expr": "id", "where": "ok"}, "beside": {"expr": "v"}, "full": {"expr": "v", "skip_empty": True}},
                           "next": {"then": {"expr": "v", "where": "ok"}}, "row_number": {"nth": {"per": ["k"], "where": "ok"}, "every": ["k"]}}},
           "measures": {"n": {"fact": "e", "agg": "count"}}}
    if skip:
        raw["facts"]["e"]["previous"]["was"]["skip_empty"] = True
    m = build(raw)
    f, rnd = m.facts["e"], random.Random(5)
    con = duckdb.connect()
    con.execute("CREATE TABLE e (id INTEGER, k INTEGER, d DATE, v INTEGER, ok BOOLEAN)")
    con.executemany("INSERT INTO e VALUES (?, ?, ?, ?, ?)", [(i, rnd.choice([1, 2, 3, None]), rnd.choice([None, *(dt.date(2026, 1, x) for x in range(1, 9))]), rnd.choice([None, 1, 2, 3]),
                                                              rnd.choice([True, True, False])) for i in range(200)])

    def rows(one_sort: bool):
        own = t.subquery(marked_t(m, f, t.relation("e AS e"), lambda hops: []), ROW)
        sql = t.duckdb_text(with_previous(f, own, neighbours_t(f, ROW), one_sort))
        return con.execute(f"SELECT id, was, was_id, beside, \"full\", \"then\", nth, every FROM ({sql}) ORDER BY id").fetchall(), sql
    (new, short), (old, long) = rows(True), rows(False)
    assert new == old and any(r[6] for r in new) and short != long and "IGNORE NULLS" in short


def test_a_snapshot_of_amounts_with_a_condition():
    """Two weekly counts of two bins: from the 12th a holds 4 and b 20, before it 10 and 3; a condition the model writes (more than 5) keeps 10, then 20."""
    con = duckdb.connect()
    con.execute("CREATE TABLE stock AS SELECT * FROM (VALUES (DATE '2026-01-05', 'a', 10), (DATE '2026-01-05', 'b', 3), (DATE '2026-01-12', 'a', 4), (DATE '2026-01-12', 'b', 20)) v(day, bin, qty)")
    engine = Engine(build({"facts": {"stock": {"table": "stock", "from": "day", "to": "day + 7"}},
                           "measures": {"held": {"fact": "stock", "agg": "sum", "expr": "qty", "read": "closing"},
                                        "held_much": {"fact": "stock", "agg": "sum", "expr": "qty", "where": "qty > 5", "read": "closing"}}}), con=con)
    r = engine.run({"measures": ["held", "held_much"], "by": ["week"], "period": ["2026-01-05", "2026-01-18"], "as_of": "2026-01-18"})
    assert [tuple(map(str, x)) for x in r.rows] == [("2026-01-05", "13", "10"), ("2026-01-12", "24", "20")] and "_spans" in r.sql


def test_a_case_that_names_groups_is_looked_for_in_a_list():
    case = "CASE WHEN n < 1 THEN 'low' WHEN n < 5 THEN 'high' END"
    assert "ARRAY_CONTAINS" in t.duckdb_text(DUCK.one_of_t(case, [t.lit("low"), t.lit("high")]))
    for x, values in ((case, ["low"]), ("n", ["a", "b"]), ("CASE WHEN n < 1 THEN 1 ELSE 2 END", ["1", "2"])):
        assert "ARRAY_CONTAINS" not in t.duckdb_text(DUCK.one_of_t(x, [t.lit(v) for v in values]))
    con = duckdb.connect()
    engine = Engine(build({"facts": {"s": {"table": "s"}}, "dimensions": {"size": {"facts": {"s": case}}}, "measures": {"n_rows": {"fact": "s", "agg": "count"}}}), con=con, check_keys=False)
    con.execute("CREATE TABLE s AS SELECT i AS n FROM range(8) r(i)")
    assert engine.run({"measures": ["n_rows"], "filters": {"size": ["low", "high"]}}).rows == ((5,),)
    assert engine.run({"measures": ["n_rows"], "filters": {"size": {"not": ["low", "high"]}}}).rows == ((3,),)           # those of no group


def test_a_window_that_ends_before_the_period_does():
    """The data end on 10 January (the watermark): the last 7 days of January are 4 to 10 January, not 25 to 31."""
    con = duckdb.connect()
    con.execute("CREATE TABLE s AS SELECT DATE '2026-01-01' + CAST(i AS INTEGER) AS d FROM range(10) r(i)")
    for watermark, want in (("max(d)", 7), (None, 0)):
        engine = Engine(build({"facts": {"s": {"table": "s", "date": "d", **({"watermark": watermark} if watermark else {})}}, "measures": {"n": {"fact": "s", "agg": "count"}}}), con=con)
        assert engine.run({"measures": ["n@last(7, day)"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28"}).rows == ((want,),)


def test_a_window_reads_from_the_first_end_of_a_row(staff):
    """The two months up to the end of each quarter: February and March 2026 (128 + 256), of the first quarter of 2025 February alone (8); January is in none."""
    r = staff.run({"measures": ["heads@last(2, month)"], "by": ["quarter"], "period": ["2025-01-01", "2026-03-31"], "as_of": "2026-04-30"})
    assert r.rows[0] == (dt.date(2025, 1, 1), 8) and r.rows[-1] == (dt.date(2026, 1, 1), 384)


def test_the_profile_counts_rows_and_not_months(staff):
    (found,) = staff.profile.facts
    assert (found.rows, found.undated, found.last_day) == (10, 1, dt.date(2026, 3, 31))
