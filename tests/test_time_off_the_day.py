"""A row whose `time` lies on another day than its `date`: the day of the books, a sale after midnight booked on the day before, a
UTC day beside a local clock. A window in hours and a funnel find a row by its time (SEMANTICS sections 1, 3 and 4); its date
says only whether it is known by `as_of`, and nothing says how far the two are apart, so no range of dates may stand for
the window. Until 22 Dec 2026 the engine and the reference both left such rows out of `life(a, b, hour)`, with no word of it.
Counted by hand; every answer is compared with the reference's too."""
from __future__ import annotations

import copy

import pytest
from reference import Data, Evaluator

from maratus import Engine, build

# person 1 joined on 10 June at 00:30 in Berlin (still 9 June in UTC), person 2 on 10 June at 12:00: units, person, date, time (UTC), step
JOINED = [(1, "2026-06-09 22:30"), (2, "2026-06-10 10:00")]
ROWS = [(1, 1, "2026-06-09", "2026-06-09 22:50", "view"),       # 20 minutes after joining, on the UTC day before
        (2, 1, "2026-06-10", "2026-06-10 08:20", "buy"),        # 9 h 50 min after
        (4, 2, "2026-06-10", "2026-06-10 11:00", "view"),       # an hour after: the second hour
        (8, 2, "2026-05-01", "2026-06-10 10:10", "none"),       # 10 minutes after, booked weeks before
        (16, 2, "2026-07-20", "2026-06-10 11:30", "buy"),       # 90 minutes after, booked weeks later: known from 20 July on
        (32, 1, "2026-06-11", None, "none"),                    # no time: at midnight of 11 June in Berlin, 23 h 30 min after
        (64, 1, "2026-06-10", "2026-06-12 08:00", "none"),      # booked on the day of joining, two days later by the clock
        (0, 2, "2026-06-09", "2026-06-10 11:45", "paid")]       # a step 45 minutes after the view of the 10th, booked on the 9th
RAW: dict = {
    "name": "books", "timezone": "Europe/Berlin", "tables": {"od_people": {"key": "id", "zoned": ["joined"]}, "od_rows": {"zoned": ["ts"]}},
    "entity": {"table": "od_people", "key": "id", "anchor": "joined", "axes": {"member": {"since": "joined", "units": ["hour"]}}},
    "facts": {"rows": {"table": "od_rows", "date": "booked", "time": "ts", "entity": "person"}},
    "measures": {"units": {"fact": "rows", "agg": "sum", "expr": "units"}, "views": {"fact": "rows", "agg": "count", "where": "step = 'view'"}},
    "funnels": {"order": {"fact": "rows", "within": "10 hours", "steps": {"viewed": "step = 'view'", "bought": "step = 'buy'"}},
                "payment": {"fact": "rows", "within": "10 hours", "steps": {"viewed": "step = 'view'", "paid": "step = 'paid'"}},
                "late": {"fact": "rows", "within": "2 hours", "steps": {"came": "step = 'none'", "bought": "step = 'buy'"}}},
}


@pytest.fixture(scope="module")
def books(con, backend):
    """A function from a request to its rows, the same on the backend and by the reference; `watermark`: the fact's own."""
    con.execute("CREATE OR REPLACE TABLE od_people AS SELECT * FROM (VALUES " + ", ".join(f"({p}, TIMESTAMPTZ '{at}:00+00')" for p, at in JOINED) + ") p(id, joined)")
    con.execute("CREATE OR REPLACE TABLE od_rows AS SELECT * FROM (VALUES " + ", ".join(
        f"({u}, {p}, DATE '{d}', CAST({repr(f'{at}:00+00') if at else 'NULL'} AS TIMESTAMPTZ), '{s}')" for u, p, d, at, s in ROWS) + ") r(units, person, booked, ts, step)")
    tables = backend.load(["od_people", "od_rows"])

    def rows(q: dict, watermark: str | None = None) -> list[tuple]:
        raw = copy.deepcopy(RAW)
        if watermark:
            raw["facts"]["rows"]["watermark"] = watermark
        model, q = build(raw), {"as_of": "2026-06-30", **q}
        got = [tuple(r) for r in backend.query(Engine(model, tables, dialect=backend.name).compile(q).sql)]
        assert got == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer(q)], q
        return got
    return rows


