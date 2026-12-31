"""The last day of a fact's data (`watermark`) is one day for the whole table, whatever SQL says it (SEMANTICS section 2). Counted by hand:

| line | day    | amount | loaded |      `DATE '2026-02-10'`: lines 1 and 2, 30. Read as a day for each row of the table, and the fact crossed with those
|------|--------|--------|--------|      days, it was 90, with nothing said; by month the database stopped.
| 1    | 5 Jan  | 10     | empty  |
| 2    | 20 Jan | 20     | empty  |
| 3    | 15 Feb | 5      | empty  |"""
from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, build
from maratus.dialect import DIALECTS
from maratus.model.last_day import made_of

JAN, FEB, MAR = (dt.date(2026, m, 1) for m in (1, 2, 3))
YEAR = {"as_of": "2026-12-01"}
MONTHS = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"], **YEAR}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("""CREATE TABLE lines AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 10, NULL::TIMESTAMP), (2, DATE '2026-01-20', 20, NULL), (1, DATE '2026-02-15', 5, NULL)) t(who, day, amount, loaded);
        CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-05'), (2, DATE '2026-01-20')) t(id, came);
        CREATE TABLE no_lines AS SELECT * FROM lines WHERE false;
        CREATE MACRO last_known(x) AS max(x) - 10; CREATE MACRO day_before(x) AS x - 1""")
    yield c
    c.close()


def raw(watermark: Any, table: str = "lines") -> dict[str, Any]:
    return {"entity": {"table": "people", "key": "id", "anchor": "came"},
            "tables": {"weeks": {"groups": {"of": "lines", "per": "who", "columns": {"last_seen": {"agg": "max", "expr": "day"}, "n": {"agg": "count"}}}}},
            "facts": {"lines": {"table": table, "date": "day", "entity": "who", "watermark": watermark}, "weeks": {"table": "weeks", "date": "last_seen", "entity": "who"}},
            "dimensions": {"first_amount": {"fact": "lines", "take": "first", "expr": "amount"}},
            "measures": {"gmv": {"fact": "lines", "agg": "sum", "expr": "amount"}, "n": {"fact": "lines", "agg": "count"}, "grouped": {"fact": "weeks", "agg": "sum", "expr": "n"},
                         "typical": {"agg": "max", "of": "gmv", "per": "entity"}}}


def answers(con, watermark: Any, request: dict[str, Any], table: str = "lines") -> list[tuple]:
    """The engine's rows, which the reference agrees with."""
    model = build(raw(watermark, table))
    got = [tuple(r) for r in Engine(model, con=con, check_keys=False).run(request).rows]
    ref = with_roles(model)
    assert got == [tuple(r) for r in Evaluator(ref, con, Data(ref, con)).answer(request)]
    return got


@pytest.mark.parametrize("watermark", ["DATE '2026-02-10'", "(SELECT DATE '2026-02-10')", "max(DATE '2026-02-10')", "last_known(day) + 5", "least(max(day), DATE '2026-02-10')"])
def test_a_day_is_one_day_for_the_whole_table(con, watermark):
    """A constant, a query of one value, an aggregate, and a function of the database's own that is one: 30 of 2 lines, not 90 of 6."""
    assert answers(con, watermark, {"measures": ["gmv", "n"], **YEAR}) == [(30, 2)]
    assert answers(con, watermark, {"measures": ["gmv"], **MONTHS}) == [(JAN, 30), (FEB, 0), (MAR, None)]
    assert answers(con, watermark, {"measures": ["gmv@last(30, day)", "typical"], **MONTHS}) == [(JAN, 30, 20), (FEB, 20, None), (MAR, None, None)]
    assert answers(con, watermark, {"measures": ["gmv"], "by": ["first_amount"], **YEAR}) == [(10, 10), (20, 20)]
    assert answers(con, watermark, {"measures": ["grouped"], **YEAR}) == [(2,)]                                # the groups are made of the lines known: 2 of 3


