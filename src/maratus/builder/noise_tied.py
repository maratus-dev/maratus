"""Whether a trim's (a cap's) threshold sits between tied scores (docs/design/noise.md, step 26): the note INTERVAL_TIED_THRESHOLD.

The noise of a threshold (thresholds.py) is that of a quantile among scores that lie close to each other. Scores that tie (a count of
orders, a price of three plans) make it jump: the 0.8 quantile of the orders per customer is 3 while 81 % have three or fewer, and 4 in the next
draw of the customers, where 79 % do. No pull to first order says so, and neither does the bootstrap, which moves the threshold by
that pull. The interval is kept, and named where a jump is near: among the scores whose rank lies within two standard errors of the
quantile's, 2 sqrt(n q (1 - q)), there are two or three different values, each held by two entities or more on average (one value: no
jump near, and no noise either: `fixed_t`; many: the scores lie as close as the threshold's own noise). Near a gap it is named
too, however many the scores (`_gap_t`, step 28). A comparison is not named: both sides are cut
at one threshold, whose jumps they share."""
from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from fractions import Fraction
from statistics import NormalDist

from sqlglot import exp

from .. import sqltree as t
from ..dialect import DuckDB
from ..model import Modifier
from ..sqltree import Piece
from .noise_few import read_t

STEP = 1.5          # how many times as far as the threshold's own noise a step between two scores is
BEYOND = 5          # ... and how many scores are expected beyond it, at least
VALUES = 3          # different scores in the band, at most: with four and more the interval holds as with scores that never tie


@dataclass(frozen=True, slots=True)
class Ranked:
    """A threshold of one side alone, a quantile of the scores in the CTE `scores` (thresholds.py: k<j>, __s, __rn, __n)."""
    scores: str
    keys: tuple[int, ...]
    levels: tuple[float, ...]        # the quantiles it is cut at: the top's, the bottom's


def ranked(scores: str, keys: Collection[int], mod: Modifier, partner: str | None) -> Ranked | None:
    """What decides whether a threshold is between tied scores; None for `drop_largest`, which cuts at a number of entities, and in a comparison."""
    levels = tuple(q for q in (mod.upper, mod.drop_below) if q is not None)
    return Ranked(scores, tuple(keys), levels) if levels and partner is None else None


def _c(n: str, table: str | None = None) -> exp.Column:
    return t.col(n, table, quoted=False)


def bandwidth_cube(q: float) -> float:
    """K^3 of Hall and Sheather's bandwidth at the quantile q, in ranks K n^(2/3) (Koenker 2005, 3.4.1; alpha 0.05):
    the scores whose rank r is within it of the threshold's, |r - c|^3 <= K^3 n^2, are read for the spacing at Q."""
    nd = NormalDist()
    x, z = nd.inv_cdf(q), nd.inv_cdf(0.975)
    return z * z * 1.5 * nd.pdf(x) ** 2 / (2 * x * x + 1)


def within_t(rank: exp.Expr, center: exp.Expr, n: exp.Expr, cube: float, side: int) -> exp.Expr:
    """Whether a rank is within the bandwidth of the threshold's rank: |r - c| <= 1 (the two ranks around it at least),
    or |r - c|^3 <= K^3 n^2 (no power function: the cube written out). `side` 1: only ranks below c count as distance
    (the kept entities under a top threshold), -1: only above, 0: both."""
    d = t.paren(t.minus(center, rank)) if side >= 0 else t.paren(t.minus(rank, t.paren(center)))
    dist = t.func("abs", t.fresh(d)) if side == 0 else t.fresh(d)
    cubed = t.times(t.times(t.fresh(d), t.fresh(d)), dist)
    return t.paren(t.or_(t.compare(t.fresh(dist), "<=", t.lit(1)),
                         t.compare(cubed, "<=", t.times(t.times(t.lit(cube), t.fresh(n)), t.fresh(n)))))


def near_t(q: float, table: str) -> exp.Expr:
    """Whether a score's rank lies within two standard errors of the q-quantile's: (r - 1 - q (n - 1))^2 <= 4 q (1 - q) n, both sides times the
    square of q's denominator: whole numbers, so that a rank at the very edge is in."""
    a, b = Fraction(str(q)).as_integer_ratio()
    n, rank = t.cast(_c("__n", table), "DOUBLE"), t.cast(_c("__rn", table), "DOUBLE")
    off = t.paren(t.minus(t.times(t.lit(b), t.paren(t.minus(rank, t.lit(1)))), t.times(t.lit(a), t.paren(t.minus(n, t.lit(1))))))
    return t.compare(t.times(off, t.fresh(off)), "<=", t.times(t.lit(4 * a * (b - a)), t.fresh(n)))


def fixed_t(q: float, table: str) -> exp.Expr:
    """1 for a group whose q-quantile cannot move: one value at every rank within two standard errors of its, and at the two it is read from. The
    quantile of the next draw is that value again, so nobody pulls it; 0 for any other."""
    a, b = Fraction(str(q)).as_integer_ratio()
    n, rank = t.cast(_c("__n", table), "DOUBLE"), t.cast(_c("__rn", table), "DOUBLE")
    off = t.func("abs", t.minus(t.times(t.lit(b), t.paren(t.minus(rank, t.lit(1)))), t.times(t.lit(a), t.paren(t.minus(n, t.lit(1))))))
    at = t.case([(t.or_(near_t(q, table), t.compare(off, "<=", t.lit(b))), _c("__s", table))])
    return t.case([(t.compare(t.agg("min", at), "=", t.agg("max", t.fresh(at))), t.lit(1))], t.lit(0))


