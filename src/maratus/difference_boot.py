"""A difference's intervals by the Poisson bootstrap (`intervals: {bootstrap: R}` in its requests; docs/design/noise.md,
step 12): of the start's and the end's values, of each part, of the whole difference, and of a split's pieces.

Each distinct statement of the steps gets its replicates statement (compiler.compile_replicates): per row and replicate
r, the step's measure and terms over the units weighted by their Poisson(1) counts. A unit's count in replicate r comes
from its key's md5 and r, so it is the same in every step: replicate r is one draw of the units for the whole difference.
In the difference's statement, the replicates' rows (`__step` -1) hold, per (row, replicate), every statement's values side
by side. Read in Python, each number of the difference is computed per replicate with the difference's own arithmetic (the
Shapley sums, the split's Owen value or mix and rate, in rationals), and its interval is the replicates' order
statistics at the level's two tails, ranked as a request's are (bootstrap.py)."""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from fractions import Fraction
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .builder.bootstrap import RANK_SLACK
from .compiler import Replicates
from .difference_noise import NOISE_STEP, DifferenceNoise, coefficients, distinct_steps
from .difference_split import Terms, Value, exact, mix_split, terms_split
from .request import Query
from .shapley import shapley_exact

Bounds = tuple[float | None, float | None]


def plan_t(steps: Sequence[tuple[Query, str]], k: int, level: float, replicates: int, replicated: Callable[[Query], Replicates],
           label: Callable[[int], str], width: int, flags: int, terms: int) -> tuple[exp.Expr | None, DifferenceNoise]:
    """The piece of the difference's statement that holds the replicates (None: no statement has one), as a tree, and what
    each number has. `steps`: each step's request and its statement (steps with one statement have one replicates
    statement)."""
    first, combined = distinct_steps(steps, coefficients(k))
    m = 1 + terms
    found = [replicated(replace(steps[on][0], intervals=level, bootstrap=replicates)) for on in first]
    why: list[str | None] = []
    for out in combined:
        missing = [n for n, c in out.items() if c and found[n].told[0].kind == "none"]
        why.append(f"{label(first[missing[0]])}: {found[missing[0]].told[0].why}" if missing else None)
    split_why = next((f"{label(first[n])}, its term {j}: {t.why}" for n, f in enumerate(found) for j, t in enumerate(f.told) if j and t.kind == "none"),
                     None) if terms else None
    kinds = tuple(tuple(t.kind for t in f.told) for f in found)
    noise = DifferenceNoise(level, tuple(why), split_why=split_why, replicates=replicates, statements=len(first), measures=m, kinds=kinds)
    read = [(n, f.sql) for n, f in enumerate(found) if f.sql is not None]
    if not read:
        return None, noise

    def branch(n: int, sql: str) -> exp.Select:
        picked: list[exp.Expr] = [
            t.alias(t.lit(n), "__n"),
            *(t.alias(t.col(f"__k{j}", "s"), f"__k{j}") for j in range(width)),
            *(t.alias(t.col(f"__f{j}", "s"), f"__f{j}") for j in range(flags)),
            t.alias(t.cast(t.col("__r", "s"), "BIGINT"), "__r"),
            *(t.alias(t.cast(t.col(f"__x{j}", "s"), "DOUBLE"), f"__x{j}") for j in range(m)),
        ]
        return t.select(picked, t.subquery(sql, "s"))

    stack = t.union_all([branch(n, sql) for n, sql in read if sql is not None])
    cells: list[exp.Expr] = [
        t.alias(t.lit(NOISE_STEP), "__step"),
        *(t.alias(t.col(f"__k{j}", "z"), f"__k{j}") for j in range(width)),
        t.alias(t.cast(t.lit(None), "DOUBLE"), "__value"),
        *(t.alias(t.cast(t.lit(None), "DOUBLE"), f"__t{j}") for j in range(terms)),
        *(t.alias(t.col(f"__f{j}", "z"), f"__f{j}") for j in range(flags)),
        t.alias(t.col("__r", "z"), "__r"),
        *(t.alias(t.agg("max", t.case([(t.compare(t.col("__n", "z"), "=", t.lit(n)), t.col(f"__x{j}", "z"))])), f"__b{n}_{j}")
          for n in range(len(first)) for j in range(m)),
    ]
    group = [*(t.col(f"__k{j}", "z") for j in range(width)), *(t.col(f"__f{j}", "z") for j in range(flags)), t.col("__r", "z")]
    return t.select(cells, t.subquery(stack, "z"), group_by=group), noise