def test_the_day_before_today_is_a_constant_too(con):
    assert answers(con, "current_date - 1", {"measures": ["gmv", "n"], **YEAR}) == [(35, 3)]                    # 105 of 9 as a day for each row


def test_a_day_the_data_do_not_tell_cuts_nothing(con):
    """No row has a load time: the lines are read up to as_of, as the windows and the entities of the same request were; the total was 0."""
    assert answers(con, "max(loaded)", {"measures": ["gmv", "gmv@last(400, day)"], **YEAR}) == [(35, 35)]
    assert answers(con, "max(loaded)", {"measures": ["gmv"], "by": ["first_amount"], **YEAR}) == [(10, 15), (20, 20)]
    assert answers(con, "max(loaded)", {"measures": ["gmv"], "as_of": "2026-02-01"}) == [(30,)]


def test_a_constant_over_a_table_without_rows(con):
    """The day is known though the table is empty: March is after it."""
    assert answers(con, "DATE '2026-02-10'", {"measures": ["gmv"], **MONTHS}, "no_lines") == [(JAN, 0), (FEB, 0), (MAR, None)]


def test_the_end_of_the_data_and_a_feature_table(con):
    """Two statements of their own read the day as well: `as_of: data`, one row of it and not one for each line, and a table of features."""
    engine = Engine(build(raw("DATE '2026-02-10'")), con=con, check_keys=False)
    r = engine.run({"measures": ["gmv"], "as_of": "data"})
    assert r.rows == ((30,),) and any("lines 2026-02-10 (its watermark)" in n for n in r.notes)
    spine = [(1, "2026-02-01"), (1, "2026-03-01"), (2, "2026-03-01")]
    assert sorted((who, day, x) for day, _, who, x in engine.features({"measures": ["gmv"]}, spine=spine).rows) == [(1, FEB, 10), (1, MAR, 10), (2, MAR, 20)]


@pytest.mark.parametrize("watermark, way", [
    ("day", r"max\(day\)"), ("day - 1", r"max\(day - 1\)"), ("lines.day", r"max\(lines\.day\)"), ("CASE WHEN count(*) > 0 THEN day END", r"max\(day\) in its place"),
    ("max(day) OVER ()", "without OVER"), ("unnest([DATE '2026-02-10', DATE '2026-02-11'])", "several values")])
def test_a_value_of_each_row_is_refused_with_the_way(watermark, way):
    with pytest.raises(ModelError, match=rf"fact lines: watermark: .*one day for the whole of lines.*{way}|{way}.*one day for the whole of lines"):
        build(raw(watermark))


def test_a_function_that_is_no_aggregate_stops_in_the_database(con):
    """What a function of the database's own does is not known when the model is loaded: held to one group, it is refused there and multiplies nothing."""
    with pytest.raises(duckdb.BinderException, match="GROUP BY|aggregate"):
        Engine(build(raw("day_before(day)")), con=con, check_keys=False).run({"measures": ["gmv"], **YEAR})


def test_what_a_watermark_is_made_of():
    for text in ("max(day)", "max(day) - INTERVAL 1 DAY", "max(day) FILTER (WHERE amount > 0)", "arg_max(day, loaded)", "count(*)", "quantile_disc(0.9) WITHIN GROUP (ORDER BY day)",
                 "CASE WHEN count(*) > 5 THEN max(day) END", "any_value(day)"):
        assert made_of(text) == "rows", text
        build(raw(text))
    for text in ("DATE '2026-02-10'", "current_date - 1", "today()", "(SELECT max(day) FROM loads)"):
        assert made_of(text) == "nothing", text
        build(raw(text))
    assert made_of("last_known(day)") == "unknown"


def test_every_dialect_reads_a_constant_without_the_table():
    for dialect in DIALECTS:
        for watermark, table in (("DATE '2026-02-10'", False), ("max(day)", True)):
            sql = Engine(build(raw(watermark)), dialect=dialect).compile({"measures": ["gmv"], **YEAR}).sql
            body = sql[sql.index("(", sql.index("wm_lines")) + 1:sql.index("f_lines")]
            assert (" lines" in body) is table, (dialect, body)
