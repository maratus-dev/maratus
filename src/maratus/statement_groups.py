"""The noise of an instance counted from an inner statement's values: a nested measure per another dimension (a count
of the groups, a formula per group, a window inside) and a measure of another anchor
(`intervals`; docs/design/noise.md, step 19).

The inner statement is asked again for its units instead of its values: as an influence statement (each unit's pull on
each group's value, the delta method) or a replicates statement (each group's value in each replicate of the Poisson
bootstrap, the same units with the same weights), and the nested aggregate is taken over those:

- the bootstrap: per row of the answer and replicate, the aggregate of the groups' values in the replicate, a group none
  of whose units is drawn absent from it, as it would be from another draw, the others weighing for it (_replicated_t);
- the delta method: a sum or an average of the groups' values has each unit's influences summed over the groups (an
  average's over their number G), that of a unit in a small group raised to what taking it away does (_edge_t);
- a minimum, a maximum, a quantile or a standard deviation of the groups' values has none by either method (CLOSE), nor
  has their median (MIDDLE);
- a count of the groups, by either method: a unit alone in a group takes the group away with it, so its component is
  the number of the groups it is alone in, x_u, and V = sum_u x_u^2 (the replicates of a bootstrap only lose groups:
  their counts lie below the value).
- a group within one entity (`per: [entity, month]`, an entity's value over a window): the entities' own values, as a
  nested measure per entity."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.beyond import quantile_read
from .builder.noise_kinds import BOOT, EXTREME, EXTREMES, GROUPED, HAS, THERE, Reading, Told, grouped_total, noise_kind, weighted_words
from .builder.poisson import ROWED
from .builder.sql import Source, agg_t
from .builder.trims import SCORE_PLACES, other_side
from .dialect import DuckDB
from .each import started
from .model import ENTITY, Model
from .model.refs import quantile_of
from .model.survey import weighted_under
from .request import PER_ENTITY, Query
from .resolve import Inst, Resolver, _Ctx, _union, context
from .sqltree import Piece
from .statement_cuts import trims_inside, values_given
from .statement_inner import _anchor_query, _frame, _groups_query

Frame = tuple[str, tuple[int, ...]]
# the least of close groups is the luckiest of them, and each replicate picks its own luckiest; a quantile off the middle and
# a spread hold the draw's noise alike: at a stated 95 % the bootstrap's interval held the truth 0 to 92 % of the time
# where the groups are close, and no rule on the data told the cells where it holds (noise.md, step 19)
CLOSE = "the bootstrap is not consistent for the {agg} of groups whose values are close, and the data do not tell which are"
# a group's value with a skewed total lies below its expected one more often than above, and the median of the groups averages
# the noise away but not that; no rule on the groups' sizes held for every tail tried (noise.md, step 23)
MIDDLE = ("the bootstrap's interval of the median of groups stated at 95 % held the truth in 0 to 99 % of draws, by the number of the groups, their sizes and "
          "how far the largest values lie, which the data do not tell")


class _Inner:
    """An instance's inner statement, compiled for its values, its influences or its replicates."""
    def __init__(self, model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, b: _Builder, i: Inst, frame: Frame | None) -> None:
        self.b, self.i, self.tables, self.d = b, i, tables, dialect
        if i.stratum is not None:      # its rows those of one stratum of the sample (statement_inner._nest_part)
            q = replace(q, sampling=replace(q.sampling, stratum=i.stratum))
        self.js = b.kept(i)
        self.ctx: _Ctx
        if i.anchor is not None:
            self.model, self.ctx, self.pers = started(model, i.anchor), context(i), list[str]()
            self.value, self.query = _anchor_query(q, b, i, frame)
            self.scaled = False
            return
        self.model = model
        nested = model.measures[i.measure].nested
        x = model.measures[i.measure if nested or i.per is None else i.per[0]]
        self.value = str(x.of) if nested else i.measure
        self.query, self.ctx, self.pers, added = _groups_query(model, q, b, i, x, self.value, None, frame)
        self.scaled = b.scaled_inside(i)
        if not nested:         # `of`, a base measure: its own guard is not read, its outliers are ranked in the answer's rows, not in each group
            self.query = replace(self.query, guards=False, rank_guards=q.ranks_guarded)
            if self.ctx.trim is not None:
                name, rank = self.ctx.trim
                self.ctx = replace(self.ctx, trim=(name, replace(rank, whole=_union(rank.whole, tuple(added)))))

    def sql(self, query: Query, told: list[Told] | None = None) -> tuple[exp.Expr, bool]:
        from .statement import _statement  # the statement this is a part of: imported when used
        sql, _, empty = _statement(self.model, query, self.tables, self.d, ctx=self.ctx, info={}, scaled=self.scaled, keyed=self.i.anchor is not None, told=told)
        return sql, empty

    def asked(self, replicates: int | None, marked: bool) -> tuple[exp.Expr | None, Told]:
        """(the influence statement, or with `bootstrap` the replicates statement, its units `marked` where they have a value; what it found)."""
        told: list[Told] = []
        sql, empty = self.sql(replace(self.query, influence=True, bootstrap=replicates, marked=marked), told)
        return None if empty or told[0].kind != "ranged" else sql, told[0]

    def key(self, name: str) -> exp.Column:
        """A key of the inner statement in its influence or replicates statement."""
        return t.col(f"k{self.query.by.index(name)}", "s", quoted=False)

    def scores(self, rank: Inst) -> tuple[exp.Expr, bool]:
        """The statement of every entity's score of a trim (its `measure` in the trim's context), by the keys the trim ranks
        within: __k<j>, __entity as the inner statement names them."""
        by = (*(self.b.q.by[j] for j in self.b.kept(rank)), PER_ENTITY)
        query = replace(self.query, measures=(rank.measure,), by=by, per=(*self.b.q.per, PER_ENTITY), guards=self.b.q.ranks_guarded)       # no score where its guard hides it
        from .statement import _statement  # as above
        sql, _, empty = _statement(self.model, query, self.tables, self.d, ctx=replace(context(rank), whole=(), keep=None), info={})
        return sql, empty

    def answer_keys(self) -> list[tuple[Piece, str]]:
        """The answer's keys (k<j>) in the influence or replicates statement."""
        return [(t.col(f"k{n}", "s", quoted=False), f"k{j}") for n, j in enumerate(self.js)]

    def in_groups(self, of: Callable[[str], exp.Expr]) -> exp.Expr | None:
        """The rows whose every key of `per` has a value: the others are not groups (statement_inner._nest_part), but of a split."""
        return None if self.i.per is None or self.model.measures[self.i.per[0]].split else t.and_(*(t.not_(t.is_null(of(per))) for per in self.pers)) if self.pers else None