@pytest.mark.parametrize(("window", "want"), [("0, 0", 1 + 8), ("0, 1", 1 + 4 + 8), ("0, 9", 1 + 2 + 4 + 8), ("0, 23", 1 + 2 + 4 + 8 + 32),
                                              ("-1, 23", 47), ("-24, 23", 47), ("0, 71", 47 + 64), ("47, 71", 64)])
def test_the_hours_of_a_life_are_those_of_the_time(books, window, want):
    """Whatever the date of a row says; the hours of the axis count the same rows, hour n of a life being hour n there."""
    assert books({"measures": [f"units@life({window}, hour)"]}) == [(want,)]
    low, high = (int(x) for x in window.split(","))
    assert books({"measures": ["units"], "filters": {"member_hour": {"between": [low, high]}}}) == [(want,)]


def test_a_period_and_a_cohort_cut_the_days_of_the_anchor(books):
    """`period`, `cohort` and the keys read the day of joining, 10 June for both: the rows booked in May and on the 9th count too."""
    for q in ({"period": ["2026-06-10", "2026-06-10"]}, {"cohort": ["2026-06-10", "2026-06-10"]}, {"period": ["2026-06-10", "2026-06-30"], "cohort": ["2026-06-01", "2026-06-10"]}):
        assert books({"measures": ["units@life(0, 23, hour)"], **q}) == [(47,)], q
    assert books({"measures": ["units@life(0, 71, hour)"], "period": ["2026-06-10", "2026-06-10"]}) == [(47 + 64,)]     # two days after the last anchor
    assert books({"measures": ["units@life(0, 23, hour)"], "period": ["2026-06-11", "2026-06-20"]}) == [(0,)]
    assert books({"measures": ["units@life(0, 23, hour)"], "by": ["day"], "fill": False}) == books({"measures": ["units@life(0, 23, hour)"], "by": ["cohort_day"], "fill": False})


def test_a_row_is_known_by_its_date(books):
    """The row booked on 20 July is not known on 30 June, and the last day of the fact's data cuts as `as_of` does."""
    one = {"measures": ["units@life(0, 23, hour)"]}
    assert books({**one, "as_of": "2026-07-19"}) == [(47,)]
    assert books({**one, "as_of": "2026-07-20"}) == [(47 + 16,)]
    assert books({**one, "as_of": "2026-07-31"}, watermark="max(DATE '2026-07-10')") == [(47,)]


def test_a_shift_forward_keeps_the_last_day_known(books):
    """June's lives in May's row: the row booked on 20 July is known on 31 July, and not by data that end on 10 July."""
    q = {"measures": ["units@life(0, 23, hour)@shift(1, month)"], "period": ["2026-05-01", "2026-05-31"], "as_of": "2026-07-31"}
    assert books(q) == [(47 + 16,)]
    assert books(q, watermark="max(DATE '2026-07-10')") == [(47,)]


def test_a_shift_moves_the_days_not_the_hours(books):
    """Last month's lives in July's row, seen as they were known a month earlier: June's 47 units, and the 16 booked on 20 July, which the
    shift moves to 20 August, from that day on. The lives themselves are known from 11 July (moved) on."""
    q = {"measures": ["units@life(0, 23, hour)@shift(-1, month)"], "by": ["month"], "period": ["2026-07-01", "2026-07-31"]}
    for as_of, want in (("2026-07-31", 47), ("2026-08-19", 47), ("2026-08-20", 47 + 16), ("2026-08-31", 47 + 16)):
        assert [r[1] for r in books({**q, "as_of": as_of})] == [want], as_of


