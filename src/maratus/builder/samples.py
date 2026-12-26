"""Sampling by entity (`sample` in a request): which entities are read, what is scaled back, the intervals (docs/design/sampling.md).

An entity is in the sample when the first eight hex digits of the md5 of its key (as text) fall below the fraction of
their range: the same entities on every database, and every row of an entity in it. A sum or a count over the sample,
divided by the fraction, estimates the whole (the Horvitz-Thompson estimator of a Bernoulli sample of entities); its
variance comes from the entities' own totals in the cell (cluster sampling), not from the rows."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Literal, assert_never

from sqlglot import exp

from .. import sqltree as t
from ..formula import parse_formula, parse_reference
from ..model import ENTITY, Fact, Measure, Model, SampleKey
from ..model.durations import COVERED, per_entity
from ..model.samples import why_live
from ..request import FRACTION, HIGH, LOW, TABLE_NAME, RollupUse
from ..resolve import GUARDED, Inst, Moment
from ..sketches import UNCUT
from ..sqltree import Piece
from .core import _Core
from .sql import Source

SampleKind = Literal["whole", "scaled", "estimate", "none"]
# whole: read in full (a fact without an entity), exact; scaled: a sum or a count over entities, divided by the fraction;
# estimate: an average, a ratio, a quantile, a minimum read from the sample as it is; none: cannot be estimated from a
# sample of entities (a distinct count of other values than the entity), empty
WHALES = "__whales"      # the CTE of the keys of the entities kept whole (__k), in the answer's statement (sampling.py)
NEED = "__need"          # the CTE of the fraction an error target needs (one row: sampling.py), and its columns:
Chosen = Literal["__f", "__t", "__s", "__w", "__v"]      # the fraction f, its last hash, 1 / f, 1 / f^2, (1 - f) / f^2
RANGE = 16 ** 8          # the hash: the first 8 hex digits of the md5 of the entity's key
STRATA = "strata"        # meta of a CASE that adds up an instance's two strata (strata.py): the column of the sampled one
SHOWN_ON = "shown_on"    # meta of a CASE that shows a measure on the rows of known calendar keys only (calcs.shown_on)
Z95 = 1.959963984540054  # the standard normal's 97.5 % quantile: a two-sided 95 % interval
FEW_ENTITIES = 30        # a cell with fewer sampled entities behind a measure is flagged (is_few_sampled) ...
COCHRAN = 25             # ... and one with fewer than COCHRAN * g1^2 of them, g1 the skewness of their totals (Cochran 2.15)
MOMENTS: tuple[Moment, ...] = (0, 1, 2, 3)
FLAT = 10 ** 9           # totals whose variance is below 1 / FLAT of their mean square are equal: no skewness (float noise)


def threshold(fraction: float) -> str | None:
    """The hash an entity's must be below to be in the sample, as 8 hex digits (compared as text); None: every entity of
    the entity table (the fraction rounds to the whole range)."""
    n = round(fraction * RANGE)
    return None if n >= RANGE else f"{n:08x}"


def scale_of(fraction: float) -> float:
    """What a sum or a count over the sample is multiplied by: one over the fraction."""
    return 1 / fraction


def square_scale_of(fraction: float) -> float:
    """What the sum of the entities' squared totals is multiplied by to give the estimate's variance, (1 - f) / f^2."""
    return (1 - fraction) / fraction ** 2


def chosen_t(column: Chosen) -> exp.Expr:
    """A number of the fraction an error target chose, read from its CTE where a fraction asked for is a literal."""
    return t.scalar(t.select([t.col(column, quoted=False)], t.table(NEED)))


def _is_entity(fact: Fact, expr: str | None) -> bool:
    """Whether a value is the fact's entity column (`customer_id`, `orders.customer_id`)."""
    if expr is None or fact.entity is None:
        return False
    return expr.strip().replace('"', "").rsplit(".", 1)[-1] == fact.entity


