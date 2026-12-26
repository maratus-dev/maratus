"""Projections in total and subtotal rows and the tail factor (docs/design/survival.md, "Totals" and "The tail factor").

projected(x) in a total or subtotal row is the sum of the projected cells under it, as R's ChainLadder prints its Total
row; its band there is Mack's (1993) error of a total, with the covariance of the cohorts that share the factors: Taylor
and Ashe's triangle gives Mack's published total reserve and its standard error. projected(x, tail, n) adds n steps past
the largest one found, the factors past the last step with one fitted as ChainLadder's tail = TRUE fits them: a straight
line of ln(f - 1) over the step, written here again with numpy's least squares."""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest
import yaml
from test_survival import AS_OF, WEEKS, chain
from test_survival_bands import GENINS, TRIANGLE, W0, Z95

from maratus import Engine, QueryError, build

LATEST = [row[-1] for row in GENINS]
AS_OF_10 = str(W0 + dt.timedelta(days=7 * 10 + 5))      # origin i has lived development weeks 0 .. 9 - i


def test_total_rows_sum_the_projected_cells(check):
    """projected(buyers) by week of life and cohort month as of 20 March, a subtotal per week and the totals row: each
    the sum of the cells under it, lived values and February's estimates of weeks 3-5 (January's growth), is_estimate
    where one of them is; the totals row adds every cell. The cells and their sums by hand (test_survival.chain)."""
    got = check({"measures": ["p"], "by": ["life_week", "cohort_month"], "subtotals": ["life_week"], "totals": True, "as_of": AS_OF,
                 "formulas": {"p": "projected(buyers)"}},
                f"""WITH r AS ({chain(WEEKS, 'm', 'k', 'e', 'lived')})
                    SELECT k, m, e, NOT lived, FALSE, FALSE FROM r
                    UNION ALL SELECT k, NULL, sum(e), bool_or(NOT lived), TRUE, FALSE FROM r GROUP BY k
                    UNION ALL SELECT NULL, NULL, sum(e), bool_or(NOT lived), TRUE, TRUE FROM r
                    ORDER BY 1 NULLS LAST, 2 NULLS LAST""", notes=1)
    assert [r[0] for r in got if r[-2] and not r[-1] and r[3]] == [3, 4, 5]     # the weeks February has not lived


def test_a_total_of_a_formula_is_the_formula_of_the_sums(check):
    """The lifetime value per customer: in a total row, the sum of the projected cumulative revenue over the sum of the
    projected cohort sizes (a ratio of sums, as a total row computes a ratio), not the sum of the ratios; `limit` cuts
    the rows of the breakdown, not what the totals row adds up."""
    cells = WEEKS.replace("count(DISTINCT o.customer_id)", "coalesce(sum(o.amount), 0)").replace(
        "BETWEEN 7 * k.k AND 7 * k.k + 6", "<= 7 * k.k + 6")
    size = "(SELECT count(*) FROM customers WHERE CAST(date_trunc('month', first_order_date) AS DATE) = r.m)"
    check({"measures": ["ltv"], "by": ["cohort_month", "life_week"], "totals": True, "limit": 4, "as_of": AS_OF,
           "formulas": {"ltv": "projected(running(revenue)) / nullif(projected(new_customers), 0)"}},
          f"""WITH r AS ({chain(cells, 'm', 'k', 'e', 'lived')})
              (SELECT m, k, e / {size}, NOT lived, FALSE FROM r ORDER BY m, k LIMIT 4)
              UNION ALL SELECT NULL, NULL, sum(e) / sum({size}), bool_or(NOT lived), TRUE FROM r""", notes=1)


