"""The groups of a nested measure with a window over dates in its formula, and `@ignore(period)` beside it (SEMANTICS section 5):
a measure that lifts nothing but `period` makes groups with the rows it has, so the answer is the one without `period`.
Every number below was counted by hand from the rows of DATA.

    in force on 31 Dec 2025: organisations 1, 2, 4, 5     events in the 30 days up to it (2 to 31 Dec): organisation 1
    in force on 31 Oct: 1, 2, 4     events 2 to 31 Oct: none        on 30 Nov: 1, 2, 4     events 1 to 30 Nov: 4"""
from __future__ import annotations

import re

import duckdb
import pytest

from maratus import Engine, build
from maratus.builder.core import _Core
from maratus.compiler import compile_query
from maratus.invariants import invariants

DATA = """
CREATE TABLE orgs AS SELECT * FROM (VALUES (1, 'DE', DATE '2024-01-01'), (2, 'DE', DATE '2024-01-01'), (3, 'FR', DATE '2024-02-01'),
                                           (4, 'FR', DATE '2025-06-01'), (5, 'FR', DATE '2025-12-01')) v(id, country, joined);
CREATE TABLE subs AS SELECT * FROM (VALUES (1, DATE '2024-01-05', NULL::DATE), (2, DATE '2024-01-05', NULL), (3, DATE '2024-02-05', DATE '2024-06-01'),
                                           (4, DATE '2025-06-10', NULL), (5, DATE '2025-12-05', NULL)) v(org, s, e);
CREATE TABLE ev AS SELECT * FROM (VALUES (1, DATE '2025-12-20', 30), (1, DATE '2025-03-01', 10), (2, DATE '2025-05-01', 20),
                                         (3, DATE '2024-03-01', 5), (4, DATE '2025-11-15', 40)) v(org, d, amount)"""
SILENT = "CASE WHEN {} > 0 AND coalesce({}, 0) = 0 THEN 1 ELSE 0 END"
AS_OF = "2025-12-31"
YEAR, AUTUMN, SPRING = ["2025-01-01", "2025-12-31"], ["2025-10-01", "2025-12-31"], ["2025-03-01", "2025-06-30"]


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    return con


def model(formula: str, agg: str = "sum", per: str | list[str] = "entity", **more):
    """A model with the nested measure `x` = {agg, of: f, per}, f the formula."""
    return build({"entity": {"table": "orgs", "key": "id", "anchor": "joined"},
                  "facts": {"subs": {"table": "subs", "from": "s", "to": "e", "entity": "org"}, "ev": {"table": "ev", "date": "d", "entity": "org"},
                            "orgs": {"table": "orgs", "date": "joined", "entity": "id"}},
                  "dimensions": {"country": {"table": "orgs"}, "org": {"table": "orgs", "expr": "id"}},
                  "measures": {"live": {"fact": "subs", "agg": "count"}, "events": {"fact": "ev", "agg": "count"},
                               "amount": {"fact": "ev", "agg": "sum", "expr": "amount"}, "biggest": {"fact": "ev", "agg": "max", "expr": "amount"},
                               "f": {"expr": formula}, "x": {"agg": agg, "of": "f", "per": per}, **more}})


@pytest.fixture(scope="module")
def ask(con):
    """The rows of a request for `x` over a formula."""
    def ask(formula: str, agg: str = "sum", **request) -> list[tuple]:
        return [tuple(r) for r in Engine(model(formula, agg), con=con).run({"measures": ["x"], "as_of": AS_OF, **request}).rows]
    return ask


@pytest.mark.parametrize("live, events", [("live@ignore(period)", "events@ignore(period)@last(30, day)"), ("live@ignore(period)", "events@last(30, day)"),
                                          ("live", "events@ignore(period)@last(30, day)")])
def test_who_has_no_row_in_the_window_is_a_group_with_a_period_as_without(ask, live, events):
    """Organisations 2, 4 and 5 hold a subscription on 31 December and have no event in the 30 days up to it: 3 with a period that
    ends there, as without one. (Groups of the window alone: organisation 1 only, and the answer 0.)"""
    formula = SILENT.format(live, events)
    assert ask(formula) == [(3,)]
    assert ask(formula, period=YEAR) == [(3,)]
    assert ask(formula, period=AUTUMN) == [(3,)]


def test_the_request_compiles_on_every_dialect_with_the_groups_of_both_parts():
    """The groups come from the subscriptions and from the events: both tables are read in every dialect."""
    m = model(SILENT.format("live@ignore(period)", "events@ignore(period)@last(30, day)"))
    for d in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        sql = compile_query(m, {"measures": ["x"], "by": ["month"], "period": AUTUMN, "as_of": AS_OF}, dialect=d).sql.lower()
        assert re.search(r"\bsubs\b", sql) and re.search(r"\bev\b", sql), d