def jumps_t(r: Ranked) -> exp.Select:
    """Per group of the scores (tk<j>): `__tied`, 1 where one of its thresholds is near a jump, else 0."""
    near: list[exp.Expr] = []
    for j, q in enumerate(r.levels):
        band = near_t(q, "k")
        values = t.agg("count", t.case([(band, _c("__s", "k"))]), distinct=True)
        held = t.agg("sum", t.case([(t.fresh(band), t.lit(1))], t.lit(0)))
        near.append(t.and_(t.compare(values, ">=", t.lit(2)), t.compare(t.fresh(values), "<=", t.lit(VALUES)),
                           t.compare(held, ">=", t.times(t.lit(2), t.fresh(values)))))
        near.append(_gap_t(q, f"__step{j}"))
    keys: list[Piece] = [t.alias(_c(f"k{j}", "k"), f"tk{j}", quoted=False) for j in r.keys]
    return t.select([*keys, t.alias(t.case([(t.or_(*near), t.lit(1))], t.lit(0)), "__tied", quoted=False)], t.subquery(_steps_t(r), "k"), group_by=[_c(f"k{j}", "k") for j in r.keys])


def _steps_t(r: Ranked) -> exp.Select:
    """The scores, each within two standard errors of a threshold's rank with its step from the one below it there (`__step0`, of the second `__step1`)."""
    cols: list[Piece] = [t.star("s")]
    for j, q in enumerate(r.levels):
        inside = t.case([(near_t(q, "s"), _c("__s", "s"))])
        below = t.window(t.func("lag", t.fresh(inside)), [_c(f"k{k}", "s") for k in r.keys], [t.ordered(_c("__rn", "s"))])
        cols.append(t.alias(t.minus(inside, below), f"__step{j}", quoted=False))
    return t.select(cols, t.table(r.scores, "s"))


def _gap_t(q: float, widest: str) -> exp.Expr:
    """Whether a threshold may jump over a gap: the widest step of two neighbouring scores near it (`widest`) is more than STEP times as far as it
    moves in two standard errors of its rank, 2 sqrt(q (1 - q) n) S (S the spacing that a cap's pull reads: the range of the scores in the band around it
    over their number less one). Squared, and in whole numbers for scores that are. Not of fewer than BEYOND scores expected beyond it, which lie apart anyway."""
    a, b = Fraction(str(q)).as_integer_ratio()
    n = t.cast(t.agg("max", _c("__n", "k")), "DOUBLE")
    size = t.cast(_c("__n", "k"), "DOUBLE")
    around = within_t(t.cast(_c("__rn", "k"), "DOUBLE"), t.plus(t.lit(1), t.times(t.lit(q), t.paren(t.minus(size, t.lit(1))))), t.fresh(size), bandwidth_cube(q), 0)
    ranks = t.paren(t.minus(t.cast(t.agg("sum", t.case([(around, t.lit(1))], t.lit(0))), "DOUBLE"), t.lit(1)))
    band = t.case([(t.fresh(around), _c("__s", "k"))])
    spread = t.paren(t.minus(t.cast(t.agg("max", band), "DOUBLE"), t.cast(t.agg("min", t.fresh(band)), "DOUBLE")))
    step = t.times(t.times(t.lit(b), ranks), t.cast(t.agg("max", _c(widest, "k")), "DOUBLE"))
    pull = t.times(t.times(t.times(t.lit(int(4 * STEP * STEP) * a * (b - a)), n), spread), t.fresh(spread))
    return t.and_(t.compare(t.times(t.lit(min(a, b - a)), t.fresh(n)), ">=", t.lit(BEYOND * b)), t.compare(t.times(step, t.fresh(step)), ">", pull))


class Ties:
    """The marks of the answer's rows whose threshold is near a jump, for the statement `run` sends, and the joins they read: the scores of
    each threshold once, by the keys it is ranked in."""

    def __init__(self, thresholds: Mapping[str, Ranked]) -> None:
        self.thresholds = thresholds
        self.names: dict[Ranked, str] = {}

    def mark(self, instances: Collection[tuple[str, exp.Expr]]) -> exp.Expr | None:
        """1 in a row where the threshold of one of the instances (its reading, 1 where the row's value reads it) is near a jump; None where none has one."""
        near = [read_t(read, t.compare(_c("__tied", self.names.setdefault(r, f"tj{len(self.names)}")), "=", t.lit(1)))
                for cte, read in instances if (r := self.thresholds.get(cte)) is not None]
        return t.case([(t.or_(*near), t.lit(1))], t.lit(0)) if near else None

    def joins_t(self, d: DuckDB, final: str) -> tuple[exp.Join, ...]:
        out = []
        for r, name in self.names.items():
            same = [d.same_t(_c(f"k{j}", final), _c(f"tk{j}", name)) for j in r.keys]
            out.append(t.join(t.subquery(jumps_t(r), name), t.and_(*same), "LEFT") if same else t.join(t.subquery(jumps_t(r), name), how="CROSS"))
        return tuple(out)
