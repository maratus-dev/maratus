"""Intervals from the entities' own totals (`intervals` in a request; docs/design/noise.md).

Each entity of a cell is one draw: its totals there (its revenue, its orders, 1 for a buyer) are x_e. A total's variance
is the sum of x_e^2 over the cell's entities (a compound Poisson sum); a measure over several instances (a ratio, a
difference with a shift) takes the delta method, V = sum_jl g_j g_l M_jl, g its gradient at the cell's values
(slopes.py), M_jl the sum over the entities of x_ej x_el. Every part whose rows are broken down by every key of the
answer reads its rows a second time per (keys, entity); the readings are stacked and summed per (keys, entity), then
into the cross moments per keys (the CTE `nz`), joined to the answer's rows by their keys."""
from __future__ import annotations

from collections.abc import Callable
from typing import assert_never

from sqlglot import exp

from .. import sqltree as t
from ..formula import parse_reference
from ..model import ENTITY, Model, compare_of, refs_under
from ..model.survey import weighted_under
from ..noise_range import lower_bound
from ..notes import Note
from ..request import HIGH, LOW
from ..resolve import Inst
from ..slopes import Rough, slope, taken
from ..sqltree import Piece
from .core import _Core
from .guests import GUEST
from .noise_few import Stood, bare_t, count, few_alone_t, held_t, marked_units, small_t, third, thirds
from .noise_kinds import (
    HAS,
    MERGED,
    MOMENTS,
    NOTHING_READ,
    READ_BEFORE,
    THERE,
    UNITS,
    Intervals,
    Moment,
    NoiseKind,
    Reading,
    Told,
    _entities_t,
    _Names,
    _one,
    _pair,
    _product,
    _stack_t,
    _sum,
    _valued,
    components,
    key_sets,
    level_z,
    mark_of,
    noise_kind,
    other_values,
    over_groups,
    pulls_of,
    read_before,
    unread,
    why_none,
)
from .noise_log import log_ends_t
from .noise_tied import Ties
from .samples import threshold
from .sql import Source, agg_t


