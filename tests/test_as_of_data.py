"""`as_of: data`: relative periods counted back from the last complete day of the data the request reads. Counted by hand first.

Orders are loaded several times a day, so the day of the latest one (10 March) is not complete: `watermark: max(day) - INTERVAL 1 DAY`,
9 March. Costs come a day late: their latest row is of 8 March, a complete day (`watermark: true`). Visits say nothing of where their data
ends, and the last visit is of 6 March. Prices have rows for days to come (`ahead: true`).

| day      | 1 Mar | 2 Mar | 3 Mar | 4 Mar | 6 Mar | 8 Mar | 9 Mar | 10 Mar | 31 Mar |
|----------|-------|-------|-------|-------|-------|-------|-------|--------|--------|
| revenue  | 1000  | 100   | 20    |       | 30    |       | 40    | 50     |        |
| cost     | 500   | 10    |       | 5     |       | 7     |       |        |        |
| visits   |       |       | 1     |       | 1     |       |       |        |        |
| plan     | 300   |       |       |       |       |       |       |        | 900    |

The last 7 days of revenue are 3 to 9 March: 20 + 30 + 40 = 90. From the latest row they are 4 to 10 March, 120, a day of them half
loaded; from today there is none. Revenue beside cost ends on 8 March: 2 to 8 March, 100 + 20 + 30 = 150 and 10 + 5 + 7 = 22."""
from __future__ import annotations

import copy
import datetime as dt
import re
from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, QueryError, build
from maratus.as_of_data import last_days
from maratus.catalog import request_schema
from maratus.dialect import DIALECTS

ROWS = """
CREATE TABLE clients AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-03')) t(client, came);
CREATE TABLE orders AS SELECT * FROM (VALUES (DATE '2026-03-01', 1, 'web', 1000, TIMESTAMP '2026-03-01 09:00'), (DATE '2026-03-02', 1, 'web', 100, TIMESTAMP '2026-03-02 09:00'),
    (DATE '2026-03-03', 2, 'app', 20, TIMESTAMP '2026-03-03 09:00'), (DATE '2026-03-06', 1, 'web', 30, TIMESTAMP '2026-03-06 09:00'),
    (DATE '2026-03-09', 2, 'app', 40, TIMESTAMP '2026-03-09 09:00'), (DATE '2026-03-10', 1, 'web', 50, TIMESTAMP '2026-03-10 09:00')) t(day, client, channel, amount, loaded);
CREATE TABLE costs AS SELECT * FROM (VALUES (DATE '2026-03-01', 500), (DATE '2026-03-02', 10), (DATE '2026-03-04', 5), (DATE '2026-03-08', 7)) t(day, cost);
CREATE TABLE visits AS SELECT * FROM (VALUES (DATE '2026-03-03', 1, 'ads'), (DATE '2026-03-06', 2, 'mail')) t(day, client, source);
CREATE TABLE plans AS SELECT * FROM (VALUES (DATE '2026-03-01', 300), (DATE '2026-03-31', 900)) t(day, planned);
CREATE TABLE returns (day DATE, amount INTEGER);
"""
RAW: dict[str, Any] = {
    "name": "shop",
    "entity": {"table": "clients", "key": "client", "anchor": "came"},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "client", "watermark": "max(day) - INTERVAL 1 DAY", "loaded_at": "loaded"},
              "costs": {"table": "costs", "date": "day", "watermark": True},
              "visits": {"table": "visits", "date": "day", "entity": "client"},
              "plans": {"table": "plans", "date": "day", "ahead": True},
              "returns": {"table": "returns", "date": "day"}},
    "dimensions": {"channel": {"table": "orders", "expr": "channel"}, "first_source": {"fact": "visits", "expr": "source", "take": "first"},
                   "visited": {"measure": "visits", "bins": [0, 1]}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "cost": {"fact": "costs", "agg": "sum", "expr": "cost"},
                 "visits": {"fact": "visits", "agg": "count"}, "plan": {"fact": "plans", "agg": "sum", "expr": "planned"},
                 "returned": {"fact": "returns", "agg": "sum", "expr": "amount"},
                 "roi": {"expr": "revenue / nullif(cost, 0)"}, "best_client": {"agg": "max", "of": "revenue", "per": "entity"}},
}
WEEK = {"as_of": "data", "period": "last 7 days"}