def order_statistics(values: Sequence[Value], level: float) -> Bounds:
    """The replicates' values at the level's two tails, ranked as bootstrap.py ranks them: the ceil(n (1 - L) / 2)-th
    from each end of the n with a value (at least the first)."""
    xs = sorted(v for v in values if v is not None)
    n = len(xs)
    if not n:
        return None, None
    at = max(1, math.ceil(n * round((1 - level) / 2, 12) - RANK_SLACK))
    return float(xs[at - 1]), float(xs[n - at])


class Draws:
    """The replicates of every row: the difference's numbers and a split's pieces per replicate, and their intervals."""

    def __init__(self, noise: DifferenceNoise, k: int, parts: Sequence[int], rows: dict[tuple[Any, ...], dict[int, Sequence[Any]]],
                 cells: dict[tuple[Any, ...], list[tuple[Value, ...]]], present: dict[tuple[Any, ...], list[bool]]):
        assert noise.replicates is not None
        self.noise, self.k, self.parts, self.rows, self.cells, self.present = noise, k, parts, rows, cells, present

    def steps(self, key: tuple[Any, ...], r: int) -> list[list[Value]]:
        """Each step's values in the row in replicate r (the measure, its terms): an exact one's as read, one without an
        interval empty, a step without the row as read (0 for a sum, else empty)."""
        got = self.rows.get(key, {}).get(r)
        m = self.noise.measures
        out = []
        for on, n in enumerate(self.parts):
            point = self.cells[key][on]
            row: list[Value] = []
            for j in range(m):
                kind = self.noise.kinds[n][j]
                if kind == "exact" or not self.present[key][on]:
                    row.append(point[j])
                elif kind == "none" or got is None:
                    row.append(None)
                else:
                    row.append(exact(got[n * m + j]))
            out.append(row)
        return out

    def numbers(self, key: tuple[Any, ...]) -> list[Bounds]:
        """Each number's interval in the row (the start, each part, the end, the whole difference)."""
        assert self.noise.replicates is not None
        drawn: list[list[Value]] = [[] for _ in self.noise.why]
        for r in range(self.noise.replicates):
            v = [s[0] for s in self.steps(key, r)]
            parts: list[Value] = (list(shapley_exact([x for x in v if x is not None], self.k)) if all(x is not None for x in v)
                                  else [None] * self.k)
            whole = None if v[-1] is None or v[0] is None else v[-1] - v[0]
            for c, x in enumerate([v[0], *parts, v[-1], whole]):
                drawn[c].append(x)
        return [(None, None) if self.noise.why[c] is not None else order_statistics(xs, self.noise.level) for c, xs in enumerate(drawn)]

    def pieces(self, t: Terms, key: tuple[Any, ...], groups: Sequence[tuple[Any, ...]]) -> list[list[Bounds]] | None:
        """Each piece's interval in the row: `formula`, from the row's terms in each replicate; `mix`, the totals row's from
        every group's (`groups`) in the same replicate. None: no replicate splits."""
        assert self.noise.replicates is not None
        if self.noise.split_why is not None:
            return None
        drawn: list[list[list[Value]]] | None = None
        for r in range(self.noise.replicates):
            split: list[list[Any]] | None
            if t.mode == "formula":
                xs = [s[1:] for s in self.steps(key, r)]
                split = terms_split(t, xs, self.k) if all(x is not None for s in xs for x in s) else None
            else:
                each = [self.steps(g, r) for g in groups]
                split = mix_split([[(s[1], s[2]) for s in g] for g in each], self.k)
            if drawn is None:
                drawn = [[[] for _ in t.labels] for _ in range(self.k)]
            for i in range(self.k):
                for j in range(len(drawn[i])):
                    drawn[i][j].append(None if split is None else _value(split[i][j]))
        if drawn is None:
            return None
        return [[order_statistics(xs, self.noise.level) for xs in piece] for piece in drawn]


def _value(x: Any) -> Value:
    return x if isinstance(x, Fraction) else exact(x)
