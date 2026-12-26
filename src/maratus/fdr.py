"""The false discovery rate of a search (Benjamini and Hochberg 1995): a search tries many groups, and at a 5 % level two
of forty look real by chance. The p-value of a number comes from its interval (half-width z * se, a normal), the
Benjamini-Hochberg step-up keeps the false discovery rate at alpha over the whole family tried (docs/design/change.md)."""
from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass

from .builder.noise_kinds import level_z


@dataclass(frozen=True, slots=True)
class Family:
    """The tests of a search and what the correction leaves: how many were tried, how many pass unadjusted and after
    the correction, how many would pass unadjusted by chance if every number were noise (m * alpha), and the largest
    p-value that passes (-1: none)."""
    alpha: float
    tried: int
    plain: int
    passing: int
    chance: float
    threshold: float
    ps: tuple[float, ...] = ()                  # the p-values, ascending
    qs: tuple[float, ...] = ()                  # their q-values: the least false discovery rate at which each passes

    def passes(self, p: float | None) -> bool:
        return p is not None and p <= self.threshold

    def q(self, p: float | None) -> float | None:
        """A p-value of the family as its q-value (BH's adjusted p: min over the larger p-values of p * m / rank)."""
        return None if p is None or not self.ps else self.qs[bisect.bisect_right(self.ps, p) - 1]


def p_value(value: float, half: float | None, level: float) -> float | None:
    """The two-sided p-value of a number from its interval's half-width at `level` (se = half / z); None: no interval."""
    if half is None or math.isnan(half):
        return None
    if half == 0:
        return 0.0 if value else 1.0
    return math.erfc(abs(value) * level_z(level) / half / math.sqrt(2))


def correct(ps: Sequence[float | None], alpha: float) -> Family:
    """The Benjamini-Hochberg step-up over the tests that have a p-value: the largest k with p_(k) <= k alpha / m, every
    test with a p-value up to p_(k) passes (valid for independent or positively dependent tests)."""
    got = sorted(p for p in ps if p is not None)
    m = len(got)
    threshold = -1.0
    for k, p in enumerate(got, 1):
        if p <= k * alpha / m:
            threshold = p
    qs = [0.0] * m
    low = 1.0
    for k in range(m, 0, -1):
        low = min(low, got[k - 1] * m / k)
        qs[k - 1] = low
    return Family(alpha, m, sum(p <= alpha for p in got), sum(p <= threshold for p in got), m * alpha, threshold, tuple(got), tuple(qs))