def triangle(con, prefix: str, rows: list[list[float]], backend=None, weeks: list[int] | None = None) -> Engine:
    """The cumulative rows of a triangle as payments of cohort weeks (one origin each, origin i opened in week i or in
    weeks[i]) by week of development."""
    con.execute(f"CREATE OR REPLACE TABLE {prefix}origins (oid INTEGER, opened DATE)")
    con.execute(f"CREATE OR REPLACE TABLE {prefix}payments (oid INTEGER, paid_on DATE, amount DOUBLE)")
    for i, row in enumerate(rows):
        w = weeks[i] if weeks else i
        con.execute(f"INSERT INTO {prefix}origins VALUES (?, ?)", [i, W0 + dt.timedelta(days=7 * w)])
        con.executemany(f"INSERT INTO {prefix}payments VALUES (?, ?, ?)",
                        [(i, W0 + dt.timedelta(days=7 * (w + j)), c - (row[j - 1] if j else 0)) for j, c in enumerate(row)])
    tables = (backend.load(["origins", "payments"], prefix=prefix) if backend else None) or {"origins": f"{prefix}origins", "payments": f"{prefix}payments"}
    if backend:                   # a backend's tests compile in its dialect, then run there
        return Engine(build(yaml.safe_load(TRIANGLE)), tables, dialect=backend.name)
    return Engine(build(yaml.safe_load(TRIANGLE)), tables, con=con)


def mack(rows: list[list[float]]) -> tuple[list[float], list[float], list[float]]:
    """Mack's (1993) chain-ladder of a cumulative triangle: the factors, sigma^2 of each (the last one extrapolated as Mack
    does) and the sums of the values before each factor, index k for development k to k + 1."""
    n = len(rows[0])
    f, s2, before = [], [], []
    for k in range(n - 1):
        pairs = [r for r in rows if len(r) > k + 1]
        before.append(sum(r[k] for r in pairs))
        f.append(sum(r[k + 1] for r in pairs) / before[-1])
        s2.append(sum(r[k] * (r[k + 1] / r[k] - f[k]) ** 2 for r in pairs) / (len(pairs) - 1) if len(pairs) > 1
                  else min(s2[-1] ** 2 / s2[-2], s2[-2], s2[-1]))
    return f, s2, before


def mack_total(rows: list[list[float]], t: int) -> tuple[float, float]:
    """The sum over the origins of their values at the t-th development (1, 2, ...: week t - 1 of life, lived or projected) and Mack's standard error
    of that sum: each origin's squared error plus, for each two origins estimated, C_i C_j times 2 sigma^2 / f^2 / the sum
    before, over the steps after the later of their last known ones (Mack 1993, the error of the overall reserve)."""
    f, s2, before = mack(rows)
    est = {i: [*r[:t]] for i, r in enumerate(rows)}
    for r in est.values():
        while len(r) < t:
            r.append(r[-1] * f[len(r) - 1])
    c = {i: est[i][t - 1] for i in est}
    last = {i: len(r) for i, r in enumerate(rows)}               # the last development each origin has lived
    mse = sum(c[i] ** 2 * sum(s2[k] / f[k] ** 2 * (1 / est[i][k] + 1 / before[k]) for k in range(last[i] - 1, t - 1)) for i in c)
    for i, ci in c.items():
        for j, cj in c.items():
            if i < j:
                mse += ci * cj * sum(2 * s2[k] / f[k] ** 2 / before[k] for k in range(max(last[i], last[j]) - 1, t - 1))
    return sum(c.values()), math.sqrt(mse)


