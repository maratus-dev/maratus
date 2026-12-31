"""One request asked twice: as the compiler writes it, and with everything that only saves work turned off (savings.py). The rows must be the same.

SQLite runs its whole suite a second time with the optimisations off, and NoREC compares a query with a form of it the database cannot optimise. Here the
engine is held against itself, so no reference evaluator is needed, and the corpus may be any request there is. On 25 December 2026 a change that reads fewer
days of a fact lost up to three days of a life window under a shift, in silence; these tests fail on it (`moved_lives`, tests/mutations/facts.py).

What is turned off, each by its name, because the rows it leaves out are left out again further on, or the same rows are only made another way:

- days_read: the first and the last day a fact's rows are read on, the stretches of days read apart, the day a state must hold on, the days of `time`;
- own_days: a shifted row, and a month of a filter, asked by the row's own day; without it the moved date and the month of each row are asked;
- known_day: the last day a fact of whole periods is known on as a literal; without it a CTE read by every row;
- filters_early: the request's filters in the CTE of the fact; without it each measure asks them of the rows it reads, as beside one with @ignore;
- values_met, values_together: which values a dimension per value is counted for, and several of them by one GROUP BY;
- months_first, days_first, spans_first: rows added up by the month, the day, the span before they meet a window, a month, a running total;
- starts_less_ends: the exact numbers of a state added at the start and taken away at the end; without it added up in blocks of days, as doubles nobody told of;
- one_sort: the nearest row that fits found in one sort; text_days: a bound asked of the text a date is made from;
- total_beside, written_once: the total rows from the scan of the rows; equal CTEs written once.

What carries meaning, and so stays on:

- the last day read: no row after as_of (after the last day known, of a fact with a `watermark` or a `grain`) is there for a measure that counts a row on
  its own date, and only the bound of the fact's CTE says so (builder/conditions.cut_to_known). `days_read` keeps as_of and drops the rest;
- the days of a drill and of the rows a rollup lacks, which are the answer itself; and `longest` of a dimension, a promise of the model by which rows farther
  away are not counted: with `days_read` off nothing is far away, and data that break the promise answer otherwise (no model here has one);
- which rollup is read: a rollup may be older than the rows, and the tests of rollups hold it to the rows;
- the one reading of a fact for min_group and its inner statement (`shared_rows`): off, DuckDB 2.0.1 itself answers wrong from the two copies.

Not compared: the notes, and the statement `run` sends for its probe. The other databases neither: most of these are chosen for DuckDB alone.
A saving that is right or wrong in both statements is not seen here, nor a wrong meaning: that is the reference evaluator's work."""
from __future__ import annotations

import datetime as dt
from collections import Counter

import compile_diff
import duckdb
import months_of_text
import pytest
import test_define_differential as defined
import test_differential as drawn
from conftest import DATA
from drawn_parts import EXAMPLES, parts, run_part
from hypothesis import event
from hypothesis import strategies as st
from test_empty_time import ORDERED, PLANS
from twice import compared, without

from maratus import Engine, build, load, savings
from maratus.number_kinds import with_numbers

MODELS = {"diff": lambda: drawn.DIFF_MODEL, "marked": lambda: drawn.MARKED_MODEL, "gaps": lambda: drawn.GAPS_MODEL, "min_group": lambda: drawn.MIN_GROUP_MODEL, "told": lambda: with_numbers(drawn.DIFF_MODEL, TOLD, "duckdb"),
          "order": lambda: build(ORDERED), "months": lambda: build(months_of_text.MODEL),
          "examples/shop/model.yaml": lambda: load(compile_diff.ROOT / "examples/shop/model.yaml")}
TOLD = [("subscriptions", "mrr", "INTEGER")]      # the types a data profile would tell of the numbers a state adds up
AS_OF = "2026-04-30"         # of a request of the corpus that names no day: the day after the last of the shop's data but for a few rows


@pytest.fixture(scope="module")
def answers():
    """(model, request, the savings to leave out) -> what became of the request, and what differs."""
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(drawn.DIRT)
    con.execute(months_of_text.DATA)
    con.execute("CREATE TABLE et_owners AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-01'), (3, DATE '2026-03-01')) o(id, joined)")
    con.execute("CREATE TABLE et_plans AS SELECT * FROM (VALUES " + ", ".join(
        f"({o}, {u}, DATE '{d}', CAST({repr(f'{d} {t}:00') if t else 'NULL'} AS TIMESTAMP), '{p}')" for o, u, d, t, p in PLANS) + ") s(owner, units, day, clock, plan)")
    engines: dict[str, Engine] = {}

    def ask(model: str, req: dict, *off: savings.Saving):
        if model not in engines:
            engines[model] = Engine(MODELS[model]())
        return compared(engines[model], con, {"as_of": AS_OF, **req}, *off)
    yield ask
    con.close()


