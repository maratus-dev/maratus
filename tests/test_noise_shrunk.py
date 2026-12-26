"""`intervals` of shrunk(x, n): the credible interval of each row's posterior, the prior's own error counted, and of a sum
or a difference of two (docs/design/noise.md, steps 9, 14 and 22). The reference averages the posterior over rho by
SciPy's quadrature and takes the matching Beta's quantiles from SciPy (beta.ppf); simulations of groups whose rates are
drawn from a Beta check that about 95 % of the intervals hold their group's rate, and the difference of two."""
from __future__ import annotations

import datetime as dt
import math
import random
from collections import defaultdict

import duckdb
import pytest
import yaml
from conftest import MODEL, said, shop_engine

from maratus import Engine, build

stats = pytest.importorskip("scipy.stats")
integrate = pytest.importorskip("scipy.integrate")

PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
ERROR = 2e-4       # the two grids' error in a rate, at most (noise.md: the quantile's 6.4e-5 at 95 %, step 9; rho's 5.6e-5, step 22)


def _fit(groups: list[tuple[float, float]]) -> tuple[float, float]:
    """(m, rho) of the rows beside each other: the pooled rate and the moment estimate of the intraclass correlation."""
    g = [(x, n) for x, n in groups if n > 0]
    big_x, big_n = sum(x for x, _ in g), sum(n for _, n in g)
    m = big_x / big_n
    s = sum(n * (x / n - m) ** 2 for x, n in g)
    rho = (s / (m * (1 - m)) - (len(g) - 1)) / (big_n - sum(n * n for _, n in g) / big_n - (len(g) - 1))
    return m, min(max(rho, 0.0), 1.0)


def rate(x: float, n: float, groups: list[tuple[float, float]]) -> float:
    """The shown value: the posterior's mean at the moment estimate of rho."""
    m, rho = _fit(groups)
    return (rho * x + (1 - rho) * m) / (rho * n + 1 - rho)


def interval(x: float, n: float, groups: list[tuple[float, float]], level: float) -> tuple[float, float]:
    """A row's credible interval by hand. With c = 1 + (n0 - 1) rho between 1 and n0, T = S / (m (1 - m)) is c times a
    chi-squared of k - 1 degrees, so u = ln c has, with the prior c^(-1/2) dc, the density e^(-u (k - 2) / 2 - T e^-u / 2);
    given rho the rate has the posterior Beta's mean and variance, plus the pooled rate's own error. Their averages over
    u by quadrature, the Beta of that mean and variance; the shown value never outside. Where no group has a success (or
    all have nothing else), Jeffreys' posterior of one rate over all the trials."""
    m = _fit(groups)[0] if 0 < sum(gx for gx, _ in groups) < sum(gn for _, gn in groups) else 0.0
    g = [(gx, gn) for gx, gn in groups if gn > 0]
    big_x, big_n, q, k = sum(gx for gx, _ in g), sum(gn for _, gn in g), sum(gn * gn for _, gn in g), len(g)
    if big_x in (0, big_n):
        shown, mu = big_x / big_n, (big_x + 0.5) / (big_n + 1)
        var = mu * (1 - mu) / (big_n + 2)
    else:
        shown = rate(x, n, groups)
        n0 = (big_n - q / big_n) / (k - 1)
        spread = sum(gn * (gx / gn - m) ** 2 for gx, gn in g) / (m * (1 - m))
        top = math.log(n0)

        def log_density(u: float) -> float:
            return -u * (k - 2) / 2 - spread * math.exp(-u) / 2
        peak = min(max(math.log(max(spread / max(k - 2, 0.5), 1e-9)), 0.0), top)

        def part(u: float, power: int) -> float:
            rho = (math.exp(u) - 1) / (n0 - 1)
            d = rho * n + 1 - rho
            mean = (rho * x + (1 - rho) * m) / d
            v = mean * (1 - mean) * rho / (rho * n + 1) + ((1 - rho) / d) ** 2 * m * (1 - m) * (big_n * (1 - rho) + rho * q) / big_n ** 2
            return math.exp(log_density(u) - log_density(peak)) * (1.0, mean, v + mean * mean)[power]
        whole, first, second = (integrate.quad(part, 0, top, args=(p,), points=[peak] if 0 < peak < top else None, limit=500)[0] for p in range(3))
        mu = first / whole
        var = second / whole - mu * mu
    t = mu * (1 - mu) / var - 1
    if t <= 0:
        return 0.0, 1.0
    lo, hi = stats.beta.ppf([(1 - level) / 2, (1 + level) / 2], mu * t, (1 - mu) * t)
    return min(float(lo), shown), max(float(hi), shown)


