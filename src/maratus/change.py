"""Why a number changed: the change of a ratio (or of a sum against its volume) between two periods split exactly into
the mix (the groups' shares moved) and the rate (each group's own value moved) by the groups of a dimension
(docs/design/change.md).

The two numbers are the request over `period` and over the period compared with: two ordinary requests (the measure,
its numerator and its denominator, by the dimension, with the totals row) stacked in one statement. Within a group the
measure's contribution to the whole is a product of factors, share times rate (times the volume for a sum split against one);
each factor's part is its change averaged over every order of the factors (Kitagawa's split for two, Das Gupta's for
three: their Shapley value), computed in rationals from the values read, so the parts add up to the change exactly.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from sqlglot import exp

from . import change_like, change_noise
from . import sqltree as t
from .change_math import TOLERANCE, ZERO, Parts, Side, decompose
from .change_noise import Noise, Plan
from .compiler import Compiled, compile_query, parse
from .dates import _move
from .dialect import DialectLike
from .dialect import dialect as get_dialect
from .drill import ADDITIVE_NODES, _shift
from .errors import Conflict, QueryError, dated
from .formula import parse_formula, parse_reference
from .model import Model, compare_of, is_share
from .model.splits import bare, halves, written
from .notes import Note
from .request import HIGH, LOW, Query, key_of, request_paths, values_only, with_formulas
from .resolve import Resolver
from .sqltree import Piece

__all__ = ["DEN", "NUM", "TOLERANCE", "Outcome", "Shape", "Side", "Split", "compile_split", "decompose", "split_request", "split_rows"]

REFUSED = ("by", "totals", "subtotals", "sort", "limit", "having", "sort_groups", "fill", "min_group", "candidates", "chart", "others")   # the split sets the rows itself
NUM, DEN = "__split_a", "__split_b"           # the request's formulas of the ratio's numerator and denominator
SUMS = ("sum", "count", "count_distinct")
MAX_DIMENSIONS = 2                             # dimensions of a group: a pair at most (the tree goes deeper instead)
START, END, SHARE_START, SHARE_END, VOLUME, MIX, RATE, PART = "start", "end", "share_start", "share_end", "volume", "mix", "rate", "part"
THIS = re.compile(r"\s*this\s+(week|month|quarter|year)s?\s*", re.IGNORECASE)     # a period to date, compared with the same days of the one before

Kind = Literal["ratio", "volume"]


@dataclass(frozen=True, slots=True)
class Shape:
    """What the measure is made of: a ratio a / b, or a sum a against its volume b."""
    kind: Kind
    measure: str                              # as requested
    a: str                                    # the references the requests compute
    b: str
    base: str                                 # b in words, for the notes
    formulas: tuple[tuple[str, str], ...]     # the request's own, and a's and b's
    volume: Literal["model", "call"] | None = None      # of a sum: whose volume it is (the model's `volume`, or the call's)

    @property
    def factors(self) -> int:
        """share and rate; volume, share and rate."""
        return 2 if self.kind == "ratio" else 3


@dataclass(frozen=True, slots=True)
class Split:
    """The statement of a split and how its rows become the split."""
    sql: str
    dimensions: tuple[str, ...]               # one dimension, or two (a group is a pair of their values)
    shape: Shape
    periods: tuple[tuple[dt.date, dt.date], tuple[dt.date, dt.date]]     # the start (compared with), the end (`period`)
    shift: tuple[int, str]
    as_of: dt.date
    notes: tuple[Note, ...]
    limit: int | None                         # at most this many groups a period (the search's bound); None: all
    noise: Plan | None = None                 # `intervals`: the noise of its parts (change_noise.py)
    apart: tuple[str, str] | None = None      # the search's, with noise: the answers' statement and the noise's, read one after the other

    @property
    def dimension(self) -> str:
        """The dimension in words (a pair's names joined)."""
        return ", ".join(self.dimensions)

    @property
    def columns(self) -> tuple[str, ...]:
        return (*self.dimensions, START, END, SHARE_START, SHARE_END, *self.parts, *self.intervals, "is_total")

    @property
    def parts(self) -> tuple[str, ...]:
        """The parts' columns: (volume,) mix, rate, and their sum."""
        return (*((VOLUME,) if self.shape.kind == "volume" else ()), MIX, RATE, PART)

    @property
    def intervals(self) -> tuple[str, ...]:
        """With `intervals`, each part's low and high after the parts."""
        return tuple(f"{c}{end}" for c in self.parts for end in (LOW, HIGH)) if self.noise is not None else ()


@dataclass(frozen=True, slots=True)
class Outcome:
    """A split computed: its answer, and for the search the whole's parts and change, the groups and their parts."""
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    notes: tuple[Note, ...]
    keys: tuple[Any, ...]                     # the groups, in the order of the rows (a pair's: a tuple of its values)
    parts: tuple[Parts, ...] | None           # None: no split (the groups do not add up, no base in a period)
    change: Fraction | None                   # the whole's change (the measure's; a sum's with its volume)
    whole: tuple[float | None, float | None]  # the whole's measure in the two periods
    why: str | None                           # why there is no split
    sides: tuple[Side, ...] = ()              # the groups' numbers, in the order of the keys
    total: Side | None = None                 # the whole's
    noise: Noise | None = None                # with `intervals`: the half-widths of the parts and lifts (None: not asked)


@dated
def compile_split(model: Model, body: Any, dimension: Any, shift: Any = None, volume: Any = None, tables: dict[str, str] | None = None,
                  dialect: DialectLike = None, rollups: dict[str, Any] | None = None, limit: int | None = None) -> Split:
    """One statement holding the request over `period` and over the period compared with, by the dimension: the measure,
    its a and its b, with the totals row (docs/design/change.md)."""
    q, _ = split_request(model, body, volume)
    if q.bootstrap is not None:
        raise QueryError("mix_rate: intervals: a split's parts are smooth functions of the groups' totals, their noise the delta method's; "
                         "the bootstrap's replicates are not taken (give `intervals: true` or a level)")
    if q.log_scale:
        raise QueryError("mix_rate: intervals: `scale: log` is for a measure that cannot be negative; the parts of a change are differences (give a level)")
    body = {k: v for k, v in body.items() if k != "intervals"}
    dims = _dimensions(dimension)
    paths = request_paths(model, {**body, "by": list(dims)})
    for name in dims:
        if key_of(paths, name).kind not in ("dimension", "stage", "part"):     # a part of a date (day_of_week): the same groups in both periods
            raise QueryError(f"mix_rate: {name} is a calendar key or a step of life: the change splits by the groups of a dimension (country, channel)")
        if name in (START, END, SHARE_START, SHARE_END, VOLUME, MIX, RATE, PART):
            raise Conflict(f"mix_rate: the column {name!r} of the split is the dimension's name too")
    shape = _shape(paths, q, volume)
    d = get_dialect(dialect)
    each = d.inside()
    first = compile_query(model, values_only(q), tables, each, rollups)        # as_of and the period's dates, a relative period resolved
    assert first.period is not None
    if shift is None and isinstance(body.get("period"), str) and (this := THIS.fullmatch(body["period"])):
        shift = [-1, this.group(1).lower()]             # "this month" as of the 18th: the first 18 days of last month
    periods, moved = _periods(model, first.period, first.as_of, shift)
    rows = {"by": list(dims), "totals": True, "min_group": False, **({"limit": limit + 1} if limit is not None else {})}
    common = {**body, **rows, "measures": [shape.measure, shape.a, shape.b], "formulas": dict(shape.formulas), "as_of": first.as_of.isoformat()}
    steps = [_compiled(model, {**c, "period": [p[0].isoformat(), p[1].isoformat()]}, tables, each, rollups)
             for c, p in zip(change_like.sides(common, moved, q.intervals), periods)]      # like-for-like: each period's other period (change_like.py)
    noise_t, noise = (None, None) if q.intervals is None else change_noise.plan_t(
        model, body, q, shape.a, shape.b, shape.formulas, dims, periods, first.as_of.isoformat(), tables, each, rollups, limit, [c.sql for c in steps])

    def answers() -> list[exp.Expr]:
        return [_part_t(n, c, change_noise.padding_t(c.keys) if noise is not None else ()) for n, c in enumerate(steps)]
    sql = d.around(t.union_all([*answers(), *([noise_t[0]] if noise_t is not None else [])]))
    apart = None
    if noise_t is not None and limit is not None:
        apart = (d.around(t.union_all(answers())), d.around(noise_t[1]))
    seen: list[Note] = []
    for c in steps:
        seen += [n for n in c.notes if isinstance(n, Note) and n not in seen]
    return Split(sql, dims, shape, (periods[0], periods[1]), moved, first.as_of, tuple(seen), limit, noise, apart)


def _dimensions(dimension: Any) -> tuple[str, ...]:
    """The dimension of a split, or a pair of them (a group of two dimensions): checked as names, two at most."""
    if isinstance(dimension, str):
        return (dimension,)
    if isinstance(dimension, (list, tuple)) and 1 <= len(dimension) <= MAX_DIMENSIONS and all(isinstance(d, str) for d in dimension):
        if len(set(dimension)) != len(dimension):
            raise QueryError(f"mix_rate: {dimension[0]} is named twice: a group of two dimensions names two")
        return tuple(dimension)
    raise QueryError(f"mix_rate: the dimension is a name, or a list of at most {MAX_DIMENSIONS} names (a group is a pair of their values: "
                     f"[\"channel\", \"country\"]); deeper, ask drivers_tree")


def split_request(model: Model, body: Any, volume: Any) -> tuple[Query, Shape]:
    """The request parsed, and its measure as a ratio of sums or a sum against `volume`; refused, with the reason, when it
    cannot be split by any dimension."""
    if not isinstance(body, dict):
        raise QueryError("mix_rate: the request is a mapping")
    if extra := [k for k in REFUSED if k in body]:
        raise Conflict(f"mix_rate: the request takes no {', '.join(extra)}: the dimension's groups are the rows, with the totals row")
    q = parse(model, body)
    if len(q.measures) != 1:
        raise QueryError("mix_rate: the request names one measure, the one whose change is split")
    if q.period is None:
        raise QueryError("mix_rate: the request needs `period`, the dates compared with the same span before (\"period\": \"last 1 month\")")
    return q, _shape(request_paths(model, body), q, volume)


def _compiled(model: Model, body: dict[str, Any], tables: dict[str, str] | None, each: DialectLike, rollups: dict[str, Any] | None) -> Compiled:
    try:
        return compile_query(model, values_only(parse(model, body)), tables, each, rollups)
    except QueryError as e:
        raise type(e)(f"mix_rate, the request over {body['period'][0]} to {body['period'][1]}: {e}") from e


def _periods(model: Model, period: tuple[dt.date, dt.date], as_of: dt.date, shift: Any) -> tuple[list[tuple[dt.date, dt.date]], tuple[int, str]]:
    """The period compared with and `period`, both cut to the days as_of reaches (the first 18 days of March against the
    first 18 of February): the shift given, or the span just before (whole months: as many months; else days)."""
    n, unit = _shift(period, shift, "mix_rate")
    last = min(period[1], as_of)
    if last < period[0]:
        raise QueryError(f"mix_rate: `period` starts after as_of ({as_of.isoformat()}): it has no days to compare")
    day = dt.timedelta(days=1)
    start = (_move(period[0], n, unit, model.calendar), _move(last + day, n, unit, model.calendar) - day)
    return [start, (period[0], last)], (n, unit)


def _shape(model: Model, q: Query, volume: Any) -> Shape:
    """The measure as a ratio of sums, or a sum against `volume`; refused, with the reason, when it is neither."""
    m = with_formulas(model, q.formulas)
    names = frozenset(m.measures)
    measure = q.measures[0]
    ref = parse_reference(measure, names)
    if ref is None:
        raise QueryError(f"mix_rate: {measure} is not a measure reference")
    if any(is_share(m) or compare_of(m) for m in ref.mods):
        mark = next(m for m in ref.mods if is_share(m) or compare_of(m))
        raise Conflict(f"mix_rate: {measure} has @{mark}: a share or a comparison is not a ratio of sums; split the measure itself")
    x = m.measures[ref.name]
    mods = "".join(f"@{mod}" for mod in ref.mods)
    if volume is not None:
        if not isinstance(volume, str):
            raise QueryError("mix_rate: volume is a measure reference, what the sum is a rate of (\"visitors\")")
        _sum(m, q, measure, "the measure")
        _sum(m, q, volume, "volume")
        return Shape("volume", measure, NUM, DEN, volume, (*q.formulas, (NUM, measure), (DEN, volume)), "call")
    if x.volume is not None:                # the model's volume, the reference's modifiers going down to it as to a ratio's parts
        volume = x.volume + mods
        _sum(m, q, measure, "the measure")
        try:
            _sum(m, q, volume, f"the model's volume of {ref.name}")
        except QueryError as e:
            raise type(e)(f"{e}; give `volume`, taken as written") from e
        return Shape("volume", measure, NUM, DEN, volume, (*q.formulas, (NUM, measure), (DEN, volume)), "model")
    if x.base or x.nested or x.funnel:
        agg = x.agg
        if agg in SUMS:
            raise Conflict(f"mix_rate: {measure} is {_a(agg)}: its change splits into mix and rate against a volume it is a rate of; give `volume` "
                           f"(revenue per visitors), or name it in the model (`volume: visitors` in {ref.name}'s entry); each group's own change "
                           f"is `change_by`")
        hint = ": write it as a ratio of a sum and a count" if agg == "avg" else ""
        raise Conflict(f"mix_rate: {measure} is {_a(agg)}, not a ratio of sums{hint}")
    f = parse_formula(str(x.expr), names)
    parts = halves(f)
    if parts is None:
        raise Conflict(f"mix_rate: {measure} is {x.expr}, not a ratio a / b of sums or counts")
    a_text, b_text = written(parts[0], f), written(parts[1], f)
    formulas = (*q.formulas, (NUM, a_text), (DEN, b_text))
    shape = Shape("ratio", measure, NUM + mods, DEN + mods, (b_text + mods) if parse_reference(b_text, names) else f"({b_text}){mods}", formulas)
    mm = with_formulas(model, formulas)
    _sum(mm, q, shape.a, f"its numerator {a_text}")
    _sum(mm, q, shape.b, f"its denominator {b_text}")
    return shape


def _a(agg: str | None) -> str:
    """An aggregate in words: a sum, an average, a quantile(0.9)."""
    word = {"avg": "average", "count_distinct": "distinct count"}.get(str(agg), str(agg))
    return ("an " if word[0] in "aeiou" else "a ") + word


def _sum(model: Model, q: Query, reference: str, what: str) -> None:
    """A sum or a difference of sums, counts and distinct counts (times a number), untrimmed: what adds up over groups."""
    r = Resolver(model, q.guards, q.period)
    try:
        tree = r.ref(reference)
    except QueryError as e:
        raise type(e)(f"mix_rate, {what}: {e}") from e
    for i in r.insts:
        x = model.measures[i.measure]
        if i.trim is not None:
            raise Conflict(f"mix_rate: {what} is trimmed (@{i.trim[0]}): its outliers are ranked within each group, so the groups do not add up to the whole")
        agg = i.per[1] if i.per else x.agg
        if agg not in SUMS:
            raise Conflict(f"mix_rate: {what} reads {i.measure}, {_a(agg)}: not a sum or a count, so its groups do not add up to the whole")
    if any(not _linear(n) for n in tree.walk()):
        shown = "" if reference.startswith((NUM, DEN)) else f" ({reference})"
        raise Conflict(f"mix_rate: {what}{shown} is not a sum or a difference of sums and counts (times a number)")


def _linear(node: exp.Expr) -> bool:
    if isinstance(node, (*ADDITIVE_NODES, exp.Literal)):
        return True
    if isinstance(node, exp.Mul):
        return any(isinstance(bare(s), exp.Literal) for s in (node.this, node.expression))
    return isinstance(node, exp.Div) and isinstance(bare(node.expression), exp.Literal)


def _part_t(n: int, c: Compiled, pad: Sequence[Piece] = ()) -> exp.Expr:
    """One period's answer in the stack: its number, its key, the measure, a and b as doubles, its flag (and with the
    noise, the moments' columns empty)."""
    width = len(c.keys)
    values = (t.cast(t.qcol(v, "s"), "DOUBLE") for v in c.columns[width:width + 3])
    cols: list[Piece] = [t.alias(t.lit(n), "__step"), *(t.alias(t.col(k, "s"), f"__k{j}") for j, k in enumerate(c.keys)),
                         *(t.alias(v, f"__v{j}") for j, v in enumerate(values)),
                         *(t.alias(t.col(f, "s"), f"__f{j}") for j, f in enumerate(c.flags)), *pad]
    return t.select(cols, t.subquery(t.piece(c.sql), "s"))


def split_rows(s: Split, rows: Sequence[Sequence[Any]]) -> Outcome:
    """The split from the rows of its statement: a row per group, in the order of the keys, then the whole's."""
    groups: dict[Any, list[tuple[Any, ...] | None]] = {}
    whole: list[tuple[Any, ...] | None] = [None, None]
    counts = [0, 0]
    w = len(s.dimensions)
    for r in rows:
        step = int(r[0])
        if step > 1:                                   # the noise's rows (change_noise.py)
            continue
        if r[4 + w]:
            whole[step] = tuple(r[1 + w:4 + w])
        else:
            groups.setdefault(r[1] if w == 1 else tuple(r[1:1 + w]), [None, None])[step] = tuple(r[1 + w:4 + w])
            counts[step] += 1
    zero = s.shape.kind == "volume"                       # a sum is 0 in a period where its group has no row; a ratio is empty
    # a group whose a and b are empty or 0 in both periods has nothing to split (every part 0): its row came from another
    # fact of the measure (a guard's), not from a or b, and the answer of a and b alone has no such group
    found = {k: side for k in groups if any((side := _side(groups[k], zero)).a) or any(side.b)}
    keys = tuple(sorted(found, key=_order))
    sides = [found[k] for k in keys]
    total = _side(whole, zero)
    notes = list(s.notes)
    if s.limit is not None and max(counts) > s.limit:
        return _unsplit(s, keys, sides, total, notes, f"more than {s.limit} groups")
    unlinked = next((n for n in s.notes if n.code == "NO_LINK"), None)
    why = f"no link to {s.dimension}: {unlinked}" if unlinked is not None else _adds(s.shape, sides, total)
    if why is not None:
        notes.append(Note("SPLIT_NOT_ADDITIVE", f"mix_rate: {why}; no part is given"))
        return _unsplit(s, keys, sides, total, notes, why)
    split = decompose(sides, s.shape.factors)
    if split is None:
        why = f"{s.shape.base} is 0 over all the groups in a period, so no group has a share"
        notes.append(Note("SPLIT_EMPTY", f"mix_rate: {why}; no part is given"))
        return _unsplit(s, keys, sides, total, notes, why)
    parts, change = split
    notes += _notes(s, keys, sides, parts, change)
    noise = None
    if s.noise is not None:
        noise = (change_noise.Noise(s.noise.level, s.noise.why) if s.noise.why is not None else
                 change_noise.measure(s.noise.level, keys, sides, parts, s.shape.factors, change_noise.read(rows, w), change_noise.cap(s.limit)))
        notes += _noise_notes(s, noise, keys, parts, change)
    rows_out = [(*_row(s, k, g, p), *_bounds(p.parts and (*p.parts, p.part), noise.parts[n] if noise and noise.parts else None, s), False)
                for n, (k, g, p) in enumerate(zip(keys, sides, parts))]
    sums = [sum((p.parts[j] for p in parts if p.parts is not None), ZERO) for j in range(s.shape.factors)]
    rows_out.append((*(None,) * len(s.dimensions), *total.value, 1.0, 1.0, *(float(x) for x in sums), float(change),
                     *_bounds((*sums, change), noise.total if noise and noise.total else None, s), True))
    return Outcome(s.columns, tuple(rows_out), tuple(notes), keys, tuple(parts), change, total.value, None, tuple(sides), total, noise)


def _bounds(values: Sequence[Fraction] | None, halves: Sequence[float] | None, s: Split) -> tuple[float | None, ...]:
    """The low and high of each part (none without `intervals`; empty where a part or its interval is)."""
    if s.noise is None:
        return ()
    if not values or halves is None:
        return (None,) * len(s.intervals)
    return tuple(x for v, h in zip(values, halves) for x in (float(v) - h, float(v) + h))


def _noise_notes(s: Split, noise: change_noise.Noise, keys: Sequence[Any], parts: Sequence[Parts], change: Fraction) -> list[Note]:
    """NOISE: what the intervals are, or why there are none; WITHIN_NOISE: the change, and the groups whose rate part,
    within the noise."""
    pct = f"{noise.level * 100:g} %"
    m = s.shape.measure
    if noise.why is not None:
        return [Note("NOISE", f"mix_rate: no interval of the parts: {noise.why}")]
    out = [Note("NOISE", f"mix_rate: {pct} intervals of every part (`__low`, `__high`) from the entities' own totals ({s.noise and s.noise.entity}: each "
                         f"one draw) in each group and period, by the delta method over their cross moments within and across the groups and periods; "
                         f"rows without an entity counted as one draw together")]
    said = []
    if noise.total and abs(float(change)) <= noise.total[-1]:
        said.append(f"the change of {m} ({float(change):,.6g} -+ {noise.total[-1]:,.6g}) holds 0: no group is likely to explain it")
    k = s.shape.factors
    within = [key for key, p, h in zip(keys, parts, noise.parts) if p.parts is not None and p.both and h is not None and abs(float(p.parts[k - 1])) <= h[k - 1]]
    rated = sum(1 for p in parts if p.parts is not None and p.both)
    if within:
        said.append(f"the rate parts of {len(within)} of {rated} groups hold 0 ({_names(within)})")
    if said:
        out.append(Note("WITHIN_NOISE", f"mix_rate, within the noise at {pct}: {'; '.join(said)}"))
    return out


def _order(key: Any) -> tuple[Any, ...]:
    """The groups' order: by value, the empty value last; a pair by its first value, then its second."""
    return tuple((k is None, k) for k in key) if isinstance(key, tuple) else (key is None, key)


def _side(found: Sequence[tuple[Any, ...] | None], zero: bool) -> Side:
    """A group's numbers: the measure as read (where the group has no row, 0 for a sum, else empty), a and b exactly as
    the doubles read (0 over no rows)."""
    def exact(v: Any) -> Fraction:
        return Fraction(float(v)) if v is not None and float(v) == float(v) else ZERO
    rows = [r if r is not None else (0.0 if zero else None, None, None) for r in found]
    value = tuple(None if r[0] is None or float(r[0]) != float(r[0]) else float(r[0]) for r in rows)
    return Side((value[0], value[1]), (exact(rows[0][1]), exact(rows[1][1])), (exact(rows[0][2]), exact(rows[1][2])))


def _adds(shape: Shape, sides: Sequence[Side], total: Side) -> str | None:
    """Why the groups do not add up to the whole (a or b), or the whole's measure is not a / b; None when they do."""
    for p, when in enumerate(("the period compared with", "`period`")):
        for name, of in (("a", shape.measure if shape.kind == "volume" else "the numerator"), ("b", shape.base)):
            parts = [getattr(g, name)[p] for g in sides]
            got, want = sum(parts, ZERO), getattr(total, name)[p]
            if abs(got - want) > TOLERANCE * max(abs(want), sum((abs(x) for x in parts), ZERO)):
                return (f"the groups of {of} add up to {float(got):,.6g} in {when}, the whole is {float(want):,.6g}: a row is in several groups "
                        f"(a distinct count over a dimension of the rows, a dimension through a bridge) or the groups are cut otherwise than the whole")
        shown = total.value[p]
        a, b = total.a[p], total.b[p]
        if shown is not None and (shape.kind == "volume" or b != 0):
            want = a if shape.kind == "volume" else a / b
            if abs(Fraction(shown) - want) > TOLERANCE * max(abs(want), abs(Fraction(shown))):
                return f"{shape.measure} is {shown:,.6g} in {when}, its parts give {float(want):,.6g}"
    return None


def _row(s: Split, key: Any, g: Side, p: Parts) -> tuple[Any, ...]:
    parts = [float(x) for x in p.parts] if p.parts is not None else [None] * s.shape.factors
    return (*_keyed(s, key), *g.value, float(p.share[0]), float(p.share[1]), *parts, float(p.part))


def _keyed(s: Split, key: Any) -> tuple[Any, ...]:
    """A group's key columns: its value, or a pair's two."""
    return tuple(key) if len(s.dimensions) > 1 else (key,)


def _unsplit(s: Split, keys: tuple[Any, ...], sides: Sequence[Side], total: Side, notes: list[Note], why: str) -> Outcome:
    """The groups and their values, every share and part empty: the split cannot be made."""
    blank = (None,) * (s.shape.factors + 3 + len(s.intervals))
    rows = [(*_keyed(s, k), *g.value, *blank, False) for k, g in zip(keys, sides)] + [(*(None,) * len(s.dimensions), *total.value, *blank, True)]
    return Outcome(s.columns, tuple(rows), tuple(notes), keys, None, None, total.value, why, tuple(sides), total)


def _notes(s: Split, keys: Sequence[Any], sides: Sequence[Side], parts: Sequence[Parts], change: Fraction) -> list[Note]:
    """What the split says besides its rows: the periods and the parts; groups of one period; groups without a base;
    Simpson's paradox."""
    shape, (p0, p1) = s.shape, s.periods
    m, n, unit = shape.measure, *s.shift
    rate = f"each group's own {m}" if shape.kind == "ratio" else f"each group's {m} per {shape.base}"
    whose = {"model": f" (the model's volume of {m})", "call": "", None: ""}[shape.volume]
    volume = f"volume: {shape.base}{whose} of all moved; " if shape.kind == "volume" else ""
    out = [Note("SPLIT_COMPARED", f"mix_rate: {m} over {_span(p1)} (end) against {_span(p0)} (start), {abs(n)} {unit}{'s' if abs(n) != 1 else ''} "
                                  f"{'back' if n < 0 else 'later'}; {volume}mix: the groups' shares of {shape.base} moved, each counted against the "
                                  f"whole's rate; rate: {rate} moved; each part is its factor's change averaged over every order of the factors "
                                  f"(Kitagawa, Das Gupta: their Shapley value), and the parts add up to the change")]
    one = [k for k, g, p in zip(keys, sides, parts) if p.parts is not None and not p.both and any(g.b)]
    if one:
        out.append(Note("SPLIT_ONE_PERIOD", f"mix_rate: {len(one)} group(s) have {shape.base} in one period only ({_names(one)}): no rate in the other, "
                                            f"so their whole part is mix"))
    bare = [(k, p.part) for k, p in zip(keys, parts) if p.parts is None]
    if bare:
        held = sum((x for _, x in bare), ZERO)
        out.append(Note("SPLIT_NO_BASE", f"mix_rate: {len(bare)} group(s) have {m}'s numerator without {shape.base} in a period ({_names([k for k, _ in bare])}): "
                                         f"no share times rate, so their part ({float(held):,.6g} of the change) is in none of the parts of the totals row"))
    alike = [p.moved for p in parts if p.both and p.parts is not None]
    big_a = [sum((g.a[i] for g in sides), ZERO) for i in (0, 1)]
    big_b = [sum((g.b[i] for g in sides), ZERO) for i in (0, 1)]
    whole = big_a[1] / big_b[1] - big_a[0] / big_b[0]
    sign = (whole > 0) - (whole < 0)
    if len(alike) >= 2 and sign and all(x == -sign for x in alike):
        mix = sum((p.parts[shape.factors - 2] for p in parts if p.parts is not None), ZERO)
        rates = sum((p.parts[shape.factors - 1] for p in parts if p.parts is not None), ZERO)
        what = m if shape.kind == "ratio" else f"{m} per {shape.base}"
        out.append(Note("SPLIT_SIMPSON", f"mix_rate: every group's {what} {'rose' if sign < 0 else 'fell'} ({len(alike)} groups), yet the whole's "
                                         f"{'fell' if sign < 0 else 'rose'}: the mix ({float(mix):,.6g}) outweighs the rates ({float(rates):,.6g}); "
                                         f"{shape.base} moved towards the groups with a {'lower' if sign < 0 else 'higher'} {what} (Simpson's paradox)"))
    return out


def _span(p: tuple[dt.date, dt.date]) -> str:
    return f"{p[0].isoformat()} to {p[1].isoformat()}"


def _names(keys: Sequence[Any], most: int = 5) -> str:
    shown = ", ".join(_shown(k) for k in keys[:most])
    return shown + (f" and {len(keys) - most} more" if len(keys) > most else "")


def _shown(key: Any) -> str:
    """A group's key as text: a pair's values in parentheses, the empty value as (empty)."""
    if isinstance(key, tuple):
        return "(" + ", ".join(_shown(k) for k in key) + ")"
    return "(empty)" if key is None else str(key)
