"""INTERVAL_TIED_THRESHOLD: the rows whose trim's or cap's threshold sits between scores that many entities share (docs/design/noise.md, step
26). What counts is a step of the scores near the quantile: not that the score is a count, and not that some scores tie."""
from __future__ import annotations

import datetime as dt
from fractions import Fraction
from itertools import count, pairwise

import duckdb
import pytest
from hypothesis import event, example, given, settings
from hypothesis import strategies as st
from thresholds_ref import Threshold

from maratus import Engine, build

Z = 1.959963984540054
CODE = "INTERVAL_TIED_THRESHOLD"
MODEL = {
    "name": "tied", "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"buys": {"table": "buys", "date": "day", "entity": "id"}}, "dimensions": {"shop": {"table": "buys"}},
    "modifiers": {"few": {"trim": {"measure": "orders", "drop_above": 0.8}}, "low": {"trim": {"measure": "orders", "drop_below": 0.2}}, "both": {"trim": {"measure": "orders", "drop_below": 0.2, "drop_above": 0.99}},
                  "capped": {"cap": {"measure": "orders", "quantile": 0.8}}, "top20": {"trim": {"measure": "orders", "drop_largest": 20}}, "cheap": {"trim": {"measure": "paid", "drop_above": 0.8}}, "dear": {"trim": {"measure": "paid", "drop_below": 0.2}},
                  "middle": {"trim": {"measure": "paid", "drop_below": 0.2, "drop_above": 0.99}},
                  "half": {"trim": {"measure": "orders", "drop_above": 0.5}}, "half_low": {"trim": {"measure": "orders", "drop_below": 0.5}}, "half_capped": {"cap": {"measure": "orders", "quantile": 0.5}},
                  "paid_capped": {"cap": {"measure": "paid", "quantile": 0.8}}, "net_capped": {"cap": {"measure": "net", "quantile": 0.8}}},
    "measures": {"orders": {"fact": "buys", "agg": "count"}, "paid": {"fact": "buys", "agg": "sum", "expr": "amount"},
                 "buyers": {"fact": "buys", "agg": "count_distinct", "expr": "id"}, "apiece": {"expr": "orders / buyers"},
                 "avg_orders": {"agg": "avg", "of": "orders", "per": "entity"}, "avg_paid": {"agg": "avg", "of": "paid", "per": "entity"}, "few_inside": {"agg": "avg", "of": "orders@few", "per": "entity"},
                 "shop_apiece": {"agg": "avg", "of": "apiece", "per": "shop"},
                 "net": {"fact": "buys", "agg": "sum", "expr": "0.5 * amount"}, "check": {"expr": "paid / orders"}, "net_check": {"expr": "net / orders"},
                 "avg_check": {"agg": "avg", "of": "check", "per": "entity"}, "avg_net": {"agg": "avg", "of": "net_check", "per": "entity"},
                 "check_twice": {"agg": "avg", "of": "avg_check", "per": "shop"}},
}
# month -> {orders: people}, a hundred people each
MONTHS = {1: {1: 45, 2: 20, 3: 16, 4: 19},          # 81 % have three or fewer: a step near 0.8
          2: {1: 45, 2: 25, 3: 20, 4: 10},          # 90 %: every rank near the 80th has three
          3: {n: 1 for n in range(1, 101)},         # scores that never tie
          4: {1: 74, 2: 8, 3: 8, 4: 10}}            # steps at 74 % and 82 %
ASKED = {"by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30", "intervals": True, "min_group": False}


def _tied_engine(months: dict[int, dict[int, int]], price: float = 1.0) -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT range AS id, DATE '2026-01-01' AS first_day FROM range(2000)")
    con.execute("CREATE TABLE sold (id BIGINT, day DATE, orders BIGINT)")
    ids = count()
    con.executemany("INSERT INTO sold VALUES (?, ?, ?)", [(next(ids), dt.date(2026, m, 5), n) for m, scores in months.items() for n, people in scores.items() for _ in range(people)])
    con.execute(f"CREATE TABLE buys AS SELECT id, day, 's' || (id % 2) AS shop, {price}::DOUBLE AS amount FROM sold, range(orders)")
    return Engine(build(MODEL), con=con, check_keys=False)