def test_a_period_that_every_part_lifts_changes_nothing(ask):
    """A period that ends long before: both parts are read up to as_of all the same."""
    formula = SILENT.format("live@ignore(period)", "events@ignore(period)@last(30, day)")
    assert ask(formula, period=SPRING) == ask(formula) == [(3,)]


def test_by_month_each_row_has_its_window_and_the_groups_in_force_at_its_end(ask):
    """October: 1, 2, 4 in force, no event. November: 1, 2, 4 in force, 4 has one: 2. December: 1, 2, 4, 5 in force, 1 has one: 3.
    (In force on as_of in every row: 4 and 3 and 3; groups of the windows alone: 0, 0, 0.)"""
    formula = SILENT.format("live@ignore(period)", "events@ignore(period)@last(30, day)")
    rows = ask(formula, by=["month"], period=AUTUMN)
    assert [r[1] for r in rows] == [3, 2, 3] and [r[0].month for r in rows] == [10, 11, 12]
    assert rows == ask(formula, by=["month"])[-3:]


def test_an_average_over_every_customer_the_ratio_has_a_divisor_for(ask):
    """The share of the last 28 days (4 to 31 December) in all a customer ever paid: 30 / 40, 0 / 20, 0 / 5, 0 / 40: 0.1875 with
    `period` and without. (Groups of the window alone: 0.75; of the period's customers: 0.25.)"""
    formula = "amount@last(28, day) / amount@ignore(period)"
    assert ask(formula, "avg") == ask(formula, "avg", period=YEAR) == [(pytest.approx(0.1875),)]


def test_a_measure_that_lifts_a_filter_or_a_key_makes_no_group(ask):
    """Under country = DE the groups are customers of DE: `live@ignore(period)` adds organisation 2 to the window's 1, `live@ignore(period, country)`
    (5 with a subscription somewhere, 3 of them in FR) and `live@total` add none."""
    window = " + coalesce(events@ignore(period)@last(30, day), 0)"
    request = {"filters": {"country": "DE"}, "period": YEAR}
    assert ask("live@ignore(period)" + window, "count", **request) == [(2,)]
    assert ask("live@ignore(period, country)" + window, "count", **request) == [(1,)]
    assert ask("live@total" + window, "count", **request) == [(1,)]
    assert ask("live@ignore(period)@total" + window, "count", **request) == [(1,)]


def test_without_a_window_the_groups_are_those_of_the_measures_that_keep_the_period(ask):
    """What customers of October to December (1 and 4) paid in all their life: 40 and 40, `events` keeping the period. A formula that only lifts it
    takes every customer who ever paid, (40 + 20 + 5 + 40) / 4, with a window beside it or without (40 without one until 23 Dec 2026)."""
    assert ask("CASE WHEN events > 0 THEN amount@ignore(period) END", "avg", period=AUTUMN) == [(40,)]
    assert ask("amount@ignore(period) + 0", "avg", period=AUTUMN) == [(26.25,)]
    assert ask("amount@ignore(period) + 0 * amount@last(28, day)", "avg", period=AUTUMN) == [(26.25,)]


def test_the_property_no_period_holds_and_catches_the_old_rule(con, monkeypatch):
    """`invariants` with such a request compares it with the one without `period`; an engine that takes the groups of the window
    alone is caught. A measure of the formula that `period` cuts makes the comparison meaningless: not made."""
    engine = Engine(model(SILENT.format("live@ignore(period)", "events@ignore(period)@last(30, day)")), con=con)

    def problems(e: Engine = engine) -> list[tuple[str, ...]]:
        request = {"measures": ["x"], "by": ["month"], "period": AUTUMN, "as_of": AS_OF}
        return [o.problems for o in invariants(e.model, e.compile, e._rows, e.dialect.finish, request, "no period").outcomes]
    assert problems() == [()]
    assert problems(Engine(model(SILENT.format("live", "events@ignore(period)@last(30, day)")), con=con)) == []
    new = _Core.makes_rows
    monkeypatch.setattr(_Core, "makes_rows", lambda self, i: new(self, i) and (i.windowed or self.span(i) == self.q.period))
    [found] = problems()
    assert len(found) == 3 and "x: row (2025-10-01): 0, without the period 3" in found


ORGS = {"orgs_n": {"fact": "orgs", "agg": "count"}}


def notes(con, formula: str, agg: str = "sum", per: str | list[str] = "entity", **request) -> tuple[list[tuple], list[str]]:
    """(the rows, the texts of the notes NO_ROWS_NO_GROUP) of `x` over the formula, in a model that counts organisations too."""
    m = model(formula, agg, per, **ORGS)
    got = Engine(m, con=con).run({"measures": ["x"], "as_of": AS_OF, **request})
    return [tuple(r) for r in got.rows], [str(n) for n in got.notes if n.code == "NO_ROWS_NO_GROUP"]