def day(n: int) -> dt.date:
    return dt.date(2026, 3, n)


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(ROWS)
    yield c
    c.close()


def _raw(**facts: dict[str, Any]) -> dict[str, Any]:
    raw = copy.deepcopy(RAW)
    for name, more in facts.items():
        raw["facts"][name].update(more)
    return raw


def _engine(con: Any, raw: dict[str, Any] = RAW) -> Engine:
    return Engine(build(raw), con=con, check_keys=False)


def _said(notes: Any) -> str:
    (note,) = [n for n in notes if n.code == "AS_OF_DATA"]
    return str(note)


@pytest.mark.parametrize("request_, rows, as_of", [
    ({"measures": ["revenue"], **WEEK}, [(90,)], 9),
    ({"measures": ["revenue", "cost"], **WEEK}, [(150, 22)], 8),                  # the earliest of the two
    ({"measures": ["roi"], **WEEK}, [(150 / 22,)], 8),                            # through a formula
    ({"measures": ["revenue"], "formulas": {"margin": "revenue - cost"}, **WEEK}, [(90,)], 9),      # a formula nobody asks for reads nothing
    ({"measures": ["best_client"], **WEEK}, [(60,)], 9),                          # client 2: 20 + 40
    ({"measures": ["revenue", "visits"], **WEEK}, [(90, 2)], 9),                  # visits say nothing of where their data ends
    ({"measures": ["visits"], "as_of": "data", "period": "last 1 day"}, [(1,)], 6),            # nobody says it: the day of the latest row
    ({"measures": ["revenue", "plan"], "as_of": "data", "period": ["2026-03-01", "2026-03-31"]}, [(1190, 1200)], 9),       # a plan's last day is no end
])
def test_the_periods_count_back_from_the_last_complete_day(con, request_, rows, as_of):
    got = _engine(con).run(request_)
    assert got.rows == tuple(rows)
    assert got.dates["as_of"] == day(as_of)
    assert f"as of 2026-03-{as_of:02}" in _said(got.notes)
    assert got.request == request_                    # asked again next week, it is as of next week's data


def test_the_reference_reads_the_same_day(con):
    model = build(RAW)
    ref = with_roles(model)
    for request in ({"measures": ["revenue", "cost"], "by": ["day"], **WEEK}, {"measures": ["revenue"], "by": ["first_source"], **WEEK},
                    {"measures": ["revenue"], "by": ["visited"], **WEEK}, {"measures": ["visits"], "by": [], **WEEK}):
        got = _engine(con).run(request)
        assert sorted(got.rows, key=str) == sorted(Evaluator(ref, con, Data(ref, con)).answer(request), key=str)


def test_the_note_names_the_facts_and_the_ones_that_do_not_decide(con):
    said = _said(_engine(con).run({"measures": ["revenue", "cost", "visits"], **WEEK}).notes)
    assert "as of 2026-03-08, the earliest last day" in said
    assert "orders 2026-03-09, costs 2026-03-08 (their watermarks)" in said
    assert "visits: without a `watermark`" in said
    said = _said(_engine(con).run({"measures": ["visits"], **WEEK}).notes)
    assert "visits 2026-03-06 (the day of its latest row: it has no `watermark`" in said


def test_a_dimension_made_of_a_fact_reads_it(con):
    """The first visit of a client: with a watermark on visits, nothing after 6 March is known of them, so the answer ends there."""
    engine = _engine(con, _raw(visits={"watermark": True}))
    for by in ("first_source", "visited"):
        assert engine.run({"measures": ["revenue"], "by": [by], **WEEK}).dates["as_of"] == day(6), by
    assert engine.run({"measures": ["revenue"], "filters": {"first_source": ["ads"]}, **WEEK}).dates["as_of"] == day(6)
    assert engine.run({"measures": ["revenue"], "by": ["channel"], **WEEK}).dates["as_of"] == day(9)


