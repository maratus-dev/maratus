"""Why two numbers differ: a difference between two requests on one model (docs/design/difference.md).

The two requests are parsed into their structures and compared part by part: the measure's name, each of its
modifiers, each condition of `filters`, and every other key that changes what is counted (`period`,
`as_of`, ...). Each difference is one part of the difference. The 2^k requests in between, each taking every difference from
one side or the other, are ordinary requests of the engine, stacked in one statement; the part of a difference is its
change averaged over every order of the differences (its Shapley value), so the parts add up to the end's value less
the start's whatever order one would have chosen.

This module computes the statement and reads its rows back; the two requests are compared in difference_plan.py.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any

from sqlglot import exp

from . import difference_boot, difference_noise
from . import sqltree as t
from .compiler import Compiled, compile_influence, compile_query, compile_replicates
from .dialect import DialectLike
from .dialect import dialect as get_dialect
from .difference_noise import DIFFERENCE, DifferenceNoise
from .difference_pair import Difference
from .difference_plan import MAX_DIFFERENCES, REFUSED, SAME, Plan, computed, prepare
from .difference_split import THROUGH, Terms, Value, exact, split_note, split_parts, terms_of
from .difference_spread import Spreads
from .drill import ADDITIVE_NODES
from .errors import Conflict, dated
from .key_labels import LabelRule
from .model import Model
from .notes import Note
from .request import Query, request_paths, with_anchor, with_formulas
from .resolve import Resolver
from .shapley import shapley

__all__ = [
    "MAX_DIFFERENCES",
    "PART",
    "REFUSED",
    "SAME",
    "STEP",
    "VALUE",
    "Decomposition",
    "Plan",
    "_part_t",
    "_zero",
    "compile_difference",
    "computed",
    "difference_rows",
    "prepare",
    "shapley",
]

STEP, PART, VALUE = "step", "part", "value"     # the columns of a difference after the keys of `by`
ZERO_AGGS = ("sum", "count", "count_distinct")


@dataclass(frozen=True, slots=True)
class Decomposition:
    """The statement of a difference and how its rows become the difference: each step's number of the part of the statement
    that computes it (steps with the same statement share one), and whether its measure is 0 where it has no row."""
    sql: str
    by: tuple[str, ...]
    flags: tuple[str, ...]
    differences: tuple[Difference, ...]
    parts: tuple[int, ...]                    # step (a set of differences, as bits) -> its part of the statement
    zero: tuple[tuple[bool, ...], ...]        # step -> per value (the measure, the terms) a row it has none of is 0 (a sum, a count), else empty
    references: tuple[str, str]               # the start's measure and the end's, as written
    notes: tuple[Note, ...]
    labels: dict[str, tuple[tuple[float, str], ...]]
    terms: Terms | None = None                # the split of the parts asked for
    noise: DifferenceNoise | None = None          # the intervals asked for: each row of the statement has their variances after its flags
    label_rules: dict[str, LabelRule] = field(default_factory=dict)      # what names the keys no list holds (key_labels.py)

    @property
    def columns(self) -> tuple[str, ...]:
        return (*self.keys, VALUE, *(difference_noise.columns(VALUE) if self.noise else ()), *self.flags)

    @property
    def keys(self) -> tuple[str, ...]:
        return (*self.by, STEP, PART, *((THROUGH,) if self.terms else ()))


@dated
def compile_difference(model: Model, start: Any, end: Any = None, tables: dict[str, str] | None = None, dialect: DialectLike = None,
                   rollups: dict[str, Any] | None = None, split: Any = None) -> Decomposition:
    """One statement holding every step of the difference from the start request to the end request (docs/design/difference.md);
    `split`: "formula" or "mix", each step's terms too (difference_split.py)."""
    plan, notes, references = prepare(model, start, end)
    terms = terms_of(model, (plan.body(0), plan.body((1 << len(plan.differences)) - 1)), plan.name, plan.tail, split)
    if terms is not None:
        plan = replace(plan, formulas={**plan.formulas, **dict(terms.formulas)}, terms=terms.names)
    d = get_dialect(dialect)
    each = d.inside()       # each step in DuckDB's SQL, the stack translated once (as a feature table's)
    plan, steps = computed(model, plan, notes, lambda k: range(1 << k), lambda q: compile_query(model, q, tables, each, rollups))
    if terms is not None and plan.name is None:
        joined = next(n for n in notes if n.code == "DIFFERENCE_JOINED")
        raise Conflict(f"difference: split {split}: {joined.removeprefix('difference: ')}; a split takes the measure's differences one at a time")
    distinct: dict[str, Compiled] = {}
    for _, c in steps:
        distinct.setdefault(c.sql, c)
    number = {sql: n for n, sql in enumerate(distinct)}
    first = steps[0][1]
    by, flags = first.keys, first.flags
    if clash := [k for k in by if k in (STEP, PART, VALUE, THROUGH)]:
        raise Conflict(f"difference: the column {clash[0]!r} of the difference is a dimension of `by` too")
    noise_tree, noise = None, None
    def label(on: int) -> str:
        took = [x.label for j, x in enumerate(plan.differences) if on >> j & 1]
        return "the start request" if not took else "the end request" if len(took) == len(plan.differences) else "the start with " + "; ".join(took)
    if plan.intervals is not None and plan.replicates is not None:       # each distinct statement's replicates, side by side per row
        noise_tree, noise = difference_boot.plan_t([(q, c.sql) for q, c in steps], len(plan.differences), plan.intervals, plan.replicates,
                                               lambda q: compile_replicates(model, q, tables, each), label, len(first.keys), len(first.flags), len(plan.terms))
    elif plan.intervals is not None:       # each step's influence statement, combined into each number's variance
        noise_tree, noise = difference_noise.plan_t([(q, c.sql) for q, c in steps], len(plan.differences), plan.intervals,
                                                lambda q: compile_influence(model, replace(q, intervals=plan.intervals), tables, each), label,
                                                len(first.keys), len(first.flags), len(plan.terms), plan.terms)
    parts = [*(_part_t(n, c, len(plan.terms), noise) for n, c in enumerate(distinct.values())), *([noise_tree] if noise_tree is not None else [])]
    sql = d.around(t.union_all(parts))
    seen: list[Note] = []
    for _, c in steps:
        seen += [n for n in c.notes if isinstance(n, Note) and n not in seen]
    if len(plan.differences) >= 2:
        notes.append(Note("DIFFERENCE_PARTS", f"difference: each part is the change its difference makes, averaged over every order of the "
                                          f"{len(plan.differences)} differences (its Shapley value), from {len(steps)} steps in one statement; "
                                          f"the parts add up to end - start"))
    if terms is not None:
        notes.append(split_note(terms, references[0], by))
    zero = tuple(tuple(_zero(model, q, j) for j in range(1 + len(plan.terms))) for q, _ in steps)
    return Decomposition(sql, by, flags, plan.differences, tuple(number[c.sql] for _, c in steps),
                  zero, references, (*seen, *notes), dict(first.labels), terms, noise, first.label_rules)


