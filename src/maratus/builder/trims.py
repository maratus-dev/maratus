"""Trims and caps: the ranking instance and the CTE of the outliers of each group."""
from __future__ import annotations

from dataclasses import replace

from sqlglot import exp

from .. import sqltree as t
from ..dialect_trees import STEADY_PLACES
from ..errors import Conflict
from ..model import Fact, Modifier
from ..notes import Unranked
from ..request_query import PER_ENTITY
from ..resolve import Inst, _union, context
from .core import _Core

SCORE_PLACES = STEADY_PLACES     # decimal places of an entity's score in a trim: the comparisons with its quantiles never see the last bit


class _Trims(_Core):
    """Trims and caps: the ranking instance and the CTE of the outliers of each group."""

    def ranking(self, trim: tuple[str, Inst]) -> Inst:
        """Outliers are ranked in the rows of the breakdown without its steps of life: a whale is left out of every step
        of its life, from the measure and from the cohort size alike. In a feature table by the entity's key, every entity
        together (each alone in its row would be its own top 1), as a dimension from a measure ranks them; a trim per a
        dimension below the entity (an order) still ranks within each entity."""
        rank = trim[1]
        own = self.m.modifiers[trim[0]].per is None       # its unit is the entity: a feature table's entity rows rank together
        ends = {self.by[j].name for j in self.window_ends(rank)} if rank.window else ()      # a window that ends at each group's period: ranked in it
        life = tuple(k.name for k in self.by if k.kind == "life" or (k.name in self.q.per and k.name not in ends)    # nor within a group of a nested measure
                     or (own and k.name == self.q.entity_rows)
                     or (self.m.trial is not None and k.name == self.m.trial.name))    # nor within a variant of an experiment: pooled
        if self.q.of_shown:              # the totals row over the rows shown: ranked as that of every row
            life = tuple(k.name for k in self.by)
        out = replace(rank, whole=_union(rank.whole, life)) if life else rank
        if self.m.trial is not None:     # an experiment: the control's value is ranked among the units of every variant too
            out = replace(out, filters=tuple(f for f in out.filters if f != f"__x_{self.m.trial.name}_control"))
        self.ranked.add(out)       # a state ranks by each entity's rows: not read as running totals of every entity together
        if (per := self.m.modifiers[trim[0]].per) is not None:
            self.rank_per.setdefault(out, set()).add(per)       # its rows carry the values it ranks
        return out

    def threshold_t(self, edge: exp.Expr) -> exp.Expr:
        """A trim's threshold `edge` (the column of a group's quantile of `__s`), rounded as the scores are: between two
        equal scores (an entity scored alike on both sides of a comparison) a database's interpolation may give their value
        less a last bit, and the entity on the threshold would be left out. Rounded where it is read, not where it is
        computed: rounding is written out on SQL Server and ClickHouse, which would write the quantile several times."""
        return t.func("round", edge, t.lit(SCORE_PLACES))

    def trim_key_t(self, mod_name: str) -> exp.Column:
        """What a trim or a cap ranks on a row and leaves out (caps): its entity, or its value of the modifier's `per`."""
        per = self.m.modifiers[mod_name].per
        return t.column("__entity") if per is None else t.col(f"__d_{per}")

    def unranked(self, insts: list[Inst]) -> None:
        """The note NOT_RANKED: rows without an entity (a guest's order), or without a value of the trim's `per`, are not
        ranked by any trim or cap; a trim keeps them (as a filter's `not` keeps rows without a value: Looker, Tableau,
        Power BI) or, with `unranked: drop`, leaves them out. Not said of the entity's own table, whose rows all have one, nor
        of a fact whose column is never empty (`not_null`, counted by `check`)."""
        seen: dict[tuple[str, str], list[str]] = {}
        for i in insts:
            if i.trim and (i.trim[0], self.fact(i).name) not in seen:
                mod, f = self.m.modifiers[i.trim[0]], self.fact(i)
                if not self._never_empty(f, mod) and (mod.per is not None or not (self.m.entity and f.table == self.m.entity.table)):
                    seen[(mod.name, f.name)] = []
            if i.trim and (i.trim[0], self.fact(i).name) in seen:
                seen[(i.trim[0], self.fact(i).name)].append(i.measure)
        for (name, fact), measures in seen.items():
            mod, f = self.m.modifiers[name], self.m.facts[fact]
            rows = f"rows of {fact} without " + (f"a value of {mod.per}" if mod.per else f"an entity ({f.entity} empty)")
            what = ", ".join(dict.fromkeys(measures))
            match (mod.kind, mod.unranked):
                case ("cap", _):
                    text = f"{what}: the {rows} are not ranked by {name}: they are not capped, counted as they are"
                case (_, "keep"):
                    text = f"{what}: the {rows} are not ranked by {name}: they are kept, whole (`unranked: drop` on the trim leaves them out)"
                case _:
                    text = f"{what}: the {rows} are not ranked by {name}: they are left out (`unranked: drop` on the trim)"
            note = Unranked("NOT_RANKED", text)
            note.fact, note.guests = fact, mod.per is None
            self.not_ranked[name, fact] = note
            self.notes.append(note)

    def _never_empty(self, f: Fact, mod: Modifier) -> bool:
        """Whether the model says that what the trim ranks is never empty on the fact's rows (`not_null` of the fact)."""
        if mod.per is None:
            return f.entity in f.not_null
        x = self.m.dimensions[mod.per]
        return x.table == f.table and x.expr in f.not_null

    def outliers_t(self, name: str, mod_name: str, rank: Inst, pooled: str | None = None) -> list[exp.CTE]:
        """CTEs: every entity's score per group of the breakdown, then the entities to leave out (marked __hit).
        `pooled`: the other side of a comparison, whose scores (`<pooled>s`) the threshold is read over too."""
        mod, f, js = self.m.modifiers[mod_name], self.fact(rank), self.kept(rank)
        if self.q.sampling.whole is not None:
            raise Conflict(f"sample.whole: {mod_name} finds its threshold among the entities read, and those kept whole are all read while the others are "
                           f"sampled: it would lie too high; ask for {mod_name} with a plain fraction, or without `sample`")
        ks = [f"k{j}" for j in js]
        key = self.trim_key_t(mod_name)      # the entity, or the value of `per` (an order): __unit, scored as __entity
        per = mod.per
        unit = "__entity" if per is None else "__unit"      # never aliased as __entity next to __entity (ClickHouse reads an alias first)
        if rank.window:    # scored on the rows of each answer row's window
            wr = t.subquery(self.windowed_rows_t(rank, [(self.value_t(rank), "__v")], key), "y")
            rows = t.subquery(t.select([t.star()], wr, where=t.not_(t.is_null(t.column(unit, "y")))), "a")
        else:
            sel: list[exp.Expr] = [*(t.alias(e, f"k{j}", quoted=False) for j, e in self.keys_t(rank)),
                                   key if per is None else t.alias(key, "__unit", quoted=False), t.alias(self.value_t(rank), "__v", quoted=False)]
            cc = [*self.conds_t(rank), t.not_(t.is_null(t.fresh(key)))]
            rows = t.subquery(t.select(sel, self.source_t(rank, f.table), where=t.and_(*cc)), "a")
        by = [*(t.column(k) for k in ks), t.column(unit)]
        # a score rounded to SCORE_PLACES: Trino and ClickHouse compute the CTE again at each reference, adding in another order,
        # and a score at the quantile must not be kept in one read and left out in the other (round first)
        grouped: list[exp.Expr] = [*(t.column(k) for k in ks), t.column("__entity")] if unit == "__entity" else [
            *(t.column(k) for k in ks), t.alias(t.column("__unit"), "__entity", quoted=False)]
        score = t.select([*grouped, t.alias(t.func("round", t.agg("sum", t.column("__v")), t.lit(SCORE_PLACES)), "__s", quoted=False)],
                         rows, group_by=by, having=t.not_(t.is_null(t.agg("sum", t.column("__v")))))
        if (shown := self.guard_holds_t(mod_name, rank)) is not None:
            own = t.compare(t.column("__entity", "h"), "=", t.column("__entity", "a"))
            groups = self.same_keys_t("h", "a", js, keyed=True)
            same = own if groups is None else t.and_(groups, own)
            score = t.select([t.star("a")], t.subquery(score, "a"), joins=[t.join(t.subquery(shown, "h"), same, "INNER")])
        return [t.cte(f"{name}s", score), self.cut_t(name, mod_name, js, pooled)]

    def guard_holds_t(self, mod_name: str, rank: Inst) -> exp.Select | None:
        """(k<j>, __entity): the units whose score the guard of the ranking measure shows, asked per unit and group as in a row of the answer broken down by
        the unit: an inner statement; None without a guard. The others have no score: DAX's BLANK, which no quantile counts."""
        if self.m.measures[rank.measure].guard is None or not self.q.ranks_guarded:
            return None
        js, unit = self.kept(rank), self.m.modifiers[mod_name].per or PER_ENTITY
        keys = [self.q.by[j] for j in js]
        added = [unit] if unit not in keys else []
        q = replace(self.q, measures=(rank.measure,), by=(*keys, *added), filters=tuple(self.filters(rank)), on_axes=tuple(self.on_axes(rank)), on_parts=tuple(self.on_parts(rank)),
                    filter_trees=tuple(w for _, w in self.filter_trees(rank)), sort=None, limit=None, totals=False, subtotals=(), sets=(), fill=False, min_group=False, kept=None,
                    of_shown=False, merging=None, having=(), formulas=(), per=(*self.q.per, *added), left_out=False, other=None, frame=None, entity_rows=None, guards=True)
        from ..statement import _statement  # the statement is built from the builder's pieces: imported when used
        sql, notes, empty = _statement(self.m, q, self.tables, self.d, ctx=replace(context(rank), whole=(), keep=None, pool=None), info={})
        self.notes.extend(n for n in notes if n.code == "GUARD" and n not in self.notes)
        value = t.compare(t.lit(1), "=", t.lit(0)) if empty else t.and_(t.not_(t.is_null(t.col(rank.measure, "s"))), t.not_(t.is_null(t.col(unit, "s"))))
        return t.select([*(t.alias(t.col(k, "s"), f"k{j}", quoted=False) for j, k in zip(js, keys)), t.alias(t.col(unit, "s"), "__entity", quoted=False)],
                        t.subquery(sql, "s"), where=value)

    def cut_t(self, name: str, mod_name: str, js: list[int], pooled: str | None = None) -> exp.CTE:
        """The CTE of the entities to leave out (marked __hit; a cap: their factor __f), read from the scores of the groups by the
        keys `js` (`<name>s`: k<j>, __entity, __s)."""
        mod, ks = self.m.modifiers[mod_name], [f"k{j}" for j in js]
        capped = mod.kind == "cap"
        out: list[exp.Expr] = [*(t.column(k, "a") for k in ks), t.column("__entity", "a"), t.alias(t.lit(1), "__hit", quoted=False),
                               *([t.alias(t.div(self.threshold_t(t.column("__qh", "q")), t.func("nullif", t.column("__s", "a"), t.lit(0))), "__f", quoted=False)]
                                 if capped else [])]   # capped: rows scaled so the entity sums to __qh
        if mod.drop_largest is not None and not capped:
            ranked = t.select([*(t.column(k) for k in ks), t.column("__entity"),
                               t.alias(t.window(t.func("row_number"), partition=[t.column(k) for k in ks],
                                                 order=[t.ordered(t.column("__s"), True), t.ordered(t.column("__entity"))]), "__rn", quoted=False)],
                              t.table(f"{name}s"))
            body = t.select(out, t.subquery(ranked, "a"), where=t.compare(t.column("__rn", "a"), "<=", t.lit(mod.drop_largest)))
            return t.cte(name, body, materialized=self.d.once_t)
        qs: list[exp.Expr] = []
        conds: list[exp.Expr] = []
        if mod.upper is not None:
            qs.append(t.alias(self.d.quantile_t("__s", mod.upper), "__qh", quoted=False))
            conds.append(t.compare(t.column("__s", "a"), ">", self.threshold_t(t.column("__qh", "q"))))
        if mod.drop_below is not None:
            qs.append(t.alias(self.d.quantile_t("__s", mod.drop_below), "__ql", quoted=False))
            conds.append(t.compare(t.column("__s", "a"), "<", self.threshold_t(t.column("__ql", "q"))))
        # a cap keeps every entity: the ones above the threshold get a factor that brings their sum down to it
        scored: exp.Expr = t.table(f"{name}s")
        if pooled:
            scored = t.subquery(t.union_all([t.select([*(t.column(k) for k in ks), t.column("__s")], t.table(f"{side}s")) for side in (name, pooled)]), "u")
        per_group = t.select([*(t.column(k) for k in ks), *qs], scored, group_by=[t.column(k) for k in ks])
        joins = [t.join(t.subquery(per_group, "q"), self.same_keys_t("a", "q", js))] if ks else [t.join(t.subquery(per_group, "q"), how="CROSS")]
        return t.cte(name, t.select(out, t.table(f"{name}s", "a"), where=t.or_(*conds), joins=joins), materialized=self.d.once_t)


def other_side(trim: tuple[str, Inst]) -> tuple[str, Inst] | None:
    """The same trim (cap) on the other side of a comparison, whose scores its threshold is read over too (Inst.pool), so
    that both sides are cut at one; None outside a comparison."""
    name, rank = trim
    return (name, replace(rank, shift=rank.pool[0], pool=(rank.shift,))) if rank.pool else None