def base_kind(model: Model, x: Measure) -> SampleKind:
    """How a base measure is read from a sample: whole (its fact has no entity), scaled (a sum, a count, a distinct count
    of the entity, a funnel's step per entity), an estimate (an average, a quantile, a minimum: not scaled), or none (a
    distinct count of other values, a funnel's step per another key: they do not grow with the entities)."""
    fact = model.facts[str(x.fact)]
    if not fact.entity or fact.uncut:
        return "whole"
    if _per_key(model, x) and x.agg == "count":
        return "none"
    if x.agg in ("sum", "count"):
        return "scaled"
    if x.agg == "count_distinct":
        return "scaled" if _is_entity(fact, x.expr) or x.one_entity_per_value else "none"
    if x.merge_overlaps is not None and not per_entity(model, x):      # the rows of other entities may cover the same time
        return "none"
    return "scaled" if x.agg == COVERED else "estimate"


def _per_key(model: Model, x: Measure) -> bool:
    """Whether a measure is a funnel's per another key than the entity."""
    return x.funnel is not None and model.funnels[x.funnel[0]].per != ENTITY


def _bases(model: Model, ref: str, seen: frozenset[str] = frozenset()) -> list[Measure]:
    """The base measures a reference reads (through formulas and nested measures)."""
    r = parse_reference(ref, frozenset(model.measures))
    if r is None or r.name in seen:
        return []
    x = model.measures[r.name]
    if x.base:
        return [x]
    if x.nested:
        return _bases(model, str(x.of), seen | {r.name})
    refs = parse_formula(str(x.expr), frozenset(model.measures)).refs
    return [b for f in refs for b in _bases(model, "@".join([f.name, *f.mods]), seen | {r.name})]


def nested_kind(agg: str, per: str, of: SampleKind) -> SampleKind:
    """A nested measure `agg` over the values of `of` per entity (or per groups within one) or per a dimension. Per entity,
    each sampled entity's value is whole: a sum or a count of them is scaled, an average or a quantile is an estimate. Per
    a dimension, each value's own value of a scaled measure is scaled, and so is any aggregate of them but a count; of an
    estimate, it is an estimate; a count of the values is none."""
    if of == "whole":
        return "whole"
    if per == ENTITY:
        return "scaled" if agg in ("sum", "count") else "none" if agg == "count_distinct" else "estimate"
    if agg in ("count", "count_distinct") or of == "none":
        return "none"
    return of


def scaled_inside(model: Model, i: Inst, whole: bool = False) -> bool:
    """Whether the inner statement of a nested measure over a formula per a dimension (not the entity) reads the sample
    as an answer does, its values scaled: each group's value is the formula over the estimates of its measures, so that
    a sum is scaled and a ratio is not, whichever the formula is; the nested aggregate then takes them as they are.
    With entities kept `whole`, one over a base measure too: a group's rows weigh differently, so that no one factor
    scales its values."""
    x = model.measures[i.measure]
    if not x.nested or i.anchor is not None or ENTITY in x.pers:
        return False
    r = parse_reference(str(x.of), frozenset(model.measures))
    return whole or r is None or not model.measures[r.name].base


def sample_kind(model: Model, i: Inst, whole: bool = False) -> SampleKind:
    """How an instance is read from a sample of entities (see SampleKind). With entities kept `whole` rows weigh
    differently: of the estimates, an average (strata.py), a minimum and a maximum are read, a quantile or a standard
    deviation is none; of the nested measures per a dimension, a sum of its groups, or one whose inner statement
    reads the strata (scaled_inside)."""
    x = model.measures[i.measure]
    kind = _sample_kind(model, i, x)
    if not whole or kind in ("whole", "none"):
        return kind
    if x.nested and scaled_inside(model, i, True):
        return "none" if x.agg in ("count", "count_distinct") or not weighable(model, str(x.of)) else "estimate"
    if i.per and i.per[2] != ENTITY:
        return "scaled" if i.per[1] == "sum" and kind == "scaled" else "none"
    if _per_key(model, x) and x.agg == "avg":        # the times of a funnel per another key: a key's rows may be of both strata
        return "none"
    return kind if kind == "scaled" or (i.per[1] if i.per else str(x.agg)) in ("avg", "min", "max") else "none"