def difference_rows(b: Decomposition, rows: Sequence[Sequence[Any]]) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...], tuple[Note, ...]]:
    """The columns, rows and notes of the difference from the rows of its statement (the part, the keys, the values: the
    measure and its terms, the flags)."""
    width, k = len(b.by), len(b.differences)
    m = 1 + (len(b.terms.formulas) if b.terms else 0)
    extra = b.noise.width if b.noise else 0
    values: dict[int, dict[tuple[Any, ...], tuple[Any, ...]]] = {}
    noisy: list[tuple[tuple[Any, ...], tuple[Any, ...]]] = []       # with intervals: per row, the variances (or a replicate's values)
    for r in rows:
        body, key = r[:len(r) - extra], tuple(r[1:1 + width]) + tuple(r[1 + width + m:len(r) - extra])
        if int(r[0]) == difference_noise.NOISE_STEP:
            noisy.append((key, tuple(r[len(r) - extra:])))
        else:
            values.setdefault(int(r[0]), {})[key] = tuple(body[1 + width:1 + width + m])
    found = sorted({key for v in values.values() for key in v}, key=_order(width))
    cells = {key: [_values(values.get(b.parts[on], {}), key, b.zero[on]) for on in range(1 << k)] for key in found}
    splits, unsplit = split_parts(b.terms, k, cells, width)
    present = {key: [key in values.get(b.parts[on], {}) for on in range(1 << k)] for key in found}
    spreads = Spreads(b.noise, k, b.parts, b.terms, noisy, cells, present, splits, width) if b.noise else None
    out: list[tuple[Any, ...]] = []
    empty: list[str] = []
    labels = [f"start: {b.references[0]}", *(d.label for d in b.differences), f"end: {b.references[1]}", DIFFERENCE]
    through: tuple[Any, ...] = (None,) if b.terms else ()
    held = [[0, 0] for _ in labels]                      # per number: the rows whose interval holds 0, the rows with one

    def bounded(value: float | None, c: int, key: tuple[Any, ...]) -> tuple[Any, ...]:
        """A number's value, and with intervals its interval in the row (a row without units: no spread)."""
        if spreads is None:
            return (value,)
        lo, hi = spreads.number(key, c, value)
        if lo is not None and hi is not None:
            held[c][0] += lo <= 0 <= hi
            held[c][1] += 1
        return value, lo, hi
    unbounded = (None, None) if b.noise else ()
    for key in found:
        v = [None if c[0] is None else float(c[0]) for c in cells[key]]
        parts = shapley(v, k)
        if parts is None:
            on = next(on for on, x in enumerate(v) if x is None)
            empty.append(_step(b, on))
        rows_of: list[list[tuple[Any, ...]]] = [[(*through, *bounded(p, i + 1, key))] for i, p in enumerate(parts if parts is not None else [None] * k)]
        if b.terms and (split := splits.get(key)) is not None and parts is not None:
            pieces = None if spreads is None else spreads.pieces.get(key)
            rows_of = [[(name, float(x), *(unbounded if pieces is None else pieces[i][j])) for j, (name, x) in enumerate(zip(b.terms.labels, split[i]))]
                       for i in range(k)]
        out.append((*key[:width], 0, labels[0], *through, *bounded(v[0], 0, key), *key[width:]))
        out += [(*key[:width], i + 1, labels[i + 1], *r, *key[width:]) for i in range(k) for r in rows_of[i]]
        out.append((*key[:width], k + 1, labels[k + 1], *through, *bounded(v[-1], k + 1, key), *key[width:]))
        if b.noise:            # the whole difference, end - start, with its interval
            ends = cells[key][-1][0], cells[key][0][0]
            whole = None if ends[0] is None or ends[1] is None else float(ends[0] - ends[1])
            out.append((*key[:width], k + 2, DIFFERENCE, *through, *bounded(whole, k + 2, key), *key[width:]))
    notes = list(b.notes)
    if empty:
        notes.append(Note("DIFFERENCE_EMPTY", f"difference: in {len(empty)} of {len(found)} rows a step has no value (empty, not 0), so the parts "
                                          f"of those rows are empty; the first: {empty[0]}"))
    notes += unsplit
    if b.noise and spreads is not None:
        notes += difference_noise.notes(b.noise, labels, [(h, n) for h, n in held], b.terms is not None, spreads.split_why)
    return b.columns, tuple(out), tuple(notes)


