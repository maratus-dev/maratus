"""A trim's or a cap's threshold counted in an interval, computed in Python from the formulas (docs/design/noise.md,
steps 15, 28 and 31), for the tests to hold the engine's SQL to: each entity's pull on the threshold, the slope of a total along
it, the corrected components. Written from the formulas, not from the engine's SQL."""
from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from statistics import NormalDist


def quantile(values: list[float], q: float) -> float:
    """The interpolated quantile at q (n - 1), as quantile_cont and PERCENTILE_CONT."""
    s = sorted(values)
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def cube(q: float) -> float:
    """K^3 of Hall and Sheather's bandwidth at q (Koenker 2005, 3.4.1): h = n^(-1/3) z^(2/3) (1.5 phi(x)^2 / (2 x^2 + 1))^(1/3)."""
    nd = NormalDist()
    x, z = nd.inv_cdf(q), nd.inv_cdf(0.975)
    return (z ** (2 / 3) * (1.5 * nd.pdf(x) ** 2 / (2 * x * x + 1)) ** (1 / 3)) ** 3


@dataclass
class Threshold:
    """One group's threshold: its scores (entity, score, own side?), the kind of the modifier, and what follows."""
    entries: list[tuple[object, float, bool]]
    kind: str                       # "trim" or "cap"
    top: float | None = None
    bottom: float | None = None
    drop_largest: int | None = None

    def __post_init__(self) -> None:
        order = sorted(self.entries, key=lambda e: (e[1], e[2], e[0]))       # by score, the partner's first, then the entity
        self.rank = {(e, own): r + 1 for r, (e, _, own) in enumerate(order)}
        n = self.n = len(order)
        scores = [s for _, s, _ in order]
        if self.drop_largest is not None:
            top = sorted(self.entries, key=lambda e: (-e[1], e[0]))[:self.drop_largest]
            self.hi = {(e, own) for e, _, own in top}
            self.lo: set[tuple[object, bool]] = set()
            self.qh: float | None = max(s for e, s, own in self.entries if (e, own) not in self.hi)
            self.ql: float | None = None
        else:
            self.qh = quantile(scores, self.top) if self.top is not None else None
            self.ql = quantile(scores, self.bottom) if self.bottom is not None else None
            self.hi = {(e, own) for e, s, own in self.entries if self.qh is not None and s > self.qh}
            self.lo = {(e, own) for e, s, own in self.entries if self.ql is not None and s < self.ql}
        self.ph = 1 - len(self.hi) / n if self.drop_largest is None else 1.0          # a number left out: the next one is let in, whoever is kept pulls nothing
        self.pl = len(self.lo) / n
        self.pull_h: dict[object, float] = {}
        self.pull_l: dict[object, float] = {}
        still_h, still_l = self.fixed(self.top), self.fixed(self.bottom)
        for e, _, own in self.entries:
            self.pull_h[e] = self.pull_h.get(e, 0.0) + (0 if still_h else self.ph - 1 + ((e, own) in self.hi))
            self.pull_l[e] = self.pull_l.get(e, 0.0) + (0 if still_l else self.pl - ((e, own) in self.lo))

    def fixed(self, level: float | None) -> bool:
        """Step 28: the quantile cannot move: one value at every rank within two standard errors of its, and at the two it is read from."""
        if level is None:
            return False
        q, n = Fraction(str(level)), self.n
        off = [(abs(r - 1 - q * (n - 1)), s) for r, s in enumerate(sorted(s for _, s, _ in self.entries), 1)]
        return len({s for d, s in off if d <= 1 or d * d <= 4 * q * (1 - q) * n}) == 1

    def kept(self, e: object, own: bool = True) -> bool:
        return (e, own) not in self.hi and (e, own) not in self.lo

    def band(self, side: str) -> list[tuple[object, float, bool]]:
        """The scores read around a threshold: a trim's kept ones nearest it (from below the top, from above the bottom),
        a cap's on both sides of its rank."""
        n = self.n
        if side == "cap":
            assert self.top is not None
            c, k3 = 1 + self.top * (n - 1), cube(self.top)
            return [x for x in self.entries if abs(self.rank[(x[0], x[2])] - c) <= 1 or abs(self.rank[(x[0], x[2])] - c) ** 3 <= k3 * n * n]
        if side == "h":
            c = n - self.drop_largest if self.drop_largest is not None else 1 + (self.top or 0.0) * (n - 1)
            k3 = cube(0.99 if self.drop_largest is not None else self.top or 0.0)
            def near(r: int) -> bool:
                d = c - r
                return d <= 1 or d ** 3 <= k3 * n * n
        else:
            assert self.bottom is not None
            c, k3 = 1 + self.bottom * (n - 1), cube(self.bottom)
            def near(r: int) -> bool:
                d = r - c
                return d <= 1 or d ** 3 <= k3 * n * n
        return [x for x in self.entries if self.kept(x[0], x[2]) and near(self.rank[(x[0], x[2])])]

    def slope(self, side: str, x: dict[object, float]) -> float:
        """A trim's mean of x at a threshold: the local linear fit of x on the score over the own side's band, at Q."""
        q = self.qh if side == "h" else self.ql
        assert q is not None
        band = self.band(side)
        mine = [(e, s) for e, s, own in band if own]
        if not mine:
            return 0.0
        n_o = len(mine)
        t1 = sum(s - q for _, s in mine)
        t2 = sum((s - q) ** 2 for _, s in mine)
        sx = sum(x.get(e, 0.0) for e, _ in mine)
        st = sum(x.get(e, 0.0) * (s - q) for e, s in mine)
        spread = t2 - t1 * t1 / n_o
        b = (st - sx * t1 / n_o) / spread if spread > 1e-9 * t2 else 0.0
        return (sx - b * t1) / len(band)

    def spacing(self) -> float:
        band = [s for _, s, _ in self.band("cap")]
        return (max(band) - min(band)) / (len(band) - 1) if len(band) > 1 else 0.0         # one score: nothing to move to

    def corrections(self, x: dict[object, float]) -> dict[object, float]:
        """Each entity's correction of its component x (x: the component as read, after the trim or the cap, of the
        own side's entities)."""
        if self.kind == "cap":
            assert self.qh is not None
            g = sum(v for e, v in x.items() if (e, True) in self.hi) / self.qh
            return {e: g * self.spacing() * self.pull_h[e] for e in self.pull_h}
        ch = self.slope("h", x) if self.qh is not None else 0.0
        cl = self.slope("l", x) if self.ql is not None else 0.0
        return {e: ch * self.pull_h[e] - cl * self.pull_l[e] for e in self.pull_h}