def weighable(model: Model, ref: str) -> bool:
    """Whether a group's value of a measure can be read from rows that weigh differently (entities kept `whole`), by the
    rules of sample_kind() at every level under it: no quantile and no standard deviation of rows or entities, no count of groups."""
    if {base_kind(model, b) for b in _bases(model, ref)} <= {"whole"}:
        return True
    r = parse_reference(ref, frozenset(model.measures))
    assert r is not None, ref
    x = model.measures[r.name]
    weighed = ("sum", "count", "avg", "min", "max")
    if x.base:
        return base_kind(model, x) == "scaled" or (str(x.agg) in weighed and not _per_key(model, x))
    if not x.nested:
        return all(weighable(model, f.name) for f in parse_formula(str(x.expr), frozenset(model.measures)).refs)
    if ENTITY in x.pers:           # an entity's own value is whole
        return str(x.agg) in weighed
    return str(x.agg) not in ("count", "count_distinct") and weighable(model, str(x.of))


def _sample_kind(model: Model, i: Inst, x: Measure) -> SampleKind:
    if not x.nested:
        # nested over a base measure: the base's instance with (nested measure, agg, per)
        return nested_kind(i.per[1], i.per[2], base_kind(model, x)) if i.per else base_kind(model, x)
    # nested over a formula or per a calendar grain: an instance of the nested measure itself
    per = ENTITY if ENTITY in x.pers else "dimension"     # per entity and a day: groups within an entity, whole too
    r = parse_reference(str(x.of), frozenset(model.measures))
    if r is not None and model.measures[r.name].base:     # per a calendar grain, or several keys
        return nested_kind(str(x.agg), per, base_kind(model, model.measures[r.name]))
    kinds = {base_kind(model, b) for b in _bases(model, str(x.of))}
    if kinds <= {"whole"}:
        return "whole"
    if per == ENTITY:          # a formula per entity: each entity's value is whole
        return nested_kind(str(x.agg), ENTITY, "scaled")
    # per a dimension: its groups' values are estimates already (scaled_inside), taken as they are; a count of the groups,
    # or a formula over a measure the sample cannot estimate, cannot be estimated
    return "none" if "none" in kinds or x.agg in ("count", "count_distinct") else "estimate"


def has_interval(model: Model, i: Inst) -> bool:
    """Whether the instance's interval is computed in the statement: a scaled base measure read from the rows of its fact
    (not a window over dates, a state, a funnel's step, a nested measure or one of another anchor)."""
    x = model.measures[i.measure]
    return (sample_kind(model, i) == "scaled" and not i.per and not x.nested and i.anchor is None and i.window is None
            and not x.funnel and x.on in (None, "started", "ended"))


def single(e: exp.Expr, insts: dict[Inst, str]) -> Inst | None:
    """The instance a measure's expression is, when it is one column (a base measure in its context), else None. A column
    shown on the rows of known calendar keys only (a window or a shift empty after `as_of`, marked SHOWN_ON), or where
    its guard holds (GUARDED), is still that instance: its interval is empty where the value is. Of an instance split in
    strata, the sampled one: the variance is that stratum's, the entities kept whole add none."""
    while True:
        if isinstance(e, exp.Paren):
            e = e.this
        elif isinstance(e, exp.Case) and (e.meta.get(SHOWN_ON) or e.meta.get(GUARDED)):
            e = e.args["ifs"][0].args["true"]
        elif isinstance(e, exp.Case) and (rest := e.meta.get(STRATA)):
            return next((i for i, a in insts.items() if a == rest), None)
        else:
            break
    if not isinstance(e, exp.Column) or e.table:
        return None
    return next((i for i, a in insts.items() if a == e.name), None)


