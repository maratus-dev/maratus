"""The Shapley value of k players from the values of their 2^k coalitions (coalition `on`: the players in its bits): each
player's change averaged over every order in which the players can join (Shapley 1953; Shorrocks 2013 for the
decomposition of a value into its factors). The difference of two requests (difference.py), the split of a change into mix and
rate (change.py) and the split of a difference's parts (difference_split.py) all take it from here."""
from __future__ import annotations

import math
from collections.abc import Sequence
from fractions import Fraction


def weights(k: int) -> list[Fraction]:
    """The weight of a coalition of s of the other players: s! (k - s - 1)! / k!."""
    return [Fraction(math.factorial(s) * math.factorial(k - s - 1), math.factorial(k)) for s in range(k)]


def shapley(values: Sequence[float | None], k: int) -> list[float] | None:
    """The Shapley value of each of k differences, from the values of the 2^k steps (step `on`: the differences in its
    bits taken from the end): the change each makes, averaged over every order of the k, computed exactly in
    rationals and rounded once. None when a step has no value."""
    if any(v is None for v in values):
        return None
    return [float(p) for p in shapley_exact([Fraction(v) for v in values if v is not None], k)]


def shapley_exact(values: Sequence[Fraction], k: int) -> list[Fraction]:
    """The Shapley value of each of k players from the values of the 2^k coalitions (coalition `on`: the players in its
    bits), in rationals: sum over the coalitions S without i of |S|! (k - |S| - 1)! / k! (v(S + i) - v(S))."""
    weight = weights(k)
    return [sum((weight[on.bit_count()] * (values[on | 1 << i] - values[on]) for on in range(1 << k) if not on >> i & 1), Fraction(0))
            for i in range(k)]
