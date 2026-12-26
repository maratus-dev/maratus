"""The intervals of a difference (`intervals` in its requests; docs/design/difference.md, "Intervals", and docs/design/noise.md):
of the start's and the end's values, of each part, and of the whole difference, end - start.

A step's measure in a row is, linearised at its value, a sum over the units of the row (an entity, a row without one)
of their influence IF_u = sum_j g_j x_uj (the delta method of noise.py: its variance sum_u IF_u^2 is sum_jl g_j g_l
M_jl). Every number of the difference is a linear combination of its steps' values: the start and the end one step each,
the whole difference the end less the start, a part its Shapley sum sum_S w_S (v(S + i) - v(S)). Its influence is the
same combination of the steps' influences, unit by unit, and its variance the sum over the units of that combined
influence squared: an entity counted on both sides of a difference counts its own change, so the covariance of the
steps is in it, as in a shift's @delta. A row without an entity is a unit of its own in each step (no key to meet on).

In the difference's statement, one more piece: each step's influence statement (compiler.compile_influence), stacked, summed
per (row, unit) with each number's coefficients, squared and summed per row: a row of `__step` -1 whose columns
`__v0` ... hold the variances (the start, each part, the end, the whole difference)."""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction

from sqlglot import exp

from . import sqltree as t
from .builder.noise_kinds import level_z
from .compiler import Influence
from .notes import Note
from .request import HIGH, LOW, Query
from .shapley import weights

NOISE_STEP = -1                          # the step of the rows holding the variances
DIFFERENCE = "difference: end - start"   # the part of the row of the whole difference (step k + 2)


MAX_DIMS = 16                            # a split's (statement, term) pairs whose cross moments a row reads at most (136 columns)


@dataclass(frozen=True, slots=True)
class DifferenceNoise:
    """The level of a difference's intervals and, for each of its numbers (the start, each part, the end, the whole
    difference), None when it has an interval, else why not. With a split (difference_split_noise.py): `dims`, the
    (distinct statement, term) pairs whose influences' cross moments each row holds after the variances, and
    `split_why`, why the rows of the split have none (None: they have one). By the Poisson bootstrap (difference_boot.py):
    `bootstrap`, and per distinct statement (`statements` of them) what each of its `measures` (the measure, its
    terms) has: "ranged", "exact" or "none" (`kinds`)."""
    level: float
    why: tuple[str | None, ...]
    dims: tuple[tuple[int, int], ...] = ()
    split_why: str | None = None
    replicates: int | None = None
    statements: int = 0
    measures: int = 0
    kinds: tuple[tuple[str, ...], ...] = ()

    @property
    def width(self) -> int:
        """The variance columns after the flags of each row of the statement, then the split's cross moments; by the
        bootstrap, the replicate's number and every statement's values."""
        if self.replicates is not None:
            return 1 + self.statements * self.measures
        return len(self.why) + len(self.pairs)

    @property
    def pairs(self) -> tuple[tuple[int, int], ...]:
        """The split's cross moments, (a, b) with a <= b over `dims`, in the order of their columns."""
        return tuple((a, b) for a in range(len(self.dims)) for b in range(a, len(self.dims)))


def coefficients(k: int) -> list[dict[int, Fraction]]:
    """Each number of a difference of k differences as a combination of its 2^k steps (step `on`: the differences in its bits
    taken from the end): the start, each part (its Shapley sum), the end, the whole difference."""
    weight = weights(k) if k else []
    full = (1 << k) - 1
    out: list[dict[int, Fraction]] = [{0: Fraction(1)}]
    for i in range(k):
        c: dict[int, Fraction] = {}
        for on in range(1 << k):
            if not on >> i & 1:
                c[on | 1 << i] = c.get(on | 1 << i, Fraction(0)) + weight[on.bit_count()]
                c[on] = c.get(on, Fraction(0)) - weight[on.bit_count()]
        out.append(c)
    whole = {full: Fraction(1)}
    whole[0] = whole.get(0, Fraction(0)) - 1
    return [*out, {full: Fraction(1)}, whole]