def groups_noise(model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, b: _Builder, i: Inst, p: str, alias: str, read: dict[Inst, Reading],
                 rowed: dict[Inst, str], rows: str | None = None, frame: Frame | None = None, named: str | None = None) -> list[exp.CTE]:
    """The CTEs of the noise of an instance whose inner statement gives it (the module's docstring), with where it is
    found noted: a reading in `read` (its kind in `b.kinds`), the entities' values in `rowed`, its values per replicate in
    `b.replicated`, or why there is none in `b.whynot`. `rows`: where a window inside reads the answer's rows (or
    `frame`, made already); `named`: the CTE of the inner statement's values, when the part has written it."""
    ctes: list[exp.CTE] = []
    if i.anchor is None and i.per and i.per[1] not in (*GROUPED, "count") and ENTITY not in i.per[2].split(", "):
        b.whynot[i] = f"a nested measure per {i.per[2]}: {MIDDLE if quantile_read(i.per[1]) == 0.5 else CLOSE.format(agg=i.per[1])}"
        return ctes
    if rows is not None and frame is None:
        more, frame = _frame(b, i, rows, f"{q.frame[0] if q.frame else ''}{p}{alias}w")
        ctes += more
    inner = _Inner(model, q, tables, dialect, b, i, frame)
    agg = i.per[1] if i.per and i.anchor is None else ""
    p = f"{p}_{alias}"
    own = [f"k{j}" for j in inner.js]

    kept: Source | None = None   # the rows a trim keeps
    tail = ""                    # the mark of a second CTE of values
    partner: str | None = None   # the scores of the other side of a comparison

    def values() -> str | None:
        """The CTE of the groups' values, or None where there are none."""
        if named is not None:
            return named
        sql, empty = inner.sql(inner.query)
        if empty:
            return None
        ctes.append(t.cte(f"{p}_n{tail}", sql))
        return f"{p}_n{tail}"

    def named_key(name: str) -> exp.Expr:
        return t.col(name, "s")

    def none(why: str) -> list[exp.CTE]:
        b.whynot[i] = why
        return ctes

    def entity_values() -> list[Piece]:
        """The columns of the entities' values among the groups': the answer's keys, `__entity`, `v<alias>`."""
        return [*(t.alias(t.col(q.by[j], "s"), f"k{j}", quoted=False) for j in inner.js), t.alias(t.col(PER_ENTITY, "s"), "__entity", quoted=False),
                t.alias(t.col(inner.value, "s"), f"v{alias}")]

    def scores_of(rank: Inst, name: str) -> exp.CTE | None:
        """The entities' scores of a trim as its own statement writes them (`<name>s`: k<j>, __entity, __s), or None without any."""
        scores, empty = inner.scores(rank)
        if empty:
            return None
        by: list[Piece] = [*(t.alias(t.col(q.by[j], "s"), f"k{j}", quoted=False) for j in b.kept(rank)), t.alias(t.col(PER_ENTITY, "s"), "__entity", quoted=False),
                           t.alias(t.func("round", t.col(rank.measure, "s"), t.lit(SCORE_PLACES)), "__s", quoted=False)]
        scored = t.and_(t.not_(t.is_null(t.col(PER_ENTITY, "s"))), t.not_(t.is_null(t.col(rank.measure, "s"))))
        return t.cte(f"{name}s", t.select(by, t.subquery(scores, "s"), where=scored))

    def take(units: exp.Expr, marked: bool) -> list[exp.CTE]:
        """The units' components (`__entity`, `v<alias>`, where they are counted HAS) read as a total."""
        got = b.noise_reading_t(p, Source(t.subquery(units, "r")), own, [i], {i: alias}, {i: "sum"}, HAS if marked else None)
        assert got is not None
        read[i] = got[0]
        return [*ctes, got[1]]

    if PER_ENTITY in inner.pers:                       # each group within one entity: its values, the entity's own
        if (survey := weighted_under(model, i.measure)) is not None and survey.replicates:
            return none(f"a nested measure of values {weighted_words(survey)}")
        kinds = {"sum": "total", "count": "total", "avg": "mean"}
        each_row = agg in ROWED or quantile_of(agg) is not None
        if agg in EXTREMES:
            return none(EXTREME.format(agg=agg))
        if agg not in kinds and (q.bootstrap is None or not each_row):
            return none(f"a nested measure: the {agg} of the entities' values" + (f"; {BOOT}" if each_row else ""))
        inside = trims_inside(model, q, i)
        cut = i.trim if inside is None else inside.trim          # on the measure, or on all of its formula
        mod = model.modifiers[cut[0]] if cut is not None else None
        if mod is not None and mod.per is not None:
            return none(f"trimmed by {mod.name}, which ranks the values of {mod.per} inside each entity's value: the noise of its threshold is not counted")
        if mod is not None and mod.kind == "cap" and each_row and inner.value != mod.measure:
            return none(f"the {agg} of the entities' values with {mod.measure} capped by {mod.name}: the cap changes a part of each value")
        if mod is not None:                            # the threshold's own noise: the entities' scores, by an inner statement too
            assert cut is not None
            rank = b.ranking(cut)
            if (scores := scores_of(rank, f"{p}x")) is None:
                return none("no entity has a score")
            ctes.append(scores)
            if (other := other_side(cut)) is not None and (theirs := scores_of(b.ranking(other), f"{p}y")) is not None:
                partner = f"{p}y"                          # a comparison: the threshold is read over both sides' scores
                ctes.append(theirs)
            if each_row:                                   # every entity's value, the trimmed ones' too: each replicate leaves out its own
                if quantile_read(agg) is not None and (stays := values()) is not None:
                    kept = Source(t.subquery(t.select(entity_values(), t.table(stays, "s")), "r"))
                inner.ctx, named, tail = replace(inner.ctx, trim=None), None, "a"
        if (cte := values()) is None:
            return none("no group of the nested measure has a value")
        picked = t.select(entity_values(), t.table(cte, "s"), where=inner.in_groups(named_key))
        if mod is not None and each_row:
            return [*ctes, *b.rerank(p, Source(t.subquery(picked, "r")), own, [i], {i: alias}, f"{p}x", rank, partner, kept)]
        if each_row:
            rowed[i] = f"{p}_q"
            return [*ctes, t.cte(f"{p}_q", picked)]
        b.kinds[i] = "mean" if agg == "avg" else "total"
        got = b.noise_reading_t(p, Source(t.subquery(picked, "r")), own, [i], {i: alias}, {i: agg})
        assert got is not None
        read[i] = got[0]
        if mod is None or cut is None:
            return [*ctes, got[1]]
        before: str | None = None
        if mod.kind == "cap" and agg != "count" and inner.value != mod.measure:         # a formula, which the cap may change in part: its values before it
            inner.ctx, named, tail = replace(inner.ctx, trim=None), None, "a"
            if (uncapped := values()) is not None:
                before = f"{p}_u"
                own_cols = [*entity_values()[:-1], t.alias(t.col(inner.value, "s"), "v", quoted=False)]
                ctes.append(t.cte(before, t.select(own_cols, t.table(uncapped, "s"), where=inner.in_groups(named_key))))
        return [*ctes, b.cut_t(f"{p}x", mod.name, b.kept(rank), partner), *b.threshold_noise(got, cut, f"{p}x", rank, partner,
                                                                                          frozenset([f"c_{alias}"] if agg == "count" and mod.kind == "cap" else []), before)]

    def groups_joined(cte: str) -> exp.Join:
        """The join of the number of groups with a value in each row (`gk.__g`) and their average (`gk.__a`) to the units' or the
        replicates' statement; `cte`: the groups' values."""
        value = t.col(inner.value, "s")
        counts = t.select([*(t.alias(t.col(q.by[j], "s"), f"k{j}", quoted=False) for j in inner.js), t.alias(t.agg("count", value), "__g", quoted=False),
                           t.alias(t.agg("avg", t.cast(t.fresh(value), "DOUBLE")), "__a", quoted=False)],
                          t.table(cte, "s"), where=inner.in_groups(named_key), group_by=[t.col(q.by[j], "s") for j in inner.js])
        on = [b.d.same_t(k, t.col(n, "gk", quoted=False)) for k, n in inner.answer_keys()]
        return t.join(t.subquery(counts, "gk"), t.and_(*on), "INNER") if on else t.join(t.subquery(counts, "gk"), how="CROSS")

    def own_value(cte: str) -> exp.Join:
        """The join of each group's own value (`gv.__v`) to the units' or the replicates' statement."""
        names = inner.query.by
        value = t.col(inner.value, "s")
        rows = t.select([*(t.alias(t.col(k, "s"), f"g{n}", quoted=False) for n, k in enumerate(names)), t.alias(t.cast(value, "DOUBLE"), "__v", quoted=False)],
                        t.table(cte, "s"), where=t.not_(t.is_null(t.fresh(value))))
        return t.join(t.subquery(rows, "gv"), t.and_(*(b.d.same_t(t.col(f"k{n}", "s", quoted=False), t.col(f"g{n}", "gv", quoted=False)) for n in range(len(names)))), "INNER")

    each = [t.col(f"k{n}", "s", quoted=False) for n in range(len(inner.query.by))]          # a group's keys
    adds_up = i.anchor is None and grouped_total(model, i)       # totals of the groups: a unit away takes its part of them, no more

    def number() -> exp.Expr:
        return t.func("nullif", t.cast(t.col("__g", "gk", quoted=False), "DOUBLE"), t.lit(0))

    over = f"a nested measure per {i.per[2]}" if i.per and i.anchor is None else ""
    if agg == "count" and _reads_elsewhere(model, q, i):
        return none(f"{over}: the count of the groups of a measure that reads other rows than the group's")
    joins: list[exp.Join] = []
    if q.bootstrap is not None and agg != "count":
        sql, told = inner.asked(q.bootstrap, b.counting)
        if sql is None:
            return _untold(b, i, told, over, ctes)
        value: exp.Expr = t.col("__x0", "s")
        group: list[Piece] = [*(k for k, _ in inner.answer_keys()), t.col("__r", "s")]
        replicates: exp.Expr = t.subquery(sql, "s")
        where = inner.in_groups(inner.key)
        if i.anchor is None and (agg == "avg" or not adds_up):
            if (cte := values()) is None:
                return none("no group of the nested measure has a value")
            if adds_up:                                # one not drawn is a total of 0, as by the delta method
                joins.append(groups_joined(cte))
                value = t.div(t.agg("sum", value), t.agg("max", number()))
            else:
                joins.append(own_value(cte))
                replicates, value = _replicated_t(sql, each, where, agg, q.bootstrap)
                where = None
        elif i.anchor is None:
            value = agg_t(agg, value, dialect)
        cols: list[Piece] = [*(t.alias(k, n, quoted=False) for k, n in inner.answer_keys()), t.alias(t.col("__r", "s"), "__r", quoted=False), t.alias(value, "t", quoted=False)]
        if told.thin:                                  # a group with too few entities beyond its quantile: no replicate of the row has a value
            b.thin.add(i)
            if i.anchor is None:
                full = t.agg("min", t.case([(t.is_null(t.col("__x0", "s")), t.lit(0))], t.lit(1)))
                whole = t.window(t.agg("min", full), partition=[t.fresh(k) for k, _ in inner.answer_keys()])
                cols[-1] = t.alias(t.case([(t.compare(whole, "=", t.lit(1)), t.fresh(value))]), "t", quoted=False)
        b.replicated[i] = f"{p}_b"
        tree = t.select(cols, replicates, joins=joins, where=where, group_by=group if i.anchor is None else ())
        return [*ctes, t.cte(f"{p}_b", tree)]
    marked = b.counting or (agg == "count" and b.alone_counted)
    sql, told = inner.asked(None, marked)
    if sql is None:
        return _untold(b, i, told, over, ctes)
    b.kinds[i] = "total"
    pulls: exp.Expr = t.subquery(sql, "s")
    unit = t.alias(t.col("__unit", "s", quoted=False), "__entity", quoted=False)
    keyed: list[Piece] = [t.alias(k, n, quoted=False) for k, n in inner.answer_keys()]
    if agg == "count":                                 # the groups a unit is alone in, one each
        b.centred.add(f"c_{alias}")
        alone = t.case([(t.compare(t.col("__m", "s", quoted=False), "=", t.lit(1)), t.lit(1.0))], t.lit(0.0))
        there = t.compare(t.col(THERE, "s"), "=", t.lit(1))          # ... the others too, with 0: a statement around this one counts the row's units
        return take(t.select([*keyed, unit, t.alias(alone, f"v{alias}"), *([t.alias(t.col(HAS, "s"), HAS)] if marked else [])],
                             _counted_t(sql, each, inner.in_groups(inner.key), marked), where=there), marked)
    pull: exp.Expr = t.col("__if", "s", quoted=False)
    where = inner.in_groups(inner.key)
    if agg == "avg" or (i.anchor is None and not adds_up):
        if (cte := values()) is None:
            return none("no group of the nested measure has a value")
        if agg == "avg":                               # over the number of groups with a value in the row
            joins.append(groups_joined(cte))
        if not adds_up:
            joins.append(own_value(cte))
            pulls, where = _counted_t(sql, each, where, marked), None
            pull = _edge_t(t.col("__a", "gk", quoted=False) if agg == "avg" else None)
        if agg == "avg":
            pull = t.div(pull, number())
    if (f := b.fraction) is not None and b.kind(i) != "scaled":      # the component of an estimate that is not scaled after: over 1 / f, which is
        pull = t.times(pull, t.lit(f))
    there = t.case([(t.not_(t.is_null(t.col("__if", "s", quoted=False))), t.col(HAS, "s"))], t.lit(0))        # a group without a value holds none
    return take(t.select([*keyed, unit, t.alias(pull, f"v{alias}"), *([t.alias(there, HAS)] if marked else [])], pulls, joins=joins, where=where), marked)


