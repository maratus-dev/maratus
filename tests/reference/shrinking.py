"""shrunk(x, n) among the rows beside each row (SEMANTICS section 5): the mean of the beta-binomial posterior, in fractions, so that no
condition of the text (a denominator above 0, a rate within 0 and 1) hangs on the last bit of a sum."""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Any


def shrunk(xs: list[Any], ns: list[Any]) -> list[Any]:
    """The value of each row of one group of rows."""
    out: list[Any] = [None] * len(ns)
    if any(v is not None and not math.isfinite(v) for v in [*xs, *ns]):
        return out
    fit = {j: (Fraction(x or 0), Fraction(n)) for j, (x, n) in enumerate(zip(xs, ns, strict=True)) if n is not None and n > 0}
    count, big_x, big_n = len(fit), sum(x for x, _ in fit.values()), sum(n for _, n in fit.values())
    if count < 2:
        return out
    m = big_x / big_n
    room = big_n - sum(n * n for _, n in fit.values()) / big_n - (count - 1)
    if room <= 0 or not 0 <= m <= 1:
        return out
    if m * (1 - m) == 0:
        return [float(fit[j][0] / fit[j][1]) if j in fit else None for j in range(len(ns))]
    spread = sum(n * (x / n - m) ** 2 for x, n in fit.values())
    rho = min(Fraction(1), max(Fraction(0), (spread / (m * (1 - m)) - (count - 1)) / room))
    for j, (x, n) in fit.items():
        out[j] = float((rho * x + (1 - rho) * m) / (rho * n + 1 - rho))
    return out
