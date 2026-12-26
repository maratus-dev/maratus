"""INTERVAL_FEW_ALONE: the rows of a distinct count of other values, or of a count of groups, where fewer than five of them stand on one entity
alone (docs/design/noise.md, step 29). A value is lost only with the last entity that holds it, so nearly nothing moves the count there, and
where none does nothing: no interval, unless there are thirty entities to a value."""
from __future__ import annotations

from collections import defaultdict

import pytest
from hypothesis import event, example, given, settings
from hypothesis import strategies as st
from test_noise_distinct import JANUARY, _ads

CODE = "INTERVAL_FEW_ALONE"


def _said(buys: list[tuple], measure: str, words: str = "too narrow in ", **more) -> list[str]:
    """The rows the note names, "few of rows"."""
    asked = {"measures": [measure], "by": ["shop"], "intervals": True, **JANUARY, **more}
    return [n.split(words)[1].split(" rows")[0] for n in _ads(buys).run(asked).notes if n.code == CODE and words in n]


def _empty(buys: list[tuple], measure: str, **more) -> list[str]:
    """The rows it says have no interval."""
    return _said(buys, measure, "no 95 % interval in ", **more)


FIVE = [(p, f"ad{p}", "x") for p in range(5)]                                                                       # five ads, each one person's alone
FOUR = [*[(p, f"ad{p}", "y") for p in range(4)], (0, "both", "y"), (1, "both", "y")]                                # four, and one of two people


def _seen(people: int, shop: str = "z") -> list[tuple]:
    """Two ads that everybody has seen."""
    return [(p, ad, shop) for p in range(people) for ad in ("a", "b")]


def test_rows_where_few_values_stand_on_one_person():
    """Five ads of one person each: named nowhere. Four such and one of two people: named, though it counts five too. Two ads that 59 people all
    saw: nobody is alone with one, nothing would give the interval a width, and 59 are fewer than 30 to an ad: no interval; 60 are enough to say that
    both are found. The count of the ads as groups is the same number."""
    for m in ("ads", "groups"):
        three = [*FIVE, *FOUR, *_seen(59)]
        assert _said(three, m) == ["1 of 2"] and _empty(three, m) == ["1 of 3"] and _said([*FIVE, *_seen(60)], m) == _empty([*FIVE, *_seen(60)], m) == [], m
    note = next(n for n in _ads(_seen(59)).run({"measures": ["ads"], "intervals": True, **JANUARY}).notes if n.code == CODE)
    assert "both ends empty: none of the values (or groups) it counts stands on one of people alone there, and there are fewer than 30 people to a value" in note


@pytest.mark.parametrize("how", [True, {"bootstrap": 40}])
def test_no_interval_where_nothing_moves_the_count(how):
    """Two ads that 59 people saw, by both methods: 2 and no ends; 60 people: 2 to 2. Twice the count, or its difference from the month before's 2, is as still; the money per
    ad has the money's noise; a formula that takes the money there does not read the count. Without an ad there are 0 of them, exactly."""
    def ends(people: int, measure: str, **more) -> tuple:
        return _ads(_seen(people)).run({"measures": [measure], "intervals": how, **JANUARY, **more}).rows[0]
    for m in ("ads", "groups"):
        assert ends(59, m) == (2, None, None) and ends(60, m) == (2, 2, 2), m
    for formula, still in (("2 * ads", True), ("ads - ads@total", True), ("revenue / ads", False), ("CASE WHEN ads > 2 THEN ads ELSE revenue END", False), ("CASE WHEN ads < 3 THEN ads ELSE revenue END", True)):
        _, low, high = ends(59, "x", formulas={"x": formula})
        assert (low, high) == (None, None) if still else low < high, formula
    assert _ads([(1, None, "x")]).run({"measures": ["ads"], "intervals": how, **JANUARY}).rows == ((0, 0, 0),)
    assert ends(59, "x", formulas={"x": "CASE WHEN ads > 2 THEN ads ELSE 5 END"}) == (5, 5, 5)                 # the 5 does not read the count
    apart = {"measures": ["x"], "formulas": {"x": "ads - groups"}, "intervals": how, **JANUARY}
    assert _ads(FIVE).run(apart).rows == ((0, 0, 0),)                                                         # each takes its ad out of both: never apart