def test_mack_error_of_the_total_reserve_as_mack_published(con, backend):
    """Taylor and Ashe's triangle, a subtotal per week of development: at week 9 (the tenth) the sum of the ultimates and Mack's
    standard error of the total: Mack's published reserve 18,680,856 and error 2,447,095 to the unit; at every week the
    sum and the error of Mack's formula written here; the totals row (which adds up weeks) has the error of all its cells."""
    engine = triangle(con, "mt_", GENINS, backend)
    c = engine.compile({"formulas": {"p": "projected(running(paid))", "lo": "projected_low(running(paid))", "hi": "projected_high(running(paid), 0.9)"},
                        "measures": ["p", "lo", "hi"], "by": ["life_week", "cohort_week"], "subtotals": ["life_week"], "totals": True, "as_of": AS_OF_10})
    rows = backend.query(c.sql)
    subtotals = {r[0]: r for r in rows if r[-2] and not r[-1]}
    assert round(subtotals[9][2] - sum(LATEST)) == 18680856
    assert round((subtotals[9][2] - subtotals[9][3]) / Z95) == 2447095
    z90 = 1.6448536269514722
    for t in range(1, 11):
        total, error = mack_total(GENINS, t)
        week = subtotals[t - 1]
        assert week[2] == pytest.approx(total, rel=1e-9) and bool(week[5]) == (t > 1)
        assert week[2] - week[3] == pytest.approx(Z95 * error, rel=1e-9, abs=1e-6), t
        assert week[4] - week[2] == pytest.approx(z90 * error, rel=1e-9, abs=1e-6), t
    whole = rows[-1]
    assert whole[-1] and whole[2] == pytest.approx(sum(r[2] for r in rows if not r[-2]), rel=1e-12)
    assert whole[2] - whole[3] == pytest.approx(Z95 * propagated(GENINS, range(10), 10), rel=1e-7)


def propagated(rows: list[list[float]], which, t: int) -> float:
    """The standard error of the sum of the cells 1 .. t of the origins `which` under Mack's model, by propagating every error
    on its own: each factor's (variance sigma^2 / the sum before) and each origin's own at each step (sigma^2 times the
    estimate before), times the slope of the sum in it, taken numerically. No formula of a total in it."""
    f, s2, before = mack(rows)

    def cells(factors: list[float], shock: tuple[int, int, float] = (-1, -1, 0.0)) -> float:
        total = 0.0
        for i in which:
            c, known = rows[i][-1], len(rows[i])
            total += sum(rows[i][:t])
            for k in range(known - 1, t - 1):
                c = c * factors[k] + (shock[2] if shock[:2] == (i, k) else 0.0)
                total += c
        return total

    mse = 0.0
    for k in range(t - 1):
        slope = (cells([x + 1e-4 * (j == k) for j, x in enumerate(f)]) - cells([x - 1e-4 * (j == k) for j, x in enumerate(f)])) / 2e-4
        mse += slope ** 2 * s2[k] / before[k]
    for i in which:
        c = rows[i][-1]
        for k in range(len(rows[i]) - 1, t - 1):
            mse += ((cells(f, (i, k, 1.0)) - cells(f, (i, k, -1.0))) / 2) ** 2 * s2[k] * c
            c *= f[k]
    return math.sqrt(mse)


def test_the_band_of_a_total_across_steps(con, backend):
    """A subtotal per cohort adds up its weeks, the totals row every cell: an error made at a step is in every later cell of
    the origin, a factor's in every origin's. The errors against each error propagated on its own (`propagated`), and the
    oldest origin, all lived, without error; the sum of the cells' errors (as if they moved together) and the root of the
    sum of their squares (as if apart) are both another number."""
    engine = triangle(con, "ms_", GENINS, backend)
    c = engine.compile({"formulas": {"p": "projected(running(paid))", "lo": "projected_low(running(paid))", "hi": "projected_high(running(paid))"},
                        "measures": ["p", "lo", "hi"], "by": ["cohort_week", "life_week"], "subtotals": ["cohort_week"], "totals": True, "as_of": AS_OF_10})
    rows = backend.query(c.sql)
    subtotals = [r for r in rows if r[-2]]
    assert len(subtotals) == 11
    for i, r in enumerate(subtotals):
        error = propagated(GENINS, [i] if i < 10 else range(10), 10)
        assert (r[2] - r[3]) / Z95 == pytest.approx(error, rel=1e-7, abs=1e-3) and (r[4] - r[2]) / Z95 == pytest.approx(error, rel=1e-7, abs=1e-3), i
        cells = [(x[2] - x[3]) / Z95 for x in rows if not x[-2] and x[3] is not None and (i == 10 or x[0] == r[0])]
        assert i < 2 or math.hypot(*cells) * 1.01 < error < sum(cells) * 0.999
    assert subtotals[0][2:5] == (pytest.approx(sum(GENINS[0])),) * 3


