"""The lifetime of an entity fitted to a histogram of its purchases (docs/design/fits.md, SEMANTICS section 17): BG/NBD
(Fader, Hardie and Lee 2005) for how many more it makes and whether it is still alive, Gamma-Gamma (Fader and Hardie
2013) for the money of one. Plain mathematics over (x, t_x, T) and the number of entities with each; no SQL here.

x: days with a purchase after the first; t_x: from the first purchase to the last; T: from the first purchase to as_of,
both in one unit of time (the unit of alpha). The likelihoods are maximised by Nelder-Mead over the logarithms of the
parameters."""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

LOG_BOUND = 12.0          # a parameter outside e^-12 .. e^12 is not identified by the data
_TERMS = 200_000          # of the series of 2F1; it needs a few thousand at z = 0.99


class FitError(ValueError):
    """The model cannot be fitted to these entities, and why."""


@dataclass(frozen=True, slots=True)
class Pattern:
    """Entities alike: `n` of them with `x` repeat purchases, the last `t_x` after the first, `t` observed."""
    x: int
    t_x: float
    t: float
    n: int


@dataclass(frozen=True, slots=True)
class BgNbd:
    """Purchases at a Poisson rate (gamma r, alpha) while alive; after each repeat one the entity leaves with a
    probability (beta a, b)."""
    r: float
    alpha: float
    a: float
    b: float
    log_likelihood: float

    def alive(self, x: int, t_x: float, t: float) -> float:
        """The probability that an entity with this history has not left by `t`. With no repeat purchase it cannot
        have: 1."""
        if x == 0:
            return 1.0
        return math.exp(-_log1p_exp(math.log(self.a / (self.b + x - 1)) + (self.r + x) * math.log((self.alpha + t) / (self.alpha + t_x))))

    def expected(self, ahead: float, x: int, t_x: float, t: float) -> float:
        """The expected purchases of the entity in (t, t + ahead] (equation 10 of the paper)."""
        a, b = self.a, self.b
        if abs(a - 1.0) < 1e-7:     # (a + b + x - 1) / (a - 1) has a removable singularity at a = 1
            a = 1.0 + 1e-7
        z = ahead / (self.alpha + t + ahead)
        f = hyp2f1(self.r + x, b + x, a + b + x - 1, z)
        left = math.exp((self.r + x) * math.log((self.alpha + t) / (self.alpha + t + ahead)))
        value = (a + b + x - 1) / (a - 1) * (1.0 - left * f)
        return value * self.alive(x, t_x, t)


@dataclass(frozen=True, slots=True)
class Money:
    """The mean value of an entity's repeat purchases: gamma values (shape p) whose rate is gamma(q, gamma) over entities."""
    p: float
    q: float
    gamma: float
    log_likelihood: float

    def expected(self, x: int, mean: float) -> float:
        """The expected value of one purchase of an entity whose `x` repeat purchases had the mean `mean`; with none,
        the population's (infinite unless q > 1)."""
        if self.p * x + self.q <= 1:
            return math.inf
        return self.p * (self.gamma + x * mean) / (self.p * x + self.q - 1)


def hyp2f1(a: float, b: float, c: float, z: float) -> float:
    """Gauss's hypergeometric function for 0 <= z < 1, by its series."""
    term = total = 1.0
    for n in range(_TERMS):
        term *= (a + n) * (b + n) / (c + n) * z / (n + 1)
        total += term
        if abs(term) <= 1e-15 * abs(total) and n > 10:
            return total
    raise FitError(f"the series of 2F1({a:g}, {b:g}; {c:g}; {z:g}) does not converge: ask for a shorter horizon")


def _log1p_exp(v: float) -> float:
    return v + math.log1p(math.exp(-v)) if v > 0 else math.log1p(math.exp(v))


def bgnbd_log_likelihood(r: float, alpha: float, a: float, b: float, patterns: Sequence[Pattern]) -> float:
    lg = math.lgamma
    base = r * math.log(alpha) - lg(r) + lg(a + b) - lg(b)
    total = 0.0
    for p in patterns:
        x = p.x
        value = base + lg(r + x) + lg(b + x) - lg(a + b + x) - (r + x) * math.log(alpha + p.t)
        if x > 0:       # alive at T, or left after the last purchase
            value += _log1p_exp(math.log(a / (b + x - 1)) + (r + x) * math.log((alpha + p.t) / (alpha + p.t_x)))
        total += p.n * value
    return total