class _Samples(_Core):
    """Sampling by entity: the cut of a fact's rows, the scale of a measure, its value per entity for the interval."""

    def sample_key(self) -> SampleKey | None:
        """The hash the sample is drawn by when it is a table's own (ClickHouse's SAMPLE BY, `sample_by` of a fact); None:
        the md5 of the key, the same sample on every database."""
        return next((f.sample_by for f in self.m.facts.values() if f.sample_by), None) if self.d.samples_by_key else None

    def drawn_t(self, key: Piece) -> exp.Expr | None:
        """The condition that keeps the keys of the sample, on a row of the entity table; None: every one."""
        assert self.q.sample is not None and self.m.entity is not None
        cut, ent, own = threshold(self.q.sample), self.m.entity, self.sample_key()
        hashed = t.func(own.function, key) if own is not None else t.col(ent.hash, ent.table, quoted=False) if ent.hash else self.d.hash8_t(key)
        if self.q.sampling.error is not None:       # the last hash in the sample of the fraction chosen in the statement
            return t.compare(hashed, "<=", chosen_t("__t"))
        if cut is None:
            return None
        return t.compare(hashed, "<", t.lit(cut if own is None else int(cut, 16) << (own.bits - 32)))

    def fact_rel_t(self, f: Fact, as_: str) -> exp.Expr:
        """What a fact's rows are read from, as FROM reads it: its table, or under `sample` a stored sample's table that
        holds them (sampling.py); on ClickHouse the table's own sample where it has a sampling key, which reads those
        granules only (the rows are cut by the same hash after it; not with entities kept whole, whose rows are outside it)."""
        if f.uncut:
            return self.rel_t(f.table, as_)
        own = f.of or f.name
        for s in self.q.sampling.stored:
            if s.fact == own:
                self.used.append(RollupUse(f"the sampled rows of {own}", s.table, "read" if s.relation else "not_built" if s.why == "not built" else "stale", s.why))
                if s.relation:
                    return t.relation(f"{s.relation} AS {as_}")
        x = self.m.repeats.get(f.table)
        rel = self.read(f.table) if x is None or not x.entity else self.one_rel(f.table)
        cut = None if self.q.sample is None or self.q.sampling.whole is not None or self.q.sampling.error is not None else threshold(self.q.sample)
        if cut is None or f.sample_by is None or why_live(f) or not self.d.samples_by_key or not TABLE_NAME.fullmatch(rel):
            return t.relation(f"{rel} AS {as_}")
        rows = t.relation(f"{rel} AS __r TABLESAMPLE ({int(cut, 16)} ROWS)")      # rows of 2^32: dialect_clickhouse_math.table_sample
        return t.subquery(t.select([t.star("__r")], rows), as_)

    def sample_cut_t(self, f: Fact, entity: Piece) -> exp.Expr | None:
        """SQL: the fact's row is of an entity in the sample (its entity column `entity` among the sampled keys of the
        entity table); None when the request reads every row of the fact (no sample, a fact without an entity). At
        `sample: 1` every key of the entity table, no hash: a row without an entity is out, as at any fraction."""
        ent = self.m.entity
        if self.q.sample is None or not f.entity or f.uncut or ent is None:
            return None

        def key() -> exp.Column:
            return t.col(ent.key, ent.table, quoted=False)

        def whales(x: Piece) -> exp.Expr:
            return t.in_query(x, t.select([t.col("__k", quoted=False)], t.table(WHALES)))
        stratum = self.q.sampling.stratum
        if any(s.fact == (f.of or f.name) and s.relation and s.exact for s in self.q.sampling.stored):      # the stored sample's rows as they are
            return None if stratum is None else whales(entity) if stratum == "big" else t.not_(whales(entity))
        where = self.drawn_t(key())
        if where is not None and self.q.sampling.whole is not None:
            big = whales(key())
            match stratum:
                case None:
                    where = t.or_(where, big)
                case "big":
                    where = big
                case "rest":
                    where = t.and_(where, t.not_(big))
                case _ as never:
                    assert_never(never)
        keys = t.select([t.alias(key(), "__k", quoted=False)], self.rel_t(ent.table, ent.table), where=where)
        return t.in_query(entity, t.select([t.col("__k", quoted=False)], self.lookup_t(keys, "__s")))

    def kind(self, i: Inst) -> SampleKind:
        return "whole" if self.q.sample is None else sample_kind(self.m, i, self.q.sampling.whole is not None)

    def scaled_inside(self, i: Inst) -> bool:
        """Whether a nested instance's inner statement reads the sample as an answer does (scaled_inside())."""
        return self.q.sample is not None and not i.raw and scaled_inside(self.m, i, self.q.sampling.whole is not None)

    def scale(self, i: Inst) -> float | None:
        """What the instance's value is multiplied by in the answer: one over the fraction for a scaled one, (1 - f) / f^2
        for a square (its variance); None for any other."""
        f = self.q.sample
        if f is None or i.raw or i.moment is not None or i.stratum == "big":
            return None
        if i.square:
            return square_scale_of(f)
        match self.kind(i):
            case "scaled":
                return scale_of(f)
            case "whole" | "estimate" | "none":
                return None
            case _:
                assert_never(self.kind(i))

    def scale_t(self, i: Inst) -> exp.Expr | None:
        """scale() in the statement: a literal, or a number of the fraction an error target chose."""
        s = self.scale(i)
        if s is None or self.q.sampling.error is None:
            return None if s is None else t.lit(s)
        return chosen_t("__v" if i.square else "__s")

    def over_t(self, power: Literal[1, 2]) -> exp.Expr:
        """One over the fraction to a power: what an entity's total (a product of two) weighs in an estimate."""
        assert self.q.sample is not None
        return t.lit(1 / self.q.sample ** power) if self.q.sampling.error is None else chosen_t("__s" if power == 1 else "__w")

    def unless_whole_t(self, held: exp.Expr) -> exp.Expr:
        """is_few_sampled's condition, that a cell has enough sampled entities; an error target may have read every one."""
        return held if self.q.sampling.error is None else t.paren(t.or_(t.compare(chosen_t("__f"), "=", t.lit(1)), t.paren(held)))

    def fraction_columns_t(self) -> list[exp.Alias]:
        """The column sample_fraction of an answer with an error target: the fraction the statement chose and read."""
        return [] if self.q.sampling.error is None else [t.alias(chosen_t("__f"), FRACTION)]

    def unknowable(self, i: Inst) -> bool:
        """Whether the instance cannot be estimated from the sample: it is empty, with a note."""
        return not i.raw and self.kind(i) == "none"

    def guards_on_sample(self, e: exp.Expr, insts: dict[Inst, str], alias: Callable[[Inst], str]) -> exp.Expr:
        """A measure's expression whose guards read the sample as it is: each instance in a guard's condition replaced by
        its raw copy, neither scaled nor emptied. A guard asks whether enough rows stand behind a value (`buyers >= 20`):
        under a sample, the rows behind it are the sample's, not the estimate's (11 sampled buyers estimate 22)."""
        if self.q.sample is None:
            return e
        names = {a: i for i, a in insts.items()}

        def raw(node: exp.Expr) -> exp.Expr:       # an estimate or a whole value is the sample's as it is already
            if (isinstance(node, exp.Column) and not node.table and (i := names.get(node.name)) is not None and not i.raw
                    and self.kind(i) in ("scaled", "none")):
                return exp.column(exp.to_identifier(alias(replace(i, raw=True)), quoted=True))
            return node

        def visit(node: exp.Expr) -> exp.Expr:     # the guards inside the value (of a formula's measures) are visited after
            if isinstance(node, exp.Case) and node.meta.get(GUARDED):
                cond = node.args["ifs"][0]
                cond.set("this", cond.this.transform(raw))
            return node
        return e.copy().transform(visit, copy=False)

    def squares(self, exprs: list[tuple[str, exp.Expr]], insts: dict[Inst, str]) -> dict[str, Inst]:
        """The requested measures with an interval: measure -> its square instance (added to `insts` by the caller)."""
        if self.q.sample is None or not self.q.ranges:
            return {}
        out = {}
        for name, e in exprs:
            if name in self.q.measures and (i := single(e, insts)) is not None and has_interval(self.m, i):
                out[name] = replace(i, square=True)
        return out

    def moments(self, squares: dict[str, Inst]) -> dict[str, tuple[Inst, ...]]:
        """The measures whose cells are judged for the flag is_few_sampled (those with an interval) -> the instances of the
        moments of their entities' totals in a cell, powers 0 to 3 (added to `insts` by the caller). None at a fraction
        that reads every entity: the answer is exact there."""
        if self.q.sample is None or threshold(self.q.sample) is None:
            return {}
        return {n: tuple(replace(sq, square=False, moment=k) for k in MOMENTS) for n, sq in squares.items()}

    def few_t(self, squares: dict[str, Inst], moments: dict[str, tuple[Inst, ...]], insts: dict[Inst, str]) -> tuple[exp.Expr, bool] | None:
        """SQL of the column is_few_sampled, and whether it reads every row of the answer (windows over them: `having`
        must keep rows after it): true where one of the measures with an interval has too few sampled entities in its
        cell for it (enough()), false where every one has enough (and at a fraction that reads every entity), empty where
        no measure has the sample's interval; None without a sample."""
        if self.q.sample is None:
            return None
        if not squares:
            return t.cast(t.lit(None), "BOOLEAN"), False
        if not moments:
            return t.lit(False), False
        held = [_few_held(ms, insts) for ms in moments.values()]
        return t.cast(t.compare(t.case([(self.unless_whole_t(t.and_(*held)), t.lit(0))], t.lit(1)), "=", t.lit(1)), "BOOLEAN"), True

    def intervals_t(self, exprs: dict[str, exp.Expr], squares: dict[str, Inst], insts: dict[Inst, str],
                    as_sql: Callable[[str, exp.Expr], exp.Expr]) -> list[exp.Alias]:
        """The columns of the requested measures' 95 % intervals, low and high after each: the estimate minus and plus Z95
        times the square root of its variance; a measure read in full, its value twice; any other, empty."""
        if self.q.sample is None:
            return []
        out: list[exp.Alias] = []
        for n in self.q.measures:
            e = exprs[n]
            low = high = self.d.empty_t()
            if n in squares:
                est = t.paren(as_sql(n, e))
                variance: exp.Expr = t.col(insts[squares[n]])
                if squares[n].stratum:         # the sampled others' rows hold no value: the entities kept whole are the estimate
                    variance = t.func("coalesce", variance, t.lit(0))
                sd = t.func("sqrt", variance)
                low = t.minus(t.fresh(est), t.times(t.lit(Z95), sd))
                high = t.plus(t.fresh(est), t.times(t.lit(Z95), t.fresh(sd)))
            elif (i := single(e, insts)) is not None and i.measure.endswith(UNCUT) and self.d.approximates:      # `approximate` reads it in full
                if self.d.sketches.count_error is not None:
                    low, high = (self.count_end_t(t.paren(as_sql(n, e)), end) for end in ("low", "high"))
            elif i is not None and self.kind(i) == "whole":
                low = as_sql(n, e)
                high = t.fresh(low)
            out += [t.alias(t.fresh(low), f"{n}{LOW}"), t.alias(t.fresh(high), f"{n}{HIGH}")]
        return out

    def entity_totals_t(self, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str],
                        aggs: dict[Inst, exp.Expr]) -> tuple[Source, list[exp.Alias], exp.Expr]:
        """A part of scaled instances whose interval is computed: its rows summed up per key and entity first (each
        instance's `aggs`, its aggregate), then (subquery, aggregates, rows) per key: the sum of those values, for a
        square the sum of their squares, for a moment its sum of powers (moment()), and the number of rows behind them."""
        keys = [t.col(k, "r", quoted=False) for k in own]
        # a square (a moment) reads the entity's total of its instance, computed once when that instance is in the part too
        of = {i: plain if (i.square or i.moment is not None) and (plain := replace(i, square=False, moment=None)) in members else i for i in members}
        inner = [*(t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in own),
                 t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False),
                 *(t.alias(aggs[i], f"v{insts[i]}") for i in members if of[i] == i),
                 t.alias(t.agg("count"), "__n", quoted=False)]
        rows = t.subquery(src.select(inner, group_by=[*keys, t.col("__entity", "r", quoted=False)]), "r")

        def outer(i: Inst) -> exp.Expr:
            def v() -> exp.Expr:
                return t.col(f"v{insts[of[i]]}", "r")
            if i.moment is not None:
                return moment_t(v(), i.moment)
            return t.agg("sum", t.times(t.cast(v(), "DOUBLE"), t.cast(v(), "DOUBLE"))) if i.square else t.agg("sum", v())
        return Source(rows), [t.alias(outer(i), insts[i]) for i in members], t.agg("sum", t.col("__n", "r", quoted=False))