def test_ten_points_by_hand(con, backend):
    """A triangle of ten points, x itself (no running): the factors 448/300, 380/304 and 189/180, and the band of the totals
    row as the sum over the steps of (the factor's error times all the later estimates it moves) and of each origin's
    own; a tail of one week with its factor, sigma and error off the three lines."""
    rows = [[100.0, 150.0, 180.0, 189.0], [110.0, 154.0, 200.0], [90.0, 144.0], [120.0]]
    engine = triangle(con, "mh_", [[sum(r[:j + 1]) for j in range(len(r))] for r in rows], backend)      # paid itself is the triangle's x
    f = [448 / 300, 380 / 304, 189 / 180]
    s2 = [((150 - 100 * f[0]) ** 2 / 100 + (154 - 110 * f[0]) ** 2 / 110 + (144 - 90 * f[0]) ** 2 / 90) / 2,
          (180 - 150 * f[1]) ** 2 / 150 + (200 - 154 * f[1]) ** 2 / 154]
    s2.append(min(s2[1] ** 2 / s2[0], s2[0], s2[1]))
    before = [300.0, 304.0, 180.0]
    def line(y: list[float]) -> float:            # over the steps 2, 3, 4, read at 5: the mean and twice the slope, half the outer difference
        return sum(y) / 3 + (y[2] - y[0]) / 2 * 2

    f.append(1 + math.exp(line([math.log(x - 1) for x in f])))
    s2.append(math.exp(2 * line([math.log(x) / 2 for x in s2])))
    of_factor = [s / b for s, b in zip(s2, before)]
    of_factor.append(math.exp(line([math.log(x) for x in of_factor])))
    est = {1: [200 * f[2]], 2: [144 * f[1]], 3: [120 * f[0]]}
    est[2].append(est[2][0] * f[2])
    est[3] += [est[3][0] * f[1], est[3][0] * f[1] * f[2]]
    for v in est.values():
        v.append(v[-1] * f[3])
    est[0] = [189 * f[3]]
    last = {0: 189.0, 1: 200.0, 2: 144.0, 3: 120.0}
    mse = 0.0
    for k in range(4):
        after = {i: sum(v[k - (3 - i):]) for i, v in est.items() if k >= 3 - i}      # the origin's estimates at step k + 2 and later
        mse += of_factor[k] / f[k] ** 2 * sum(after.values()) ** 2
        for i, x in after.items():
            start = last[i] if k == 3 - i else est[i][k - (3 - i) - 1]
            mse += s2[k] / (f[k] ** 2 * start) * x ** 2
    c = engine.compile({"formulas": {"p": "projected(paid, tail, 1)", "lo": "projected_low(paid, tail, 1, 0.9)"}, "measures": ["p", "lo"],
                        "by": ["cohort_week", "life_week"], "totals": True, "as_of": str(W0 + dt.timedelta(days=7 * 4 + 5))})
    got = backend.query(c.sql)
    z90 = 1.6448536269514722
    assert len(got) == 21 and got[-1][2] == pytest.approx(sum(map(sum, rows)) + sum(map(sum, est.values())), rel=1e-9)
    assert got[-1][2] - got[-1][3] == pytest.approx(z90 * math.sqrt(mse), rel=1e-9)
    oldest = next(r for r in got if r[1] == 4)                                          # its one step: the tail's own errors
    assert oldest[2] == pytest.approx(189 * f[3], rel=1e-9)
    assert oldest[2] - oldest[3] == pytest.approx(z90 * math.sqrt(189 * s2[3] + 189 ** 2 * of_factor[3]), rel=1e-9)