def _said(e: Engine, measure: str, **more) -> list[str]:
    """The rows the note names, "few of rows"."""
    return [n.split("too narrow in ")[1].split(" rows")[0] for n in e.run({**ASKED, "measures": [measure], **more}).notes if n.code == CODE]


def test_a_threshold_between_tied_scores_is_said():
    """Of 100 people the 80th place is 1 + 0.8 * 99 = 80.2, give or take 2 sqrt(100 * 0.8 * 0.2) = 8: places 73 to 88. January: places 66 to 81
    have three orders, 82 to 100 four: a step among them. February: 71 to 90 have three, no step near. March: 16 people
    of 73 to 88 orders, steps too small to matter. April: one (to 74), two (to 82), three. So January and April. A rule that names every count
    would name four rows, one that names a threshold held by several people three."""
    e = _tied_engine(MONTHS)
    for m in ("orders@few", "orders@capped", "avg_orders@few", "avg_orders@capped", "few_inside", "apiece@few"):
        assert _said(e, m) == ["2 of 4"], m
    assert _said(e, "orders@few", period=["2026-02-01", "2026-03-31"]) == []
    assert _said(e, "orders@few", sort=["month", "asc"], limit=1) == ["1 of 1"]
    assert _said(e, "orders") == _said(e, "orders@top20") == _said(e, "orders@few@delta(-1, month)") == []         # no threshold, a number of people, one threshold for both sides
    note = next(n for n in e.run({**ASKED, "measures": ["orders@few"]}).notes if n.code == CODE)
    assert "scores that many people share" in note and "as few as 33 %" in note


def test_what_the_note_warns_of():
    """January's average up to the threshold, 3, is (45 + 2 * 20 + 3 * 16) / 81 = 133 / 81 = 1.64. Ten of the people of one order fewer, one
    standard error of 100: the 0.8 quantile of the 90 is at place 1 + 0.8 * 89 = 72.2, and only 71 have three orders or fewer. The threshold is
    4, all 90 are kept, and the average is (35 + 40 + 48 + 76) / 90 = 2.21, far above the interval that the 100 people gave."""
    def january(ones: int) -> list[float]:
        return list(_tied_engine({1: {**MONTHS[1], 1: ones}}).run({**ASKED, "by": [], "measures": ["avg_orders@few"]}).rows[0])
    value, _, high = january(45)
    assert value == pytest.approx(133 / 81) and january(35)[0] == pytest.approx(199 / 90) and high < 1.9


def test_the_bottom_and_scores_of_money():
    """The lowest fifth: January's 20.8th place, 13 to 28, all have one order; a month of 18 people of one order, 30 of two, 52 of five steps at the
    18th. A sum of one price ties as its orders do. With a price of each person's own, from 1 to 1.4,
    no two sums tie, but January's lie in heaps: place 81 paid 3 * 1.08 = 3.24, place 82 4 * 1.081 = 4.32, a step of 1.08 where the places 68 to 92 lie (4.36 - 3.2) / 24 = 0.048
    apart, and 1.08 > 3 * 4 * 0.048. April's steps are among more heaps, 0.17 a place. With prices from 1 to 3 the heaps run together."""
    e = _tied_engine({1: MONTHS[1], 2: {1: 18, 2: 30, 5: 52}})
    assert _said(e, "orders@low", period=["2026-01-01", "2026-02-28"]) == _said(e, "orders@both", period=["2026-01-01", "2026-02-28"]) == ["1 of 2"]
    assert _said(_tied_engine(MONTHS, 9.5), "paid@cheap") == ["2 of 4"]
    e = _tied_engine(MONTHS)
    e.con.execute("UPDATE buys SET amount = 1 + id / 1000")
    assert _said(e, "paid@cheap") == ["1 of 4"] and _said(e, "paid@cheap", period=["2026-01-01", "2026-01-31"]) == ["1 of 1"]
    e.con.execute("UPDATE buys SET amount = 1 + (id * 37 % 100) / 50")
    assert _said(e, "paid@cheap") == []