class _Noise(_Core):
    """The entities' totals of each part, their cross moments, and the intervals of the requested measures."""

    def kind_of(self, i: Inst) -> NoiseKind:
        """How the instance's noise is read: by its measure (noise_kind), or as its inner statement gives it (statement_groups.py)."""
        return self.kinds.get(i) or noise_kind(self.m, i)

    def why_not(self, i: Inst) -> str:
        """Why an instance has no interval, in words."""
        if self.fraction is not None and self.kind(i) == "none":
            return "a sample of entities cannot estimate it"
        return self.whynot.get(i) or why_none(self.m, i)

    def noise_reading_t(self, p: str, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str],
                        aggs: dict[Inst, str] | None = None, marked: str | None = None, guests: bool = False) -> tuple[Reading, exp.CTE] | None:
        """A part's rows per (keys, entity), each member's components there, as (the reading, its CTE); a row without an
        entity is a unit of its own (its values as they are). None when no member has components. A nested member
        (`per` entity) has one row per entity, its value: aggregated by the nested measure's aggregate. `aggs`: a member's
        aggregate over its rows where it is not the measure's own (a capped count: the sum of its rows' factors). Where the units are counted (noise_small.py),
        each member's mark: 1 for a unit of whose rows a value goes into the member's groups (`marked`: the source's column of it). Where rows without an entity are
        named (guests.py) every unit is a text, and the source's rows have their names with `guests`."""
        comps: list[tuple[str, exp.Expr, exp.Expr]] = []        # (column, per entity, per row without an entity)
        marks: list[tuple[str, exp.Expr]] = []
        for i in members:
            if i.raw or i.square:
                continue
            alias = insts[i]

            def v(alias: str = alias) -> exp.Column:
                return t.col(f"v{alias}", "e")

            def some(alias: str = alias) -> exp.Expr:
                return t.case([(t.is_null(t.col(f"v{alias}", "e")), t.lit(0))], t.lit(1))

            agg = (aggs or {}).get(i) or (i.per[1] if i.per else str(self.m.measures[i.measure].agg))
            if (self.counting and (self.grouped or over_groups(i)) or self.alone_counted and f"c_{alias}" in self.centred) and self.kind_of(i) in ("total", "mean"):
                own_mark = f"h{alias}" if other_values(self.m, i) else marked
                there = t.compare(t.col(own_mark, "e"), "=", t.lit(1)) if own_mark else t.not_(t.is_null(v()))
                if not marked and i.per and i.per[2] != ENTITY and self.m.measures[i.measure].agg in ("count", "count_distinct"):     # a share of 0 of a count: no row
                    there = t.and_(there, t.compare(v(), "<>", t.lit(0)))
                marks.append((mark_of(alias), t.case([(there, t.lit(1))], t.lit(0))))
            match self.kind_of(i):
                case "total":      # a distinct count of the entity: a row without one counts none
                    if agg == "sum":
                        per_row: exp.Expr = t.func("coalesce", v(), t.lit(0))
                    elif agg == "count":
                        per_row = some()
                    else:              # ... of other values, a row alone with one (distinct.py)
                        per_row = some() if f"c_{alias}" in self.centred else t.lit(0)
                    comps.append((f"c_{alias}", agg_t(agg, v(), self.d), per_row))
                case "mean":
                    comps += [(f"c_{alias}_s", t.agg("sum", v()), t.func("coalesce", v(), t.lit(0))),
                              (f"c_{alias}_n", t.agg("count", v()), some())]
                case "exact" | "none":
                    pass
                case _ as never:
                    assert_never(never)
        if not comps:
            return None

        def rows() -> exp.Subquery:
            picked: list[Piece] = [t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in own]
            picked.append(t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False))
            picked += [t.alias(t.col(GUEST, "r", quoted=False), GUEST, quoted=False)] if guests else []
            picked += [t.alias(t.col(f"v{insts[i]}", "r"), f"v{insts[i]}") for i in members]
            picked += [t.alias(t.col(m, "r"), m) for m in [*([marked] if marked else []), *(f"h{insts[i]}" for i in members if self.alone_counted and other_values(self.m, i))]]
            return t.subquery(src.select(picked), "e")

        def key_cols(table: str) -> list[Piece]:
            return [t.col(k, table, quoted=False) for k in own]

        def unit(column: str) -> exp.Expr:
            """The unit's name: a key of its own type, or a text beside the rows named."""
            found = t.col(column, "e", quoted=False) if column == "__entity" or guests else t.lit(None)
            return t.cast(found, "VARCHAR") if self.guests else found
        grouped_cols: list[Piece] = [t.alias(t.col(k, "e", quoted=False), k, quoted=False) for k in own]
        grouped_cols.append(t.alias(unit("__entity"), "__entity", quoted=False))
        grouped_cols += [t.alias(t.cast(t.fresh(g), "DOUBLE"), c) for c, g, _ in comps]
        grouped_cols += [t.alias(t.agg("max", t.fresh(x)), c) for c, x in marks]
        single_cols: list[Piece] = [t.alias(t.col(k, "e", quoted=False), k, quoted=False) for k in own]
        single_cols.append(t.alias(unit(GUEST if self.guests else "__entity"), "__entity", quoted=False))
        single_cols += [t.alias(t.cast(t.fresh(r), "DOUBLE"), c) for c, _, r in comps]
        single_cols += [t.alias(t.fresh(x), c) for c, x in marks]
        grouped = t.select(grouped_cols, rows(), where=t.not_(t.is_null(t.col("__entity", "e", quoted=False))),
                           group_by=[*key_cols("e"), t.col("__entity", "e", quoted=False)])
        single = t.select(single_cols, rows(), where=t.is_null(t.col("__entity", "e", quoted=False)))
        cte_name = f"{p}_e"
        cte = t.cte(cte_name, t.union_all([grouped, single]))
        return Reading(cte_name, tuple(c for c, _, _ in comps), tuple(int(k[1:]) for k in own), marks=tuple(c for c, _ in marks)), cte

    def entity_values_t(self, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str],
                        aggs: dict[Inst, str]) -> exp.Subquery:
        """FROM item: a nested part's rows (per entity: `r.__per`) as one row per (keys, entity), each member's value of
        the entity (its own aggregate, `aggs`), which noise_reading reads as the entity's value."""
        values: list[Piece] = [t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in own]
        values.append(t.alias(t.col("__per", "r", quoted=False), "__entity", quoted=False))
        values += [t.alias(agg_t(aggs[i], t.col(f"v{insts[i]}", "r"), self.d), f"v{insts[i]}") for i in members]
        group_by: list[Piece] = [t.col(k, "r", quoted=False) for k in own]
        group_by.append(t.col("__per", "r", quoted=False))
        return t.subquery(src.select(values, group_by=group_by), "r")

    def group_values_t(self, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str], aggs: dict[Inst, str]) -> exp.Subquery:
        """FROM item: a nested part's rows per another dimension (`r.__per`) as each entity's share of the groups' values,
        one row per (keys, group, entity) with each member's value of the entity in the group (its own aggregate, `aggs`),
        a row without an entity as it is; for an average of the groups, divided by the number of groups with a value in
        the row (the slope of the average along each group's value), so that noise_reading sums them per entity."""
        assert all(i.per for i in members)

        def key_cols(table: str) -> list[exp.Column]:
            return [t.col(k, table, quoted=False) for k in own]

        def entity_select(grouped: bool) -> exp.Select:
            cols: list[Piece] = [t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in own]
            cols.append(t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False))
            for i in members:
                vname = f"v{insts[i]}"
                if grouped:
                    value: exp.Expr = agg_t(aggs[i], t.col(vname, "r"), self.d)
                elif aggs[i] == "sum":
                    value = t.col(vname, "r")
                elif aggs[i] == "count":
                    value = t.case([(t.is_null(t.col(vname, "r")), t.lit(0))], t.lit(1))
                else:
                    value = t.lit(0)
                cols.append(t.alias(value, vname))
            if grouped:
                group_by: list[Piece] = [*key_cols("r"), t.col("__per", "r", quoted=False), t.col("__entity", "r", quoted=False)]
                return src.select(cols, where=t.not_(t.is_null(t.col("__entity", "r", quoted=False))), group_by=group_by)
            return src.select(cols, where=t.is_null(t.col("__entity", "r", quoted=False)))

        entity = t.union_all([entity_select(True), entity_select(False)])
        groups_cols: list[Piece] = [t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in own]
        groups_cols += [t.alias(agg_t(aggs[i], t.col(f"v{insts[i]}", "r"), self.d), f"g{insts[i]}") for i in members]
        groups_group_by: list[Piece] = [*key_cols("r"), t.col("__per", "r", quoted=False)]
        groups = src.select(groups_cols, group_by=groups_group_by)
        counted_cols: list[Piece] = [t.alias(t.col(k, "gk", quoted=False), k, quoted=False) for k in own]
        counted_cols += [t.alias(t.agg("count", t.col(f"g{insts[i]}", "gk")), f"g{insts[i]}") for i in members]
        counted = t.select(counted_cols, t.subquery(groups, "gk"), group_by=key_cols("gk"))
        cols: list[Piece] = [t.alias(t.col(k, "e", quoted=False), k, quoted=False) for k in own]
        cols.append(t.alias(t.col("__entity", "e", quoted=False), "__entity", quoted=False))
        for i in members:
            vname = f"v{insts[i]}"
            base: exp.Expr = t.cast(t.col(vname, "e"), "DOUBLE")
            if i.per and i.per[1] == "avg":
                base = t.div(base, t.func("nullif", t.cast(t.col(f"g{insts[i]}", "gk"), "DOUBLE"), t.lit(0)))
            cols.append(t.alias(base, vname))
        if own:
            on = t.and_(*(self.d.same_t(t.col(k, "e", quoted=False), t.col(k, "gk", quoted=False)) for k in own))
            join = t.join(t.subquery(counted, "gk"), on, "INNER")
        else:
            join = t.join(t.subquery(counted, "gk"), how="CROSS")
        return t.subquery(t.select(cols, t.subquery(entity, "e"), joins=[join]), "r")

    def noise_moments_t(self, readings: list[Reading], pairs: set[tuple[str, str]], firsts: set[str], name: str = MOMENTS,
                        triples: set[tuple[str, str, str]] | None = None, counted: set[tuple[str, ...]] | None = None,
                        marked: set[str] | None = None) -> exp.CTE:
        """The CTE of the cross moments per keys of one set (nk0, nk1, ...; the readings' own, all the same): the
        readings stacked, each entity's components summed over them (one row per entity and keys, a row without an
        entity as it is), then the sums of the products `pairs` and of the components `firsts` (an average's count);
        without the pulls on a threshold that do not sum to 0 (`nz_o_`: `let_in`); for is_few_sampled (noise_few.py), of the products of `triples` and the number of units with any component of
        each of `counted` other than 0; `marked`: the marks whose units are counted (noise_small.py)."""
        keys = [f"k{j}" for j in readings[0].keys] if readings else []
        marks = sorted(marked or ())
        every = [c for r in readings for c in r.columns]
        apart = [c for c in every if c in firsts and c in self.let_in]

        def per_entity_select(nulls: bool) -> exp.Select:
            cols: list[Piece] = [t.alias(t.col(k, "s", quoted=False), k, quoted=False) for k in keys]
            if nulls:
                cols += [t.alias(t.func("coalesce", t.col(c, "s"), t.lit(0)), c) for c in every]
                cols += [t.alias(t.col(c, "s"), c) for c in marks]
                cols += [t.alias(t.col(pulls_of(c), "s"), pulls_of(c)) for c in apart]
                return t.select(cols, t.subquery(_stack_t(keys, readings, marks=bool(marks), apart=apart), "s"), where=t.is_null(t.col("__entity", "s", quoted=False)))
            cols += [t.alias(t.func("coalesce", t.agg("sum", t.col(c, "s")), t.lit(0)), c) for c in every]
            cols += [t.alias(t.agg("max", t.col(c, "s")), c) for c in marks]
            cols += [t.alias(t.agg("sum", t.col(pulls_of(c), "s")), pulls_of(c)) for c in apart]
            group_by: list[Piece] = [t.col(k, "s", quoted=False) for k in keys]
            group_by.append(t.col("__entity", "s", quoted=False))
            return t.select(cols, t.subquery(_stack_t(keys, readings, marks=bool(marks), apart=apart), "s"),
                            where=t.not_(t.is_null(t.col("__entity", "s", quoted=False))), group_by=group_by)

        per_entity = t.union_all([per_entity_select(False), per_entity_select(True)])
        sums: list[Piece] = []
        for a, b in sorted(pairs):
            sums.append(t.alias(t.agg("sum", t.times(t.col(a, "u"), t.col(b, "u"))), _pair(a, b)))
        for c in sorted(firsts):
            sums.append(t.alias(t.agg("sum", t.col(c, "u")), f"nz_s_{c}"))
        sums += [t.alias(t.agg("sum", t.col(pulls_of(c), "u")), f"nz_o_{c}") for c in apart]
        for triple in sorted(triples or ()):
            arg: exp.Expr = t.cast(t.col(triple[0], "u"), "DOUBLE")
            for c in triple[1:]:
                arg = t.times(arg, t.cast(t.col(c, "u"), "DOUBLE"))
            sums.append(t.alias(t.agg("sum", arg), third(*triple)))
        for cs in sorted(counted or ()):
            cond = t.or_(*(t.compare(t.col(c, "u"), "<>", t.lit(0)) for c in cs))
            sums.append(t.alias(t.cast(t.agg("sum", t.case([(cond, t.lit(1))], t.lit(0))), "DOUBLE"), count(cs)))
        sums += [t.alias(t.agg("sum", t.col(c, "u")), marked_units(c)) for c in marks]
        cols: list[Piece] = [t.alias(t.col(k, "u", quoted=False), f"n{k}", quoted=False) for k in keys]
        cols += sums
        group_by: list[Piece] = [t.col(k, "u", quoted=False) for k in keys]
        return t.cte(name, t.select(cols, t.subquery(per_entity, "u"), group_by=group_by))

    def _crossed(self, name: str, a: list[Reading], b: list[Reading], pairs: set[tuple[str, str]]) -> Moment:
        """The CTE of the cross moments of two key sets (a part broken down by fewer keys than another: @total): each set's
        entities' totals (rows without an entity meet nothing here), joined on the entity and the keys both keep,
        summed per the keys either keeps; `pairs` (a column of a, a column of b)."""
        ka, kb = a[0].keys, b[0].keys
        both = sorted({*ka, *kb})
        tables = [(j, "a" if j in ka else "b") for j in both]
        cols: list[Piece] = [t.alias(t.col(f"k{j}", table, quoted=False), f"nk{j}", quoted=False) for j, table in tables]
        for x, y in sorted(pairs):
            cols.append(t.alias(t.agg("sum", t.times(t.col(x, "a"), t.col(y, "b"))), _pair(x, y)))
        conds: list[exp.Expr] = [t.compare(t.col("__entity", "a", quoted=False), "=", t.col("__entity", "b", quoted=False))]
        conds += [self.d.same_t(t.col(f"k{j}", "a", quoted=False), t.col(f"k{j}", "b", quoted=False)) for j in both if j in ka and j in kb]
        left = t.subquery(_entities_t(a), "a")
        right = t.subquery(_entities_t(b), "b")
        group_by: list[Piece] = [t.col(f"k{j}", table, quoted=False) for j, table in tables]
        select = t.select(cols, left, joins=[t.join(right, t.and_(*conds), "INNER")], group_by=group_by)
        return Moment(name, tuple(both), t.cte(name, select))

    def noise_influence_t(self, exprs: dict[str, exp.Expr], insts: dict[Inst, str], read: dict[Inst, Reading], merged: bool,
                          final: str) -> tuple[list[exp.CTE], exp.Expr | None, Told]:
        """The influence statement of the first measure (a difference's intervals, difference_noise.py): per row of the answer and
        unit (an entity, or a row without one, numbered in `__row`), its influence on the measure, sum_j g_j x_j over the
        unit's components, so that the measure's variance is the sum of the squared influences (the delta method, as
        noise_intervals: sum_jl g_j g_l M_jl). Its CTEs and SELECT (None when there is none: exact, or no interval) and
        what was found."""
        assert self.q.intervals is not None
        e = exprs[self.q.measures[0]]
        names = {a: i for i, a in insts.items()}
        used = list(dict.fromkeys(names[c] for c in _valued(e) if c in names and not names[c].raw))
        why = self._no_interval(used, read, merged)
        if why is None and read_before(e, names, len(self.by)):
            why = READ_BEFORE
        if why is None and all(self.kind_of(i) == "exact" for i in used):
            return [], None, Told("exact")
        f = self.fraction
        if why is None:
            try:
                self._gradient(e, dict.fromkeys(i for i in used if self.kind_of(i) != "exact"), insts, None, lambda c: MOMENTS)
            except Rough as r:
                why = f"its formula holds {r}, whose slope is not taken"
        if why is not None:
            return [], None, Told("none", why)
        sets = key_sets(dict.fromkeys(read[i] for i in used if i in read))
        named = _Names(tuple(range(len(self.by))))
        where = {c: r.keys for rs in sets.values() for r in rs for c in r.columns}
        grads = self._gradient(e, dict.fromkeys(i for i in used if self.kind_of(i) != "exact"), insts,
                               None if f is None else self.over_t(1), lambda c: named.of(where[c], where[c]))
        whales = {c for i in read if i.stratum == "big" for c in components(self.kind_of(i), insts[i])}       # each weighing 1
        firsts = {c[:-2] + "_n" for c, _ in grads if c.endswith("_s")}
        ctes = [self._units_t(rs, f"{UNITS}{n or ''}", n, len(sets)) for n, rs in enumerate(sets.values())]
        moments: list[Moment] = []
        for k, rs in sets.items():
            if any(where[c] == k for c in firsts):
                cte_name = named.of(k, k)
                cte = self.noise_moments_t(rs, set(), {c for c in firsts if where[c] == k}, cte_name)
                moments.append(Moment(cte_name, k, cte))
        selects = []
        for n, (k, rs) in enumerate(sets.items()):          # each set's units: their part of the influence (a difference sums them per unit)
            mine = {c for r in rs for c in r.columns}
            units = f"{UNITS}{n or ''}"
            terms: list[exp.Expr] = []
            for c, g in grads:
                if c not in mine:
                    continue
                column: exp.Expr = t.col(c, units)
                if whales and f is not None and c not in whales:
                    column = t.times(column, t.cast(t.lit(1 / f), "DOUBLE"))
                terms.append(column if _one(g) else t.times(t.paren(t.fresh(g)), column))
            total = _sum(*terms) if terms else t.lit(0)
            cols: list[Piece] = [t.alias(t.col(f"k{j}", final, quoted=False), f"k{j}", quoted=False) for j in range(len(self.by))]
            cols.append(t.alias(t.col("__entity", units, quoted=False), "__unit", quoted=False))
            cols.append(t.alias(t.col("__row", units, quoted=False), "__row", quoted=False))
            inner = t.times(t.paren(total), t.lit(1 / f)) if f is not None and not whales else t.paren(total)
            cols.append(t.alias(t.cast(inner, "DOUBLE"), "__if", quoted=False))
            if self.grouped:       # whether the unit has rows of its own in the group (statement_groups.py counts them)
                cols.append(t.alias(t.col(THERE, units) if len(k) == len(self.by) else t.lit(0), THERE))
                if self.counting:
                    cols.append(t.alias(t.col(HAS, units) if len(k) == len(self.by) else t.lit(0), HAS))
            if k:
                on = t.and_(*(self.d.same_t(t.col(f"k{j}", final, quoted=False), t.col(f"uk{j}", units, quoted=False)) for j in k))
                base = t.join(t.table(units), on, "INNER")
            else:
                base = t.join(t.table(units), how="CROSS")
            joins = [base, *self.noise_join_t(final, moments)]
            selects.append(t.select(cols, t.table(final), joins=joins))
        tree: exp.Expr | None = t.union_all(selects) if selects else None
        return [*ctes, *(m.cte for m in moments)], tree, Told("ranged")

    def _units_t(self, readings: list[Reading], name: str, n: int, sets: int) -> exp.CTE:
        """The CTE of each unit's components per keys of one set (uk0, uk1, ...): an entity's summed over the readings, a
        row without one as it is, numbered (`__row`, empty for an entity; set n of `sets` numbers its rows n, n + sets,
        ...) so that no two of them are taken for one unit."""
        keys = [f"k{j}" for j in readings[0].keys]
        every = [c for r in readings for c in r.columns]
        marks = [c for r in readings for c in r.marks] if self.grouped and self.counting else []

        def has(of: Callable[[exp.Expr], exp.Expr]) -> exp.Expr:
            """1 where a value of the unit's rows goes into any of the instances."""
            return t.case([(t.or_(*(t.compare(of(t.col(c, "s")), "=", t.lit(1)) for c in marks)), t.lit(1))], t.lit(0)) if marks else t.lit(0)

        def key_cols() -> list[exp.Column]:
            return [t.col(k, "s", quoted=False) for k in keys]

        grouped_cols: list[Piece] = [t.alias(t.col(k, "s", quoted=False), f"u{k}", quoted=False) for k in keys]
        grouped_cols.append(t.alias(t.col("__entity", "s", quoted=False), "__entity", quoted=False))
        grouped_cols.append(t.alias(t.cast(t.lit(None), "BIGINT"), "__row", quoted=False))
        grouped_cols += [t.alias(t.func("coalesce", t.agg("sum", t.col(c, "s")), t.lit(0)), c) for c in every]
        if self.grouped:
            grouped_cols.append(t.alias(t.agg("max", t.col(THERE, "s")), THERE))
            if self.counting:
                grouped_cols.append(t.alias(has(lambda x: t.agg("max", x)), HAS))
        grouped = t.select(grouped_cols, t.subquery(_stack_t(keys, readings, self.grouped, bool(marks)), "s"),
                           where=t.not_(t.is_null(t.col("__entity", "s", quoted=False))),
                           group_by=[*key_cols(), t.col("__entity", "s", quoted=False)])
        numbered = t.window(t.func("row_number"), order=[t.ordered(t.col(c, "s")) for c in every])
        row_number: exp.Expr = numbered if sets == 1 else t.plus(t.times(numbered, t.lit(sets)), t.lit(n))
        single_cols: list[Piece] = [t.alias(t.col(k, "s", quoted=False), f"u{k}", quoted=False) for k in keys]
        single_cols.append(t.alias(t.col("__entity", "s", quoted=False), "__entity", quoted=False))
        single_cols.append(t.alias(row_number, "__row", quoted=False))
        single_cols += [t.alias(t.func("coalesce", t.col(c, "s"), t.lit(0)), c) for c in every]
        if self.grouped:
            single_cols.append(t.alias(t.lit(1), THERE))
            if self.counting:
                single_cols.append(t.alias(has(lambda x: x), HAS))
        single = t.select(single_cols, t.subquery(_stack_t(keys, readings, marks=bool(marks)), "s"), where=t.is_null(t.col("__entity", "s", quoted=False)))
        return t.cte(name, t.union_all([grouped, single]))

    def noise_join_t(self, final: str, moments: list[Moment]) -> list[exp.Join]:
        """How the answer's last CTE reads the moments: each CTE by its keys, or its one row when it keeps none."""
        joins: list[exp.Join] = []
        for m in moments:
            if m.keys:
                on = t.and_(*(self.d.same_t(t.col(f"k{j}", final, quoted=False), t.col(f"nk{j}", m.name, quoted=False)) for j in m.keys))
                joins.append(t.join(t.table(m.name), on, "LEFT"))
            else:
                joins.append(t.join(t.table(m.name), how="CROSS"))
        return joins

    def noise_intervals_t(self, exprs: dict[str, exp.Expr], insts: dict[Inst, str], read: dict[Inst, Reading], merged: bool,
                          final: str, as_sql: Callable[[str, exp.Expr], exp.Expr], entities: bool = False) -> Intervals:
        """The interval columns of the requested measures: value ∓ z sqrt(|V|), V by the delta method over the moments of
        the instances in `read` (the parts read per entity); a measure of instances without an entity only, its value
        twice; any other, empty, with the reason. `entities`: the entities behind each row of a measure over groups are
        counted too (noise_small.py), the rows of few values that one is alone with, and the rows whose threshold sits between tied scores marked (noise_tied.py)."""
        assert self.q.intervals is not None
        z = level_z(self.q.intervals)
        f = self.fraction
        first_scale = None if f is None else self.over_t(1)            # a sample: the process's estimate, each unit's total by its weight
        weighs = {c: (None if i.stratum == "big" else first_scale, i.stratum) for i in read for c in components(self.kind_of(i), insts[i])}
        names = {a: i for i, a in insts.items()}
        sets = key_sets(dict.fromkeys(read.values()))
        where = {c: r.keys for rs in sets.values() for r in rs for c in r.columns}
        ctes = _Names(tuple(range(len(self.by))))
        out: list[exp.Alias] = []
        pairs: dict[str, set[tuple[str, str]]] = {}          # moments' CTE -> its products (a column of its first set, one of its second)
        firsts: dict[str, set[str]] = {}                     # ... its sums of a component (an average's count)
        triples: dict[str, set[tuple[str, str, str]]] = {}   # ... its third moments (is_few_sampled)
        counted: dict[str, set[tuple[str, ...]]] = {}        # ... its numbers of units with a component other than 0
        marked: dict[str, set[str]] = {}                     # ... its marks whose units are counted (noise_small.py)
        few: list[exp.Expr] = []
        judged: list[str] = []
        small: list[tuple[str, exp.Expr]] = []
        tied: list[tuple[str, exp.Expr]] = []
        ties = Ties(self.tied)
        alone: list[tuple[str, exp.Expr]] = []
        bare: list[tuple[str, exp.Expr]] = []                # ... the rows without an interval, for nobody is alone with a value
        logged: list[str] = []
        sampled = f is not None and threshold(f) is not None    # a sample that leaves entities out: its cells are judged
        ranged: list[str] = []
        exact: list[str] = []
        without: list[tuple[str, str]] = []
        for n in self.q.measures:
            e = exprs[n]
            low = high = self.d.empty_t()
            used = list(dict.fromkeys(names[c] for c in _valued(e) if c in names and not names[c].raw))
            why = READ_BEFORE if read_before(e, names, len(self.by)) else self._no_interval(used, read, merged)    # a payback alone reads none
            if why is None and all(self.kind_of(i) == "exact" for i in used):
                low = as_sql(n, e)
                high = t.fresh(low)
                exact.append(n)
            elif why is None:
                try:
                    grads = self._gradient(e, dict.fromkeys(i for i in used if self.kind_of(i) != "exact"), insts, first_scale,
                                           lambda c: ctes.of(where[c], where[c]))
                except Rough as r:
                    grads, why = [], f"its formula holds {r}, whose slope is not taken"
                if why is None:
                    terms = []
                    for p, (a, ga) in enumerate(grads):
                        for b, gb in grads[p:]:
                            wa, wb = weighs[a][0], weighs[b][0]      # (of the two strata: no entity is in both, their product is 0)
                            x, y = sorted((a, b), key=lambda c: (where[c], c))     # x of the first key set
                            cte = ctes.of(where[x], where[y])
                            pairs.setdefault(cte, set()).add((x, y) if where[x] != where[y] else (min(a, b), max(a, b)))
                            factors: list[exp.Expr] = []
                            if a != b:
                                factors.append(t.lit(2))
                            for g in (ga, gb):
                                if not _one(g):
                                    factors.append(t.paren(t.fresh(g)))
                            factors.append(t.func("coalesce", t.col(_pair(a, b), cte), t.lit(0)))
                            if f is not None and (wa is not None or wb is not None):
                                factors.append(self.over_t(2 if wa is not None and wb is not None else 1))
                            terms.append(_product(*factors))
                    for c, _ in grads:
                        if c.endswith("_s"):
                            firsts.setdefault(ctes.of(where[c], where[c]), set()).add(c[:-2] + "_n")
                    if sampled and grads and len({where[c] for c, _ in grads}) == 1:    # one set of keys: its third moments
                        cte = ctes.of(where[grads[0][0]], where[grads[0][0]])
                        comps = [c for c, _ in grads]
                        firsts.setdefault(cte, set()).update(comps)
                        triples.setdefault(cte, set()).update(thirds(comps))
                        counted.setdefault(cte, set()).add(tuple(sorted(comps)))
                        strata = any(weighs[c][1] for c in comps)       # units that weigh differently: judged by their weighed values
                        few.append(held_t([(c, t.times(t.paren(t.fresh(g)), t.cast(t.fresh(w), "DOUBLE")) if strata and (w := weighs[c][0]) is not None else g)
                                           for c, g in grads], cte))
                        judged.append(n)
                    moving = {c for c, _ in grads}
                    if entities and (over := [i for i in used if over_groups(i) and moving & set(components(self.kind_of(i), insts[i]))]):
                        behind = [(ctes.of(read[i].keys, read[i].keys), mark_of(insts[i]), taken(e, insts[i])) for i in over]
                        for cte, mark, _ in behind:
                            marked.setdefault(cte, set()).add(mark)
                        small.append((n, small_t(behind)))
                    if lone := [i for i in used if self.alone_counted and f"c_{insts[i]}" in self.centred and f"c_{insts[i]}" in moving]:
                        for i in lone:
                            cte = ctes.of(read[i].keys, read[i].keys)
                            marked.setdefault(cte, set()).add(mark_of(insts[i]))
                            firsts.setdefault(cte, set()).add(f"c_{insts[i]}")
                        stood = [Stood(ctes.of(read[i].keys, read[i].keys), marked_units(mark_of(insts[i])), f"nz_s_c_{insts[i]}", t.col(insts[i], final), taken(e, insts[i])) for i in lone]
                        if entities:
                            alone.append((n, few_alone_t(stood)))
                    if entities and (mark_tied := ties.mark([(read[i].cte, taken(e, insts[i])) for i in used if i in read and moving & set(components(self.kind_of(i), insts[i]))])) is not None:
                        tied.append((n, mark_tied))
                    var = _sum(*terms) if terms else t.lit(0)
                    est = as_sql(n, e)

                    def half(v: exp.Expr) -> exp.Expr:
                        return t.times(t.lit(z), t.sqrt(t.func("abs", v)))
                    if self.q.log_scale and (bound := lower_bound(self.m, n, e, names)) is not None:      # above its range by itself
                        low, high = log_ends_t(t.fresh(est), half(t.fresh(var)), bound)
                        logged.append(n)
                    else:
                        low = t.minus(t.paren(t.fresh(est)), half(t.fresh(var)))
                        high = t.plus(t.paren(t.fresh(est)), half(t.fresh(var)))
                    if lone:         # no width, and nobody alone with a value: no interval
                        still = t.and_(bare_t(stood), t.compare(t.paren(t.fresh(var)), "=", t.lit(0)))
                        low, high = (t.case([(t.fresh(still), self.d.null_of_t("DOUBLE"))], end) for end in (low, high))
                        if entities:
                            bare.append((n, t.case([(t.fresh(still), t.lit(1))], t.lit(0))))
                    ranged.append(n)
            if why is not None:
                without.append((n, why))
            out += [t.alias(t.fresh(low), f"{n}{LOW}"), t.alias(t.fresh(high), f"{n}{HIGH}")]
        moments = []
        for (ka, kb), name in ctes.names.items():
            if not pairs.get(name) and not firsts.get(name) and not counted.get(name) and not marked.get(name):      # asked for by a measure whose slope was then not taken
                continue
            if ka == kb:
                moment_cte = self.noise_moments_t(sets[ka], pairs.get(name, set()), firsts.get(name, set()), name,
                                                  triples.get(name), counted.get(name), marked.get(name))
                moments.append(Moment(name, ka, moment_cte))
            else:
                moments.append(self._crossed(name, sets[ka], sets[kb], pairs.get(name, set())))
        return Intervals(out, moments, ranged, exact, without, tuple(few), tuple(judged), tuple(logged), tuple(small), tuple(alone), tuple(bare), tuple(tied), ties.joins_t(self.d, final))

    def _no_interval(self, used: list[Inst], read: dict[Inst, Reading], merged: bool) -> str | None:
        """Why a measure over these instances has no interval (None: it has one, or it is exact)."""
        if not used:
            return NOTHING_READ
        for i in used:
            match self.kind_of(i):
                case "none":
                    return MERGED if merged and i not in self.whynot and (i.per or self.nest(i) or other_values(self.m, i)) else self.why_not(i)
                case "total" | "mean":
                    if merged:
                        return MERGED
                    if i not in read:
                        return unread(i)
                case "exact":
                    pass
                case _ as never:
                    assert_never(never)
        return None

    def _gradient(self, e: exp.Expr, used: dict[Inst, None], insts: dict[Inst, str], scale: exp.Expr | None,
                  at: Callable[[str], str]) -> list[tuple[str, exp.Expr]]:
        """(component, its slope as a tree) for the measure's expression e: an instance's slope for a total; for an average
        a = S / N, the slope times 1 / N for S and times -a / N for N (N from the moments' CTE `at` names for the
        component)."""
        alias = set(insts.values())

        def doubled(node: exp.Expr) -> exp.Expr:       # each column a DOUBLE: integer division nowhere
            if isinstance(node, exp.Column) and not node.table and node.name in alias:
                return exp.cast(node.copy(), "DOUBLE")
            return node
        out: list[tuple[str, exp.Expr]] = []
        for i in used:
            a = insts[i]
            d = slope(e, a)
            if d is None:
                continue
            g = d.transform(doubled)
            match self.kind_of(i):
                case "total":
                    out.append((f"c_{a}", g))
                case "mean":
                    def count(a: str = a) -> exp.Expr:
                        arg: exp.Expr = t.cast(t.col(f"nz_s_c_{a}_n", at(f"c_{a}_s")), "DOUBLE")
                        if f"c_{a}_n" in self.let_in:
                            arg = t.paren(t.minus(arg, t.col(f"nz_o_c_{a}_n", at(f"c_{a}_s"))))
                        if scale is not None:
                            arg = t.times(arg, t.fresh(scale))
                        return t.func("nullif", arg, t.lit(0))
                    out += [(f"c_{a}_s", t.div(t.paren(t.fresh(g)), count())),
                            (f"c_{a}_n", t.div(t.times(t.neg(t.paren(t.fresh(g))), t.cast(t.col(a), "DOUBLE")), count()))]
                case "exact" | "none":
                    pass
                case _ as never:
                    assert_never(never)
        return out