def test_the_error_across_steps_is_that_of_triangles_drawn_from_the_model():
    """Mack's model drawn 200 000 times past the last diagonal of Taylor and Ashe (the factors about the fitted ones, each
    origin's value about its factor's): the standard deviation of the youngest origin's sum and of all the cells' sum is
    within 2 % of the propagated error, which leaves out the products of two errors."""
    f, s2, before = mack(GENINS)
    rng = np.random.default_rng(22)
    drawn = [f[k] + rng.normal(size=200_000) * math.sqrt(s2[k] / before[k]) for k in range(9)]
    sums = []
    for row in GENINS:
        c, total = np.full(200_000, float(row[-1])), np.full(200_000, float(sum(row)))
        for k in range(len(row) - 1, 9):
            c = c * drawn[k] + rng.normal(size=200_000) * np.sqrt(s2[k] * np.maximum(c, 0))
            total += c
        sums.append(total)
    assert sums[9].std() == pytest.approx(propagated(GENINS, [9], 10), rel=0.02)
    assert sum(sums).std() == pytest.approx(propagated(GENINS, range(10), 10), rel=0.02)


def test_a_step_of_one_pair_after_another_has_no_band(con):
    """Two origins two weeks apart: weeks 4 and 5 each have one pair (the older origin). Week 4's sigma^2 is Mack's
    extrapolation from weeks 2 and 3; week 5's would need week 4's own, which one pair does not give, so the band of
    week 5 is empty (docs/design/survival.md, "Where none"), not read from week 3 alone (SQL's least skips an empty
    value on DuckDB and PostgreSQL, not on Oracle)."""
    engine = triangle(con, "m1_", [[100, 150, 180, 200, 210, 215], [100, 140, 170, 190]], weeks=[0, 2])
    got = engine.run({"formulas": {"p": "projected(running(paid))", "hi": "projected_high(running(paid))"}, "measures": ["p", "hi"],
                      "by": ["cohort_week", "life_week"], "as_of": str(W0 + dt.timedelta(days=7 * 6 + 5))}).rows
    young = {r[1]: r[2:4] for r in got if r[0] == W0 + dt.timedelta(days=14)}
    f4, f5 = 210 / 200, 215 / 210
    assert young[4][0] == pytest.approx(190 * f4, rel=1e-12) and young[5][0] == pytest.approx(190 * f4 * f5, rel=1e-12)
    assert young[4][1] is not None and young[5][1] is None


def chainladder_tail(f: list[float]) -> tuple[float, float, int]:
    """ChainLadder's tailfactor over the factors f (f[i - 1] for development i to i + 1): (intercept, slope, the last
    index above 1) of the least-squares line of log(f - 1) over the indices of the factors above 1."""
    up = [i + 1 for i, x in enumerate(f) if x > 1]
    slope, intercept = np.polyfit(up, [math.log(f[i - 1] - 1) for i in up], 1)
    return float(intercept), float(slope), max(up)


# R's ChainLadder on Taylor and Ashe with a tail of one factor (the line's at the step after the last), as its port to Python
# (chainladder 0.10.1, sigma and the factors' errors extrapolated log-linearly) prints it: Mack's standard error of each
# origin's ultimate and of the total
TAIL_ERRORS = [33257.2592, 86925.3027, 129832.233, 141136.602, 267300.491, 417811.743, 566587.685, 887098.576, 983777.870, 1379990.21]