def distinct_steps(steps: Sequence[tuple[Query, str]], coefs: Sequence[dict[int, Fraction]]) -> tuple[list[int], list[dict[int, Fraction]]]:
    """The first step of each distinct statement (steps with one statement share it), and each number's coefficients
    on the distinct statements (those of its steps added)."""
    by_sql: dict[str, int] = {}                     # a step's statement -> its number among the distinct ones
    first: list[int] = []                           # distinct statement -> its first step
    for on, (_, sql) in enumerate(steps):
        if sql not in by_sql:
            by_sql[sql] = len(first)
            first.append(on)
    return first, [{n: sum((c for on, c in out.items() if by_sql[steps[on][1]] == n), Fraction(0)) for n in range(len(first))} for out in coefs]


def plan_t(steps: Sequence[tuple[Query, str]], k: int, level: float, influence: Callable[[Query], Influence], label: Callable[[int], str],
           width: int, flags: int, terms: int, split: Sequence[str] = ()) -> tuple[exp.Expr | None, DifferenceNoise]:
    """The piece of the difference's statement that holds the variances (None: no step has noise), as a tree, and what each
    number has. `steps`: each step's request and its statement (steps with one statement have one influence). `split`:
    the formulas of a split's terms (difference_split.py): each distinct statement's influence on each term too, their cross
    moments per row in columns after the variances (difference_split_noise.py)."""
    first, combined = distinct_steps(steps, coefficients(k))
    needed = sorted({n for out in combined for n, c in out.items() if c})
    found = {n: influence(steps[first[n]][0]) for n in needed}
    why: list[str | None] = []
    for out in combined:
        missing = [n for n, c in out.items() if c and found[n].sql is None and found[n].why is not None]
        why.append(f"{label(first[missing[0]])}: {found[missing[0]].why}" if missing else None)
    dims, split_why, by_term = _split_dims(steps, first, influence, label, split)
    noise = DifferenceNoise(level, tuple(why), dims, split_why)
    read = [n for n in needed if found[n].sql is not None]
    term_read = [(len(first) + d, by_term[d]) for d in range(len(dims)) if by_term[d] is not None]    # a term's rows: their own codes
    if not read and not term_read:
        return None, noise
    every = [(n, found[n].sql) for n in read] + term_read

    def stacked(n: int, sql: str) -> exp.Select:
        cols: list[exp.Expr] = [
            t.alias(t.lit(n), "__n"),
            *(t.col(f"__k{j}", "s", quoted=False) for j in range(width)),
            *(t.col(f"__f{j}", "s", quoted=False) for j in range(flags)),
            t.alias(t.col("__unit", "s"), "__unit"),
            t.alias(t.case([(t.is_null(t.col("__unit", "s")), t.lit(n))]), "__m"),
            t.alias(t.col("__row", "s"), "__row"),
            t.alias(t.cast(t.col("__if", "s"), "DOUBLE"), "__if"),
        ]
        return t.select(cols, t.subquery(sql, "s"))

    stack = t.union_all([stacked(n, sql) for n, sql in every if sql is not None])
    unit_cols: list[exp.Expr] = [
        *(t.alias(t.col(f"__k{j}", "z"), f"__k{j}") for j in range(width)),
        *(t.alias(t.col(f"__f{j}", "z"), f"__f{j}") for j in range(flags)),
    ]
    for c, out in enumerate(combined):
        if why[c] is not None:
            continue
        given = [(n, x) for n, x in out.items() if x and n in read]
        coef = t.case_of(t.col("__n", "z"), [(t.lit(n), t.lit(float(x))) for n, x in given], t.lit(0)) if given else t.lit(0)
        empty = (t.case([(t.and_(t.is_null(t.col("__if", "z")), t.one_of(t.col("__n", "z"), [t.lit(n) for n, _ in given])), t.lit(1))], t.lit(0))
                 if given else t.lit(0))
        d_sum = t.agg("sum", t.times(t.paren(coef), t.col("__if", "z")))
        unit_cols.extend([t.alias(d_sum, f"__d{c}"), t.alias(t.agg("max", empty), f"__z{c}")])
    for d in range(len(dims)):       # a unit's influence on each (statement, term) of the split, and whether one is empty
        code = len(first) + d
        e_sum = t.agg("sum", t.case([(t.compare(t.col("__n", "z"), "=", t.lit(code)), t.col("__if", "z"))], t.lit(0)))
        y_max = t.agg("max", t.case([(t.and_(t.compare(t.col("__n", "z"), "=", t.lit(code)), t.is_null(t.col("__if", "z"))), t.lit(1))], t.lit(0)))
        unit_cols.extend([t.alias(e_sum, f"__e{d}"), t.alias(y_max, f"__y{d}")])
    group_units = [
        *(t.col(f"__k{j}", "z") for j in range(width)), *(t.col(f"__f{j}", "z") for j in range(flags)),
        t.col("__unit", "z"), t.col("__m", "z"), t.col("__row", "z"),
    ]
    units = t.select(unit_cols, t.subquery(stack, "z"), group_by=group_units)
    cells: list[exp.Expr] = [
        t.alias(t.lit(NOISE_STEP), "__step"),
        *(t.alias(t.col(f"__k{j}", "e"), f"__k{j}") for j in range(width)),
        t.alias(t.cast(t.lit(None), "DOUBLE"), "__value"),
        *(t.alias(t.cast(t.lit(None), "DOUBLE"), f"__t{j}") for j in range(terms)),
        *(t.alias(t.col(f"__f{j}", "e"), f"__f{j}") for j in range(flags)),
    ]
    for c in range(len(combined)):
        if why[c] is not None:
            cells.append(t.alias(t.cast(t.lit(None), "DOUBLE"), f"__v{c}"))
            continue
        cond = t.compare(t.agg("max", t.col(f"__z{c}", "e")), "=", t.lit(1))
        variance = t.agg("sum", t.times(t.col(f"__d{c}", "e"), t.col(f"__d{c}", "e")))
        cells.append(t.alias(t.case([(cond, t.lit(None))], variance), f"__v{c}"))
    for a, b in noise.pairs:
        cond = t.or_(t.compare(t.agg("max", t.col(f"__y{a}", "e")), "=", t.lit(1)),
                     t.compare(t.agg("max", t.col(f"__y{b}", "e")), "=", t.lit(1)))
        covariance = t.agg("sum", t.times(t.col(f"__e{a}", "e"), t.col(f"__e{b}", "e")))
        cells.append(t.alias(t.case([(cond, t.lit(None))], covariance), f"__w{a}_{b}"))
    group = [*(t.col(f"__k{j}", "e") for j in range(width)), *(t.col(f"__f{j}", "e") for j in range(flags))]
    return t.select(cells, t.subquery(units, "e"), group_by=group), noise


