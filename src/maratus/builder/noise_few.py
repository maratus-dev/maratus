"""is_few_sampled under `intervals` (docs/design/sampling.md, "The flag under intervals"): a sampled answer's cells
judged by the units behind each measure's interval by the delta method.

The delta method's interval of a measure is the normal interval of a sum over the cell's units of each unit's
linearised value z_u = sum_c g_c y_uc (y_uc its components: its totals of the measure's instances, an average's sum and
count; g_c the measure's gradient at the cell's values). So the rule of a total's interval (samples.enough: at least
FEW_ENTITIES units with a z other than 0, and at least COCHRAN g1^2, g1 the skewness of the z pooled over the answer's
rows) applies to z. Its moments come from the components' cross moments: sum z = sum_c g_c S_c, sum z^2 =
sum_cd g_c g_d P_cd (the interval's own), sum z^3 = sum_cde g_c g_d g_e T_cde, the third moments T read in the same
CTE as the second (noise_moments); the number of units with a z other than 0 is that of units with any component
other than 0 (a z of exactly 0 from components that cancel is taken as a unit with a value). Of a plain total, z is
the entity's total and the flag is the one without `intervals`. Pooled over the rows, the cells' z must be on one scale:
each cell's gradient is taken of length 1 (z / |g|: a ratio X / Y's is (x - R y) / sqrt(1 + R^2), its 1 / Y, which
differs from cell to cell, left out); a total's, a sum's or a difference's gradient has one length in every cell."""
from __future__ import annotations

import hashlib
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import combinations_with_replacement
from math import factorial

from sqlglot import exp

from .. import sqltree as t
from ..noise_small import ALONE, EACH, SMALL
from ..sqltree import Piece
from .samples import enough_t


def third(a: str, b: str, c: str) -> str:
    """The column of the sum over the units of the product of three components (sorted)."""
    x, y, z = sorted((a, b, c))
    return f"nz_t_{x}_{y}_{z}"


def count(components: tuple[str, ...]) -> str:
    """The column of the number of units with any of these components other than 0 (a short hash of their names)."""
    return "nz_n_" + hashlib.md5("|".join(sorted(components)).encode()).hexdigest()[:10]


def marked_units(mark: str) -> str:
    """The column of the number of units with a value in an instance's groups (`mark`: noise_kinds.mark_of)."""
    return f"nz_{mark}"


def small_t(instances: Collection[tuple[str, str, exp.Expr]]) -> exp.Expr:
    """1 in a row of the answer where one of the instances (its moments' CTE, its mark, 1 where the row's value reads it: slopes.taken) has
    fewer than SMALL units with a value in its groups and at least one (none: a row filled, or made by another measure), else 0."""
    under = [read_t(read, t.and_(t.compare(t.col(marked_units(mark), cte), ">", t.lit(0)), t.compare(t.col(marked_units(mark), cte), "<", t.lit(SMALL))))
             for cte, mark, read in instances]
    return t.case([(t.or_(*under), t.lit(1))], t.lit(0))


@dataclass(frozen=True, slots=True)
class Stood:
    """What a count of values or of groups stands on in a row of the answer: the CTE of its sums, the columns there of the units with a value and of the
    values that one unit alone holds, the count itself, and 1 where the row's value reads it (slopes.taken)."""
    cte: str
    units: str
    alone: str
    value: exp.Expr
    read: exp.Expr

    def unseen_t(self) -> exp.Expr:
        """Whether there are fewer than EACH units to a value, so that some may not have been found though no unit is alone with one. (Not of
        no value and no unit, an exact 0.)"""
        return t.compare(t.col(self.units, self.cte), "<", t.times(t.lit(EACH), t.paren(t.fresh(self.value))))


def few_alone_t(counts: Collection[Stood]) -> exp.Expr:
    """1 in a row of the answer where one of the counts has fewer than ALONE of its values on one unit alone, else 0; of none on one unit
    alone, only where some may not have been found."""
    under = []
    for c in counts:
        lone = t.col(c.alone, c.cte)
        found = t.paren(t.or_(t.compare(t.fresh(lone), ">", t.lit(0)), c.unseen_t()))
        under.append(read_t(t.fresh(c.read), t.and_(t.compare(lone, "<", t.lit(ALONE)), found)))
    return t.case([(t.or_(*under), t.lit(1))], t.lit(0))