def _repeated_averages(model: Model, names: list[str]) -> list[str]:
    """The measures of `names` that are an average over rows that repeat the entity (a base measure with `agg: avg` on a
    fact of the entity other than its own row): the interval clusters by the entity and does not count the dependence
    within another dimension (a product) of rows that repeat it."""
    out: list[str] = []
    ent = model.entity
    for name in names:
        ref = parse_reference(name, frozenset(model.measures))
        if ref is None or ref.name not in model.measures:
            continue
        for m, _ in refs_under(model, ref.name, tuple(ref.mods)):
            x = model.measures.get(m)
            f = model.facts.get(str(x.fact)) if x is not None and x.base and x.agg == "avg" else None
            if f is not None and f.entity and (ent is None or model.source(f.table) != model.source(ent.table)):
                out.append(name)
                break
    return out


def noise_note(model: Model, level: float, ranged: list[str], exact: list[str], without: list[tuple[str, str]], sampled: bool,
               replicates: int | None = None, posterior: list[str] | None = None, through: list[str] | None = None,
               paired: dict[str, bool] | None = None, more: list[str] | None = None) -> Note:
    """The note of an answer with intervals: what they are, and the measures by what their interval is (`posterior`:
    a shrunk rate's credible interval; `through`: a formula's around a shrunk rate, its ends through the formula; `paired`: a sum's or a
    difference's of two, true where they are of the same trials; `more`:
    what the intervals hold besides, said after what they are: a threshold's noise, a range kept)."""
    entity = model.entity.table if model.entity else "entities"
    how = ("a measure of several instances by the delta method, with their covariance" if replicates is None else
           f"by the Poisson bootstrap: {replicates} replicates, each entity weighted by a Poisson(1) count drawn from its key's hash "
           f"and the replicate, the interval between the replicates' {(1 - level) / 2 * 100:g} % and {(1 + level) / 2 * 100:g} % order statistics")
    parts = [f"{level * 100:g} % intervals (columns __low, __high) from the entities' own totals: each of {entity} one draw, its total in "
             f"the row (however many rows one has, it is one draw); clusters: {entity}; {how}"
             + ("; with `sample`, the sample's error is in the interval too" if sampled else ""), *(more or [])]
    if averages := _repeated_averages(model, ranged):
        parts.append(f"{', '.join(averages)}: an average over rows that repeat {entity}; the interval clusters their rows by {entity}, "
                     "and the dependence within another dimension (a product) is not counted")
    if ranged:
        parts.append(f"{', '.join(ranged)}: with an interval")
    if exact:
        parts.append(f"{', '.join(exact)}: exact (no entity: its value in both columns)")
    if posterior:
        parts.append(f"{', '.join(posterior)}: the credible interval of the shrunk rate, its quantiles (the prior fitted to the rows beside it, "
                     "its own error counted)")
    if through:
        parts.append(f"{', '.join(through)}: the credible interval of the shrunk rate inside it carried through the formula (its value at the rate's "
                     f"two ends)")
    for same in (False, True):
        if ms := [m for m, s in (paired or {}).items() if s == same]:
            parts.append(f"{', '.join(ms)}: two shrunk rates' credible intervals combined, the root of their squared distances "
                         + ("widened as far as two outcomes of the same trials can go against each other" if same else
                            "(the two taken as independent: rates of different trials)"))
    for n, why in without:
        parts.append(f"{n}: no interval ({why})")
    return Note("NOISE", "; ".join(parts))


def within_noise(model: Model, level: float, columns: tuple[str, ...], rows: tuple[tuple[object, ...], ...]) -> list[Note]:
    """WITHIN_NOISE, read from an answer's rows: for each comparison asked (a measure ending in @delta or @relative_change), the
    rows where its interval holds 0, how many of how many."""
    out = []
    for name in columns:
        ref = parse_reference(name, frozenset(model.measures))
        if ref is None or not any(compare_of(m) is not None for m in ref.mods) or f"{name}{LOW}" not in columns:
            continue
        lo, hi = columns.index(f"{name}{LOW}"), columns.index(f"{name}{HIGH}")
        valued = [(r[lo], r[hi]) for r in rows]
        bounds = [(a, b) for a, b in valued if isinstance(a, (int, float)) and isinstance(b, (int, float))]
        if held := sum(1 for a, b in bounds if a <= 0 <= b):
            of = "sample" if (d := weighted_under(model, ref.name)) is not None and d.replicates else "entities' own totals"
            out.append(Note("WITHIN_NOISE", f"{name}: its {level * 100:g} % interval holds 0 in {held} of {len(bounds)} rows: there the change is "
                                            f"within the noise of the {of}, not a rise or a fall"))
    return out