def test_a_shift_over_the_end_of_a_month(con, backend):
    """A life that starts on 28 February at 12:00 and the sales 6 hours (1) and 14 hours (2) after it, on 28 February and 1 March: a month later, 28 March
    and 1 April. As of 30 March the second is not known by the hour. In days it is on day 1 of its own dates (SEMANTICS 4), so both are in days 0 and 1."""
    con.execute("CREATE OR REPLACE TABLE od_one AS SELECT 1 AS id, TIMESTAMP '2026-02-28 12:00' AS joined")
    con.execute("CREATE OR REPLACE TABLE od_two AS SELECT * FROM (VALUES (1, 1, TIMESTAMP '2026-02-28 18:00'), (2, 1, TIMESTAMP '2026-03-01 02:00')) s(units, person, ts)")
    tables = backend.load(["od_one", "od_two"])
    model = build({"name": "ends", "tables": {"od_one": {"key": "id"}}, "entity": {"table": "od_one", "key": "id", "anchor": "joined"},
                   "facts": {"sales": {"table": "od_two", "date": "ts", "entity": "person"}}, "measures": {"u": {"fact": "sales", "agg": "sum", "expr": "units"}}})
    for window, as_of, want in (("0, 23, hour", "2026-03-30", 1), ("0, 23, hour", "2026-03-31", 1), ("0, 23, hour", "2026-04-01", 3), ("0, 1", "2026-04-01", 3)):
        q = {"measures": [f"u@life({window})@shift(-1, month)"], "as_of": as_of}
        assert backend.query(Engine(model, tables, dialect=backend.name).compile(q).sql) == Evaluator(model, con, Data(model, con)).answer(q) == [(want,)], q


def test_the_life_of_an_event(books):
    """`each(views)`: person 1's view at 00:50 on 10 June, booked on the 9th, and its own rows 9 h 30 min and 23 h 10 min later;
    person 2's at 13:00 with itself (the row booked in May is 50 minutes before it)."""
    assert books({"measures": ["units@each(views)@life(0, 23, hour)"]}) == [(1 + 2 + 32 + 4,)]
    assert books({"measures": ["units@each(views)@life(-1, -1, hour)"]}) == [(8,)]


def test_the_steps_of_a_funnel_are_found_by_time(books):
    """Two views; person 1 bought 9.5 hours after hers. Person 2's purchase, half an hour after his view, is booked on 20 July:
    known from then on, though `period` ends on 10 June; his payment is booked before `period` starts. The period cuts the date of a start: person 1's view is of the 9th."""
    steps = {"measures": ["order.viewed", "order.bought"]}
    assert books(steps) == [(2, 1)]
    assert books({**steps, "as_of": "2026-07-31"}) == [(2, 2)]
    assert books({**steps, "as_of": "2026-07-31", "period": ["2026-06-10", "2026-06-10"]}) == [(1, 1)]
    assert books({**steps, "as_of": "2026-07-31", "period": ["2026-06-09", "2026-06-09"]}) == [(1, 1)]
    assert books({"measures": ["payment.viewed", "payment.paid"], "period": ["2026-06-10", "2026-06-10"]}) == [(1, 1)]
    assert books({**steps, "as_of": "2026-07-31"}, watermark="max(DATE '2026-07-10')") == [(2, 1)]


def test_the_times_read_are_those_of_the_starts(books):
    """The only row booked on 1 May starts at 12:10 on 10 June; its step comes 80 minutes later, within the limit of two hours. A measure
    of the same rows beside a funnel reads them all, the one without a time too."""
    assert books({"measures": ["late.came", "late.bought"], "period": ["2026-05-01", "2026-05-01"], "as_of": "2026-07-31"}) == [(1, 1)]
    assert books({"measures": ["late.came"], "period": ["2026-05-02", "2026-05-03"], "as_of": "2026-07-31"}) == [(0,)]
    assert books({"measures": ["order.bought", "units@ignore(period)"], "period": ["2026-06-10", "2026-06-10"], "as_of": "2026-07-31"}) == [(1, 127)]


