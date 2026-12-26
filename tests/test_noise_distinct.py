"""The interval of a distinct count of other values than the entity (the campaigns used; docs/design/noise.md, step 27): a customer
takes away with it the values that only it has, so that number is its component, by the delta method and by the bootstrap."""
from __future__ import annotations

import datetime as dt
import math
import random
from collections import defaultdict

import duckdb
import pytest
from conftest import shop_engine
from hypothesis import event, given, settings
from hypothesis import strategies as st
from test_noise import Z, _poisson, order_statistics, weights

from maratus import Engine, build

R = 40
MODEL = {
    "name": "ads", "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"buys": {"table": "buys", "date": "day", "entity": "id"}}, "dimensions": {"shop": {"table": "buys"}, "ad": {"table": "buys"}},
    "modifiers": {"most": {"trim": {"measure": "revenue", "drop_above": 0.8}}},
    "measures": {"revenue": {"fact": "buys", "agg": "sum", "expr": "amount"}, "ads": {"fact": "buys", "agg": "count_distinct", "expr": "ad"},
                 "groups": {"agg": "count", "of": "revenue", "per": "ad"}, "per_ad": {"expr": "revenue / ads"},
                 "shops": {"agg": "count", "of": "revenue", "per": "shop"}, "mean_shops": {"agg": "avg", "of": "shops", "per": "ad"},
                 "shop_ads": {"agg": "sum", "of": "ads", "per": "shop"}, "shop_ads_cut": {"agg": "sum", "of": "ads@most", "per": "shop"}},
}
# (person, ad, shop), the k-th for k + 1 in money; no person: a guest, each row a unit of its own
BUYS = [(0, "a", "x"), (0, "b", "x"), (0, "b", "y"), (1, "b", "x"), (1, "c", "y"), (2, "d", "y"), (2, "e", "y"), (2, "f", "x"), (3, None, "x"),
        (None, "g", "x"), (None, "c", "y"), (None, "h", "y"), (4, "b", "y")]
JANUARY = {"period": ["2026-01-01", "2026-01-31"], "as_of": "2026-01-31", "min_group": False}


def _ads(buys: list[tuple]) -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT range AS id, DATE '2026-01-01' AS first_day FROM range(20)")
    con.execute("CREATE TABLE buys (id BIGINT, day DATE, ad VARCHAR, shop VARCHAR, amount DOUBLE)")
    if buys:
        con.executemany("INSERT INTO buys VALUES (?, ?, ?, ?, ?)", [(p, dt.date(2026, 1, 1 + k % 31), ad, shop, float(k + 1)) for k, (p, ad, shop) in enumerate(buys)])
    return Engine(build(MODEL), con=con, check_keys=False)


def _ends(value: float, pulls: list[float]) -> list[float]:
    half = Z * math.sqrt(sum(x * x for x in pulls))
    return [value, max(0.0, value - half), value + half]


def _still(values: int, alone: int, units: int) -> bool:
    """No interval (step 29): nobody is alone with a value, and there are fewer than thirty units to one."""
    return alone == 0 and units < 30 * values


def test_the_ads_only_one_person_saw():
    """Eight ads: a is person 0's alone, d, e and f person 2's, g and h each a guest's; b has three people, c one and a guest. V = 1^2 + 3^2 +
    1^2 + 1^2 = 12. Person 3 bought without an ad: 0. The three ads of person 2 go together (one each would give 6), and nobody takes b away. The
    same as the count of the ads as groups, and as over a window of two months."""
    e = _ads(BUYS)
    want = pytest.approx(_ends(8, [1, 3, 1, 1]), rel=1e-12)
    for m, by in (("ads", []), ("groups", []), ("ads@last(2, month)", ["month"])):
        assert list(e.run({"measures": [m], "by": by, "intervals": True, **JANUARY}).rows[0][len(by):]) == want, m


def test_with_a_total_in_a_formula_and_without_those_who_spent_most():
    """revenue / ads = 91 / 8: a person of revenue r alone with x ads pulls by r / 8 - 91 x / 64, a guest too. ads@most: the people's totals are 6, 9,
    21, 9 and 13, their 0.8 quantile 14.6: person 2 is left out, five ads stay (a, b, c, g, h), a, g and h with one unit; the threshold as given, as said."""
    e = _ads(BUYS)
    units = [(6, 1), (9, 0), (21, 3), (9, 0), (13, 0), (10, 1), (11, 0), (12, 1)]
    r = e.run({"measures": ["per_ad", "ads@most"], "intervals": True, **JANUARY})
    assert list(r.rows[0]) == pytest.approx([91 / 8, 5, *_ends(91 / 8, [s / 8 - 91 * x / 64 for s, x in units])[1:], *_ends(5, [1, 1, 1])[1:]], rel=1e-12)
    assert any("ads@most: a count of groups or of distinct values under a trim or a cap: its threshold is taken as given" in n for n in r.notes)