def test_only_the_branch_a_row_takes_is_looked_at():
    """January and April are near a step; January has 209 orders, April 154."""
    e = _tied_engine(MONTHS)
    for formula, said in (("CASE WHEN orders > 180 THEN avg_orders@few ELSE paid END", ["1 of 4"]), ("coalesce(paid, avg_orders@few)", []), ("coalesce(avg_orders@few, paid)", ["2 of 4"]),
                          ("CASE WHEN avg_orders@few > 0 THEN paid ELSE 0 END", []), ("2 * avg_orders@few + CASE WHEN orders > 180 THEN avg_orders@few ELSE 0 END", ["2 of 4"])):
        assert _said(e, "x", formulas={"x": formula}) == said, formula


def test_where_the_statement_does_not_look_NOISE_says_the_rule():
    """The bootstrap and an answer with total rows; not of a comparison, a sum of money, a number of people, nor by the bootstrap of the
    groups of another dimension, whose entities it ranks again."""
    e = _tied_engine(MONTHS)
    rule = "cut at a quantile of a count, whose scores tie"
    for more in ({"intervals": {"bootstrap": 20}}, {"totals": True}):
        r = e.run({**ASKED, "measures": ["orders@few", "avg_orders@capped", "orders@few@delta(-1, month)", "paid@cheap", "orders@top20", "shop_apiece@few"], **more})
        noise = next(n for n in r.notes if n.code == "NOISE")
        assert f"; orders@few, avg_orders@capped: {rule}" in noise and (f"; shop_apiece@few: {rule}" in noise) == ("totals" in more) and not [n for n in r.notes if n.code == CODE], more
    r = e.run({**ASKED, "measures": ["shop_apiece@few", "orders@few"]})          # the groups' own statement ranks: not looked at from the answer's
    assert f"; shop_apiece@few: {rule}" in next(n for n in r.notes if n.code == "NOISE")


def test_a_few_people_of_different_scores_do_not_tie():
    """Four people of one to four orders: the places near 3.4 (give or take 1.6) hold three scores of one person each, which is a small group and no tie;
    eight, six of one order and two of four: the places near 6.6 (give or take 2.3) hold two scores of two people each."""
    assert _said(_tied_engine({1: {1: 1, 2: 1, 3: 1, 4: 1}}), "orders@few") == [] and _said(_tied_engine({1: {1: 6, 4: 2}}), "orders@few", period=["2026-01-01", "2026-01-31"]) == ["1 of 1"]


def test_a_cap_that_caps_nothing_of_the_formula_has_no_threshold():
    """Paid per order has no net in it, so a cap of the net leaves each customer's as it was, and the answer with it: nothing in it reads the
    threshold, though the net ties as the orders do. Net per order is capped."""
    e = _tied_engine(MONTHS, 9.5)
    for m in ("check", "avg_check", "check_twice"):
        r = e.run({**ASKED, "measures": [f"{m}@net_capped"]})
        assert _said(e, f"{m}@net_capped") == [] and not any("threshold" in n for n in r.notes), m
        assert next(n for n in r.notes if n.code == "CAP_OTHER_MEASURE").endswith("not changed by net_capped, which caps net only"), m
        assert r.rows == e.run({**ASKED, "measures": [m]}).rows, m
    assert _said(e, "avg_net@net_capped") == ["2 of 4"]


def test_a_place_at_the_very_edge_counts():
    """Nine people, five of one order, four of two: the 0.8 quantile is at place 1 + 0.8 * 8 = 7.4, and (5 - 7.4)^2 = 5.76 = 4 * 0.8 * 0.2 * 9, so the
    fifth, the last with one order, is just near. Of 64, 45 of one order: place 51.4, and (45 - 51.4)^2 = 40.96 = 4 * 0.8 * 0.2 * 64. With one person of one
    order less the last of them is out."""
    for ones, more in ((5, 4), (45, 19)):
        for n, said in ((ones, ["1 of 1"]), (ones - 1, [])):
            assert _said(_tied_engine({1: {1: n, 2: more + ones - n}}), "orders@few", period=["2026-01-01", "2026-01-31"]) == said, (n, more)