def test_the_credible_interval_is_the_posteriors_quantiles(backend):
    """shrunk(orders@refunded, orders) by month and agency, at 95 % and 80 %: each row's interval by hand (`interval`),
    the month's prior fitted by hand, the quantiles from SciPy; the rates are from 0.001 to 0.25, so the Betas range from
    a long tail to a narrow hump."""
    for level in (0.95, 0.8):
        request = {"measures": ["orders@refunded", "orders", "s"], "by": ["month", "agency"], **PERIOD, "formulas": {"s": "shrunk(orders@refunded, orders)"},
                   "intervals": level}
        rows = backend.query(shop_engine(backend.name).compile(request).sql)
        months = defaultdict(list)
        for r in rows:
            months[r[0]].append((r[2] or 0, r[3]))
        for r in rows:
            want = interval(r[2] or 0, r[3], months[r[0]], level)
            assert list(r[-2:]) == pytest.approx(list(want), abs=ERROR), (level, r[:2])


def test_the_note_names_the_credible_interval():
    c = shop_engine("duckdb").compile({"measures": ["s"], "by": ["month", "agency"], **PERIOD, "formulas": {"s": "shrunk(orders@refunded, orders)"},
                                       "intervals": True})
    assert c.notes[-1].endswith("s: the credible interval of the shrunk rate, its quantiles (the prior fitted to the rows beside it, "
                                "its own error counted)")


def _shop(of_run: list[int], seen: list[int], outcomes: dict[str, list[int]]) -> Engine:
    """An engine over groups (their number the place in `of_run`, which holds each one's run) and their visits: `seen` holds
    each visit's group, `outcomes` a 0 or 1 per visit, a measure each."""
    con = duckdb.connect()
    con.execute("CREATE TABLE grps AS SELECT unnest($1) AS grp, unnest($2) AS run, DATE '2026-01-01' AS first_day", [list(range(len(of_run))), of_run])
    columns = ", ".join(f"unnest(${k}) AS {name}" for k, name in enumerate(outcomes, 2))
    con.execute(f"CREATE TABLE visits AS SELECT unnest($1) AS grp, {columns}, DATE '2026-01-01' AS day", [seen, *outcomes.values()])
    return Engine(build({"name": "groups", "tables": {"grps": {"key": "grp"}},
                         "entity": {"table": "grps", "key": "grp", "anchor": "first", "anchors": {"first": "first_day"}},
                         "facts": {"visits": {"table": "visits", "date": "day", "entity": "grp"}},
                         "dimensions": {"grp": {"table": "grps", "expr": "grp"}, "run": {"table": "grps", "expr": "run"}},
                         "measures": {"visitors": {"fact": "visits", "agg": "count"},
                                      **{name: {"fact": "visits", "agg": "sum", "expr": name} for name in outcomes}}}), con=con)


def _groups(groups: list[tuple[int, int]]) -> list[tuple]:
    """(run, group, shrunk rate, low, high) of groups of (visits, conversions)."""
    seen = [k for k, (n, _) in enumerate(groups) for _ in range(n)]
    converted = [int(v < x) for n, x in groups for v in range(n)]
    return _shop([0] * len(groups), seen, {"conversions": converted}).run(
        {"measures": ["s"], "by": ["run", "grp"], "as_of": "2026-01-31", "intervals": True, "formulas": {"s": "shrunk(conversions, visitors)"}}).rows