def _zero(model: Model, q: Query, j: int = 0) -> bool:
    """Whether the step's measure is 0 in a row it has no rows for: sums, counts and distinct counts (nested sums and
    counts of them), and sums and differences of those (SEMANTICS section 5); else it is empty there."""
    m = with_anchor(with_formulas(request_paths(model, q), q.formulas), q.anchor)
    r = Resolver(m, q.guards, q.period)
    tree = r.ref(q.measures[j])
    for i in r.insts:
        x = m.measures[i.measure]
        if x.funnel or x.on is not None or (i.per[1] not in ("sum", "count") if i.per else x.agg not in ZERO_AGGS):
            return False
    return all(isinstance(node, (*ADDITIVE_NODES, exp.Literal)) or _running_node(node) for node in tree.walk())


def _running_node(node: exp.Expr) -> bool:
    """A running total of an additive measure is 0 over no rows too (a sum over no rows)."""
    return isinstance(node, exp.Anonymous) and node.name.lower() == "running"


def _part_t(n: int, c: Compiled, terms: int = 0, noise: DifferenceNoise | None = None) -> exp.Select:
    """One step's statement in the stack, as a tree: its number, its keys, its value and its terms' as doubles, its flags
    (with intervals, the variance columns after them, empty: difference_noise.py)."""
    width = len(c.keys)
    cols: list[exp.Expr] = [
        t.alias(t.lit(n), "__step"),
        *(t.alias(t.col(k, "s"), f"__k{j}") for j, k in enumerate(c.keys)),
        t.alias(t.cast(t.qcol(c.columns[width], "s"), "DOUBLE"), "__value"),
        *(t.alias(t.cast(t.qcol(c.columns[width + 1 + j], "s"), "DOUBLE"), f"__t{j}") for j in range(terms)),
        *(t.alias(t.col(f, "s"), f"__f{j}") for j, f in enumerate(c.flags)),
        *difference_noise.empty_columns_t(noise),
    ]
    return t.select(cols, t.subquery(c.sql, "s"))


def _values(rows: dict[tuple[Any, ...], tuple[Any, ...]], key: tuple[Any, ...], zero: tuple[bool, ...]) -> tuple[Value, ...]:
    """A step's values in a row (the measure, its terms) as rationals: as read; where it has no row, 0 for a sum or a
    count, else empty; NaN is empty."""
    got = rows.get(key)
    if got is None:
        return tuple(Fraction(0) if z else None for z in zero)
    return tuple(exact(v) for v in got)


def _order(width: int) -> Callable[[tuple[Any, ...]], tuple[Any, ...]]:
    """Rows by their flags (the total rows last), then their keys, empty keys last, as an answer orders them."""
    def key(row: tuple[Any, ...]) -> tuple[Any, ...]:
        return (tuple(bool(f) for f in row[width:]), tuple((v is None, v) for v in row[:width]))
    return key


def _step(b: Decomposition, on: int) -> str:
    took = [d.label for j, d in enumerate(b.differences) if on >> j & 1]
    return "the start request" if not took else "the end request" if len(took) == len(b.differences) else "the start with " + "; ".join(took)