def test_the_replicates_move_the_count_both_ways():
    """In replicate r the count is 8 + (w_0 - 1) + 3 (w_2 - 1) + (w_g - 1) + (w_h - 1), w the units' weights: a replicate's own ads are at most 8, so
    its interval would lie below the value. The guests are numbered by their component: c's row (0) the first."""
    want = {}
    for m, base, xs in (("ads", 8, {"0": 1, "2": 3, "~2": 1, "~3": 1}), ("ads@most", 5, {"0": 1, "~2": 1, "~3": 1})):
        w = {u: weights(u, R) for u in xs}
        want[m] = [base, *order_statistics([base + sum(x * (w[u][r] - 1) for u, x in xs.items()) for r in range(R)], 0.95)]
        assert want[m][2] > base
    e = _ads(BUYS)
    for m, ends in want.items():
        assert list(e.run({"measures": [m], "intervals": {"bootstrap": R}, **JANUARY}).rows[0]) == pytest.approx(ends, rel=1e-12), m


def test_the_people_not_alone_make_the_group_too():
    """The average over two ads of the number of shops: ad A in shop x (people 1 and 2) and y (person 3 alone), ad B in x (people 4 and 5): (2 + 1) / 2.
    Only person 3 pulls: by 1 on A's 2, raised for a group of three people by sqrt((3 - 1 / 2) / 2) (step 24), over the 2 ads. Until 22 Dec
    2026 the two who take no shop away were not seen: person 3 passed as alone with the ad, and took all of its value away."""
    e = _ads([(1, "A", "x"), (2, "A", "x"), (3, "A", "y"), (4, "B", "x"), (5, "B", "x")])
    r = e.run({"measures": ["mean_shops"], "intervals": True, **JANUARY})
    assert list(r.rows[0]) == pytest.approx(_ends(1.5, [math.sqrt(1.25) / 2]), rel=1e-12)
    assert sum(n.code == "INTERVAL_FEW_ENTITIES" for n in r.notes) == 1


def test_groups_of_distinct_counts_are_said_to_take_the_threshold_as_given():
    """The sum of the shops' ads: x has a, b, f and g, y has b, c, d, e and h; person 0 is alone with a, 2 with d, e and f, the guests with g and h."""
    e = _ads(BUYS)
    r = e.run({"measures": ["shop_ads", "shop_ads_cut"], "intervals": True, **JANUARY})
    assert r.rows[0][:2] == (9, 6) and None not in r.rows[0]
    noise = next(n for n in r.notes if n.code == "NOISE")
    given = "shop_ads_cut: a count of groups or of distinct values under a trim or a cap: its threshold is taken as given"
    assert given in noise and "its own noise is in the interval" not in noise
    noise = next(n for n in e.run({"measures": ["shop_ads_cut"], "intervals": {"bootstrap": R}, **JANUARY}).notes if n.code == "NOISE")
    assert given in noise and "ranked again" not in noise


ROWS = st.lists(st.tuples(st.one_of(st.none(), st.integers(0, 9)), st.sampled_from([None, *"abcdefgh"]), st.sampled_from(["x", "y", None])), min_size=1, max_size=40)


@settings(max_examples=25, deadline=None)
@given(buys=ROWS, by=st.sampled_from([[], ["shop"]]), replicates=st.booleans())
def test_drawn_purchases_against_the_units_alone_with_an_ad(buys, by, replicates):
    e = _ads(buys)
    got = e.run({"measures": ["ads"], "by": by, "intervals": {"bootstrap": R} if replicates else True, **JANUARY}).rows
    cells: dict = defaultdict(list)
    for n, (p, ad, shop) in enumerate(buys):
        cells[shop if by else None].append((f"guest {n}" if p is None else str(p), ad))
    assert len(got) == len(cells)
    for row in got:
        rows = cells[row[0] if by else None]
        holders: dict = defaultdict(set)
        for u, ad in rows:
            if ad is not None:
                holders[ad].add(u)
        x = {u: sum(us == {u} for us in holders.values()) for u, _ in rows}
        event(f"a person alone with two ads: {max(x.values()) > 1}")
        value = len(holders)
        if not replicates:
            want = _ends(value, list(x.values()))
        else:
            guests = sorted(k for u, k in x.items() if u.startswith("guest"))
            w = [(k, weights(u, R)) for u, k in [*((u, k) for u, k in x.items() if not u.startswith("guest")), *((f"~{n}", k) for n, k in enumerate(guests, 1))]]
            want = [value, *order_statistics([value + sum(k * (ws[r] - 1) for k, ws in w) for r in range(R)], 0.95)]
        if _still(value, sum(x.values()), len({u for u, ad in rows if ad is not None})):
            assert row[len(by):] == (value, None, None), row
            continue
        assert list(row[len(by):]) == pytest.approx(want, rel=1e-9, abs=1e-9), row


