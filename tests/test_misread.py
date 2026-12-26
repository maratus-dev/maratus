"""Requests a real model sent again and again: each refusal names what to write instead, and what it names is answered."""
from __future__ import annotations

import json
import re

import pytest

from maratus import QueryError
from maratus.errors import UnknownDimension, UnknownMeasure

AS_OF = {"as_of": "2026-04-30"}


def refused(engine, request) -> QueryError:
    with pytest.raises(QueryError) as e:
        engine.compile({**request, **AS_OF})
    return e.value


@pytest.mark.parametrize(("given", "span"), [
    ({"between": ["2026-01-01", "2026-02-01"]}, ["2026-01-01", "2026-02-28"]), (["2026-01", "2026-02"], ["2026-01-01", "2026-02-28"]), ("2026-02", ["2026-02-01", "2026-02-28"]),
    (["2026-01", "2026-03"], ["2026-01-01", "2026-03-31"]),               # months apart: no one span, the example's
    ({"gt": "2026-01"}, ["2026-01-01", "2026-03-31"]), ("soon", ["2026-01-01", "2026-03-31"])])
def test_cohorts_chosen_in_filters_are_sent_to_the_key_that_chooses_them(engine, given, span):
    """The key `cohort` with the days the filter meant: a filter on cohort_month = February is the cohort of 1 to 28 February, not of its first day."""
    request = {"measures": ["buyers"], "by": ["cohort_month"], "filters": {"cohort_month": given}}
    said = str(refused(engine, request))
    assert json.loads("{" + re.search(r'"cohort": \[[^]]*\]', said)[0] + "}") == {"cohort": span}
    engine.compile({"measures": ["buyers"], "by": ["cohort_month"], "cohort": span, **AS_OF})


def test_the_word_formulas_among_the_measures(engine):
    e = refused(engine, {"measures": ["orders", "formulas"], "formulas": {"share": "buyers / orders"}})
    assert isinstance(e, UnknownMeasure) and "name in `measures` what it gives: share" in str(e)
    assert [a.request["measures"] for a in e.alternatives] == [["orders", "share"]]


def test_a_modifier_without_its_measure(engine):
    e = refused(engine, {"measures": ["orders@paid", "relative_change(-1, month)"], "by": ["month"]})
    assert isinstance(e, UnknownMeasure) and str(e).endswith("written after a measure: orders@paid@relative_change(-1, month)")
    assert [a.request["measures"] for a in e.alternatives] == [["orders@paid", "orders@paid@relative_change(-1, month)"]]
    assert "revenue@delta(-1, month)" in str(refused(engine, {"measures": ["delta(-1, month)"]}))       # no measure to stand after: an example


def test_a_formula_among_the_measures(engine):
    said = str(refused(engine, {"measures": ["buyers@life(1, 29)/new_customers"], "by": ["cohort_month"]}))
    engine.compile({**json.loads("{" + said.split("`measures` names: ", 1)[1] + "}"), "by": ["cohort_month"], **AS_OF})


@pytest.mark.parametrize(("formula", "name"), [("expected_low(orders, 4, 2)", "expected_low"), ("expected_high(orders, 4, 2, mad)", "expected_high"), ("expected(orders, 4)", "expected"),
                                               ("zscore(orders, 4)", "zscore"), ("backtest_mae(orders, 1, naive)", "backtest_mae"), ("forecast(orders, 1, naive)", "forecast")])
def test_a_calculation_is_refused_by_its_own_name(engine, formula, name):
    """expected_low was called `low` and, without a date, `anomaly`; a backtest `forecast`: words the request does not hold (26 Dec 2026)."""
    for by in (["month", "week"], ["country"]):
        said = str(refused(engine, {"measures": ["f"], "formulas": {"f": formula}, "by": by, "period": ["2026-01-01", "2026-04-30"]}))
        assert said.startswith(f"{name}(...) goes along "), said