def _counted_t(units: exp.Expr, each: list[exp.Column], in_groups: exp.Expr | None, marked: bool = False) -> exp.Expr:
    """FROM item: an influence statement's units with a value there (its keys `each`, __unit, __if, THERE; `marked`: HAS), how many of the group's
    own there are (`__m`) and the sum of their pulls on it (`__t`)."""
    group = [t.fresh(k) for k in each]
    pull, there = t.col("__if", "s", quoted=False), t.col(THERE, "s")
    mine = t.case([(t.compare(t.fresh(there), "=", t.lit(1)), t.fresh(pull))], t.lit(0.0))
    return t.subquery(t.select([*(t.alias(k, k.name, quoted=False) for k in each), t.alias(t.col("__unit", "s", quoted=False), "__unit", quoted=False),
                                t.alias(pull, "__if", quoted=False), t.alias(there, THERE), *([t.alias(t.col(HAS, "s"), HAS)] if marked else []),
                                t.alias(t.window(t.agg("sum", t.fresh(there)), partition=group), "__m", quoted=False),
                                t.alias(t.window(t.agg("sum", mine), partition=[t.fresh(k) for k in group]), "__t", quoted=False)], t.subquery(units, "s"),
                               where=t.and_(t.not_(t.is_null(t.fresh(pull))), *([in_groups] if in_groups is not None else []))), "s")