# ---- the corpus of compile_diff.py: every control and saved request of the shop's model, every measure and dimension of it, the clock, trims, intervals

CORPUS = 6                   # parts, some 100 requests each


@pytest.mark.parametrize("part", range(CORPUS))
def test_the_corpus_answers_alike_without_what_saves_work(answers, part):
    items = [x for one in (compile_diff.control_items(), compile_diff.shop_items()) for x in one[1] if x[1] in MODELS][part::CORPUS]
    became, wrong = Counter(), []
    for origin, model, req in items:
        what, differs = answers(model, {k: v for k, v in req.items() if k != compile_diff.FEATURES})
        became[what] += 1
        if differs:
            wrong.append(f"{origin}: {req}\n    {differs}")
    assert not wrong, "\n".join(wrong)
    assert became["compared"] > len(items) // 5, became


# ---- drawn requests

LIVES, MOVES = ["D7", "D30", "D30", "DAY29", "DAY29+", "life(7, 13)", "life(20, 30)", "life(-3, 2)"], ["(-1, month)", "(-1, month)", "(-1, quarter)", "(1, month)", "(-1, fiscal_quarter)", "(-2, day)"]


@st.composite
def moved_lives(draw):
    """Windows of life, windows of dates and steps of life under a shift, as of any day: months of other lengths meet there."""
    def ref() -> str:
        m = draw(st.sampled_from(["revenue", "orders", "buyers", "carts", "refunds", "arpu", "new_customers", "tips"]))
        live = draw(st.sampled_from([*LIVES, "last(7, day)", "last(1, month)", "to_date(month)", ""]))
        moved = draw(st.sampled_from(["shift", "shift", "delta"])) + draw(st.sampled_from(MOVES))
        return "@".join(x for x in (m, live, moved, draw(st.sampled_from(["", "", "", "paid", "no_top1", "total"]))) if x)
    as_of = dt.date(2026, 2, 1) + dt.timedelta(days=draw(st.integers(0, 110)))
    req = {"measures": list(dict.fromkeys(ref() for _ in range(draw(st.integers(1, 3))))), "as_of": str(as_of),
           "by": draw(st.sampled_from([[], ["month"], ["week"], ["cohort_month"], ["day"], ["country"], ["life_week"], ["cohort_month", "life_week"], ["month", "channel"]]))}
    if draw(st.integers(0, 2)):
        first = as_of - dt.timedelta(days=draw(st.integers(0, 70)))
        req["period"] = [str(first), str(first + dt.timedelta(days=draw(st.integers(0, 80))))]
    if draw(st.integers(0, 3)) == 0:
        req["filters"] = {"month": draw(st.sampled_from([["2026-03"], ["2026-01", "2026-04"], {"gt": "2026-01"}, {"not": ["2026-02"]}]))}
    return req


KINDS = {"any": [("diff", drawn.requests), ("told", drawn.requests), ("marked", drawn.requests), ("gaps", drawn.gap_requests)],
         "windows": [("diff", drawn.window_requests), ("marked", drawn.window_requests)],
         "lives": [("diff", drawn.triangle_requests)], "moved": [("diff", moved_lives), ("marked", moved_lives)],
         "nested": [("diff", drawn.nested_requests), ("diff", defined.define_requests)], "sampled": [("diff", drawn.sampled_requests)],
         "small": [("min_group", drawn.min_group_requests), ("diff", drawn.others_requests), ("diff", drawn.shown_requests)], "months": [("months", months_of_text.requests)]}
SHARDS = parts(EXAMPLES)


