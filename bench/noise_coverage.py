"""How often a 95 % interval holds the truth, by simulation: the tables of docs/design/noise.md (numpy, and SciPy for `shrunk`; no database).

    python bench/noise_coverage.py [log]     # all the tables, or one; a few seconds to a minute each

Each formula is written here again from the design, not called from the engine: the tests hold the engine to the same
formulas by hand, and these tables say what the formulas are worth."""
from __future__ import annotations

import math
import sys
from collections.abc import Callable

import numpy as np

Z = 1.959963984540054
Draw = Callable[[np.random.Generator, int], np.ndarray]


def log_scale(runs: int = 4000) -> None:
    """Step 18: a total, a mean and the change of a total between two periods, of a Poisson(λ) number of entities with
    amounts of several distributions: the normal interval against the one on the log scale."""
    draws: dict[str, Draw] = {"lognormal(0, 1)": lambda r, n: r.lognormal(0, 1, n), "lognormal(0, 1.5)": lambda r, n: r.lognormal(0, 1.5, n),
                              "exponential": lambda r, n: r.exponential(1, n), "a count": lambda r, n: np.ones(n)}
    print("amounts, mean size | total: normal, log | mean: normal, log | change: normal, log")
    for name, draw in draws.items():
        mean = {"lognormal(0, 1)": math.exp(0.5), "lognormal(0, 1.5)": math.exp(1.125)}.get(name, 1.0)
        for size in (10, 30, 100, 300):
            rng = np.random.default_rng(1)
            held = np.zeros(6)
            for _ in range(runs):
                a, b = (draw(rng, max(1, rng.poisson(size))) for _ in range(2))
                total, other = a.sum(), b.sum()
                m, c = total / len(a), total / other
                half = [Z * math.sqrt((a * a).sum()), Z * math.sqrt(((a - m) ** 2).sum()) / len(a),
                        Z * c * math.sqrt((a * a).sum() / total ** 2 + (b * b).sum() / other ** 2)]
                for j, (x, h, truth) in enumerate(zip((total, m, c), half, (size * mean, mean, 1.0))):
                    held[2 * j] += x - h <= truth <= x + h
                    held[2 * j + 1] += x * math.exp(-h / x) <= truth <= x * math.exp(h / x)
            print(f"{name}, {size} | " + " | ".join(f"{100 * held[2 * j] / runs:.1f}, {100 * held[2 * j + 1] / runs:.1f}" for j in range(3)), flush=True)


