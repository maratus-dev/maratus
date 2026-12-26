"""A filter modifier on one side of a difference and the same condition as a filter of the request on the other
(docs/design/difference.md, "A modifier and a filter of the same condition"): no part where both count the same rows, one
part where that is not shown, two parts (as before) where the conditions are not the same. Every step is the reference
evaluator's answer to the request written out here; the parts are Shapley's, computed here over every order."""
from __future__ import annotations

import itertools

import pytest
from conftest import MODEL, shop_engine
from reference import Evaluator, with_roles

from maratus.difference import compile_difference, difference_rows
from maratus.model import load

AS_OF = "2026-04-01"
Q1, FEB_MAR = ["2026-01-01", "2026-03-31"], ["2026-02-01", "2026-03-31"]
BASE = {"by": ["country"], "as_of": AS_OF, "min_group": False}


def _answer(con, request: dict) -> dict[tuple, float]:
    """Row key (country) -> the reference evaluator's value."""
    ev = Evaluator(with_roles(load(MODEL)), con)
    return {tuple(r[:1]): float(r[1] or 0) for r in ev.answer(request)}


def _difference(backend, start: dict, end: dict):
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, start, end, engine.tables, engine.dialect)
    _, rows, notes = difference_rows(b, backend.query(b.sql))
    by_key: dict[tuple, list[float]] = {}
    for r in rows:
        by_key.setdefault(tuple(r[:1]), []).append(float(r[3] or 0))
    return b, by_key, [n for n in notes if n.code == "DIFFERENCE_PAIRED"]


@pytest.mark.parametrize("modifier_at_end", [True, False])
def test_a_filter_and_the_same_filter_modifier_are_no_part(con, backend, modifier_at_end):
    """revenue with the filter channel paid in Q1 against revenue@paid in February and March (and the other way): the
    filter and @paid count the same rows, so the one part is the period's; the start's and the end's values are the
    reference's answers to the two requests as written."""
    filtered = {**BASE, "measures": ["revenue"], "filters": {"channel": "paid"}, "period": Q1}
    modified = {**BASE, "measures": ["revenue@paid"], "period": FEB_MAR}
    start, end = (filtered, modified) if modifier_at_end else ({**modified, "period": Q1}, {**filtered, "period": FEB_MAR})
    b, rows, paired = _difference(backend, start, end)
    assert [d.label.split(":")[0] for d in b.differences] == ["period"]
    assert len(paired) == 1 and "channel in (paid)" in paired[0] and "@paid" in paired[0] and "count the same rows: no part" in paired[0]
    want_start, want_end = _answer(con, start), _answer(con, end)
    assert want_start and want_end
    for key in set(want_start) | set(want_end):
        start_value, part, end_value = rows[key]
        assert start_value == pytest.approx(want_start.get(key, 0.0))
        assert end_value == pytest.approx(want_end.get(key, 0.0))
        assert part == pytest.approx(end_value - start_value)


def test_a_pair_not_shown_to_count_the_same_rows_is_one_part(con, backend):
    """The same pair under @ignore(channel), which drops the request's filter on the channel and keeps the modifier's:
    one part, `filters: channel in (paid) -> @paid`, taking both together (here it is not 0: the two count other rows);
    with the period, two parts, each the Shapley value of the four requests in between written out here."""
    start = {**BASE, "measures": ["revenue@ignore(channel)"], "filters": {"channel": "paid"}, "period": Q1}
    end = {**BASE, "measures": ["revenue@ignore(channel)@paid"], "period": FEB_MAR}
    b, rows, paired = _difference(backend, start, end)
    assert b.differences[0].label == "filters: channel in (paid) -> @paid"
    assert len(b.differences) == 2 and "one part" in paired[0] and "@ignore(channel) is not a filter modifier" in paired[0]
    assert any(abs(r[1]) > 1 for r in rows.values()), "the filter and the modifier count other rows under @ignore"
    steps = [start, {**end, "period": Q1}, {**start, "period": FEB_MAR}, end]     # bit 0: the pair, bit 1: the period
    answers = [_answer(con, s) for s in steps]
    for key in set().union(*answers):
        values = [a.get(key, 0.0) for a in answers]
        want = [0.0, 0.0]
        orders = list(itertools.permutations(range(2)))
        for order in orders:
            on = 0
            for i in order:
                want[i] += (values[on | 1 << i] - values[on]) / len(orders)
                on |= 1 << i
        got = rows[key]
        assert got[0] == pytest.approx(values[0]) and got[-1] == pytest.approx(values[-1])
        assert got[1:3] == pytest.approx(want)


@pytest.mark.parametrize(("modifier", "filters"), [("completed", {"status": "completed"}), ("paid", {"channel": "organic"})])
def test_other_conditions_stay_two_parts(engine, modifier, filters):
    """A modifier with its own `where` (@completed: status <> 'refunded') is not compared with a filter, nor a modifier
    with a filter of other values: the modifier and the filter are two parts, as before."""
    start = {**BASE, "measures": ["revenue"], "filters": filters, "period": Q1}
    end = {**BASE, "measures": [f"revenue@{modifier}"], "period": Q1}
    b = compile_difference(engine.model, start, end, engine.tables, engine.dialect)
    assert [d.kind for d in b.differences] == ["modifier", "condition"]
    assert not [n for n in b.notes if n.code == "DIFFERENCE_PAIRED"]


def test_a_pair_in_a_joined_measure_is_its_conditions_again(con):
    """orders@D7 with the filter channel paid against purchase.bought@paid: the funnel's step takes no life window, so
    the measure's differences are one part (with @paid in it), and the filter is a part of its own again; no note of a
    pair. The parts add up to the reference's end less its start."""
    from maratus import Engine
    engine = Engine.from_file(MODEL, con=con)
    start = {"measures": ["orders@D7"], "filters": {"channel": "paid"}, "as_of": AS_OF}
    end = {"measures": ["purchase.bought@paid"], "as_of": AS_OF}
    result = engine.difference(start, end)
    assert [r[1] for r in result.rows] == ["start: orders@D7", "measure: orders@D7 -> purchase.bought@paid", "filters: channel in (paid) removed",
                                           "end: purchase.bought@paid"]
    assert [n.code for n in result.notes if n.code.startswith("DIFFERENCE")] == ["DIFFERENCE_JOINED", "DIFFERENCE_PARTS"]
    ev = Evaluator(with_roles(load(MODEL)), con)
    want_start, want_end = ev.answer(start)[0][0], ev.answer(end)[0][0]
    values = [r[2] for r in result.rows]
    assert values[0] == pytest.approx(want_start) and values[-1] == pytest.approx(want_end)
    assert sum(values[1:-1]) == pytest.approx(want_end - want_start)
