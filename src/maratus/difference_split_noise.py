"""The intervals of a split difference's rows (`intervals` with `split`; docs/design/noise.md, step 11).

A term's piece of a part is no linear combination of the steps' values: it is the Owen value of the formula over the
terms of every step (`formula`), or the mix and rate of the groups' numerators and denominators (`mix`), so its
gradient is taken by running the split's own arithmetic (difference_split.terms_split, mix_split) on numbers that carry
their derivatives. Linearised, a piece's influence of a unit is sum_x g_x IF_u,x over the inputs x (a distinct step
statement's term), so its variance is g' M g, M the units' cross moments of those influences in the row, which the
difference's statement holds (difference_noise.plan). The totals row of `mix` reads every group's terms: its M is block by
block the groups' own when no unit is in two groups (checked: the totals row's moments are then the groups' summed),
else it has none."""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from .difference_noise import DifferenceNoise
from .difference_split import Terms, mix_split, terms_split

TOLERANCE = 1e-6        # the totals row's moments against the groups' summed, relative to the largest (sums of doubles in another order)


class Dual:
    """A number with its derivatives by some inputs (forward-mode automatic differentiation, sparse), adding,
    multiplying, dividing and comparing as the Fractions of the split do."""
    __slots__ = ("d", "v")

    def __init__(self, v: float, d: dict[Any, float] | None = None) -> None:
        self.v = v
        self.d = d or {}

    def _of(self, o: Any) -> Dual:
        return o if isinstance(o, Dual) else Dual(float(o))

    def __add__(self, o: Any) -> Dual:
        x = self._of(o)
        d = dict(self.d)
        for k, g in x.d.items():
            d[k] = d.get(k, 0.0) + g
        return Dual(self.v + x.v, d)

    __radd__ = __add__

    def __neg__(self) -> Dual:
        return Dual(-self.v, {k: -g for k, g in self.d.items()})

    def __sub__(self, o: Any) -> Dual:
        return self + -self._of(o)

    def __rsub__(self, o: Any) -> Dual:
        return self._of(o) - self

    def __mul__(self, o: Any) -> Dual:
        x = self._of(o)
        d = {k: g * x.v for k, g in self.d.items()}
        for k, g in x.d.items():
            d[k] = d.get(k, 0.0) + self.v * g
        return Dual(self.v * x.v, d)

    __rmul__ = __mul__

    def __truediv__(self, o: Any) -> Dual:
        x = self._of(o)
        d = {k: g / x.v for k, g in self.d.items()}
        for k, g in x.d.items():
            d[k] = d.get(k, 0.0) - self.v * g / (x.v * x.v)
        return Dual(self.v / x.v, d)

    def __rtruediv__(self, o: Any) -> Dual:
        return self._of(o) / self

    def __bool__(self) -> bool:
        return self.v != 0

    def __float__(self) -> float:
        return self.v

    def __eq__(self, o: object) -> bool:
        return self.v == float(o) if isinstance(o, (Dual, int, float)) or hasattr(o, "__float__") else NotImplemented

    def __hash__(self) -> int:
        return hash(self.v)

    def __lt__(self, o: Any) -> bool:
        return self.v < float(o)

    def __gt__(self, o: Any) -> bool:
        return self.v > float(o)

    def __le__(self, o: Any) -> bool:
        return self.v <= float(o)

    def __ge__(self, o: Any) -> bool:
        return self.v >= float(o)


def _grad(x: Any) -> dict[Any, float]:
    return x.d if isinstance(x, Dual) else {}


def moments(noise: DifferenceNoise, row: Sequence[Any]) -> list[list[float]] | None:
    """A row's cross moments of the split's inputs (`row`: its variance columns, then the moments), None where one is
    empty (an influence empty: a guard's)."""
    got = row[len(noise.why):]
    n = len(noise.dims)
    m = [[0.0] * n for _ in range(n)]
    for (a, b), v in zip(noise.pairs, got):
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return None
        m[a][b] = m[b][a] = float(v)
    return m


def _quadratic(g: dict[int, float], m: list[list[float]]) -> float:
    return sum(ga * gb * m[a][b] for a, ga in g.items() for b, gb in g.items())


def formula_variances(t: Terms, terms: Sequence[Sequence[Any]], parts: Sequence[int], noise: DifferenceNoise, row: Sequence[Any] | None,
                      k: int) -> list[list[float | None]] | None:
    """`formula`: each piece's variance in a row, from each step's terms there (`parts`: a step's distinct statement),
    None where the row has no moments."""
    m = None if row is None else moments(noise, row)
    if m is None:
        return None
    index = {d: x for x, d in enumerate(noise.dims)}
    xs = [[Dual(float(v), {index[(parts[on], j)]: 1.0}) for j, v in enumerate(step)] for on, step in enumerate(terms)]
    split = terms_split(t, xs, k)
    if split is None:
        return None
    return [[_quadratic(_grad(p), m) for p in piece] for piece in split]


def mix_variances(groups: Sequence[tuple[Sequence[tuple[Any, Any]], Sequence[Any] | None]], whole: Sequence[Any] | None, parts: Sequence[int],
                  noise: DifferenceNoise, k: int) -> tuple[list[list[float | None]] | None, str | None]:
    """`mix`: the totals row's mix and rate variances from each group's terms (a, b) in every step and its row of
    moments, and the totals row's own moments (`whole`); None and why when not given."""
    if whole is None or (mw := moments(noise, whole)) is None:
        return None, None
    index = {d: x for x, d in enumerate(noise.dims)}
    ms: list[list[list[float]]] = []
    for _, row in groups:
        if row is None or (m := moments(noise, row)) is None:
            return None, None
        ms.append(m)
    n = len(noise.dims)
    summed = [[sum(m[a][b] for m in ms) for b in range(n)] for a in range(n)]
    scale = max((abs(x) for r in mw for x in r), default=0.0)
    if any(abs(mw[a][b] - summed[a][b]) > TOLERANCE * max(scale, 1e-12) for a in range(n) for b in range(n)):
        return None, ("an entity is in several groups of the breakdown: its totals in two groups move together, and the moments "
                      "between groups are not read")
    xs = [[(Dual(float(a or 0), {(g, index[(parts[on], 0)]): 1.0}), Dual(float(b or 0), {(g, index[(parts[on], 1)]): 1.0}))
           for on, (a, b) in enumerate(values)] for g, (values, _) in enumerate(groups)]
    split = mix_split(xs, k)
    if split is None:
        return None, None
    out: list[list[float | None]] = []
    for piece in split:
        row_out: list[float | None] = []
        for p in piece:
            by_group: dict[int, dict[int, float]] = {}
            for (g, x), v in _grad(p).items():
                by_group.setdefault(g, {})[x] = v
            row_out.append(sum(_quadratic(gr, ms[g]) for g, gr in by_group.items()))
        out.append(row_out)
    return out, None