def _split_dims(steps: Sequence[tuple[Query, str]], first: Sequence[int], influence: Callable[[Query], Influence], label: Callable[[int], str],
                split: Sequence[str]) -> tuple[tuple[tuple[int, int], ...], str | None, list[str | None]]:
    """The (distinct statement, term) pairs of a split, why its rows have no interval (None: they have one), and each
    pair's influence statement (None: the term is exact there, no noise)."""
    if not split:
        return (), None, []
    dims = tuple((n, j) for n in range(len(first)) for j in range(len(split)))
    if len(dims) > MAX_DIMS:
        return (), (f"{len(first)} statements times {len(split)} terms read {len(dims)} influences, at most {MAX_DIMS} (their cross moments "
                    f"are columns of each row): split a difference of fewer differences or terms"), []
    # a step's statement computes its measure, then each term with the step's modifiers (Plan.body)
    found = [influence(replace(steps[first[n]][0], measures=(steps[first[n]][0].measures[1 + j],))) for n, j in dims]
    for (n, j), got in zip(dims, found):
        if got.sql is None and got.why is not None:
            return (), f"{label(first[n])}, its term {j + 1}: {got.why}", []
    return dims, None, [got.sql for got in found]


def empty_columns_t(noise: DifferenceNoise | None) -> list[exp.Expr]:
    """The variance columns of a step's rows in the statement (and a split's cross moments): empty."""
    if noise is not None and noise.replicates is not None:
        return [
            t.alias(t.cast(t.lit(None), "BIGINT"), "__r"),
            *(t.alias(t.cast(t.lit(None), "DOUBLE"), f"__b{n}_{j}") for n in range(noise.statements) for j in range(noise.measures)),
        ]
    return [] if noise is None else [
        *(t.alias(t.cast(t.lit(None), "DOUBLE"), f"__v{c}") for c in range(len(noise.why))),
        *(t.alias(t.cast(t.lit(None), "DOUBLE"), f"__w{a}_{b}") for a, b in noise.pairs),
    ]