def _covered(runs: int, size: int, visitors: tuple[int, int], prior: tuple[float, float]) -> float:
    """`runs` runs of `size` groups, each of `visitors` visitors (from, to), its rate drawn from Beta(`prior`) and its
    conversions from Binomial(n, rate); shrunk(conversions, visitors, run) among the groups of a run: the share of the
    95 % intervals that hold their group's rate."""
    rng = random.Random(20261219)
    of_run, rates, seen, converted = [], [], [], []
    for run in range(runs):
        for _ in range(size):
            p = rng.betavariate(*prior)
            of_run.append(run)
            rates.append(p)
            for _ in range(rng.randrange(visitors[0], visitors[1] + 1)):
                seen.append(len(rates) - 1)
                converted.append(int(rng.random() < p))
    rows = _shop(of_run, seen, {"conversions": converted}).run({"measures": ["s"], "by": ["run", "grp"], "as_of": "2026-01-31", "intervals": True,
                                                                "formulas": {"s": "shrunk(conversions, visitors, run)"}}).rows
    assert len(rows) == runs * size and all(r[3] is not None for r in rows)
    return sum(1 for r in rows if r[3] <= rates[r[1]] <= r[4]) / len(rows)


def test_about_95_percent_of_the_credible_intervals_hold_the_groups_rate():
    """80 runs of 50 groups of 5 to 200 visitors, rates from Beta(2, 18) (mean 0.1): 0.942 of the 4000 intervals hold
    their group's rate (0.939 with the prior taken as known: with 50 groups its error is small)."""
    assert 0.92 <= _covered(80, 50, (5, 200), (2, 18)) <= 0.97


def test_with_few_groups_the_priors_error_widens_the_interval():
    """500 runs of 8 groups of 5 to 30 visitors, rates from Beta(1, 9): the prior fitted to 8 small groups is far from
    known. 0.943 of the 4000 intervals hold their group's rate; 0.897 with the prior's error to first order (step 14),
    0.736 with the prior taken as known, most of the misses where rho came out 0 and the interval was a point."""
    assert 0.92 <= _covered(500, 8, (5, 30), (1, 9)) <= 0.97


def test_of_three_groups_the_interval_still_holds():
    """1000 runs of 3 groups of 5 to 30 visitors, rates from Beta(1, 9): 0.934 of the 3000 intervals."""
    assert 0.92 <= _covered(1000, 3, (5, 30), (1, 9)) <= 0.97


SHRUNK = "shrunk(orders@refunded, orders)"


@pytest.mark.parametrize("formula, to", [(f"100 * {SHRUNK}", lambda v: 100 * v), (f"1 - {SHRUNK}", lambda v: 1 - v), (f"-{SHRUNK} / 4", lambda v: -v / 4),
                                         (f"1 / {SHRUNK}", lambda v: 1 / v), (f"1 / ({SHRUNK} - 0.008)", lambda v: 1 / (v - 0.008))])
def test_a_formula_around_shrunk_carries_its_interval(backend, formula, to):
    """A formula of one shrunk and numbers: its interval the formula at the rate's two ends (by hand, `interval`), the
    smaller one low; where a denominator crosses 0 between them (1 / (rate - 0.008) where the rate's interval holds 0.008),
    empty."""
    request = {"measures": ["orders@refunded", "orders", "t"], "by": ["month", "agency"], **PERIOD, "formulas": {"t": formula}, "intervals": True}
    c = shop_engine(backend.name).compile(request)
    assert said(c.notes, backend)[-1].endswith("t: the credible interval of the shrunk rate inside it carried through the formula (its value at the rate's two ends)")
    rows = backend.query(c.sql)
    months = defaultdict(list)
    for r in rows:
        months[r[0]].append((r[2] or 0, r[3]))
    crossed = 0
    for r in rows:
        lo, hi = interval(r[2] or 0, r[3], months[r[0]], 0.95)
        if "0.008" in formula and lo <= 0.008 <= hi:
            assert tuple(r[-2:]) == (None, None), r
            crossed += 1
            continue
        want = sorted([to(lo), to(hi)])
        assert list(r[-2:]) == pytest.approx(want, rel=1e-3, abs=100 * ERROR), (formula, r[:2])
    assert crossed > 0 if "0.008" in formula else crossed == 0