def bare_t(counts: Collection[Stood]) -> exp.Expr:
    """Whether one of the counts has no value on one unit alone, though some may not have been found: its own noise cannot be read from the row."""
    return t.paren(t.or_(*(read_t(t.fresh(c.read), t.and_(t.compare(t.col(c.alone, c.cte), "=", t.lit(0)), c.unseen_t())) for c in counts)))


def read_t(read: exp.Expr, cond: exp.Expr) -> exp.Expr:
    """The condition, in the rows whose value reads the instance (`read` 1)."""
    return cond if read == t.lit(1) else t.and_(t.compare(t.paren(read), "=", t.lit(1)), cond)


def thirds(components: list[str]) -> set[tuple[str, str, str]]:
    """The triples of components whose third moments a measure's flag reads."""
    return {(a, b, c) for a, b, c in combinations_with_replacement(sorted(components), 3)}


def _times(*names: str) -> int:
    """How many orderings a sorted tuple of components has (the multinomial count: 1, 3 or 6 for three)."""
    out = factorial(len(names))
    for n in set(names):
        out //= factorial(names.count(n))
    return out


def _one(x: Piece) -> bool:
    return x in ("1", t.lit(1))


def _sum(*terms: exp.Expr) -> exp.Expr:
    out = terms[0]
    for term in terms[1:]:
        out = t.plus(out, term)
    return out


def held_t(grads: Sequence[tuple[str, Piece]], cte: str) -> exp.Expr:
    """SQL, a condition over the answer's rows (window sums over all of them): the measure's cell has enough units for
    its interval (samples.enough over the moments of z). `grads`: (component, its slope as SQL), all of one moments' CTE."""
    g = dict(grads)
    comps = sorted(g)

    def factor(names: tuple[str, ...], column: str) -> exp.Expr:
        parts: list[exp.Expr] = []
        if (n := _times(*names)) > 1:
            parts.append(t.lit(n))
        parts += [t.paren(t.fresh(g[c])) for c in names if not _one(g[c])]
        parts.append(t.func("coalesce", t.col(column, cte), t.lit(0)))
        out = parts[0]
        for p in parts[1:]:
            out = t.times(out, p)
        return out

    first = _sum(*(factor((c,), f"nz_s_{c}") for c in comps))
    second = _sum(*(factor((a, b), f"nz_m_{a}_{b}") for a, b in combinations_with_replacement(comps, 2)))
    cube = _sum(*(factor((a, b, c), third(a, b, c)) for a, b, c in combinations_with_replacement(comps, 3)))

    def n() -> exp.Expr:
        return t.col(count(tuple(comps)), cte)
    a, b, c, m = (t.cast(first, "DOUBLE"), t.cast(second, "DOUBLE"), t.cast(cube, "DOUBLE"),
                  t.cast(t.func("nullif", n(), t.lit(0)), "DOUBLE"))

    def s2() -> exp.Expr:
        # the cells' z on one scale: each cell's gradient made of length 1 (a ratio's 1 / Y differs from cell to cell)
        terms = [t.lit(1) if _one(g[comp]) else t.times(t.paren(t.fresh(g[comp])), t.paren(t.fresh(g[comp]))) for comp in comps]
        return t.func("nullif", t.cast(_sum(*terms) if terms else t.lit(0), "DOUBLE"), t.lit(0))
    one = t.paren(t.minus(t.fresh(b), t.div(t.times(t.fresh(a), t.fresh(a)), t.fresh(m))))
    two = t.plus(
        t.minus(t.fresh(c), t.div(t.times(t.times(t.lit(3), t.fresh(a)), t.fresh(b)), t.fresh(m))),
        t.div(t.times(t.times(t.times(t.lit(2), t.fresh(a)), t.fresh(a)), t.fresh(a)),
              t.paren(t.times(t.fresh(m), t.fresh(m)))))
    pooled = [t.window(t.agg("sum", t.div(one, s2()))),
              t.window(t.agg("sum", t.div(t.paren(two), t.paren(t.times(s2(), t.sqrt(s2())))))),
              t.window(t.agg("sum", n())),
              t.window(t.agg("sum", t.div(t.fresh(b), s2())))]
    return t.paren(enough_t(n(), *pooled))

