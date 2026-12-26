"""The intervals of an approximate answer (`approximate`, docs/design/sketches.md).

A sketch's error is known: a distinct count is within a part of itself, a quantile between the values at two near
ranks. A measure is written again with each sketch it reads at either end of its error, the
others at their values; how far it moves is that sketch's part of the interval, and the parts are added up. Added, not
squared and added: the sketches of one statement hash the values alike, so their errors may go together."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from sqlglot import exp

from .. import sqltree as t
from ..calc_words import _calc
from ..dialect import DuckDB
from ..formula import parse_reference
from ..model import Model
from ..notes import Note
from ..request import Query, is_flag
from ..resolve import GUARDED, Inst, Resolver, _show
from ..sketches import KINDS, UNCUT, Approximate, End, approximate_note, end_name, quantile_at, refuse_unknown, with_ends, with_whole_counts
from .core import _Core
from .samples import base_kind

Moves = tuple[Inst, tuple[Inst, Inst] | None]     # an instance and those at its low and its high end; None: a distinct count, by its own error


@dataclass(frozen=True, slots=True)
class Range:
    """What a measure's interval is made of: the sketches it reads (none: exact), or why it has no interval."""
    sources: tuple[Moves, ...] = ()
    why: str | None = None


class _Sketches(_Core):
    """How far the sketches a measure reads may move it."""

    def approximated(self, i: Inst) -> tuple[set[Approximate], set[Approximate]]:
        """The kinds of sketches an instance is read by: its own, and those of the values a nested measure aggregates."""
        x = self.m.measures[i.measure]
        inner: set[Approximate] = set()
        if x.nested:
            r = Resolver(self.m, self.q.guards, self.q.period)
            r.ref(str(x.of))
            for under in r.insts:
                inner = inner.union(*self.approximated(under))
        own = _kinds(i.per[1] if i.per else str(x.agg))
        if i.per is not None and not x.nested:
            inner |= _kinds(str(x.agg))
        return own & set(self.q.approximate), inner & set(self.q.approximate)

    def _range(self, insts: list[Inst]) -> Range:
        found: list[Moves] = []
        for i in insts:
            kinds, inner = self.approximated(i)
            if inner:
                return Range(why="a nested measure over values that are approximate themselves")
            if i.anchor is not None and kinds:
                return Range(why="a measure of another anchor")
            if "counts" in kinds and self.d.approximates:
                if self.d.sketches.count_error is None:
                    return Range(why=f"{self.d.name} states no error of its approximate distinct count")
                found.append((i, None))
            if "quantiles" in kinds:
                if self.d.sketches.rank_error(0.5) is None:
                    return Range(why=f"{self.d.name} states no error of its quantile sketch")
                found.append((i, (self._quantile_end(i, "low"), self._quantile_end(i, "high"))))
        return Range(tuple(found))

    def _quantile_end(self, i: Inst, end: End) -> Inst:
        """The quantile's instance at an end of its rank error."""
        measure = end_name(i.measure, end)
        if i.per is None:
            return replace(i, measure=measure)
        name = end_name(i.per[0], end)
        return replace(i, measure=i.measure if i.per[0] != i.measure else name, per=(name, str(self.m.measures[name].agg), i.per[2]))

    def sketch_ranges(self, exprs: list[tuple[str, exp.Expr]], insts: dict[Inst, str]) -> dict[str, Range]:
        """The requested measures' ranges (no request to approximate, or one with the entities' own intervals: none).
        The instances at the ends (ends()) are to be read beside the measures'."""
        if not self.q.approximate or not self.q.ranges or self.q.intervals is not None or self.q.sample is not None:
            return {}
        names = {a: i for i, a in insts.items()}
        out: dict[str, Range] = {}
        for n, e in exprs:
            if n not in self.q.measures:
                continue
            read = list(dict.fromkeys(names[c.name] for c in _values(e) if c.name in names))
            got = self._range(read)
            if got.sources and any(_calc(node) is not None for node in e.walk()):
                got = Range(why="it is calculated over the answer's rows")
            ref = parse_reference(n, frozenset(self.m.measures))
            if got.sources and ref is not None and is_flag(self.m, ref.name):
                got = Range(why="it is true or false")
            out[n] = got
        return out

    @staticmethod
    def ends(ranges: dict[str, Range]) -> list[Inst]:
        return list(dict.fromkeys(i for r in ranges.values() for _, pair in r.sources if pair for i in pair))

    def sketch_columns_t(self, exprs: dict[str, exp.Expr], ranges: dict[str, Range], insts: dict[Inst, str], as_sql: Callable[[str, exp.Expr], exp.Expr]) -> list[exp.Alias]:
        """The columns <measure>__low and <measure>__high: a measure no sketch moves, its value twice; one without a
        range, empty."""
        out: list[exp.Alias] = []
        for n in self.q.measures:
            r, e = ranges[n], exprs[n]
            low = high = self.d.empty_t()
            if not r.sources and r.why is None:
                low = as_sql(n, e)
                high = t.fresh(low)
            elif r.sources:
                value = t.paren(as_sql(n, e))
                spans: list[list[exp.Expr]] = [[t.paren(as_sql(n, _moved(e, {insts[i]: self._end_t(insts, i, pair, k)}))) for k in (0, 1)]
                                                 for i, pair in r.sources]
                # an end is empty in a group too small to judge, and so is the interval (least passes over a NULL in some databases)
                known = t.and_(*(t.not_(t.is_null(t.fresh(x))) for ends in spans for x in ends))
                low, high = (t.case([(t.fresh(known), self._reach(value, spans, fn))], self.d.empty_t()) for fn in ("least", "greatest"))
            out += [t.alias(x, f"{n}{end}") for x, end in ((low, "__low"), (high, "__high"))]
        return out

    @staticmethod
    def _reach(value: exp.Expr, spans: list[list[exp.Expr]], fn: str) -> exp.Expr:
        """One sketch: the furthest of the value and it at both ends; several: the value and how far each moves it."""
        far = [t.func(fn, t.fresh(value), *map(t.fresh, ends)) for ends in spans]
        if len(far) == 1:
            return far[0]
        out = t.fresh(value)
        for x in far:
            out = t.plus(out, t.paren(t.minus(x, t.fresh(value))))
        return out

    def _end_t(self, insts: dict[Inst, str], i: Inst, pair: tuple[Inst, Inst] | None, k: int) -> exp.Expr:
        if pair is not None:
            return t.col(insts[pair[k]])
        return self.count_end_t(t.col(insts[i]), "low" if k == 0 else "high")

    def count_end_t(self, v: exp.Expr, end: End) -> exp.Expr:
        """The smallest or the largest number of distinct values a sketch would count as v."""
        s = self.d.sketches
        assert s.count_error is not None
        out = t.div(t.cast(t.fresh(v), "DOUBLE"), t.lit(round(1 + (s.count_error if end == "low" else -s.count_error), 6)))
        if s.count_exact_to:
            return t.case([(t.compare(t.fresh(v), "<=", t.lit(s.count_exact_to)), t.cast(t.fresh(v), "DOUBLE"))], out)
        return t.paren(out)

    def sketches_of(self, i: Inst) -> tuple[Approximate, ...]:
        """What of an instance is read from a sketch. On a sample, only the distinct counts read in full beside it: a
        sketch of the sampled entities would add an error the sampling interval does not hold."""
        return () if self.q.sample is not None and not i.measure.endswith(UNCUT) else self.q.approximate