def fit_bgnbd(patterns: Sequence[Pattern]) -> BgNbd:
    for p in patterns:
        if p.x < 0 or p.n < 0 or not 0 <= p.t_x <= p.t or (p.x == 0 and p.t_x != 0):
            raise FitError(f"not a history of purchases: x = {p.x}, t_x = {p.t_x}, T = {p.t}")
    repeaters = sum(p.n for p in patterns if p.x > 0)
    if repeaters == 0:
        raise FitError("no entity has a repeat purchase (a second day with one): the rates of purchase and of leaving cannot be told apart")
    if len({p.t for p in patterns}) == 1 and len({(p.x, p.t_x) for p in patterns}) < 3:
        raise FitError("the entities are all alike: nothing to fit four parameters to")

    def loss(v: Sequence[float]) -> float:
        r, alpha, a, b = (math.exp(x) for x in v)
        return -bgnbd_log_likelihood(r, alpha, a, b, patterns)

    mean_t = sum(p.n * p.t for p in patterns) / sum(p.n for p in patterns)
    best, value = _minimise(loss, [0.0, math.log(max(mean_t, 1e-3) / 4), 0.0, math.log(2.0)])
    r, alpha, a, b = (math.exp(x) for x in best)
    _identified(("r", "alpha", "a", "b"), best)
    return BgNbd(r, alpha, a, b, -value)


def fit_money(values: Sequence[tuple[int, float, int]]) -> Money:
    """`values`: (x, the mean value of the entity's x repeat purchases, entities alike), x > 0 and the mean above 0. Fitted
    to the means divided by their mean, so that the unit of money (cents, thousands) changes nothing: p and q have none,
    gamma is multiplied back, and the log-likelihood is that of the values as given."""
    if not values:
        raise FitError("no entity has a repeat purchase with a value above 0: the values cannot be fitted")
    if len({(x, m) for x, m, _ in values}) < 3:
        raise FitError("the entities' values are all alike: nothing to fit three parameters to")
    count = sum(n for _, _, n in values)
    scale = sum(m * n for _, m, n in values) / count
    scaled = [(x, m / scale, n) for x, m, n in values]

    def loss(v: Sequence[float]) -> float:
        p, q, g = (math.exp(x) for x in v)
        lg = math.lgamma
        base = q * math.log(g) - lg(q)
        total = 0.0
        for x, m, n in scaled:
            px = p * x
            total += n * (base + lg(px + q) - lg(px) + (px - 1) * math.log(m) + px * math.log(x) - (px + q) * math.log(g + x * m))
        return -total

    best, value = _minimise(loss, [math.log(2.0), math.log(3.0), 0.0])
    p, q, g = (math.exp(x) for x in best)
    _identified(("p", "q", "gamma"), best)
    return Money(p, q, g * scale, -value - count * math.log(scale))


def _identified(names: Sequence[str], at: Sequence[float]) -> None:
    out = [n for n, v in zip(names, at, strict=True) if abs(v) > LOG_BOUND - 0.5]
    if out:
        raise FitError(f"the data do not determine {', '.join(out)} (it runs to a bound): the model does not describe these entities, "
                       "or there are too few repeat purchases")


def _minimise(f: Callable[[Sequence[float]], float], start: Sequence[float]) -> tuple[list[float], float]:
    """Nelder-Mead, started again from where it stopped until it no longer improves."""
    def bounded(v: Sequence[float]) -> float:
        if any(abs(x) > LOG_BOUND for x in v):
            return math.inf
        return f(v)

    at, value = list(start), bounded(start)
    for _ in range(8):
        found, got, converged = _simplex(bounded, at)
        improved = value - got
        at, value = found, got
        if converged and improved <= 1e-7 * (1 + abs(value)):
            return at, value
    raise FitError("the fit did not converge: the likelihood has no clear maximum")


def _simplex(f: Callable[[Sequence[float]], float], start: Sequence[float], step: float = 0.5, limit: int = 2000) -> tuple[list[float], float, bool]:
    n = len(start)
    points = [list(start), *([v + (step if j == i else 0.0) for j, v in enumerate(start)] for i in range(n))]
    scored = sorted(((f(p), p) for p in points), key=lambda s: s[0])
    for _ in range(limit):
        best, worst = scored[0], scored[-1]
        if worst[0] - best[0] <= 1e-9 * (1 + abs(best[0])) and max(abs(p - q) for _, v in scored[1:] for p, q in zip(v, best[1])) <= 1e-6:
            return best[1], best[0], True
        centre = [sum(v[j] for _, v in scored[:-1]) / n for j in range(n)]

        def move(k: float, c_: list[float] = centre, w_: list[float] = worst[1]) -> tuple[float, list[float]]:
            p = [c + k * (c - w) for c, w in zip(c_, w_)]
            return f(p), p

        reflected = move(1.0)
        if reflected[0] < best[0]:
            expanded = move(2.0)
            scored[-1] = expanded if expanded[0] < reflected[0] else reflected
        elif reflected[0] < scored[-2][0]:
            scored[-1] = reflected
        else:
            contracted = move(0.5 if reflected[0] < worst[0] else -0.5)
            if contracted[0] < min(reflected[0], worst[0]):
                scored[-1] = contracted
            else:       # shrink towards the best
                scored = [best, *((f(p), p) for p in ([b + 0.5 * (v - b) for b, v in zip(best[1], point)] for _, point in scored[1:]))]
        scored.sort(key=lambda s: s[0])
    return scored[0][1], scored[0][0], False