def test_a_calculation_over_rows_one_of_which_is_still():
    """The running count over the weeks, by the bootstrap (the k-th purchase on the k-th of January, the 5th a Monday): the same two people saw the ad in both, and nothing moves
    either sum; with a third person's own ad in the second week that sum moves, by it alone, and the first does not."""
    still = [(1 + k % 2, "a", "x") for k in range(6)]
    asked = {"measures": ["so_far"], "formulas": {"so_far": "running(ads)"}, "by": ["week"], "intervals": {"bootstrap": 40}, **JANUARY}
    assert [r[1:] for r in _ads(still).run(asked).rows][:2] == [(1, None, None), (2, None, None)]
    first, second = _ads([*still, (3, "b", "x")]).run(asked).rows[:2]
    assert first[1:] == (1, None, None) and second[1] == 3 and second[2] < second[3]


def test_a_guest_stands_alone_too_and_what_a_formula_reads():
    """A row without a person is a unit of its own: five guests with an ad each. In a formula the count is judged where the value reads it: shop y has 51 in
    money and x 15. A sum of money beside it, and a count of the people, are not such counts."""
    assert _said([(None, f"ad{k}", "x") for k in range(5)], "ads") == [] and _said([(None, f"ad{k}", "x") for k in range(4)], "ads") == ["1 of 1"]
    both = [*FIVE, *FOUR]                      # 1 + 2 + 3 + 4 + 5 = 15 in x, 6 + ... + 11 = 51 in y
    assert _said(both, "revenue") == [] and _said(both, "per_ad") == ["1 of 2"]
    for formula, said in (("CASE WHEN revenue > 20 THEN ads ELSE revenue END", ["1 of 2"]), ("CASE WHEN revenue > 20 THEN revenue ELSE ads END", []), ("CASE WHEN ads > 2 THEN revenue END", [])):
        assert _said(both, "x", formulas={"x": formula}) == said, formula


def test_where_the_statement_does_not_count_NOISE_says_the_rule():
    e = _ads([*FIVE, *FOUR])
    for more in ({"intervals": {"bootstrap": 20}}, {"totals": True}):
        r = e.run({"measures": ["ads", "revenue"], "by": ["shop"], "intervals": True, **JANUARY, **more})
        noise = next(n for n in r.notes if n.code == "NOISE")
        assert "; ads: both ends empty in a row where none of the values (or groups) counted stands on one unit alone" in noise and not [n for n in r.notes if n.code == CODE], more


BUYS = st.lists(st.tuples(st.one_of(st.none(), st.integers(0, 40)), st.sampled_from([None, *"abcdefghijkl"]), st.sampled_from(["x", "y"])), min_size=1, max_size=60)


@settings(max_examples=25, deadline=None)
@example(buys=[*FIVE, *FOUR])
@given(buys=BUYS)
def test_drawn_purchases_against_those_alone_counted_by_hand(buys):
    held: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for k, (person, ad, shop) in enumerate(buys):
        held[shop]                                                          # a row of the answer though no ad is in it
        if ad is not None:
            held[shop][ad].add(person if person is not None else ("guest", k))
    few = still = 0
    for ads in held.values():
        alone, units = sum(len(who) == 1 for who in ads.values()), len(set().union(*ads.values()))
        few += 0 < alone < 5
        still += alone == 0 and 0 < units < 30 * len(ads)
    event(f"{few} of {len(held)} shops named, {still} without an interval")
    assert _said(buys, "ads") == ([f"{few} of {len(held) - still}"] if few else []) and _empty(buys, "ads") == ([f"{still} of {len(held)}"] if still else [])