def _drawn_groups(rng: np.random.Generator, count: int, size: int, step: float, replicates: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """One draw of `count` groups, each a Poisson(size) number of entities with exponential amounts, their expected totals
    equal or each `step` standard errors (sqrt(2 size)) above the one before: the expected totals, the totals found, their
    variances sum x^2, and the totals per replicate of the Poisson bootstrap."""
    scale = 1 + step * math.sqrt(2 / size) * np.arange(count)
    n = np.maximum(rng.poisson(size, count), 1)
    of, starts = np.repeat(np.arange(count), n), np.concatenate([[0], np.cumsum(n)[:-1]])
    amounts = rng.exponential(1, len(of)) * scale[of]
    drawn = np.add.reduceat(rng.poisson(1, (replicates, len(of))) * amounts, starts, axis=1)
    return size * scale, np.add.reduceat(amounts, starts), np.add.reduceat(amounts ** 2, starts), drawn


def groups(runs: int = 1000, replicates: int = 200) -> None:
    """Step 19: the least, the 0.25 quantile, the median, the 0.9 quantile, the largest and the standard deviation of the
    revenues of several groups, by the Poisson bootstrap."""
    print("groups, mean size, step in standard errors | min | 0.25 | median | 0.9 | max | stddev")
    lo, hi = math.ceil(replicates * 0.025) - 1, replicates - math.ceil(replicates * 0.025)

    def of(x: np.ndarray) -> list[np.ndarray]:
        return [*np.quantile(x, (0, 0.25, 0.5, 0.9, 1), axis=-1), np.std(x, axis=-1, ddof=1)]
    for count, size in ((3, 100), (10, 100), (30, 100), (90, 100), (10, 30), (30, 30), (90, 30), (30, 10)):
        for step in (0.0, 1.0, 3.0):
            rng, held = np.random.default_rng(1), np.zeros(6)
            for _ in range(runs):
                expected, _, _, drawn = _drawn_groups(rng, count, size, step, replicates)
                for j, (truth, values) in enumerate(zip(of(expected), of(drawn))):
                    ends = np.sort(values)
                    held[j] += ends[lo] <= truth <= ends[hi]
            print(f"{count}, {size}, {step:g} | " + " | ".join(f"{100 * h / runs:.1f}" for h in held), flush=True)


def apart(runs: int = 1000, replicates: int = 200) -> None:
    """Step 19: whether the data tell where the least group's interval holds: only the draws where one group is the least of
    99 % (of every one) of the replicates, or lies 3 (4) standard errors of the difference below every other: how many
    draws pass, and how many of those hold the truth."""
    print("groups, mean size, step | every draw held | least in 99 % of the replicates: passed, held | in every one | 3 errors apart | 4 errors apart")
    lo, hi = math.ceil(replicates * 0.025) - 1, replicates - math.ceil(replicates * 0.025)
    for count, size in ((3, 100), (30, 100), (30, 10)):
        for step in (0.0, 1.0, 2.0, 3.0, 6.0, 10.0):
            rng, passed, held, every = np.random.default_rng(1), np.zeros(4), np.zeros(4), 0
            for _ in range(runs):
                expected, found, v, drawn = _drawn_groups(rng, count, size, step, replicates)
                ends = np.sort(drawn.min(1))
                holds = ends[lo] <= expected.min() <= ends[hi]
                least = int(found.argmin())
                same = np.bincount(drawn.argmin(1), minlength=count).max() / replicates
                gap = np.delete((found - found[least]) / np.sqrt(v + v[least]), least).min()
                rules = np.array([same >= 0.99, same == 1, gap >= 3, gap >= 4])
                every, passed, held = every + holds, passed + rules, held + rules * holds
            print(f"{count}, {size}, {step:g} | {100 * every / runs:.1f} | " +
                  " | ".join(f"{100 * n / runs:.1f}, " + (f"{100 * h / n:.0f}" if n else "-") for n, h in zip(passed, held)), flush=True)


def group_counts(runs: int = 4000) -> None:
    """Step 19: the number of the groups with any entity, by the entities alone in their group (V = their number) and by
    the replicates' own counts (biased low): 200 groups of a Poisson(λ) number of entities each."""
    print("mean size of a group, expected groups | the entities alone, half-width | the replicates' own counts")
    for size in (0.5, 1, 2, 4):
        rng = np.random.default_rng(1)
        truth, alone, boot, width = 200 * (1 - math.exp(-size)), 0, 0, 0.0
        for _ in range(runs):
            n = rng.poisson(size, 200)
            value, single = (n > 0).sum(), (n == 1).sum()
            half = Z * math.sqrt(single)
            alone += value - half <= truth <= value + half
            width += half
            kept = np.sort((rng.poisson(np.broadcast_to(n, (200, 200))) > 0).sum(1))
            boot += kept[4] <= truth <= kept[195]
        print(f"{size:g}, {truth:.1f} | {100 * alone / runs:.1f}, {width / runs:.1f} | {100 * boot / runs:.1f}", flush=True)


def distinct_values(runs: int = 1000, replicates: int = 200) -> None:
    """Step 27: how many different values (campaigns, products) a Poisson number of entities uses, 1 + Poisson(1) rows each, some values
    far more popular than others (Zipf) or none: by the entities alone with a value (x = how many a unit is alone with), the delta
    method and the bootstrap (the value + sum of (w - 1) x), and by the replicates' own counts (biased low). A count is whole: an
    interval that ends within half a value of the expected number holds it (where every value is found it has no width)."""
    lo, hi = math.ceil(replicates * 0.025) - 1, replicates - math.ceil(replicates * 0.025)
    print("values, popularity, entities | different values, expected | delta method: held, se / sd | bootstrap: held | the replicates' own counts: held")
    for many in (5, 50, 1000, 20000):
        for zipf in (False, True):
            chance = 1 / np.arange(1, many + 1) if zipf else np.ones(many)
            chance /= chance.sum()
            for size in (30, 200, 2000):
                rng = np.random.default_rng(1)
                found, held, ses = [], [], []
                for _ in range(runs):
                    unit = np.repeat(np.arange(k := max(rng.poisson(size), 1)), 1 + rng.poisson(1, k))
                    pairs = np.unique(np.stack([rng.choice(many, len(unit), p=chance), unit], 1), axis=0)
                    value, first, m = np.unique(pairs[:, 0], return_index=True, return_counts=True)
                    x = np.bincount(pairs[first[m == 1], 1], minlength=k)
                    w = rng.poisson(1, (replicates, k))
                    boot = np.sort(len(value) + (w - 1) @ x)
                    own = np.sort((np.add.reduceat(w[:, pairs[:, 1]], first, axis=1) > 0).sum(1))
                    ses.append(math.sqrt(x @ x))
                    found.append(len(value))
                    held.append([len(value) - Z * ses[-1], len(value) + Z * ses[-1], boot[lo], boot[hi], own[lo], own[hi]])
                truth, ends = np.mean(found), np.array(held)
                a, b, c = (100 * ((ends[:, j] <= truth + 0.5) & (truth - 0.5 <= ends[:, j + 1])).mean() for j in (0, 2, 4))
                sd = np.std(found)
                print(f"{many}, {'Zipf' if zipf else 'equal'}, {size} | {truth:.1f} | {a:.1f}, {np.sqrt(np.mean(np.square(ses))) / sd if sd else float('nan'):.2f} | {b:.1f} | {c:.1f}",
                      flush=True)


def nearly_all(runs: int = 1000) -> None:
    """Step 29: how many of 100 intervals hold, by the number f of the values that one entity alone holds: of the count of distinct_values where nearly
    every value is found (held to a twentieth of a value), of a sum of money over it, and of its change between two draws (f the smaller of the two)."""
    print("values, popularity, entities | not found, expected | the count: f = 0; 1; 2; 3; 4; 5 and more (draws, held) | money / count | change")
    for many, zipf, size in ((5, 0, 8), (5, 0, 15), (5, 1, 15), (5, 1, 60), (30, 0, 60), (30, 0, 90), (30, 1, 60), (30, 1, 120), (30, 1, 400), (30, 1.5, 400), (50, 0, 120), (50, 1, 400), (200, 0, 700),
                             (200, 1, 2000)):
        chance = np.arange(1, many + 1.0) ** -zipf
        chance /= chance.sum()
        rng = np.random.default_rng(1)
        got = []
        for _ in range(runs):
            unit = np.repeat(np.arange(k := max(rng.poisson(size), 1)), 1 + rng.poisson(1, k))
            money = np.bincount(unit, rng.exponential(1, len(unit)), k)
            pairs = np.unique(np.stack([rng.choice(many, len(unit), p=chance), unit], 1), axis=0)
            _, first, m = np.unique(pairs[:, 0], return_index=True, return_counts=True)
            x = np.bincount(pairs[first[m == 1], 1], minlength=k)
            got.append((len(first), x.sum(), x @ x, money.sum(), money @ money, money @ x))
        y, f, xx, total, mm, mx = np.array(got, dtype=float).T
        truth = (1 - np.exp(-size * (1 - (1 - chance) * np.exp(-chance)))).sum()          # a Poisson number of entities holds the value
        ratio = total / y
        half = runs // 2
        cells = []
        for by, held in ((f, np.abs(y - truth) <= Z * np.sqrt(xx) + 0.05),
                         (f, np.abs(ratio - ratio.mean()) <= Z * np.sqrt(mm - 2 * ratio * mx + ratio ** 2 * xx) / y),
                         (np.minimum(f[:half], f[half:]), np.abs(y[:half] - y[half:]) <= Z * np.sqrt(xx[:half] + xx[half:]) + 0.05)):
            of = [np.minimum(by, 5) == n for n in range(6)]
            cells.append("; ".join(f"{o.sum()}, {100 * held[o].mean():.0f}" if o.sum() >= 20 else "-" for o in of))
        print(f"{many}, k^-{zipf}, {size} | {many - truth:.2f} | {' | '.join(cells)}", flush=True)


def trims(runs: int = 1000, replicates: int = 200) -> None:
    """Step 20: the total of the entities up to their p-quantile, by the bootstrap: the threshold moved by its entities' pull
    (step 15) and the entities ranked again in each replicate; and the median of those kept, ranked again. The truth is the
    statistic's mean over 4000 other draws."""
    draws: dict[str, Draw] = {"lognormal(0, 1)": lambda r, n: r.lognormal(0, 1, n), "lognormal(0, 1.5)": lambda r, n: r.lognormal(0, 1.5, n),
                              "exponential": lambda r, n: r.exponential(1, n)}
    lo, hi = math.ceil(replicates * 0.025) - 1, replicates - math.ceil(replicates * 0.025)
    print("amounts, mean size, p | total: the pull, ranked again, its width over the pull's | median, ranked again")
    for name, draw in draws.items():
        for size in (50, 200, 1000):
            for p in (0.9, 0.99):
                rng = np.random.default_rng(1)

                def kept(x: np.ndarray, p: float = p) -> np.ndarray:
                    return x[x <= np.quantile(x, p)]
                others = [kept(draw(rng, max(rng.poisson(size), 2))) for _ in range(4000)]
                total, middle = np.mean([x.sum() for x in others]), np.mean([np.median(x) for x in others])
                held, width = np.zeros(3), np.zeros(2)
                for _ in range(runs):
                    x = np.sort(draw(rng, max(rng.poisson(size), 2)))
                    q = np.quantile(x, p)
                    stays = x <= q
                    w = rng.poisson(1, (replicates, len(x)))
                    pulled = np.sort(w @ (x * stays + q * (stays.mean() - stays)))
                    again = [kept(np.repeat(x, k)) if k.any() else np.zeros(1) for k in w]
                    sums, medians = np.sort([a.sum() for a in again]), np.sort([np.median(a) for a in again])
                    held += [pulled[lo] <= total <= pulled[hi], sums[lo] <= total <= sums[hi], medians[lo] <= middle <= medians[hi]]
                    width += [pulled[hi] - pulled[lo], sums[hi] - sums[lo]]
                print(f"{name}, {size}, {p:g} | {100 * held[0] / runs:.1f}, {100 * held[1] / runs:.1f}, {width[1] / width[0]:.2f} | {100 * held[2] / runs:.1f}", flush=True)



def scores(runs: int = 1000, replicates: int = 200) -> None:
    """Step 21: why a score and a backtest have no interval. Weekly totals of a Poisson(100) number of exponential amounts,
    the last week raised by `jump` standard errors; zscore(x, 8) of it, and the mean absolute error of the mean of the 4
    weeks before over the last 4: the replicates' median over the value, and how often their 95 % interval holds the
    statistic's mean over the runs."""
    lo, hi = math.ceil(replicates * 0.025) - 1, replicates - math.ceil(replicates * 0.025)
    print("jump | zscore: the replicates' median over the value, held | backtest_mae: the same")
    for jump in (3, 6, 12):
        rng = np.random.default_rng(1)
        ratios: list[list[float]] = [[], []]
        found: list[list[tuple[float, float, float]]] = [[], []]
        for _ in range(runs):
            drawn = np.zeros((replicates + 1, 9))
            for week in range(9):
                x = rng.exponential(1, max(rng.poisson(100), 1)) * (1 + jump * math.sqrt(2 / 100) * (week == 8))
                drawn[0, week], drawn[1:, week] = x.sum(), rng.poisson(1, (replicates, len(x))) @ x
            errors = np.mean([abs(drawn[:, k] - drawn[:, k - 4:k].mean(axis=1)) for k in range(4, 8)], axis=0)
            for j, value in enumerate(((drawn[:, 8] - drawn[:, :8].mean(axis=1)) / drawn[:, :8].std(axis=1, ddof=1), errors)):
                again = np.sort(value[1:])
                ratios[j].append(np.median(again) / value[0])
                found[j].append((again[lo], value[0], again[hi]))
        held = [np.mean([low <= np.mean([v for _, v, _ in of]) <= high for low, _, high in of]) for of in found]
        print(f"{jump} | " + " | ".join(f"{np.median(ratios[j]):.2f}, {100 * held[j]:.1f}" for j in range(2)), flush=True)


def _shrunk(x: np.ndarray, n: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(the shrunk rates, their low, their high) of groups of x successes among n trials, as step 22 has them."""
    from scipy.stats import beta
    trials, total, count, squares = n.sum(), x.sum(), len(n), (n * n).sum()
    m = total / trials
    if m * (1 - m) == 0:
        mu = np.full(count, (total + 0.5) / (trials + 1))
        value, v = np.full(count, m), mu * (1 - mu) / (trials + 2)
    else:
        n0 = (trials - squares / trials) / (count - 1)
        spread, nu, top = max((x * x / n).sum() - total * m, 0) / (m * (1 - m)), max(count - 2, 0.5), math.log(n0)
        mode = min(max(math.log(spread / nu), 0), top) if spread > 0 else 0.0
        far = 8 * math.sqrt(2 / nu)
        start, stop = max(0, mode - far), min(top, mode + far + 40 / nu)
        u = start + (stop - start) * (np.arange(60) + 0.5) / 60
        density = -(count - 2) / 2 * u - spread / 2 * np.exp(-u)
        w = np.exp(density - density.max())
        rho = ((np.exp(u) - 1) / (n0 - 1))[:, None]
        d = rho * n + 1 - rho
        means = (rho * x + (1 - rho) * m) / d
        within = means * (1 - means) * rho / (rho * n + 1) + ((1 - rho) / d) ** 2 * m * (1 - m) * (trials * (1 - rho) + rho * squares) / trials ** 2
        mu = np.average(means, axis=0, weights=w)
        v = np.average(within + means ** 2, axis=0, weights=w) - mu * mu
        r = min(max((spread - (count - 1)) / (trials - squares / trials - (count - 1)), 0), 1)
        value = (r * x + (1 - r) * m) / (r * n + 1 - r)
    t = np.maximum(mu * (1 - mu) / v - 1, 1e-9)
    return value, np.minimum(beta.ppf(0.025, mu * t, (1 - mu) * t), value), np.maximum(beta.ppf(0.975, mu * t, (1 - mu) * t), value)


def shrunk(rows: int = 6000) -> None:
    """Step 22: the credible interval of a shrunk rate, and of the difference of two: of other trials, and of the same trials
    (the second outcome only where the first is not), taken as independent and with Frechet's bound of their correlation."""
    print("groups, their rates, their trials | one rate | a difference: other trials | the same trials: as independent, with the bound")
    for count in (3, 5, 8, 20, 50):
        for a, b, least, most in ((2, 18, 5, 200), (1, 9, 5, 30), (1, 60, 20, 300), (5, 5, 5, 30)):
            rng = np.random.default_rng(3)
            held, runs = np.zeros(4), max(200, rows // count)
            for _ in range(runs):
                rates, others = rng.beta(a, b, count), rng.beta(a, b, count)
                n, k = (rng.integers(least, most + 1, count) for _ in range(2))
                x, y = rng.binomial(n, rates), rng.binomial(k, others)
                z = rng.binomial(n - x, others)
                one, two, same = _shrunk(x * 1.0, n * 1.0), _shrunk(y * 1.0, k * 1.0), _shrunk(z * 1.0, n * 1.0)
                held[0] += ((one[1] <= rates) & (rates <= one[2])).mean()
                p, q = one[0] * same[0], (1 - one[0]) * (1 - same[0])
                bound = np.sqrt(np.minimum(p, q) / np.maximum(p, q))
                for j, (other, truth, r) in enumerate(((two, others, 0.0), (same, (1 - rates) * others, 0.0), (same, (1 - rates) * others, bound)), 1):
                    d = one[0] - other[0]
                    down, up, left, right = one[0] - one[1], one[2] - one[0], other[0] - other[1], other[2] - other[0]
                    low, high = d - np.sqrt(down ** 2 + right ** 2 + 2 * r * down * right), d + np.sqrt(up ** 2 + left ** 2 + 2 * r * up * left)
                    held[j] += ((low <= rates - truth) & (rates - truth <= high)).mean()
            print(f"{count}, Beta({a}, {b}), {least}-{most} | " + " | ".join(
                (f"{held[0] / runs:.1%}", f"{held[1] / runs:.1%}", f"{held[2] / runs:.1%}, {held[3] / runs:.1%}")), flush=True)


def _repeated(x: np.ndarray, w: np.ndarray, q: float) -> np.ndarray:
    """Per replicate (a row of `w`), the quantile of the sorted values `x` each repeated w times, linear as `quantile_cont`."""
    ends = np.cumsum(w, 1)
    place = q * np.maximum(ends[:, -1] - 1, 0)
    low, last = np.floor(place), len(x) - 1
    a, b = (np.minimum((ends <= k[:, None]).sum(1), last) for k in (low, np.ceil(place)))
    return np.where(ends[:, -1] > 0, x[a] * (1 - (place - low)) + x[b] * (place - low), np.nan)


def _ends(values: np.ndarray) -> tuple[float, float]:
    """The 95 % interval of the replicates' values: their order statistics."""
    v = np.sort(values)
    n = np.count_nonzero(~np.isnan(v))
    k = max(1, math.ceil(n * 0.025))
    return v[k - 1], v[n - k]


def extremes(runs: int = 1000, replicates: int = 200) -> None:
    """Step 23: the least and the largest of the rows, by the bootstrap; the truth the statistic's own mean."""
    print("amounts, rows | min | max")
    draws: dict[str, Draw] = {"exponential": lambda r, n: r.exponential(1, n), "lognormal(0, 1.5)": lambda r, n: r.lognormal(0, 1.5, n)}
    for name, draw in draws.items():
        for size in (30, 100, 1000):
            rng, held = np.random.default_rng(1), np.zeros(2)
            truth = [np.mean([f(draw(rng, size)) for _ in range(20_000)]) for f in (np.min, np.max)]
            for _ in range(runs):
                x = np.sort(draw(rng, size))
                there = rng.poisson(1, (replicates, size)) > 0
                for j, at in enumerate((there.argmax(1), size - 1 - there[:, ::-1].argmax(1))):
                    lo, hi = _ends(x[at])
                    held[j] += lo <= truth[j] <= hi
            print(f"{name}, {size} | " + " | ".join(f"{100 * h / runs:.1f}" for h in held), flush=True)


ROWS: dict[str, Draw] = {"one": lambda r, n: np.ones(n, int), "five": lambda r, n: np.full(n, 5), "geometric": lambda r, n: r.geometric(0.2, n),
                         "Pareto": lambda r, n: np.ceil(2 * (r.pareto(1.5, n) + 1e-9)).clip(1, 400).astype(int)}
SHAPES = (("one", 0.0), ("five", 1.0), ("five", 0.3), ("geometric", 0.8), ("geometric", 0.2), ("Pareto", 0.8), ("Pareto", 0.3))


def quantiles(runs: int = 700, replicates: int = 200, shapes: tuple[tuple[str, float], ...] = SHAPES) -> None:
    """Step 23: a quantile of the rows of a Poisson(n) number of entities, by the bootstrap. An entity has one row, five, a
    geometric number (mean 5) or a Pareto one (index 1.5, cut at 400); the values are lognormal(0, 1), a part `like` of the
    logarithm's variance the entity's own. The effective number of entities beyond the quantile, (sum m)^2 / sum m^2 * min(q, 1 - q),
    on average; the share held; and among the draws with 8 or more."""
    print("rows of an entity, alike, quantile, entities | expected beyond | held | draws with 8 or more, held among them | among the others")
    for name, like in shapes:
        def draw(r: np.random.Generator, n: int, name: str = name, like: float = like) -> tuple[np.ndarray, np.ndarray]:
            of = np.repeat(np.arange(n), ROWS[name](r, n))
            return np.exp(math.sqrt(like) * r.normal(0, 1, n)[of] + math.sqrt(1 - like) * r.normal(0, 1, len(of))), of
        for q in (0.5, 0.9, 0.95, 0.99):
            truth = math.exp({0.5: 0.0, 0.9: 1.2815515655446004, 0.95: 1.6448536269514722, 0.99: 2.3263478740408408}[q])
            for size in (k for k in (10, 20, 30, 60, 100, 200, 400, 800, 1600) if 1.9 <= k * (1 - q) <= 45):
                rng, found = np.random.default_rng(11), np.zeros((runs, 2))
                for run in range(runs):
                    n = max(1, rng.poisson(size))
                    x, of = draw(rng, n)
                    order = np.argsort(x)
                    lo, hi = _ends(_repeated(x[order], rng.poisson(1, (replicates, n))[:, of[order]], q))
                    m = np.bincount(of).astype(float)
                    found[run] = m.sum() ** 2 / (m * m).sum() * (1 - q), lo <= truth <= hi
                enough = found[:, 0] >= 8
                shares = [f"{100 * found[k, 1].mean():.0f}" if k.sum() >= 30 else "-" for k in (enough, ~enough)]
                print(f"{name}, {like:g}, {q}, {size} | {found[:, 0].mean():.1f} | {100 * found[:, 1].mean():.1f} | {100 * enough.mean():.0f} %, {shares[0]} | {shares[1]}",
                      flush=True)


TAILS: tuple[tuple[Draw, float, float], ...] = (                  # amounts, their mean, the mean of their squares
    (lambda r, n: r.exponential(1, n), 1.0, 2.0), (lambda r, n: r.lognormal(0, 1.5, n), math.exp(1.125), math.exp(4.5)),
    (lambda r, n: r.pareto(2.5, n) + 1, 2.5 / 1.5, 2.5 / 0.5))


def _median_group(values: np.ndarray) -> np.ndarray:
    """Per replicate, the median of the groups' values, those without an entity (nan) left out."""
    v = np.sort(values, -1)
    last = np.maximum((~np.isnan(v)).sum(-1) - 1, 0)
    return (np.take_along_axis(v, (last // 2)[..., None], -1)[..., 0] + np.take_along_axis(v, ((last + 1) // 2)[..., None], -1)[..., 0]) / 2


HEAVIER: tuple[tuple[Draw, float, float], ...] = ((lambda r, n: r.lognormal(0, 2, n), math.exp(2), math.exp(8)),)


def group_medians(count: int = 10, sizes: tuple[int, ...] = (5, 10, 30, 100, 300), runs: int = 1000, replicates: int = 200,
                  tails: tuple[tuple[Draw, float, float], ...] = TAILS) -> None:
    """Step 23: the median of the totals and of the means of `count` groups, by the bootstrap; groups of a Poisson number of
    entities, equal or spread e^-1.2 to e^1.2 around the size, expected values 0, 1 or 3 standard errors apart. A row a cell."""
    print("groups, size, spread, apart | per tail: total, mean (exponential, lognormal(0, 1.5) and Pareto(2.5) by default)")
    rng = np.random.default_rng(count)
    pool = min(max(4000, int(count * 300 * 2.2) + 3000) + 20000, 110000) if max(sizes) <= 300 else int(count * max(sizes) * 1.6) + 20000
    weights = rng.poisson(1, (replicates, pool)).astype(np.float32)
    for n in sizes:
        for spread in (False, True):
            size = (n * (np.exp(np.linspace(-1.2, 1.2, count)) if spread else np.ones(count)))[np.random.default_rng(7).permutation(count)]
            for step in (0.0, 1.0, 3.0):
                held = np.zeros(2 * len(tails))
                for _ in range(runs):
                    m = rng.poisson(size)
                    there, m = m > 0, m[m > 0]
                    ends = np.cumsum(m)
                    of, found, truth = np.repeat(np.arange(len(m)), m), [], []
                    for draw, mean, square in tails:
                        totals = n * mean + step * math.sqrt(n * square) * np.arange(count)
                        means = mean * (1 + step * math.sqrt(square - mean * mean) / mean / math.sqrt(n) * np.arange(count))
                        x = draw(rng, len(of))
                        found += [x * (totals / (size * mean))[there][of], x * (means / mean)[there][of]]
                        truth += [np.median(totals), np.median(means)]
                    found = np.stack([*found, np.ones(len(of))], 1).astype(np.float32)
                    at = rng.integers(0, pool - len(of))
                    sums = np.stack([weights[:, at + a:at + b] @ found[a:b] for a, b in zip(ends - m, ends)], 1)
                    number = np.where(sums[:, :, -1] > 0, sums[:, :, -1], np.nan)
                    for j, t in enumerate(truth):
                        lo, hi = _ends(_median_group(sums[:, :, j] / number if j % 2 else np.where(np.isnan(number), np.nan, sums[:, :, j])))
                        held[j] += lo <= t <= hi
                h = 100 * held / runs
                print(f"{count}, {n}, {spread}, {step:g} | " + " | ".join(f"{a:.1f}, {b:.1f}" for a, b in zip(h[::2], h[1::2])), flush=True)


def group_formulas(runs: int = 1000, replicates: int = 200) -> None:
    """Step 24: the average and the sum over G groups of a formula of each group's totals (S an amount, N a count), a Poisson
    number of entities each, the sizes spread e^-1.2 to e^1.2 around the mean, the groups' means 20 to 80: the pulls and the
    replicates as they are (step 19), and with step 24. The truth: the mean of the values over the runs."""
    formulas: dict[str, tuple[Callable[..., np.ndarray], Callable[..., tuple[np.ndarray, np.ndarray]]]] = {
        "S / N": (lambda s, n: s / n, lambda s, n: (1 / n, -s / n ** 2)), "S - 20 N": (lambda s, n: s - 20 * n, lambda s, n: (np.ones(len(s)), np.full(len(s), -20.0))),
        "S^2 / N": (lambda s, n: s * s / n, lambda s, n: (2 * s / n, -s * s / n ** 2))}
    print("formula, groups, mean size | average: delta before, now, bootstrap before, now | sum: the same")
    rng = np.random.default_rng(1)
    k = math.ceil(replicates * 0.025) - 1
    for name, (value, slopes) in formulas.items():
        for count, size in ((30, 1), (100, 1), (100, 2), (30, 4), (100, 10), (30, 30)):
            sizes, means = size * np.exp(np.linspace(-1.2, 1.2, count)), 20 + 60 * np.arange(count) / count
            found, low, high = np.zeros((runs, 2)), np.zeros((runs, 2, 4)), np.zeros((runs, 2, 4))
            for run in range(runs):
                m = rng.poisson(sizes)
                g = np.repeat(np.arange(count), m)
                orders = 1 + rng.poisson(1, len(g))
                amount = rng.gamma(orders, 1.0) * means[g]
                n, s = np.bincount(g, orders, count), np.bincount(g, amount, count)
                one = np.maximum(n, 1)
                x = np.where(n > 0, value(s, one), 0)
                a, b = slopes(s, one)
                pull = a[g] * amount + b[g] * orders
                d = np.clip(np.abs(np.bincount(g, pull, count)) / np.maximum(np.abs(x), 1e-9), 0, 1)
                raised = pull * np.sqrt((m[g] - d[g]) / np.maximum(m[g] - 1, 1))
                w = rng.poisson(1, (replicates, len(g)))
                at = (np.arange(replicates)[:, None] * count + g).ravel()
                nr, sr = (np.bincount(at, (w * v).ravel(), replicates * count).reshape(replicates, count) for v in (orders, amount))
                there = nr > 0
                xr = np.where(there, value(sr, np.maximum(nr, 1)), 0)
                times = there * replicates / np.maximum(there.sum(0), 1)
                moved = times * (xr - xr.sum(0) / np.maximum(there.sum(0), 1) + x)
                groups_there = (n > 0).sum()
                for q, (v, over) in enumerate(((x.sum() / groups_there, groups_there), (x.sum(), 1))):
                    found[run, q] = v
                    alone = x[g] - (v if q == 0 else 0)
                    for j, p in ((0, pull), (1, np.where(m[g] == 1, alone, raised))):
                        half = Z * math.sqrt((p * p).sum()) / over
                        low[run, q, j], high[run, q, j] = v - half, v + half
                    for j, (total, number) in ((2, (xr.sum(1), there.sum(1))), (3, (moved.sum(1), times.sum(1)))):
                        t = np.sort(total / number if q == 0 else total)
                        low[run, q, j], high[run, q, j] = t[k], t[replicates - 1 - k]
            truth = found.mean(0)[None, :, None]
            held = 100 * ((low <= truth) & (truth <= high)).mean(0)
            print(f"{name}, {count}, {size} | " + " | ".join(", ".join(f"{h:.1f}" for h in row) for row in held), flush=True)


def small_groups(runs: int = 2000, replicates: int = 100) -> None:
    """Step 25: an average of the groups' totals S, an average and a sum of their ratio S / N (N orders of a Poisson number of entities a
    group, an entity's orders 1 + Poisson(1)), by the number of entities in all the groups together and in each; the total and
    the mean of the same entities without groups; the average of the ratio by the bootstrap too."""
    draws: dict[str, Draw] = {"exponential": lambda r, n: r.exponential(1, n), "lognormal(0, 1)": lambda r, n: r.lognormal(0, 1, n) / math.exp(0.5)}
    print("amounts, groups, entities in all | average of totals | average of a ratio, by the bootstrap | sum of a ratio | plain total | plain mean")
    lo, hi = math.ceil(replicates * 0.025) - 1, replicates - math.ceil(replicates * 0.025)
    for name, draw in draws.items():
        for groups_ in (6, 12, 40, 200):
            for size in (20, 30, 60, 100, 240, 600):
                if size / groups_ < 0.5:
                    continue
                each, rng, cells = size / groups_, np.random.default_rng(3), runs * groups_
                n = rng.poisson(each, (runs, groups_))
                n[n.sum(1) == 0, 0] = 1
                of = np.repeat(np.arange(cells), n.ravel())
                row, orders = of // groups_, 1 + rng.poisson(1, len(of))
                s = np.add.reduceat(draw(rng, orders.sum()), np.concatenate([[0], np.cumsum(orders)[:-1]]))
                total, number = np.bincount(of, s, cells), np.bincount(of, orders, cells)
                there = (n > 0).sum(1)
                x = total / np.maximum(number, 1)
                average, m = x.reshape(runs, groups_).sum(1) / there, n.ravel()[of]
                raised = (s - x[of] * orders) / number[of] * np.sqrt(m / np.maximum(m - 1, 1))
                full, count = total.reshape(runs, groups_).sum(1), n.sum(1)
                found = (1 - math.exp(-each)) * groups_              # the groups with an entity, expected
                shapes = [(full / there, s / there[row], 2 * size / found), (average, np.where(m == 1, x[of] - average[row], raised) / there[row], 1.0),
                          (average * there, np.where(m == 1, x[of], raised), found), (full, s, 2.0 * size),
                          (full / count, (s - (full / count)[row]) / count[row], 2.0)]
                held = [100 * np.mean(np.abs(y - truth) <= Z * np.sqrt(np.bincount(row, pull ** 2, runs))) for y, pull, truth in shapes]
                xr = np.full((replicates, cells), np.nan)
                for r in range(replicates):
                    w = rng.poisson(1, len(of))
                    drawn = np.bincount(of, w * orders, cells)
                    np.divide(np.bincount(of, w * s, cells), drawn, out=xr[r], where=drawn > 0)
                times = (~np.isnan(xr)).sum(0)
                moved = xr - np.nansum(xr, 0) / np.maximum(times, 1) + x
                weight = np.where(np.isnan(xr), 0, replicates / np.maximum(times, 1))
                there_r = weight.reshape(replicates, runs, groups_).sum(2)
                sums = (np.nan_to_num(moved) * weight).reshape(replicates, runs, groups_).sum(2)
                means = np.sort(np.divide(sums, there_r, out=np.full_like(sums, np.inf), where=there_r > 0), 0)
                boot = 100 * np.mean((means[lo] <= 1) & (means[hi] >= 1))
                print(f"{name}, {groups_}, {size} | {held[0]:.1f} | {held[1]:.1f}, {boot:.1f} | " + " | ".join(f"{h:.1f}" for h in held[2:]), flush=True)


TABLES = {"log": log_scale, "groups": groups, "apart": apart, "group_counts": group_counts, "distinct_values": distinct_values, "nearly_all": nearly_all, "trims": trims, "scores": scores, "shrunk": shrunk,
          "extremes": extremes, "quantiles": quantiles, "group_medians": group_medians,
          "group_formulas": group_formulas, "small_groups": small_groups}

if __name__ == "__main__":
    for table in sys.argv[1:] or TABLES:
        print(f"\n{table}")
        TABLES[table]()