@pytest.mark.parametrize("test", ["events = 0", "events <= 0", "events < 1", "coalesce(events, 0) = 0", "NOT events > 0", "coalesce(amount, 0) = 0",
                                  "biggest IS NULL", "coalesce(biggest, 0) = 0"])
def test_who_has_no_rows_at_all_is_asked_for_and_not_counted_a_note_says_so(con, test):
    """Organisation 5 never had an event: 1 organisation without events for a reader, 0 by the groups, and the note."""
    rows, said = notes(con, f"CASE WHEN {test} THEN 1 ELSE 0 END")
    assert rows == [(0,)] and len(said) == 1 and "`orgs_n > 0 AND ...`" in said[0], said
    assert len(notes(con, f"if({test}, 1, 0)")[1]) == 1


def test_the_note_is_gone_once_a_measure_of_the_entity_table_is_there(con):
    """What the note says to write: 1."""
    assert notes(con, "CASE WHEN orgs_n > 0 AND events = 0 THEN 1 ELSE 0 END") == ([(1,)], [])


@pytest.mark.parametrize("formula, agg", [
    ("CASE WHEN live > 0 AND events = 0 THEN 1 ELSE 0 END", "sum"),        # without rows of both: 0, nothing is lost
    ("CASE WHEN live = 0 THEN NULL ELSE events / live END", "avg"),        # ... empty: no value to aggregate
    ("CASE WHEN events = 0 THEN 0 ELSE amount / events END", "avg"),       # ... a guard against a division, not a question
    ("amount / nullif(events, 0)", "avg"), ("events + 1", "avg"),          # no test of a measure
    ("CASE WHEN events > 1 THEN 1 ELSE 0 END", "sum")])
def test_no_note_where_nobody_asks_for_the_groups_without_rows(con, formula, agg):
    assert notes(con, formula, agg)[1] == []


def test_a_cut_inside_the_period_asks_for_no_group_that_is_not_there(con):
    """Who had an event from 10 October to 30 November, asked over October to December: `period` lifted or not, the days are the same and nobody is lost. From
    1 September on somebody would be, one with an event in September alone, were the groups not those of the measure that lifts the period; beside one that keeps it
    they are not, and the note says so."""
    lifted = "CASE WHEN events@ignore(period)@after(2025-{})@before(2025-12-01) > 0 THEN 1 ELSE 0 END"
    kept = "CASE WHEN events@after(2025-10-10)@before(2025-12-01) > 0 THEN 1 ELSE 0 END"
    assert notes(con, lifted.format("10-10"), period=AUTUMN) == notes(con, kept, period=AUTUMN) and notes(con, kept, period=AUTUMN)[1] == []
    assert notes(con, lifted.format("09-01"), period=AUTUMN)[1] == []
    beside = "CASE WHEN events@ignore(period)@after(2025-09-01)@before(2025-12-01) > 0 AND events < 5 THEN 1 ELSE 0 END"
    assert len(notes(con, beside, period=AUTUMN)[1]) == 1


def test_under_a_period_the_note_says_how_to_lift_it(con):
    """Without an event from October to December: 2, 3 and 5. A measure that lifts the period makes no group without a window: 0,
    and the note; beside a window it does (the 92 days up to 31 December are the period): 3."""
    rows, said = notes(con, "CASE WHEN orgs_n@ignore(period) > 0 AND events = 0 THEN 1 ELSE 0 END", period=AUTUMN)
    assert rows == [(0,)] and len(said) == 1 and "beside a window over dates" in said[0]
    assert notes(con, "CASE WHEN orgs_n > 0 AND events = 0 THEN 1 ELSE 0 END", period=AUTUMN) == ([(1,)], [])       # of who joined in it: 5
    assert notes(con, "CASE WHEN orgs_n@ignore(period) > 0 AND events@last(92, day) = 0 THEN 1 ELSE 0 END", period=AUTUMN) == ([(3,)], [])
    assert len(notes(con, "CASE WHEN coalesce(events@last(30, day), 0) = 0 THEN 1 ELSE 0 END")[1]) == 1      # the window's groups alone


def test_per_a_dimension_and_per_a_day(con):
    """Per country the table of organisations has every country; a day without rows has no table."""
    formula = "CASE WHEN events = 0 THEN 1 ELSE 0 END"
    assert "`orgs_n > 0 AND ...`" in notes(con, formula, per="country")[1][0]
    assert "has to come from a measure that has rows for it" in notes(con, formula, per="day")[1][0]
    assert notes(con, "CASE WHEN orgs_n > 0 AND events = 0 THEN 1 ELSE 0 END", per="country")[1] == []