def test_a_step_of_life_is_one_of_dates(books):
    """In the first day by the clock, by the step the date is in: 2 and 4 are booked on the day of joining (step 0), 32 on the next day (1),
    1 and 8 before the day of joining, which lies in no step."""
    assert [r[1:] for r in books({"measures": ["units@life(0, 23, hour)"], "by": ["cohort_day", "life_day"], "fill": False})] == [(0, 6), (1, 32)]
    codes = lambda **q: [n.code for n in Engine(build(RAW)).compile({"measures": ["units@life(0, 23, hour)"], "as_of": "2026-06-30", **q}).notes]
    assert "DATED_BEFORE_ANCHOR" in codes(by=["cohort_day", "life_day"])          # 38 of the window's 47: the answer says why
    assert "DATED_BEFORE_ANCHOR" not in codes(by=["cohort_day"]) and "DATED_BEFORE_ANCHOR" not in codes(by=["cohort_day", "life_day"], measures=["units@D7"])
    assert dict(books({"measures": ["units@life(0, 23, hour)"], "by": ["stage_day"], "fill": False})) == {"new": 6, "returning": 32, None: 9}


@pytest.mark.parametrize(("window", "want", "period"), [("0, 0", 1, "2026-06-10"), ("0, 2", 3, "2026-06-10"), ("-24, -1", 4, "2026-06-10"), ("0, 2", 3, None), ("0, 2", 0, "2026-06-09"),
                                                        ("0, 0", 1 + 8, "2026-06-01")])
def test_an_event_may_lie_outside_the_days_of_the_period(con, backend, window, want, period):
    """A visit at 23:00 on 9 June that the log dates on the 10th (an event of the period of the 10th): sales, which name no `time`, half an hour
    later (1), at 01:00 on the 10th (2) and the evening before (4). A visit without a time is at the midnight of its day, 1 June: 8, ten minutes later."""
    con.execute("CREATE OR REPLACE TABLE od_visits AS SELECT * FROM (VALUES (1, DATE '2026-06-10', TIMESTAMP '2026-06-09 23:00'), (1, DATE '2026-06-01', NULL)) v(person, booked, ts)")
    con.execute("""CREATE OR REPLACE TABLE od_sales AS SELECT * FROM (VALUES (1, 1, TIMESTAMP '2026-06-09 23:30'), (2, 1, TIMESTAMP '2026-06-10 01:00'),
        (4, 1, TIMESTAMP '2026-06-08 23:30'), (8, 1, TIMESTAMP '2026-06-01 00:10')) s(units, person, ts)""")
    con.execute("CREATE OR REPLACE TABLE od_ones AS SELECT 1 AS id, DATE '2026-01-01' AS joined")
    tables = backend.load(["od_visits", "od_sales", "od_ones"])
    model = build({"name": "visits", "tables": {"od_ones": {"key": "id"}}, "entity": {"table": "od_ones", "key": "id", "anchor": "joined"},
                   "facts": {"visits": {"table": "od_visits", "date": "booked", "time": "ts", "entity": "person"}, "sales": {"table": "od_sales", "date": "ts", "entity": "person"}},
                   "measures": {"v": {"fact": "visits", "agg": "count"}, "u": {"fact": "sales", "agg": "sum", "expr": "units"}}})
    q = {"measures": [f"u@each(v)@life({window}, hour)"], "as_of": "2026-06-30", **({"period": [period, "2026-06-10"]} if period else {})}
    q |= {"period": ["2026-06-09", "2026-06-09"]} if period == "2026-06-09" else {}
    if period is None:
        want += 8
    assert backend.query(Engine(model, tables, dialect=backend.name).compile(q).sql) == [(want,)]
    assert Evaluator(model, con, Data(model, con)).answer(q) == [(want,)]