def test_the_band_of_a_tail_step_as_chainladder_gives_it(con, backend):
    """projected_low(running(paid), tail, 3) on Taylor and Ashe: at week 10 the errors ChainLadder prints with a tail of one
    step, of each origin and of their total; at weeks 11 and 12 the same lines read a step further each."""
    engine = triangle(con, "mtb_", GENINS, backend)
    c = engine.compile({"formulas": {"p": "projected(running(paid), tail, 3)", "lo": "projected_low(running(paid), tail, 3)", "own": "projected_low(running(paid))"},
                        "measures": ["p", "lo", "own"], "by": ["life_week", "cohort_week"], "subtotals": ["life_week"], "as_of": AS_OF_10})
    rows = {(r[0], r[1]): r[2:5] for r in backend.query(c.sql)}
    origins = sorted({o for _, o in rows if o is not None})
    error = {k: (v[0] - v[1]) / Z95 for k, v in rows.items() if v[1] is not None}
    assert [error[(10, o)] for o in origins] == pytest.approx(TAIL_ERRORS, rel=1e-8)
    assert error[(10, None)] == pytest.approx(2490253.39300577, rel=1e-9)
    f, s2, before = mack(GENINS)
    a, b, m = chainladder_tail(f)
    of = [math.sqrt(s / p) for s, p in zip(s2, before)]
    sigma_line, error_line = (np.polyfit(range(1, 10), np.log(y), 1) for y in (np.sqrt(s2), of))
    for i, o in enumerate(origins):
        c_, mse = rows[(9, o)][0], (error[(9, o)] / rows[(9, o)][0]) ** 2 if i else 0.0
        for j in (1, 2, 3):
            fj = 1 + math.exp(a + b * (m + j))
            mse += (math.exp(2 * np.polyval(sigma_line, m + j)) / c_ + math.exp(2 * np.polyval(error_line, m + j))) / fj ** 2
            c_ *= fj
            assert rows[(9 + j, o)][0] == pytest.approx(c_, rel=1e-9) and error[(9 + j, o)] == pytest.approx(c_ * math.sqrt(mse), rel=1e-9), (o, j)
    assert all(v[2] is None for (t, _), v in rows.items() if t > 9)                  # without `tail` no factor there, no band
    assert all(rows[(t, o)][1] == pytest.approx(rows[(t, o)][2], rel=1e-12) for t in range(1, 10) for o in origins if rows[(t, o)][2] is not None)


def test_the_tail_extends_the_triangle_as_chainladder_does(con, backend):
    """projected(running(paid), tail, 100) on Taylor and Ashe: 100 more weeks of rows, each an estimate; past week 9
    (the last with a factor) each week's factor is 1 + exp(a + b (m + j)), ChainLadder's line, and at week 109 every
    origin's value is its ultimate times ChainLadder's tail factor (the product of the 100). Without a tail the same
    request ends at week 9."""
    engine = triangle(con, "mtl_", GENINS, backend)
    c = engine.compile({"formulas": {"p": "projected(running(paid), tail, 100)", "q": "projected(running(paid))", "hi": "projected_high(running(paid), tail, 100)"},
                        "measures": ["p", "q", "hi"], "by": ["cohort_week", "life_week"], "as_of": AS_OF_10})
    rows = {(r[0], r[1]): r[2:] for r in backend.query(c.sql)}
    f, _, _ = mack(GENINS)
    a, b, m = chainladder_tail(f)
    tail = math.prod(1 + math.exp(a + b * (m + j)) for j in range(1, 101))
    assert tail == pytest.approx(1.0294991710529175, rel=1e-12)
    origins = sorted({k[0] for k in rows})
    assert max(k[1] for k in rows) == 109 and len(rows) == 10 * 110
    for i, o in enumerate(origins):
        assert rows[(o, 109)][0] == pytest.approx(rows[(o, 9)][0] * tail, rel=1e-9)
        for t in (10, 11, 49):
            assert rows[(o, t)][0] / rows[(o, t - 1)][0] == pytest.approx(1 + math.exp(a + b * (m + t - 9)), rel=1e-9)
            assert rows[(o, t)][1] is None and rows[(o, t)][2] > rows[(o, t)][0] and rows[(o, t)][3]      # without a tail empty there; an estimate
        assert rows[(o, 9)][1] == pytest.approx(rows[(o, 9)][0], rel=1e-12)
    assert rows[(origins[0], 9)][2] is None and rows[(origins[1], 9)][2] is not None