def _interval(e: Engine, measure: str, month: int = 1) -> tuple[float, float, float]:
    """The value of a month and what its interval's two ends say of its variance: (half width / 1.96)^2."""
    row = next(r for r in e.run({**ASKED, "measures": [measure]}).rows if r[0].month == month)
    return row[1], ((row[3] - row[1]) / Z) ** 2, ((row[1] - row[2]) / Z) ** 2


def test_a_threshold_that_cannot_move_has_no_noise():
    """Ten people: two of one order, six of two, two of five. The median is between places 5 and 6, and two standard errors, 2 sqrt(10 / 4) = 3.2, reach
    places 3 to 8, all of two orders: 2 in the next draw as well. So the trim keeps eight people, a count of variance 8 (0.8 of each of the ten,
    6.4, when the threshold was taken to move); their 14 orders 2 * 1 + 6 * 4 = 26; 14 / 8 = 1.75 apiece (2 * 0.75^2 + 6 * 0.25^2) / 64. The
    cap brings the last two down to two: 18 orders, 2 * 1 + 8 * 4 = 34, and 1.8 each, (2 * 0.8^2 + 8 * 0.2^2) / 100. In February a third person has
    one order: place 3 is another value, the median may move, and the 0.8 come back."""
    e = _tied_engine({1: {1: 2, 2: 6, 5: 2}, 2: {1: 3, 2: 5, 5: 2}})
    for m, value, variance in (("buyers@half", 8, 8), ("orders@half", 14, 26), ("avg_orders@half", 1.75, 1.5 / 64), ("orders@half_capped", 18, 34), ("avg_orders@half_capped", 1.8, 0.016),
                               ("buyers@half_low", 8, 8), ("orders@half_low", 22, 6 * 4 + 2 * 25)):
        assert _interval(e, m) == pytest.approx((value, variance, variance)), m
    assert _interval(e, "buyers@half", 2) == pytest.approx((8, 6.4, 6.4))


def _hundred(gap: int, people: int = 100, below: int = 84) -> Engine:
    """People who paid 1, 2, 3 ... once each, all but the lowest `below` of a hundred `gap` more."""
    e = _tied_engine({1: {1: people}})
    e.con.execute(f"UPDATE buys SET amount = id + 1 + CASE WHEN id >= {people * below // 100} THEN {gap} ELSE 0 END")
    return e


def test_a_threshold_near_a_gap_is_said():
    """The 0.8 quantile of a hundred is at place 80.2, give or take 8, and the gap is above place 84. The pull reads how far apart the scores lie at places
    68 to 92, (24 + gap) / 24 a place, so in 8 places it moves the cap by (24 + gap) / 3; the cap may jump by 1 + gap. With 22 that is 23
    against 15.33, 1.5 times as far and no more; with 23 it is 24 against 15.67. A trim there lets in scores of the other side of the gap, or none. The same
    at the bottom, place 20.8, with the gap above place 16, and with a top at 0.99 beside it, which has too few scores above it to be judged; a bottom far from the gap is not.
    Of twenty people only four are above the threshold, too few to say where a gap begins."""
    january = {"period": ["2026-01-01", "2026-01-31"]}
    for gap, said in ((0, []), (22, []), (23, ["1 of 1"]), (100, ["1 of 1"])):
        for m in ("paid", "avg_paid"):
            assert _said(_hundred(gap), f"{m}@paid_capped", **january) == _said(_hundred(gap), f"{m}@cheap", **january) == said, (m, gap)
            assert _said(_hundred(gap, below=16), f"{m}@dear", **january) == _said(_hundred(gap, below=16), f"{m}@middle", **january) == said, (m, gap)
            assert _said(_hundred(gap), f"{m}@dear", **january) == [], (m, gap)
    assert _said(_hundred(100, 20), "paid@paid_capped", **january) == _said(_hundred(100, 20), "paid@cheap", **january) == []