# someone of 22 February is 29 days old on 23 March, and the rows were read up to the 20th for a day of 25 December 2026; the days of two shifts read apart; a drawn few of each saving
CASES = {
    "moved": [("diff", {"measures": ["revenue@D30@shift(-1, month)", "orders@DAY29@shift(-1, month)"], "by": ["month"], "period": ["2026-03-01", "2026-04-20"], "as_of": "2026-04-20"}),
              ("diff", {"measures": ["carts@D30@shift(-1, month)"], "by": [], "as_of": "2026-03-30"}),
              ("diff", {"measures": ["revenue", "revenue@shift(-1, quarter)"], "by": ["week"], "period": ["2026-04-20", "2026-04-26"], "as_of": "2026-04-30"}),
              # moved a month ahead the window ends on 2 March, not on as_of, and reads from 3 March: it was read from 26 March (0.0.1 and 0.0.2: 127 for 635)
              ("diff", {"measures": ["carts@last(1, month)@shift(1, month)"], "by": [], "period": ["2026-02-21", "2026-04-14"], "as_of": "2026-04-02"})],
    "months": [("months", {"measures": ["heads", "heads@shift(-1, year)", "held", "moves"], "by": ["unit"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-05-10", "totals": True})],
}


@pytest.mark.parametrize("shard", range(SHARDS))
@pytest.mark.parametrize("kind", KINDS)
def test_drawn_requests_answer_alike_without_what_saves_work(answers, kind, shard):
    def check(req):
        model, asked = req
        what, differs = answers(model, asked)
        if differs and asked.get("limit") and asked.get("sort"):         # two shares of 1.0 and 1.0000000000000002, summed in another order, tie at the cut: the rows before it
            what, differs = answers(model, {k: v for k, v in asked.items() if k != "limit"})
        event(what)
        assert differs is None, f"{model}: {asked}\n{differs}\nsavings that do it alone: {[s for s in savings.ALL if answers(model, asked, s)[1]]}"
    strategy = st.sampled_from(KINDS[kind]).flatmap(lambda x: st.tuples(st.just(x[0]), x[1]()))
    run_part(check, f"twice_{kind}", strategy, CASES.get(kind, []), EXAMPLES, shard, SHARDS)


# ---- the switch itself

CHOSEN = {        # a request each saving changes the statement of
    "days_read": ("diff", {"measures": ["revenue"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"]}),
    "own_days": ("diff", {"measures": ["revenue@shift(-1, month)"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"]}),
    "known_day": ("months", {"measures": ["moves"], "by": ["unit"]}),
    "filters_early": ("diff", {"measures": ["revenue"], "filters": {"country": ["DE"]}}),
    "values_met": ("months", {"measures": ["moves"], "by": ["unit_moves"], "period": ["2026-01-01", "2026-03-31"]}),
    "values_together": ("months", {"measures": ["moves"], "by": ["unit_moves", "unit_leavers"]}),
    "months_first": ("diff", {"measures": ["revenue@last(2, month)"], "by": ["month"]}),
    "spans_first": ("months", {"measures": ["counted"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"]}),
    "starts_less_ends": ("told", {"measures": ["mrr"], "by": ["month"]}),
    "one_sort": ("months", {"measures": ["back"], "by": ["unit"]}),
    "text_days": ("months", {"measures": ["heads"], "by": ["quarter"], "period": ["2025-01-01", "2026-03-31"]}),
    "total_beside": ("diff", {"measures": ["revenue"], "by": ["country"], "totals": True}),
    "days_first": ("diff", {"measures": ["revenue"], "by": ["month"]}),
    "written_once": ("diff", {"measures": ["avg_aov", "median_aov"], "by": ["month"]}),
}


@pytest.mark.parametrize("saving", savings.ALL)
def test_each_saving_can_be_turned_off_and_changes_the_statement(answers, saving):
    """Else the comparison above would hold a statement against itself: a saving whose switch nobody asks any more."""
    model, req = CHOSEN[saving]
    assert answers(model, req, saving) == ("compared", None)


def test_nothing_is_turned_off_outside_the_tests():
    assert savings.OFF == frozenset() and all(map(savings.saves, savings.ALL))
    with without("days_first"):
        assert not savings.saves("days_first") and savings.saves("days_read")
    assert savings.OFF == frozenset()


@pytest.mark.parametrize("window, first", [("last(1, month)", "2026-03-03"), ("last(14, day)", "2026-03-20"), ("to_date(month)", "2026-04-01")])
def test_a_window_moved_ahead_reads_its_first_days(window, first):
    """As of 2 April a window moved a month ahead ends on 2 March, whose own day is 2 April: the carts from `first` to 2 April, counted in the table."""
    con = duckdb.connect()
    con.execute(DATA)
    want = con.execute(f"SELECT count(*) FROM events WHERE event_type = 'cart' AND event_time >= DATE '{first}' AND event_time < DATE '2026-04-03'").fetchall()
    request = {"measures": [f"carts@{window}@shift(1, month)"], "by": [], "period": ["2026-02-21", "2026-04-14"], "as_of": "2026-04-02"}
    assert con.execute(Engine(MODELS["examples/shop/model.yaml"]()).sql(request)).fetchall() == want and want[0][0] > 0
    con.close()
