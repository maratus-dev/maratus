"""A trimmed or capped measure under the bootstrap with the outliers ranked again in every replicate (`intervals` with
`bootstrap`; docs/design/noise.md, step 20).

A total's threshold is moved in each replicate by its entities' pull on it (thresholds.py). That does not say which rows
stay, which a quantile of the rows a trim keeps needs, nor has it a meaning for a trim
`per` a dimension, whose units (an order, a campaign) are not the entities drawn. Here each replicate ranks for itself:

- a unit ranked is there as often as it is drawn: an entity w_e times. A value of a trim's `per` dimension that belongs to
  one entity (an order) comes with it, w_e copies with its own score; where some value holds rows of several entities (a
  campaign), a value is there once, its score the sum over its entities of w_e times their part of it. Which of the two is
  read from the data: whether any value has rows of two entities;
- the threshold is the quantile of the replicate's scores (each as many times as it is there; both sides' of a comparison),
  or the n highest left out;
- each unit's factor f in the replicate: 1 kept, 0 left out (of `drop_largest`, the share of its copies kept), threshold / score of
  one capped. A row counts w_e f times (a cap: its value times f), and the measure's aggregate is taken over those.

R rankings of the scores per group: the cost of a quantile's bootstrap, so only for the measures that need it."""
from __future__ import annotations

from dataclasses import dataclass

from sqlglot import exp

from .. import sqltree as t
from ..model import ENTITY
from ..model.refs import quantile_of
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core
from .noise_kinds import is_extreme, noise_kind, other_values
from .poisson import ROWED, unit_hash_t, weight_t, weighted_agg_t, weighted_quantile_t
from .samples import _is_entity
from .sql import Source
from .trims import SCORE_PLACES


@dataclass(frozen=True, slots=True)
class Rerank:
    """What a replicate ranks again for an instance: the CTE of its rows before the trim (k0 ..., __entity, __unit, v), its
    aggregate over the rows kept, the trim's modifier, the CTEs its scores are named after (the other side's of a
    comparison second) and the keys of the breakdown it ranks within."""
    rows: str
    agg: str
    mod: str
    scores: tuple[str, ...]
    ks: tuple[int, ...]
    kept: str = ""              # of a quantile: the CTE of the rows the answer keeps (k0 ..., __entity, v; beyond.py)
    factors: bool = False       # a capped count of rows: the sum of their factors


def _c(n: str, table: str | None = None) -> exp.Column:
    return t.col(n, table, quoted=False)


def _as(x: Piece, n: str) -> exp.Alias:
    return t.alias(x, n, quoted=False)