def _edge_t(average: exp.Expr | None) -> exp.Expr:
    """A unit's pull on the sum of the groups' values (of an average, `average`, before its division by their number), from its pull
    on its group's (_counted_t, `gv.__v` the group's value): alone in the group it takes the value away; among m units its
    pull is raised by sqrt((m - d) / (m - 1)), d = |the sum of the pulls / the value| up to 1: 0 for a ratio, whose pulls are
    taken from the group's own value and so are too short by (m - 1) / m, 1 for a total (docs/design/noise.md, step 24)."""
    def m() -> exp.Expr:
        return t.cast(t.col("__m", "s", quoted=False), "DOUBLE")

    def size(name: str, table: str) -> exp.Expr:
        return t.func("abs", t.col(name, table, quoted=False))
    v = t.col("__v", "gv", quoted=False)
    degree = t.case([(t.compare(size("__v", "gv"), "=", t.lit(0)), t.lit(0.0)), (t.compare(size("__t", "s"), ">=", size("__v", "gv")), t.lit(1.0))],
                    t.div(size("__t", "s"), t.func("nullif", size("__v", "gv"), t.lit(0))))
    pull = t.col("__if", "s", quoted=False)
    raised = t.times(pull, t.sqrt(t.div(t.paren(t.minus(m(), degree)), t.func("nullif", t.minus(m(), t.lit(1)), t.lit(0)))))
    outside = t.compare(t.col(THERE, "s"), "=", t.lit(0))
    alone = v if average is None else t.paren(t.minus(v, average))
    return t.paren(t.case([(outside, t.fresh(pull)), (t.compare(t.col("__m", "s", quoted=False), "=", t.lit(1)), alone)], raised))