@pytest.mark.parametrize("formula", [f"{SHRUNK} * orders", f"{SHRUNK} / shrunk(orders@paid, orders)", f"round({SHRUNK}, 2)",
                                     f"{SHRUNK} + shrunk(orders@paid, orders) + orders", f"{SHRUNK} + shrunk(orders@paid, orders) - shrunk(orders, orders)"])
def test_a_shrunk_beside_a_measure_or_a_function_has_no_interval(backend, formula):
    c = shop_engine(backend.name).compile({"measures": ["t"], "by": ["month", "agency"], **PERIOD, "formulas": {"t": formula}, "intervals": True})
    assert ("t: no interval (shrunk(x, n) beside a measure, a product or a ratio of two of them, or a function: its credible interval, a posterior's, is "
            "carried only through arithmetic with numbers and a sum or a difference of two)") in said(c.notes, backend)[-1]
    assert {tuple(r[-2:]) for r in backend.query(c.sql)} == {(None, None)}


def combined(value: float, first: tuple[float, float, float], second: tuple[float, float, float], correlation: float) -> tuple[float, float]:
    """The interval of value = first + second, each (its value, its low, its high), by the method of variance estimates
    recovery (Zou and Donner 2008): the squares of the distances to the ends that move it the same way."""
    def half(end: int) -> float:
        a, b = abs(first[end] - first[0]), abs(second[end] - second[0])
        return math.sqrt(a * a + b * b + 2 * correlation * a * b)
    return value - half(1), value + half(2)


@pytest.mark.parametrize("formula, a, b", [(f"{SHRUNK} - shrunk(orders@paid, orders)", 1, -1), (f"100 * {SHRUNK} + 80 * shrunk(orders@paid, orders) + 7", 100, 80),
                                           (f"1 - ({SHRUNK} - shrunk(orders@paid, orders)) / 4", -0.25, 0.25)])
@pytest.mark.parametrize("asked", [True, {"bootstrap": 20}])
def test_two_shrunk_rates_of_the_same_trials(backend, formula, a, b, asked):
    """A sum or a difference of two shrunk rates of the same orders: each rate's own interval by hand, combined with the
    correlation furthest from 0 that two outcomes of one order can have against each other (Frechet), whichever the method."""
    request = {"measures": ["orders@refunded", "orders@paid", "orders", "t"], "by": ["month", "agency"], **PERIOD, "formulas": {"t": formula}, "intervals": asked}
    c = shop_engine(backend.name).compile(request)
    assert ("t: two shrunk rates' credible intervals combined, the root of their squared distances widened as far as two outcomes of the same trials can go "
            "against each other") in said(c.notes, backend)[-1]
    rows = backend.query(c.sql)
    months: dict = defaultdict(list)
    for r in rows:
        months[r[0]].append(r)
    for r in rows:
        ends = []
        for column, by in ((2, a), (3, b)):
            groups = [(g[column] or 0, g[4]) for g in months[r[0]]]
            lo, hi = interval(r[column] or 0, r[4], groups, 0.95)
            value = rate(r[column] or 0, r[4], groups)
            ends.append((value, (by * value, min(by * lo, by * hi), max(by * lo, by * hi))))
        p, o = ends[0][0], ends[1][0] if a * b < 0 else 1 - ends[1][0]
        odds = p * o / ((1 - p) * (1 - o))
        lo, hi = combined(r[5], ends[0][1], ends[1][1], math.sqrt(min(odds, 1 / odds)))
        assert list(r[-2:]) == pytest.approx([lo, hi], abs=3 * ERROR * max(abs(a), abs(b))), (formula, r[:2])