def _few_held(ms: tuple[Inst, ...], insts: dict[Inst, str]) -> exp.Expr:
    """The flag's condition of one measure (enough() over the moments of its linearised value)."""
    def col(pos: int) -> exp.Expr:
        return t.col(insts[ms[pos]])

    def nullif_n() -> exp.Expr:
        return t.func("nullif", col(0), t.lit(0))

    def first() -> exp.Expr:
        return t.minus(col(2), t.div(t.times(col(1), col(1)), nullif_n()))

    def second() -> exp.Expr:
        m = [nullif_n(), nullif_n()]
        sub = t.minus(col(3), t.div(t.times(t.times(t.lit(3), col(1)), col(2)), t.fresh(m[0])))
        add = t.div(t.times(t.times(t.times(t.lit(2), col(1)), col(1)), col(1)), t.paren(t.times(t.fresh(m[1]), t.fresh(m[1]))))
        return t.plus(sub, add)

    pooled = [t.window(t.agg("sum", first())), t.window(t.agg("sum", second())),
              t.window(t.agg("sum", col(0))), t.window(t.agg("sum", col(2)))]
    return t.paren(enough_t(col(0), *pooled))


def moment_t(v: Piece, k: Moment) -> exp.Expr:
    """SQL, an aggregate over the entities' totals `v` in a cell, as a DOUBLE: the number of those other than 0 (k = 0:
    an entity without rows in the cell adds nothing to the estimate), or the sum of their k-th powers."""
    def doubled() -> exp.Expr:
        return t.cast(t.fresh(v), "DOUBLE")
    match k:
        case 0:
            return t.cast(t.agg("sum", t.case([(t.compare(t.piece(v), "<>", t.lit(0)), t.lit(1))], t.lit(0))), "DOUBLE")
        case 1 | 2 | 3:
            arg = doubled()
            for _ in range(k - 1):
                arg = t.times(arg, doubled())
            return t.agg("sum", arg)
        case _:
            assert_never(k)