@pytest.mark.parametrize("name, request_, as_of", [
    ("a trim ranks by it", {"measures": ["revenue@quiet"]}, 6),
    ("the nested measure of a trim's ranking", {"measures": ["best_client@quiet"]}, 6),
    ("a condition of a modifier", {"measures": ["revenue@seen"]}, 6),
    ("a guard", {"measures": ["guarded"]}, 6),
    ("... turned off", {"measures": ["guarded"], "guards": False}, 9),
    ("having", {"measures": ["revenue"], "by": ["channel"], "having": {"visits": {"gt": 0}}}, 6),
    ("a dimension from a measure in the value", {"measures": ["weighed"]}, 6),
    ("a state in the value", {"measures": ["in_usd"]}, 4),
    ("... of the measure a trim ranks by", {"measures": ["revenue@no_top_usd"]}, 4),
    ("... of the measure a dimension is made of", {"measures": ["revenue"], "by": ["usd_spent"]}, 4),
    ("... of that dimension's, in a filter", {"measures": ["revenue"], "filters": {"usd_spent": {"gt": 0}}}, 4),
    ("... a filter nobody reads", {"measures": ["revenue@ignore(usd_spent)"], "filters": {"usd_spent": {"gt": 0}}}, 9),
    ("a column of a table of groups", {"measures": ["revenue"], "by": ["calls"]}, 6),
])
def test_every_way_a_request_reads_a_fact(con, name, request_, as_of):
    """Orders end on 9 March, visits on the 6th, the exchange rates on the 4th (rows of 1 and 4 March): a request that reads them only to
    rank, to filter, to hide or to convert is as of their end. The drawn request of 23 Dec 2026: a price in force summed was not followed."""
    con.execute("CREATE OR REPLACE TABLE rates AS SELECT * FROM (VALUES (DATE '2026-03-01', DATE '2026-03-04', 1, 2.0), (DATE '2026-03-04', NULL, 1, 3.0)) t(day, until, client, rate)")
    raw = _raw(visits={"watermark": True})
    raw["tables"] = {"callers": {"key": "client", "groups": {"of": "visits", "per": "client", "columns": {"calls": {"agg": "count"}}}}}
    raw["facts"]["orders"]["joins"] = {"callers": "client"}
    raw["facts"]["rates"] = {"table": "rates", "from": "day", "to": "until", "entity": "client", "watermark": True}
    raw["dimensions"] |= {"rate": {"fact": "rates", "expr": "rate"}, "usd_spent": {"measure": "in_usd"}, "calls": {"table": "callers", "expr": "calls"}}
    raw["measures"] |= {"in_usd": {"fact": "orders", "agg": "sum", "expr": "amount * {rate}"}, "weighed": {"fact": "orders", "agg": "sum", "expr": "amount * {visited}"},
                        "guarded": {"fact": "orders", "agg": "sum", "expr": "amount", "guard": "visits >= 1"}}
    raw["modifiers"] = {"quiet": {"trim": {"measure": "visits", "drop_largest": 1}}, "no_top_usd": {"trim": {"measure": "in_usd", "drop_largest": 1}}, "seen": {"where": "{visited} > 0"}}
    asked = {"by": [], **request_, "as_of": "data"}
    assert _engine(con, raw).compile(asked).as_of == day(as_of), name
    ref = with_roles(build(raw))
    assert Evaluator(ref, con, Data(ref, con)).last_complete_day(asked) == day(as_of), name


def test_the_condition_of_the_small_groups_is_read(con):
    """The clients of a day are few with under 200 of revenue a visit: the condition reads visits, whose data ends on 6 March, where the answer merges
    the groups; not by day, nor with the merge turned off, nor for the costs, which the condition does not read."""
    raw = _raw(visits={"watermark": True})
    raw["min_group"] = "revenue / nullif(visits, 0) >= 200"
    raw["dimensions"]["came_in"] = {"table": "clients", "expr": "came"}
    engine, ref = _engine(con, raw), with_roles(build(raw))
    for more, last in (({"by": ["came_in"]}, 6), ({"by": ["day"]}, 9), ({"by": ["came_in"], "min_group": False}, 9), ({"by": ["came_in"], "measures": ["cost"]}, 8)):
        request = {"measures": ["revenue"], **WEEK, **more}
        got = engine.run(request)
        assert got.dates["as_of"] == day(last), more
        assert sorted(got.rows, key=str) == sorted(Evaluator(ref, con, Data(ref, con)).answer(request), key=str), more