def prepared_sketches(model: Model, q: Query, d: DuckDB) -> tuple[Model, Query]:
    """The model and the request a statement with sketches is built from: beside a sample, the distinct counts it cannot
    estimate on facts of their own, read in full; without one, the quantiles at the ends of their rank errors."""
    if not q.approximate:
        return model, q
    refuse_unknown(q.approximate, d)
    if q.sample is not None:
        unknown = [n for n, x in model.measures.items() if x.base and x.agg == "count_distinct" and not x.funnel and base_kind(model, x) == "none"]
        return with_whole_counts(model, unknown), q
    return (with_ends(model, d) if "quantiles" in q.approximate and q.intervals is None and q.ranges else model), q


def whole_counts(model: Model, insts: dict[Inst, str]) -> None:
    """The distinct counts read in full beside a sample in place of the sample's, in the same columns: those the sample
    cannot estimate, whose rows nothing of the sample cuts (a trim's threshold is of the sampled entities)."""
    for i in [i for i in insts if i.measure + UNCUT in model.measures and not (i.trim or i.per or i.anchor or i.like or i.raw)]:
        insts[replace(i, measure=i.measure + UNCUT)] = insts.pop(i)


def approximate_words(model: Model, q: Query, tables: dict[str, str], d: DuckDB) -> Note | None:
    """The answer's note on what its sketches read (approximate_note), `model` and `q` as prepared_sketches made them."""
    r = Resolver(model, q.guards, q.period)     # shift(n, period) reads the period
    exprs = [(n, r.ref(n)) for n in dict.fromkeys([*q.measures, *(m for m, _ in q.having)])]
    if q.sample is not None:
        whole_counts(model, r.insts)
    b = _Sketches(model, q, tables, d)
    found: dict[Approximate, list[str]] = {k: [] for k in KINDS}
    for i in r.insts:
        for k in set[Approximate]().union(*b.approximated(i)):
            if k in b.sketches_of(i) and _show(i) not in found[k]:
                found[k].append(_show(i))
    ranges = b.sketch_ranges(exprs, r.insts)
    return approximate_note(q.approximate, found, [(n, g.why) for n, g in ranges.items() if g.why is not None], d, q.intervals is not None, q.sample is not None, q.ranges)


def _kinds(agg: str) -> set[Approximate]:
    """The sketch an aggregate has."""
    return {"counts"} if agg == "count_distinct" else {"quantiles"} if quantile_at(agg) is not None else set()


def _values(e: exp.Expr) -> list[exp.Column]:
    """The columns a measure's value is computed from: not those its guards read, which say only whether it is shown."""
    hidden = {id(c) for node in e.find_all(exp.Case) if node.meta.get(GUARDED) for c in node.args["ifs"][0].this.find_all(exp.Column)}
    return [c for c in e.find_all(exp.Column) if not c.table and id(c) not in hidden]


def _moved(e: exp.Expr, to: dict[str, exp.Expr]) -> exp.Expr:
    """The expression with the values of some of its columns at an end of their error."""
    out = exp.Paren(this=e.copy())
    for c in _values(out):
        if (end := to.get(c.name)) is not None:
            c.replace(end.copy())
    return t.piece(out.this)