def test_the_plus_of_an_open_window_is_no_sum(engine):
    """`@DAY29+`, a life from a day on, was taken for a formula on 25 Dec 2026, and the request refused."""
    for ref in ("revenue@DAY29+", "revenue@DAY2+@paid", "arpu@paid@DAY2+"):
        engine.compile({"measures": [ref], **AS_OF})
    assert str(refused(engine, {"measures": ["revenue @ DAY2+"]})).endswith("did you mean revenue@DAY2+?")
    assert "only DAY2+ is open" in str(refused(engine, {"measures": ["revenue@D2+"]})) and "a formula has a name" in str(refused(engine, {"measures": ["revenue@DAY2++orders"]}))


def test_a_value_per_customer_written_as_a_modifier(engine):
    define = {"march": {"measure": "orders", "period": ["2026-03-01", "2026-03-31"]}}
    said = str(refused(engine, {"measures": ["new_customers@march"], "define": define}))
    engine.compile({"measures": ["new_customers"], "define": define, "filters": json.loads(said.split("goes in `filters`: ", 1)[1]), **AS_OF})


def test_a_period_written_as_a_mapping(engine):
    said = str(refused(engine, {"measures": ["orders"], "period": {"from": "2026-03-01", "to": "2026-03-31"}}))
    assert said == 'period: expected two dates in a list, the first and the last day, both counted: ["2026-03-01", "2026-03-31"]'


@pytest.mark.parametrize("where", ["by", "filters"])
def test_a_measure_where_a_dimension_stands(engine, where):
    """What it says to define is answered, and is a value for each customer."""
    e = refused(engine, {"measures": ["buyers"], **({"by": ["orders"]} if where == "by" else {"filters": {"orders": {"gt": 1}}})})
    assert isinstance(e, UnknownDimension) and "it is a measure" in str(e) and ("`having`" in str(e)) == (where == "filters") and "for each customer_id" in str(e)
    define = json.loads(str(e).split("`define` that value: ", 1)[1])
    notes = engine.compile({"measures": ["buyers"], "by": ["orders_of_each"], "define": define, "period": ["2026-02-01", "2026-02-28"], **AS_OF}).notes
    assert any("orders_of_each (orders per customer_id of customers in the request's period)" in str(n) for n in notes)      # whose value: never read as a value of a row


@pytest.mark.parametrize(("formula", "instead"), [("orders / shift(-1, month) - 1", "revenue@shift(-1, month)"), ("relative_change(-1, month)", "revenue@relative_change(-1, month)")])
def test_a_modifier_called_as_a_function(engine, formula, instead):
    said = str(refused(engine, {"measures": ["g"], "formulas": {"g": formula}, "by": ["month"]}))
    assert said.endswith(f"written after a measure: {instead}")


def test_a_nested_measure_with_a_condition_of_its_own(engine):
    said = str(refused(engine, {"measures": ["x"], "define": {"x": {"of": "revenue", "agg": "max", "per": "country", "filters": {"status": "refunded"}}}}))
    define = json.loads("{" + said[said.index('"define"'):].replace("...", '{"status": "refunded"}') + "}")
    engine.compile({"measures": ["x"], **define, **AS_OF})
    said = str(refused(engine, {"measures": ["x"], "define": {"x": {"of": "revenue", "agg": "max", "per": "country", "fact": "orders"}}}))
    assert said.endswith("over the rows of `of`: leave `fact` out")


@pytest.mark.parametrize("name", ["snapshot", "cohort", "period"])
def test_a_formula_may_be_called_as_a_key_of_the_request(engine, con, name):
    """A request that names its own formula `snapshot` asks for it (a question of the schools' data did, and was refused on 25 Dec 2026); the same word without one is a key."""
    asked = engine.compile({"measures": ["orders", name], "formulas": {name: "orders + 1"}, **AS_OF})
    orders, own = con.execute(asked.sql).fetchone()
    assert (asked.columns, own) == (("orders", name), orders + 1)
    engine.compile({"measures": [name], "define": {name: {"of": "orders", "filters": {"country": ["DE"]}}}, **AS_OF})
    assert f"`{name}` is a key of the request" in str(refused(engine, {"measures": ["orders", name]}))