def test_rows_dated_in_the_future_do_not_move_the_day_past_the_calendar(con):
    """A row of 2099 (a typo) is the latest one; the last complete day is not after the day a request without as_of is as of."""
    raw = _raw(costs={"watermark": "max(day) + INTERVAL 80 YEAR"})
    got = _engine(con, raw).run({"measures": ["cost"], "as_of": "data"})
    assert got.dates["as_of"] == build(raw).default_as_of()
    assert "the last complete day by the calendar" in _said(got.notes)


def test_a_row_that_stands_for_a_month_ends_with_the_month(con):
    """Rents are dated on the 1st: the row of 1 February is the whole of February, so the last month of the data is February, 80, not
    January, 70, as counted from the day of the row. A watermark that names a day inside a month has no whole month but the one before."""
    con.execute("CREATE OR REPLACE TABLE rents AS SELECT * FROM (VALUES (DATE '2026-01-01', 70), (DATE '2026-02-01', 80)) t(day, rent)")
    for mark, as_of, rent in ((True, dt.date(2026, 2, 28), 80), (False, dt.date(2026, 2, 28), 80), ("max(day) + INTERVAL 9 DAY", dt.date(2026, 1, 31), 70)):
        raw = _raw()
        raw["facts"]["rents"] = {"table": "rents", "date": "day", "grain": "month", "watermark": mark}
        raw["measures"]["rent"] = {"fact": "rents", "agg": "sum", "expr": "rent"}
        asked = {"measures": ["rent"], "by": [], "as_of": "data", "period": "last 1 month"}
        got = _engine(con, raw).run(asked)
        assert (got.dates["as_of"], got.rows) == (as_of, ((rent,),)), mark
        ref = with_roles(build(raw))
        assert Evaluator(ref, con, Data(ref, con)).answer(asked) == [(rent,)]


def test_a_table_of_groups_ends_where_its_rows_do(con):
    """Clients made of their visits, dated by the first one: the last client came on 6 March with the last visit here; with one more visit of
    client 1 on 7 March nobody came, but the data goes on to the 7th (the wrong answer: the day the last client came)."""
    con.execute("CREATE OR REPLACE TABLE calls AS SELECT * FROM visits UNION ALL SELECT DATE '2026-03-07', 1, 'ads'")
    raw = _raw(visits={"table": "calls"})
    raw["tables"] = {"callers": {"groups": {"of": "visits", "per": "client", "columns": {"since": {"agg": "min", "expr": "day"}}}}}
    raw["facts"]["callers"] = {"table": "callers", "date": "since"}
    raw["measures"]["callers"] = {"fact": "callers", "agg": "count"}
    asked = {"measures": ["callers"], "by": [], "as_of": "data", "period": "last 2 days"}
    got = _engine(con, raw).run(asked)
    assert (got.dates["as_of"], got.rows) == (day(7), ((1,),))
    ref = with_roles(build(raw))
    assert Evaluator(ref, con, Data(ref, con)).answer(asked) == [(1,)]


def test_a_last_day_that_may_be_loaded_in_part_says_its_last_time():
    """The last call is of 13:00 on 10 March: the day is taken, and the note says up to when it is known. A log of days alone, a watermark: nothing to say."""
    c = duckdb.connect()
    c.execute("CREATE TABLE calls AS SELECT * FROM (VALUES (TIMESTAMP '2026-03-09 18:00', 1), (TIMESTAMP '2026-03-10 13:00', 2)) t(at_, n)")

    def said(**more: Any) -> str:
        raw = {"facts": {"calls": {"table": "calls", "date": "at_", **more}}, "measures": {"calls": {"fact": "calls", "agg": "count"}}}
        got = Engine(build(raw), con=c, check_keys=False).run({"measures": ["calls"], "as_of": "data", "period": "last 1 day"})
        return f"{got.rows[0][0]} {_said(got.notes)}"
    assert "though the last row of calls is of 13:00: what came after it that day may not be loaded" in said() and said().startswith("1 as_of: data: as of 2026-03-10")
    assert "though the last row" in said(date="CAST(at_ AS DATE)", time="at_")
    assert "though" not in said(date="CAST(at_ AS DATE)") and "though" not in said(watermark="max(at_) - INTERVAL 1 DAY")


