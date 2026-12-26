"""The arithmetic of a split (change.py): a group's parts from its numbers and the whole's, in rationals for the answer;
the same code run on numbers that carry their derivatives gives the noise its gradient (change_noise.py). A number here
is a Fraction, or anything that adds, multiplies and divides as one (change_noise.Dual)."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .shapley import shapley_exact

ZERO = Fraction(0)
TOLERANCE = Fraction(1, 10 ** 9)               # the groups add up to the whole within this share of it (sums of doubles in another order)


@dataclass(frozen=True, slots=True)
class Side:
    """A group's (or the whole's) numbers in the two periods: the measure as shown, a and b."""
    value: tuple[float | None, float | None]
    a: tuple[Fraction, Fraction]
    b: tuple[Fraction, Fraction]


@dataclass(frozen=True, slots=True)
class Parts:
    """A group's split: its shares, its parts (volume, mix, rate; None: it has a without b), their sum, and what the
    search reads: its weight in the rate part, whether it has a rate in both periods and which way it moved."""
    share: tuple[Fraction, Fraction]
    parts: tuple[Fraction, ...] | None
    part: Fraction
    weight: Fraction
    both: bool
    moved: int


def decompose(sides: Sequence[Side], k: int) -> tuple[list[Parts], Fraction] | None:
    """Each group's parts (Shapley over its factors: share and rate, or volume, share and rate), the mix of each counted
    against the whole's rate, and the whole's change; None when b is 0 over all the groups in a period."""
    big_b = [sum((g.b[p] for g in sides), ZERO) for p in (0, 1)]
    big_a = [sum((g.a[p] for g in sides), ZERO) for p in (0, 1)]
    if not big_b[0] or not big_b[1]:
        return None
    change = big_a[1] / big_b[1] - big_a[0] / big_b[0] if k == 2 else big_a[1] - big_a[0]
    return [group_parts(g, (big_a[0], big_a[1]), (big_b[0], big_b[1]), k) for g in sides], change


def group_parts(g: Side, big_a: tuple[Fraction, Fraction], big_b: tuple[Fraction, Fraction], k: int) -> Parts:
    """One group's parts from its numbers and the whole's (its sums over the groups), b nonzero in both periods."""
    mean = (big_a[0] / big_b[0], big_a[1] / big_b[1])
    share = (g.b[0] / big_b[0], g.b[1] / big_b[1])

    def game(rate: tuple[Fraction, Fraction]) -> list[Fraction]:
        factors = [share, rate] if k == 2 else [big_b, share, rate]
        values = []
        for on in range(1 << k):
            v = Fraction(1)
            for j, f in enumerate(factors):
                v *= f[on >> j & 1]
            values.append(v)
        return shapley_exact(values, k)
    centre = game(mean)[k - 2]
    if any(not g.b[p] and g.a[p] for p in (0, 1)):           # a without b: no share times rate
        contribution = [g.a[p] / big_b[p] if k == 2 else g.a[p] for p in (0, 1)]
        return Parts(share, None, contribution[1] - contribution[0] - centre, ZERO, False, 0)
    rates = [g.a[p] / g.b[p] if g.b[p] else None for p in (0, 1)]
    rate = (rates[0] if rates[0] is not None else rates[1] or ZERO, rates[1] if rates[1] is not None else rates[0] or ZERO)
    raw = game(rate)
    raw[k - 2] -= centre
    both = rates[0] is not None and rates[1] is not None
    moved = (rate[1] > rate[0]) - (rate[1] < rate[0])
    return Parts(share, tuple(raw), sum(raw, ZERO), game((ZERO, Fraction(1)))[k - 1], both, moved)


def lift_of(rate: Any, weight: Any, weights: Any, rates: Any) -> Any:
    """A group's lift: how much of the rate part comes from the group moving otherwise than the rest, (rate_g - u_g *
    rate) / (1 - u_g), u_g its weight over the weights of every group with a rate in both periods, rate their rate
    parts' sum; None when the group is all of them (no rest)."""
    u = weight / weights if weights else ZERO
    return None if u >= 1 else (rate - u * rates) / (1 - u)