def _replicated_t(sql: exp.Expr, each: list[exp.Column], in_groups: exp.Expr | None, agg: str, replicates: int) -> tuple[exp.Expr, exp.Expr]:
    """(FROM item, value) of a sum or an average over the groups' values per replicate that are not totals: a group is
    drawn in c of the R replicates only, so where it is it counts R / c times, its values moved to lie around the answer's
    (`gv.__v`): the replicates' sums lie around the sum, though each has fewer groups (docs/design/noise.md, step 24)."""
    x = t.col("__x0", "s")
    group = [t.fresh(k) for k in each]
    rows = t.select([*(t.alias(k, k.name, quoted=False) for k in each), t.alias(t.col("__r", "s"), "__r"), t.alias(x, "__x0"),
                     t.alias(t.window(t.agg("count", t.fresh(x)), partition=group), "__c", quoted=False),
                     t.alias(t.window(t.agg("avg", t.cast(t.fresh(x), "DOUBLE")), partition=[t.fresh(k) for k in group]), "__mean", quoted=False)],
                    t.subquery(sql, "s"), where=in_groups)
    drawn = t.cast(t.func("nullif", t.col("__c", "s", quoted=False), t.lit(0)), "DOUBLE")
    moved = t.plus(t.minus(t.cast(t.fresh(x), "DOUBLE"), t.col("__mean", "s", quoted=False)), t.col("__v", "gv", quoted=False))
    total = t.agg("sum", t.div(t.times(t.paren(moved), t.lit(replicates)), drawn))
    if agg == "sum":
        return t.subquery(rows, "s"), total
    number = t.agg("sum", t.case([(t.not_(t.is_null(t.fresh(x))), t.div(t.cast(t.lit(replicates), "DOUBLE"), t.fresh(drawn)))]))
    return t.subquery(rows, "s"), t.div(total, number)