def enough_t(n: Piece, p2: Piece, p3: Piece, big: Piece, squares: Piece) -> exp.Expr:
    """SQL, a condition: a cell whose entities' totals (n of them other than 0, a DOUBLE, empty without rows) are enough
    for the normal interval of its total. Enough: at least FEW_ENTITIES entities, and at least COCHRAN * g1^2
    (Cochran, Sampling Techniques, 1977, 2.15), g1 the skewness of the entities' totals, m3 / m2^(3/2), its moments
    about each cell's mean pooled over the answer's rows: p2 and p3 the sums over the rows of n m2 and n m3 of each cell,
    `big` the sum of n, `squares` of the totals' squares. So n >= 25 g1^2 is n p2^3 >= 25 big p3^2, no division.
    Pooled, not the cell's own: a cell's sample misses the rare large totals that make the skewness (a whale), and its
    own g1 is small exactly where its interval fails (bench/sample_cells.py: 44 % held where the cell's own g1 said
    enough, 94 % where the pooled one did). Totals of one value have no skewness: p2 below 1 / FLAT of `squares` is
    float noise, not spread."""
    def prod(*xs: Piece) -> exp.Expr:
        out = t.fresh(xs[0])
        for x in xs[1:]:
            out = t.times(out, t.fresh(x))
        return out
    left = t.compare(t.func("coalesce", t.fresh(n), t.lit(0)), ">=", t.lit(FEW_ENTITIES))
    skew = t.or_(t.compare(prod(p2, t.lit(FLAT)), "<=", t.fresh(squares)),
                 t.compare(prod(n, p2, p2, p2), ">=", prod(t.lit(COCHRAN), big, p3, p3)))
    return t.and_(left, t.paren(skew))