def interval(value: float | None, variance: float | None, noise: DifferenceNoise, c: int) -> tuple[float | None, float | None]:
    """Number c's interval in a row: its value ∓ z sqrt(V); empty where it has none, no value or no variance (a unit's
    influence empty: a guard's)."""
    if value is None or variance is None or noise.why[c] is not None or math.isnan(variance):
        return None, None
    half = level_z(noise.level) * math.sqrt(abs(variance))
    return value - half, value + half


def spread(value: float, variance: float | None, level: float) -> tuple[float | None, float | None]:
    """A piece of a split's interval: its value ∓ z sqrt(V); empty without a variance."""
    if variance is None or math.isnan(variance):
        return None, None
    half = level_z(level) * math.sqrt(abs(variance))
    return value - half, value + half


def columns(value: str) -> tuple[str, str]:
    return f"{value}{LOW}", f"{value}{HIGH}"


def notes(noise: DifferenceNoise, labels: Sequence[str], held: Sequence[tuple[int, int]], split: bool = False, split_why: str | None = None) -> list[Note]:
    """DIFFERENCE_NOISE: what the intervals are, and which numbers have none and why (`split`: the rows of a split, with
    their own or none for `split_why`); WITHIN_NOISE: the parts and the whole difference whose interval holds 0, in how
    many rows of how many (`held`, per number: the start, the parts, the end, the whole difference, as `labels`)."""
    level = f"{noise.level * 100:g} %"
    numbers = f"of the start's and the end's values, of each part and of the whole difference (the row `{DIFFERENCE}`)"
    if noise.replicates is not None:
        text = (f"difference: {level} intervals (value__low, value__high) by the Poisson bootstrap of the entities, {noise.replicates} replicates, "
                f"{numbers}: in each replicate every step weighs each entity (a row without one) by the same Poisson(1) count, the numbers are "
                f"computed from the steps' values in it, and the interval is the replicates' order statistics at the two tails")
        pieces = "each piece's interval from its value in each replicate (the split computed again per replicate)"
    else:
        text = (f"difference: {level} intervals (value__low, value__high) from the entities' own totals, each entity one draw: {numbers}, by the "
                f"delta method over every step's entities' totals side by side, so that an entity counted on both sides counts its own change "
                f"(the covariance of the steps)")
        pieces = "each piece's interval by the delta method over every step's terms, its gradient through the split's own arithmetic"
    without = [f"{labels[c]}: no interval ({w})" for c, w in enumerate(noise.why) if w is not None]
    if split:
        without.append("the rows of the split: no interval (" + split_why + ")" if split_why is not None else "the rows of the split: " + pieces)
    out = [Note("DIFFERENCE_NOISE", "; ".join([text, *without]))]
    compared = [*range(1, len(labels) - 2), len(labels) - 1]          # the parts and the whole difference
    if within := [f"{labels[c]} in {held[c][0]} of {held[c][1]} rows" for c in compared if held[c][0]]:
        out.append(Note("WITHIN_NOISE", f"difference: the {level} interval holds 0 for " + "; ".join(within)
                        + ": there the difference is within the noise of the entities' own totals, not a rise or a fall"))
    return out