def replicated_notes(b: _Builder, exprs: dict[str, exp.Expr], insts: dict[Inst, str], ranged: list[str]) -> list[str]:
    """What the bootstrap's interval of a measure holds that reads instances computed per replicate, for NOISE: the outliers
    ranked again."""
    names = {a: i for i, a in insts.items()}

    def reading(of: Callable[[Inst], bool]) -> list[str]:
        return [m for m in ranged if any((i := names.get(c.name)) is not None and of(i) for c in exprs[m].find_all(exp.Column))]
    out = []
    if again := reading(lambda i: i in b.replicated and not values_given(b.m, i) and (i.trim is not None or ((inside := trims_inside(b.m, b.q, i)) is not None and inside.counted))):
        out.append(f"{', '.join(again)}: the outliers are ranked again in each replicate, as often as they are drawn")
    return out


def _untold(b: _Builder, i: Inst, told: Told, over: str, ctes: list[exp.CTE]) -> list[exp.CTE]:
    """An inner statement without units to read: every value exact (no entity), or why it has no interval."""
    if told.kind == "exact":
        b.kinds[i] = "exact"
    else:
        what = over or "a measure of another anchor"
        b.whynot[i] = f"{what}: {told.why}" if told.why is not None else f"{what} without a value"
    return ctes


def _reads_elsewhere(model: Model, q: Query, i: Inst) -> bool:
    """Whether the formula counted per group reads an instance broken down by fewer keys than the group (`x@total` in it):
    its units are not the group's, so a unit alone in the group is not told."""
    if not model.measures[i.measure].nested:
        return False
    _, under = Resolver(model, q.guards, q.period).inner(i)
    return any(set(j.whole) != set(i.whole) or j.keep != i.keep for j in under.insts)


def by_groups(model: Model, b: _Builder, i: Inst, rowed: bool) -> bool:
    """Whether an instance's noise is read from its inner statement (groups_noise): nested or of another anchor, not a
    raw copy, and not one the parts read by themselves (`rowed`: its rows, by the bootstrap); every trimmed one an inner
    statement counts, whose threshold's noise is read there (its trim on the measure, or on all of its formula)."""
    if i.raw or i.square or rowed or (i.per is None and not b.nest(i)):
        return False
    return noise_kind(model, i) == "none" or (b.nest(i) and (i.trim is not None or ((inside := trims_inside(model, b.q, i)) is not None and inside.trim is not None)))