@pytest.mark.parametrize(("rows", "after"), [
    # the last two factors multiply to 1.00005: development has ended, the tail's factors are 1
    ([[100, 200, 250, 250, 250.0125], [100, 210, 260, 260], [100, 190, 240], [100, 205], [100]], "flat"),
    # one factor above 1 (into week 2), the last two multiplying to more than 1.0001: no line through one point
    ([[100, 90, 108, 102.6], [100, 90, 108], [100, 90], [100]], "empty"),
    # f - 1 falls slowly (0.5, 0.45, 0.405): the 100 factors after the last multiply to more than 2
    ([[100, 150, 217.5, 305.6], [100, 150, 217.5], [100, 150], [100]], "empty"),
])
def test_the_tail_where_the_fit_says_no(con, rows, after):
    """ChainLadder's rules: no tail (1) past two last factors that multiply to at most 1.0001, none at all (empty here)
    with fewer than two factors above 1 or a tail factor above 2, which ChainLadder resets to 1."""
    engine = triangle(con, "mtn_", rows)
    n = len(rows[0])
    got = engine.run({"formulas": {"p": "projected(running(paid), tail, 3)", "hi": "projected_high(running(paid), tail, 3)"}, "measures": ["p", "hi"], "by": ["cohort_week", "life_week"],
                      "as_of": str(W0 + dt.timedelta(days=7 * n + 5))}).rows
    last = {r[0]: r[2:4] for r in got if r[1] == n - 1}
    for r in got:
        if r[1] >= n:
            value, high = last[r[0]]          # where development has ended the last week's estimate and its band go on
            assert (r[2], r[3]) == ((value, value if high is None else pytest.approx(high, rel=1e-12)) if after == "flat" else (None, None)), r


def test_a_subtotal_of_tail_steps_has_a_row(con):
    """A subtotal per week of development reaches the tail's weeks too, which no statement of the subtotal rows has rows
    for: each is the sum of the origins' estimates there."""
    engine = triangle(con, "mts_", GENINS)
    got = engine.run({"formulas": {"p": "projected(running(paid), tail, 2)"}, "measures": ["p"], "by": ["life_week", "cohort_week"],
                      "subtotals": ["life_week"], "as_of": AS_OF_10}).rows
    sub = {r[0]: r[2] for r in got if r[-1]}
    assert sorted(sub) == list(range(12))
    for t in (10, 11):
        assert sub[t] == pytest.approx(sum(r[2] for r in got if r[0] == t and not r[-1]), rel=1e-12)


@pytest.mark.parametrize(("query", "words"), [
    ({"formulas": {"p": "projected(buyers, tail, 0)"}}, "a whole number from 1 to 100"),
    ({"formulas": {"p": "projected(buyers, tail, 101)"}}, "a whole number from 1 to 100"),
    ({"formulas": {"p": "projected(buyers, tail)"}}, "a whole number from 1 to 100"),
    ({"formulas": {"p": "survival(buyers, tail, 3)"}}, "a tail is projected's"),
    ({"formulas": {"p": "projected(buyers, tail, 3) + projected(orders, tail, 4)"}}, "one number of steps"),
    ({"formulas": {"p": "projected(buyers, tail, 3)"}, "by": ["cohort_month", "life_bracket"]}, "brackets"),
    ({"formulas": {"p": "projected(buyers) - buyers"}, "totals": True}, "outside projected"),
    ({"formulas": {"p": "projected(buyers) + running(buyers)"}, "totals": True}, "a calculation over the rows"),
    ({"formulas": {"p": "projected(buyers)", "r": "rank(buyers, all_levels)"}, "measures": ["p", "r"], "totals": True}, "all_levels"),
    ({"formulas": {"p": "projected(buyers)"}, "totals": True, "having": {"orders": {"gt": 1}}}, "in `measures` too"),
])
def test_refused(engine, query, words):
    with pytest.raises(QueryError, match=words):
        engine.compile({"measures": ["p"], "by": ["cohort_month", "life_week"], "as_of": AS_OF, **query})