def test_two_shrunk_rates_of_different_trials(con):
    """A shrunk rate against its own a month before (`@delta`): two months' orders, taken as independent; their
    ratio (`@relative_change`) has no interval."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["refund_rate"] = {"expr": SHRUNK}
    engine = Engine(build(raw), con=con)
    plain = engine.run({"measures": ["orders@refunded", "orders"], "by": ["month", "agency"], **PERIOD}).rows
    months: dict = defaultdict(list)
    for month, agency, x, n in plain:
        months[month].append((agency, x or 0, n))

    def of(month: dt.date, agency: str) -> tuple[float, float, float]:
        groups = [(x, n) for _, x, n in months[month]]
        x, n = next((x, n) for who, x, n in months[month] if who == agency)
        return (rate(x, n, groups), *interval(x, n, groups, 0.95))
    result = engine.run({"measures": ["refund_rate@delta(-1, month)", "refund_rate@relative_change(-1, month)"], "by": ["month", "agency"], **PERIOD,
                         "intervals": True})
    compared = 0
    for month, agency, delta, _, lo, hi, *change in result.rows:
        assert change == [None, None]
        if month == dt.date(2026, 1, 1):
            continue
        now, (v, low, high) = of(month, agency), of((month - dt.timedelta(days=1)).replace(day=1), agency)
        assert delta == pytest.approx(now[0] - v)
        assert [lo, hi] == pytest.approx(list(combined(delta, now, (-v, -high, -low), 0)), abs=2 * ERROR), (month, agency)
        compared += 1
    assert compared >= 4
    note = next(n for n in result.notes if n.code == "NOISE")
    assert "@delta(-1, month): two shrunk rates' credible intervals combined, the root of their squared distances (the two taken as independent: rates of different trials)" in note
    assert "@relative_change(-1, month): no interval (shrunk(x, n) beside a measure, a product or a ratio of two of them" in note


def test_groups_without_a_success(con):
    """No visit converted in any of four groups: the rate shown is 0 and the interval, which was a point, goes up to the
    quantile of Jeffreys' posterior of one rate over all the 43 visits."""
    rows = _groups([(5, 0), (8, 0), (10, 0), (20, 0)])
    want = float(stats.beta.ppf(0.975, 0.5, 43.5))
    assert [(r[2], r[3]) for r in rows] == [(0, 0)] * 4
    assert [r[4] for r in rows] == pytest.approx([want] * 4, abs=ERROR)
    rows = _groups([(5, 5), (8, 8), (10, 10), (20, 20)])
    assert [(r[2], r[4]) for r in rows] == [(1, 1)] * 4
    assert [r[3] for r in rows] == pytest.approx([1 - want] * 4, abs=ERROR)


def test_about_95_percent_of_the_differences_hold_the_truth():
    """400 runs of 5 groups of 5 to 30 visitors; each visit is bought (its rate drawn from Beta(5, 5)), else complained of
    (likewise), never both: the difference of the two shrunk rates. 0.955 of the 2000 intervals hold the difference of
    the group's rates, 0.893 would with the two taken as independent."""
    rng = random.Random(20261224)
    of_run, truth, seen, bought, complained = [], [], [], [], []
    for run in range(400):
        for _ in range(5):
            p, other = rng.betavariate(5, 5), rng.betavariate(5, 5)
            for _ in range(rng.randrange(5, 31)):
                buys = rng.random() < p
                seen.append(len(truth))
                bought.append(int(buys))
                complained.append(int(not buys and rng.random() < other))
            truth.append(p - (1 - p) * other)
            of_run.append(run)
    rows = _shop(of_run, seen, {"bought": bought, "complained": complained}).run(
        {"measures": ["d"], "by": ["run", "grp"], "as_of": "2026-01-31", "intervals": True,
         "formulas": {"d": "shrunk(bought, visitors, run) - shrunk(complained, visitors, run)"}}).rows
    assert len(rows) == 2000 and all(r[3] is not None for r in rows)
    assert 0.93 <= sum(1 for r in rows if r[3] <= truth[r[1]] <= r[4]) / 2000 <= 0.98