def _near_a_step(scores: list[int], q: Fraction) -> bool:
    """By hand: the different scores at the places within two standard errors of the quantile's, and the widest step between two of them,
    against three times the spacing of the scores around the quantile times the standard error (squared)."""
    n, places = len(scores), sorted(scores)
    band = [s for k, s in enumerate(places, 1) if (k - 1 - q * (n - 1)) ** 2 <= 4 * q * (1 - q) * n]
    if n * min(q, 1 - q) >= 5:
        around = [int(s) for _, s, _ in Threshold([(k, float(s), True) for k, s in enumerate(places)], "cap", top=float(q)).band("cap")]
        if max(b - a for a, b in pairwise(band)) ** 2 > 9 * Fraction(max(around) - min(around), len(around) - 1) ** 2 * q * (1 - q) * n:
            return True
    return 2 <= len(set(band)) <= 3 and len(band) >= 2 * len(set(band))


SCORES = st.dictionaries(st.integers(1, 9), st.integers(1, 40), min_size=1, max_size=6)


@settings(max_examples=25, deadline=None)
@example(jan={1: 5, 2: 4}, feb={1: 45, 3: 19}, cut="few")
@example(jan={6: 9, 7: 1, 3: 39, 8: 17, 1: 34}, feb={3: 14, 8: 37, 4: 25, 7: 17, 6: 3, 9: 36}, cut="capped")
@given(jan=SCORES, feb=SCORES, cut=st.sampled_from(["few", "low", "capped"]))
def test_drawn_scores_against_the_places_counted_by_hand(jan, feb, cut):
    q = Fraction(1, 5) if cut == "low" else Fraction(4, 5)
    near = [_near_a_step([n for n, people in month.items() for _ in range(people)], q) for month in (jan, feb)]
    event(f"{sum(near)} of 2 months near a step")
    assert _said(_tied_engine({1: jan, 2: feb}), f"avg_orders@{cut}", period=["2026-01-01", "2026-02-28"]) == ([f"{sum(near)} of 2"] if any(near) else [])


@settings(max_examples=25, deadline=None)
@example(scores={1: 2, 2: 6, 5: 2}, cut="half")
@example(scores={2: 1}, cut="half_capped")            # one person: the orders are 2, their variance 2 squared, the threshold stays
@given(scores=SCORES, cut=st.sampled_from(["half", "half_low", "half_capped"]))
def test_drawn_scores_against_each_persons_pull(scores, cut):
    """The variance of the orders and of the orders apiece from each person's part and its pull on the threshold, both by hand."""
    people = dict(enumerate(n for n, k in scores.items() for _ in range(k)))
    level = {"bottom": 0.5} if cut == "half_low" else {"top": 0.5}
    th = Threshold([(p, float(n), True) for p, n in people.items()], "cap" if "cap" in cut else "trim", **level)
    event("cannot move" if th.fixed(0.5) else "may move")
    x = {p: float(n if "cap" not in cut else min(n, th.qh)) for p, n in people.items() if "cap" in cut or th.kept(p)}
    pulled = th.corrections(x)
    e = _tied_engine({1: scores})
    v = sum((x.get(p, 0.0) + pulled[p]) ** 2 for p in people)
    assert _interval(e, f"orders@{cut}")[:2] == pytest.approx((sum(x.values()), v))          # the low end stops at 0
    ones = th.corrections(dict.fromkeys(x, 1.0)) if "cap" not in cut else dict.fromkeys(people, 0.0)
    mean = sum(x.values()) / len(x)
    v = sum((x.get(p, 0.0) + pulled[p] - mean * ((p in x) + ones[p])) ** 2 for p in people) / len(x) ** 2
    assert _interval(e, f"avg_orders@{cut}")[:2] == pytest.approx((mean, v), abs=1e-9)