class _Reranked(_Core):
    """Which instances rank their outliers again per replicate, their rows and scores, and their values per replicate."""

    def reranks(self, i: Inst) -> bool:
        """Whether an instance's outliers are ranked again in each replicate: under a trim or a cap `per` a dimension, a total
        too; by the entity, one read from the rows a trim keeps, and any inside an inner statement's groups, where a few
        entities move the threshold further than its pull to first order says."""
        if self.q.bootstrap is None or i.trim is None or i.raw or i.square or i.moment is not None or i.window is not None or i.anchor is not None or is_extreme(self.m, i):
            return False
        if self.q.ranks_guarded and self.m.measures[i.trim[1].measure].guard is not None:      # which scores the guard shows is not asked again per replicate
            return False
        if other_values(self.m, i):            # by the units alone with a value, the threshold as given (distinct.py)
            return False
        x, per = self.m.measures[i.measure], self.m.modifiers[i.trim[0]].per
        if x.nested or x.funnel or not self.m.facts[str(x.fact)].entity:
            return False
        agg = i.per[1] if i.per else str(x.agg)
        if i.per:              # an entity's value one row: with a trim by the entity, all of it stays or goes
            return i.per[2] == ENTITY and per is None and self._by_rows(agg)
        if self._by_rows(agg) and not self._each_owned(i):
            return x.on in (None, "started", "ended")
        return per is not None or (self.grouped and noise_kind(self.m, i) in ("total", "mean"))

    def _by_rows(self, agg: str) -> bool:
        return agg in ROWED or quantile_of(agg) is not None

    def _each_owned(self, i: Inst) -> bool:
        """A distinct count whose values each belong to one entity (the entity itself): as many as the entity is drawn."""
        x = self.m.measures[i.measure]
        return x.agg == "count_distinct" and (_is_entity(self.m.facts[str(x.fact)], x.expr) or bool(x.one_entity_per_value))

    def rerank(self, p: str, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str], outliers: str, rank: Inst, partner: str | None,
               kept: Source | None) -> list[exp.CTE]:
        """The CTEs of the rows of a part's instances ranked again per replicate, before the trim (`src`: k<j>, __entity,
        __unit for a trim per a dimension, v<alias>; `kept`: after it), and of their scores' parts per entity; what the bootstrap reads of
        them noted (`reranks_of`)."""
        out: list[exp.CTE] = []
        for i in members:
            assert i.trim is not None
            mod = self.m.modifiers[i.trim[0]]
            alias = insts[i]
            cols: list[Piece] = [*(_as(_c(k, "r"), k) for k in own), _as(_c("__entity", "r"), "__entity"),
                                 _as(_c("__entity" if mod.per is None else "__unit", "r"), "__unit"), _as(t.col(f"v{alias}", "r"), "v")]
            out.append(t.cte(f"{p}_{alias}q", src.select(cols, where=t.not_(t.is_null(t.col(f"v{alias}", "r"))))))
            agg = i.per[1] if i.per else "units" if self._each_owned(i) else str(self.m.measures[i.measure].agg)
            factors = mod.kind == "cap" and agg == "count" and not i.per
            self.kinds[i] = "none"                         # not read as a total
            self.reranked[i] = Rerank(f"{p}_{alias}q", "sum" if factors else agg, mod.name, (outliers,) if partner is None else (outliers, partner),
                                      tuple(self.kept(rank)), f"{p}_{alias}k", factors)
            if self.quantile_of_rows(i) is not None:
                assert kept is not None, "a quantile reads the rows the trim keeps"
                out.append(t.cte(f"{p}_{alias}k", kept.select([*(_as(_c(k, "r"), k) for k in own), _as(_c("__entity", "r"), "__entity"), _as(t.col(f"v{alias}", "r"), "v")])))
            for side in self.reranked[i].scores:
                if side not in self.scored:
                    self.scored.add(side)
                    out.append(t.cte(f"{side}u", self._parts_t(side, mod.name, self.reranked[i].ks, rank if side == outliers else None)))
        return out

    def _parts_t(self, side: str, mod_name: str, ks: tuple[int, ...], rank: Inst | None) -> exp.Select:
        """Each ranked unit's score per entity, k<j>, __unit, __entity, __s, `__g` (a row without an entity numbered in its
        unit, a draw of its own) and `__shared`, 1 where some unit of the statement holds rows of two entities."""
        keys = [f"k{j}" for j in ks]
        if self.m.modifiers[mod_name].per is None:
            return t.select([*(_as(_c(k), k) for k in keys), _as(_c("__entity"), "__unit"), _as(_c("__entity"), "__entity"), _as(_c("__s"), "__s"),
                             _as(t.lit(1), "__g"), _as(t.lit(0), "__shared")], t.table(f"{side}s"))
        assert rank is not None, "a trim per a dimension pools no scores"
        f, key = self.fact(rank), self.trim_key_t(mod_name)
        cc = [*self.conds_t(rank), t.not_(t.is_null(t.fresh(key)))]
        sel: list[Piece] = [*(_as(e, f"k{j}") for j, e in self.keys_t(rank)), _as(key, "__unit"), _as(_c("__entity"), "__entity"), _as(self.value_t(rank), "__v")]
        rows = t.select(sel, self.source_t(rank, f.table), where=t.and_(*cc))

        def group(table: str) -> list[Piece]:
            return [*(_c(k, table) for k in keys), _c("__unit", table)]

        def named(table: str) -> list[Piece]:
            return [*(_as(_c(k, table), k) for k in keys), _as(_c("__unit", table), "__unit"), _as(_c("__entity", table), "__entity")]
        entities = t.select([*named("a"), _as(t.agg("sum", _c("__v", "a")), "__s"), _as(t.lit(1), "__g")], t.subquery(rows, "a"),
                            where=t.not_(t.is_null(_c("__entity", "a"))), group_by=[*group("a"), _c("__entity", "a")], having=t.not_(t.is_null(t.agg("sum", _c("__v", "a")))))
        number = t.window(t.func("row_number"), partition=group("a"), order=[t.ordered(_c("__v", "a"))])
        single = t.select([*named("a"), _as(_c("__v", "a"), "__s"), _as(number, "__g")], t.subquery(rows.copy(), "a"),
                          where=t.and_(t.is_null(_c("__entity", "a")), t.not_(t.is_null(_c("__v", "a")))))
        held = t.window(t.agg("sum", t.case([(t.or_(t.not_(t.is_null(_c("__entity", "b"))), t.compare(_c("__g", "b"), "=", t.lit(1))), t.lit(1))], t.lit(0))), partition=group("b"))
        counted = t.select([*named("b"), _as(_c("__s", "b"), "__s"), _as(_c("__g", "b"), "__g"), _as(held, "__m")], t.subquery(t.union_all([entities, single]), "b"))
        shared = t.case([(t.compare(t.window(t.agg("max", _c("__m", "c"))), ">", t.lit(1)), t.lit(1))], t.lit(0))
        return t.select([*named("c"), _as(_c("__s", "c"), "__s"), _as(_c("__g", "c"), "__g"), _as(shared, "__shared")], t.subquery(counted, "c"))

    def _hashed_t(self, columns: list[str], from_: exp.Expr) -> exp.Select:
        """The rows of a relation `h` (__entity, __unit, __g, `columns`) with their unit's two numbers __a, __b: the entity's, a
        row's without one from its unit and its number there."""
        number = t.cast(_c("__g", "h"), "VARCHAR")
        unit = t.concat(t.lit("~"), t.cast(_c("__unit", "h"), "VARCHAR"), t.lit("/"), t.fresh(number))
        name = t.case([(t.not_(t.is_null(_c("__entity", "h"))), t.cast(_c("__entity", "h"), "VARCHAR")),
                       (t.is_null(_c("__unit", "h")), t.concat(t.lit("~"), number))], unit)
        digest = t.select([*(_as(_c(c, "h"), c) for c in columns), _as(t.func("md5", name), "__h")], from_)
        a, b = unit_hash_t(_c("__h", "d"))
        return t.select([*(_as(_c(c, "d"), c) for c in columns), _as(a, "__a"), _as(b, "__b")], t.subquery(digest, "d"))

    def reranked_t(self, i: Inst, cte: str, written: set[str]) -> list[exp.CTE]:
        """The CTEs of an instance's values per replicate (`cte`: its keys, __r, t), its trim's factors first (`written`: the
        CTEs of scores and factors made so far, one per trim)."""
        r = self.reranked[i]
        mod = self.m.modifiers[r.mod]
        out: list[exp.CTE] = []
        if f"{r.scores[0]}f" not in written:
            written.add(f"{r.scores[0]}f")
            out += self._factors_t(r, written)
        own = [f"k{j}" for j in self.kept(i)]
        once = self.d.computed_once_t
        number = t.window(t.func("row_number"), partition=[*(_c(k, "q") for k in own), _c("__unit", "q"), _c("__entity", "q")], order=[t.ordered(_c("v", "q"))])
        numbered = t.select([*(_as(_c(c, "q"), c) for c in [*own, "__entity", "__unit", "v"]),
                             _as(t.case([(t.is_null(_c("__entity", "q")), number)], t.lit(1)), "__g")], t.table(r.rows, "q"))
        out.append(t.cte(f"{cte}h", self._hashed_t([*own, "__unit", "v"], t.subquery(numbered, "h")), materialized=once))
        on = [*([same] if (same := self.same_keys_t("x", "h", [j for j in self.kept(i) if j in r.ks], keyed=True)) is not None else []),
              t.compare(_c("__unit", "x"), "=", _c("__unit", "h")), t.compare(_c("__r", "x"), "=", _c("n", "b"))]
        factor = t.func("coalesce", _c("__f", "x"), t.lit(1))
        drawn: exp.Expr = weight_t("h", t.plus(_c("n", "b"), t.lit(1)))
        value: exp.Expr = _c("v", "h")
        if mod.kind == "cap":
            value = t.times(t.lit(1.0) if r.factors else t.cast(value, "DOUBLE"), factor)
        else:                  # a whole number of copies (of `drop_largest`, those kept)
            drawn = t.cast(t.func("round", t.times(drawn, factor)), "BIGINT")
        cols: list[Piece] = [*(_as(_c(k, "h"), k) for k in own), _as(_c("n", "b"), "__r"), _as(_c("__a", "h"), "__a"), _as(_c("__b", "h"), "__b"), _as(value, "v"), _as(drawn, "w")]
        rows = t.select(cols, t.table(f"{cte}h", "h"), joins=[t.join(t.table("bn", "b"), how="CROSS"), t.join(t.table(f"{r.scores[0]}f", "x"), t.and_(*on), "LEFT")])
        out.append(t.cte(f"{cte}z", t.select([t.star()], t.subquery(rows, "z"), where=t.compare(_c("w", "z"), ">", t.lit(0))), materialized=once))
        out.append(t.cte(cte, weighted_agg_t(r.agg, [*own, "__r"], t.table(f"{cte}z", "z"))))
        return out

    def _factors_t(self, r: Rerank, written: set[str]) -> list[exp.CTE]:
        """The CTEs of a trim's factors: each side's scores as each replicate draws them (`<x>w`: k<j>, __r, __unit, __s, w), and
        the units whose rows do not count whole (`<x>f`: k<j>, __r, __unit, __f)."""
        mod = self.m.modifiers[r.mod]
        ks = [f"k{j}" for j in r.ks]
        keys = [*ks, "__r"]
        once = self.d.computed_once_t
        out = []
        for side in [s for s in r.scores if f"{s}w" not in written]:
            written.add(f"{side}w")
            hashed = self._hashed_t([*ks, "__unit", "__s", "__shared"], t.table(f"{side}u", "h"))
            w = weight_t("u", t.plus(_c("n", "b"), t.lit(1)))
            drawn: exp.Expr = t.select([*(_as(_c(k, "u"), k) for k in ks), _as(_c("n", "b"), "__r"), *(_as(_c(c, "u"), c) for c in ("__unit", "__s", "__shared")), _as(w, "w")],
                                       t.subquery(hashed, "u"), joins=[t.join(t.table("bn", "b"), how="CROSS")])
            there = t.compare(_c("w", "z"), ">", t.lit(0))
            if mod.per is None:
                body = t.select([*(_as(_c(c, "z"), c) for c in [*keys, "__unit", "__s", "w"])], t.subquery(drawn, "z"), where=there)
            else:              # a unit of one entity in as many copies as it is drawn, one of several once, its score their sum
                together = t.compare(t.agg("max", _c("__shared", "z")), "=", t.lit(1))
                score = t.case([(together, t.agg("sum", t.times(_c("w", "z"), _c("__s", "z"))))], t.agg("sum", _c("__s", "z")))
                times = t.case([(t.fresh(together), t.lit(1))], t.agg("max", _c("w", "z")))
                body = t.select([*(_as(_c(c, "z"), c) for c in [*keys, "__unit"]), _as(t.func("round", score, t.lit(SCORE_PLACES)), "__s"), _as(times, "w")],
                                t.subquery(drawn, "z"), where=there, group_by=[_c(c, "z") for c in [*keys, "__unit"]])
            out.append(t.cte(f"{side}w", body, materialized=once))
        own = r.scores[0]

        def picked(factor: exp.Expr) -> list[Piece]:
            return [*(_as(_c(c, "a"), c) for c in [*keys, "__unit"]), _as(factor, "__f")]
        if mod.drop_largest is not None:            # the copies above it in the order, then its own: how many of them are among the n left out
            before = t.framed(t.agg("sum", _c("w", "s")), partition=[_c(k, "s") for k in keys], order=[t.ordered(_c("__s", "s"), True), t.ordered(_c("__unit", "s"))])
            ranked = t.select([*(_as(_c(c, "s"), c) for c in [*keys, "__unit", "w"]), _as(t.minus(before, _c("w", "s")), "__c")], t.table(f"{own}w", "s"))
            left = t.minus(t.lit(mod.drop_largest), _c("__c", "a"))
            kept = t.case([(t.compare(t.fresh(left), ">=", _c("w", "a")), t.lit(0.0))],
                          t.minus(t.lit(1), t.div(t.cast(t.paren(t.fresh(left)), "DOUBLE"), _c("w", "a"))))
            return [*out, t.cte(f"{own}f", t.select(picked(kept), t.subquery(ranked, "a"), where=t.compare(_c("__c", "a"), "<", t.lit(mod.drop_largest))), materialized=once)]
        joins, conds = [], []
        for side, q in (("h", mod.upper), ("l", mod.drop_below)):
            if q is None:
                continue
            scores: exp.Expr = t.table(f"{own}w", "z")
            if len(r.scores) > 1:
                scores = t.subquery(t.union_all([t.select([_c(c) for c in [*keys, "__s", "w"]], t.table(f"{s}w")) for s in r.scores]), "z")
            on = [*([same] if (same := self.same_keys_t("a", side, list(r.ks))) is not None else []), t.compare(_c("__r", "a"), "=", _c("__r", side))]
            joins.append(t.join(t.subquery(weighted_quantile_t(q, keys, scores, "__s", "w"), side), t.and_(*on), "INNER"))
            conds.append(t.compare(_c("__s", "a"), ">" if side == "h" else "<", _c("t", side)))
        factor: exp.Expr = t.div(_c("t", "h"), t.func("nullif", _c("__s", "a"), t.lit(0))) if mod.kind == "cap" else t.lit(0)
        return [*out, t.cte(f"{own}f", t.select(picked(factor), t.table(f"{own}w", "a"), joins=joins, where=t.or_(*conds)), materialized=once)]