@pytest.mark.parametrize("replicates", [None, R])
def test_the_campaigns_used_by_day(con, backend, replicates):
    """The shop's campaigns: each customer's number of the day's campaigns that no one else used; and without the whales."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["campaigns_used", "campaigns_used@no_whales"], "by": ["day"], "period": ["2026-01-05", "2026-03-29"],
                                        "as_of": "2026-04-30", "intervals": {"bootstrap": R} if replicates else True, "min_group": False}).sql)
    days: dict = defaultdict(list)
    for d, c, k, a in con.execute("SELECT order_date, customer_id, campaign_id, amount FROM orders "
                                  "WHERE order_date BETWEEN DATE '2026-01-05' AND DATE '2026-03-29'").fetchall():
        days[d].append((c, k, a))
    assert [r[0] for r in got] == sorted(days)
    alone = 0
    for day, *values in got:
        rows, spent = days[day], defaultdict(float)
        for c, _, a in rows:
            if c is not None:
                spent[c] += a
        scores = sorted(round(s, 6) for s in spent.values())
        at = 0.99 * (len(scores) - 1)
        q = scores[int(at)] + (at - int(at)) * (scores[min(int(at) + 1, len(scores) - 1)] - scores[int(at)])
        for j, stays in enumerate((lambda c: True, lambda c, q=q, spent=spent: c is None or round(spent[c], 6) <= q)):
            holders: dict = defaultdict(set)
            x: dict = {}
            for n, (c, k, _) in enumerate(rows):
                if stays(c):
                    unit = ("guest", n) if c is None else c
                    x[unit] = 0
                    if k is not None:
                        holders[k].add(unit)
            for us in holders.values():
                if len(us) == 1:
                    x[next(iter(us))] += 1
            alone += sum(x.values())
            assert not any(k for u, k in x.items() if isinstance(u, tuple)) or not replicates, "guests alone with a campaign: number them"
            want = _ends(len(holders), list(x.values()))
            if replicates:
                w = {c: weights(str(c), R) for c in x}
                want = [len(holders), *order_statistics([len(holders) + sum(k * (w[c][r] - 1) for c, k in x.items()) for r in range(R)], 0.95)]
            if _still(len(holders), sum(x.values()), len(set().union(*holders.values()))):
                assert [values[j], *values[2 + 2 * j:4 + 2 * j]] == [len(holders), None, None], (day, j)
                continue
            assert [values[j], *values[2 + 2 * j:4 + 2 * j]] == pytest.approx(want, rel=1e-9), (day, j)
    assert alone


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 60}])
def test_the_interval_holds_the_expected_number_of_values(intervals):
    """400 runs of a Poisson(60) number of people of 1 + Poisson(1) purchases, each of one of 100 ads at random: the number of different ads has
    the mean 100 (1 - exp(-60 (1 - g(0.99)))), g(s) = s exp(s - 1) the purchases' generating function. Held at least as often as stated; the
    replicates' own counts held it in 0 % of the runs."""
    rng = random.Random(27)
    buys, person = [], 0
    for run in range(400):
        for _ in range(_poisson(rng, 60)):
            person += 1
            buys += [(person, str(rng.randrange(100)), str(run)) for _ in range(1 + _poisson(rng, 1))]
    e = _ads([])
    e.con.execute("INSERT INTO buys SELECT unnest(?::BIGINT[]), DATE '2026-01-05', unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), 1.0", [list(x) for x in zip(*buys)])
    truth = 100 * (1 - math.exp(-60 * (1 - 0.99 * math.exp(-0.01))))
    rows = e.run({"measures": ["ads"], "by": ["shop"], "intervals": intervals, **JANUARY}).rows
    assert len(rows) == 400 and abs(sum(r[1] for r in rows) / 400 - truth) < 1
    assert 0.93 <= sum(r[2] <= truth <= r[3] for r in rows) / 400


def test_a_sample_does_not_estimate_it():
    c = shop_engine("duckdb").compile({"measures": ["campaigns_used"], "by": ["month"], "as_of": "2026-04-30", "sample": 0.5, "intervals": {"bootstrap": 20}})
    assert "a sample of entities cannot estimate it" in next(n for n in c.notes if n.code == "NOISE")