def test_a_fact_without_rows_has_no_last_day(con):
    engine = _engine(con)
    got = engine.run({"measures": ["returned"], "as_of": "data"})
    assert got.dates["as_of"] == engine.model.default_as_of()
    assert "no fact with a dated row" in _said(got.notes)
    assert engine.run({"measures": ["returned", "visits"], "as_of": "data"}).dates["as_of"] == day(6)


def test_the_rows_loaded_by_a_moment_end_where_they_ended_then(con):
    """Known as of 6 March, noon: the latest order is of 6 March, the last complete day the 5th; the last 7 days 27 February to 5 March."""
    got = _engine(con).run({"measures": ["revenue"], **WEEK, "known_as_of": "2026-03-06T12:00"})
    assert got.rows == ((1120,),)
    assert got.dates["as_of"] == day(5)


def test_the_other_questions_of_a_request_read_the_day_too(con):
    engine, asked = _engine(con), {"measures": ["revenue"], "as_of": "data", "period": "last 2 days"}
    behind = engine.rows(asked, {})
    assert [r[-1] for r in behind.rows] == [40] and _said(behind.notes)
    top = engine.change_by(asked, "channel")                         # 8 and 9 March against 6 and 7: app +40, web -30
    assert {r[0]: r[3] for r in top.rows if r[0]} == {"app": 40, "web": -30} and _said(top.notes)
    parts = engine.difference(asked, {**asked, "period": "last 7 days"})
    at = parts.columns.index("revenue") if "revenue" in parts.columns else parts.columns.index("value")
    assert (parts.rows[0][at], parts.rows[-1][at]) == (40, 90), parts.columns
    assert _said(parts.notes)
    assert _said(engine.series({"measures": ["revenue"], "by": ["day"], "as_of": "data", "period": "last 7 days"}).notes)
    assert _said(engine.compile(asked).notes)
    assert not engine.nearest(asked).refused


def test_without_a_connection_it_is_refused_and_a_saved_request_may_ask_for_it(con):
    asked = {"measures": ["revenue"], **WEEK}
    raw = _raw()
    raw["saved"] = {"week": {"request": asked, "as": "table"}}
    model = build(raw)
    with pytest.raises(QueryError, match="as_of: data .* connection"):
        Engine(model).compile(asked)
    assert Engine(model).nearest(asked).refused
    with pytest.raises(QueryError, match="as_of: data .* give the date"):
        Engine(model, con=con, check_keys=False).invariants(request={"as_of": "data"})
    lines = Engine(model, con=con, check_keys=False).materialize()
    assert lines[0] == "table week: as of 2026-03-09"
    assert con.execute("SELECT * FROM week").fetchall() == [(90,)]
    raw["saved"]["week"]["request"] = {**asked, "measures": ["nothing"]}
    with pytest.raises(ModelError, match="nothing"):
        build(raw)
    assert {"const": "data"} in request_schema(model)["properties"]["as_of"]["anyOf"]


def test_a_refusal_keeps_its_alternatives(con):
    asked = {"measures": ["revenu"], **WEEK}
    with pytest.raises(QueryError, match="revenu") as e:
        _engine(con).run(asked)
    near = e.value.alternatives_to(asked)
    assert near and near[0].request["measures"] == ["revenue"]


@pytest.mark.parametrize("name", list(DIALECTS))
def test_the_day_is_read_by_one_small_statement_on_every_database(name):
    x = last_days(build(RAW), {"measures": ["roi"], "by": ["first_source"], **WEEK}, dialect=name)
    assert x.sql is not None
    assert [f.name for f in x.facts] == ["orders", "costs"]
    assert x.others == ("visits",)
    assert x.sql.upper().count("UNION ALL") == 1
    plain = last_days(build(RAW), {"measures": ["visits"], **WEEK}, dialect=name).sql
    # ClickHouse writes the time out by the type of its column, the same maximum several times: computed once
    assert plain is not None and len(set(re.findall(r"(?i)\bmax(?:OrNull)?\([^()]*\)", plain))) <= 2 and plain.upper().count(" FROM ") == 1, "the day and the time of the latest row, in one pass"