def test_an_event_is_old_enough_when_its_own_hours_are_over(con, backend):
    """A visit dated 1 March at 12:00 on 4 March, sales 2 hours (1) and 23 hours (2) after it: its 24 hours end on 5 March at 12:00, so as of the 4th it is
    not counted, though its date is old enough, and from the 5th it is; its first 48 hours are over on the 6th. A visit dated and timed on 2 March (4)."""
    con.execute("CREATE OR REPLACE TABLE od_calls AS SELECT * FROM (VALUES (1, DATE '2026-03-01', TIMESTAMP '2026-03-04 12:00'), (2, DATE '2026-03-02', TIMESTAMP '2026-03-02 09:00')) v(person, booked, ts)")
    con.execute("""CREATE OR REPLACE TABLE od_after AS SELECT * FROM (VALUES (1, 1, TIMESTAMP '2026-03-04 14:00'), (2, 1, TIMESTAMP '2026-03-05 11:00'),
        (4, 2, TIMESTAMP '2026-03-02 10:00')) s(units, person, ts)""")
    con.execute("CREATE OR REPLACE TABLE od_both AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01')) p(id, joined)")
    tables = backend.load(["od_calls", "od_after", "od_both"])
    model = build({"name": "calls", "tables": {"od_both": {"key": "id"}}, "entity": {"table": "od_both", "key": "id", "anchor": "joined"},
                   "facts": {"calls": {"table": "od_calls", "date": "booked", "time": "ts", "entity": "person"}, "sales": {"table": "od_after", "date": "ts", "entity": "person"}},
                   "measures": {"v": {"fact": "calls", "agg": "count"}, "u": {"fact": "sales", "agg": "sum", "expr": "units"}}})
    for window, as_of, want in (("0, 23, hour", "2026-03-02", 0), ("0, 23, hour", "2026-03-03", 4), ("0, 23, hour", "2026-03-04", 4), ("0, 23, hour", "2026-03-05", 7), ("0, 47, hour", "2026-03-05", 4),
                                ("0, 47, hour", "2026-03-06", 7), ("-4, -1, hour", "2026-03-04", 0), ("0, 23, hour)@shift(-1, month", "2026-04-04", 4), ("0, 23, hour)@shift(-1, month", "2026-04-05", 7)):
        q = {"measures": [f"u@each(v)@life({window})"], "as_of": as_of}
        assert backend.query(Engine(model, tables, dialect=backend.name).compile(q).sql) == [(want,)] == Evaluator(model, con, Data(model, con)).answer(q), q
    told = lambda **q: [n for n in Engine(model).compile({"measures": ["u@each(v)@life(0, 23, hour)"], "as_of": "2026-03-04", **q}).notes if "though its date" in str(n)]
    assert [n.code for n in told()] == ["PARTLY_LIVED"] and not told(measures=["u@each(v)@D1"])


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_the_day_of_an_event_s_time_is_read_on_every_database(dialect):
    """The day of the event's own time stands beside its date in the statement, with a shift back too; where the time is the date there is no such column."""
    raw = {"name": "calls", "tables": {"od_both": {"key": "id"}}, "entity": {"table": "od_both", "key": "id", "anchor": "joined"},
           "facts": {"calls": {"table": "od_calls", "date": "booked", "time": "ts", "entity": "person"}, "sales": {"table": "od_after", "date": "ts", "entity": "person"}},
           "measures": {"v": {"fact": "calls", "agg": "count"}, "w": {"fact": "sales", "agg": "count"}, "u": {"fact": "sales", "agg": "sum", "expr": "units"}}}
    engine = Engine(build(raw), dialect=dialect)
    for ref, there in (("u@each(v)@life(0, 23, hour)", True), ("u@each(v)@life(0, 23, hour)@shift(-1, month)", True), ("u@each(w)@life(0, 23, hour)", False)):
        assert ("__event_day" in engine.compile({"measures": [ref], "as_of": "2026-04-05"}).sql) is there, (dialect, ref)
