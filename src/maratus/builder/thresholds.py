"""The noise of a trim's or a cap's threshold in an interval (`intervals`; docs/design/noise.md, step 15).

A trim leaves out the entities whose score is above the q-quantile Q of the scores in their group; a cap brings them
down to Q. Q is read from the same data, so it moves with the draw: taken as given, the interval of a trimmed or
capped measure is too narrow (a 95 % interval held the truth in 87 % of simulated data sets). Each entity's influence
on Q is counted as well (the delta method of a statistic with a sample quantile inside: Serfling 1980, 2.5; the
trimmed mean's variance this gives is Yuen's winsorized one, Yuen 1974, Charette 2025 eq. 7):

    an entity's component  x_e 1{kept}  (a cap: x_e min(1, Q / s_e))  gets  + D * S * (p - 1{s_e <= Q})

summed over the entity's scores in the group (two, one per side, when a comparison pools the threshold), with p the
share of the scores at or below Q, S = 1 / (n f(Q)) the spacing of the scores at Q (the scores per unit of score
inverted) and D the slope of the instance's total along Q:

- a trim: D S = c, the instance's mean value at the threshold among the group's entities (x_e = s_e, the ranking
  measure itself: c = Q; x_e = 1, a count of the entity: c = 1), from a local linear fit of x on s over the kept
  entities nearest Q (Hall and Sheather's bandwidth); no density at all. For the ranking measure this is the
  winsorized sample: each trimmed entity counts as Q, each kept one as itself, less (1 - p) Q.
- a cap: D = sum over the capped entities of x_e / s_e (their number, for the ranking measure), and S read from the
  order statistics around Q (Siddiqui's estimate with Hall and Sheather's bandwidth, Koenker 2005, 3.4): the
  winsorized mean's variance holds the density at Q, unlike the trimmed mean's.
  A mean's second component, the number of its values, does not move with a cap.
- a bottom quantile the same with the sign turned.
- `drop_largest`: a fixed number left out, of a number of entities that varies with the draw: one more above the cut lets the
  next one in, one more below moves nothing. So an entity left out has c, c read at the highest score kept, a kept one 0
  (p = 1; step 31). These pulls sum to c k and not to 0, so they stand in columns of their own too (`o_<component>`):
  what reads a total from the components takes them off, unweighted.

The corrections are rows added to the part's reading per (keys, entity) (`{reading}` = its own rows UNION ALL the
corrections), so the delta method, the Poisson bootstrap (whose replicates then move the threshold by its influence
rather than ranking the entities again) and a difference's influence read them alike.
"""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..model import Modifier
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core
from .noise_kinds import Reading, pulls_of
from .noise_tied import bandwidth_cube, fixed_t, ranked, within_t

LARGEST_LEVEL = 0.99          # the level whose bandwidth a `drop_largest` trim's band takes (its level is n - k over n, known only in the data)


def _c(n: str, table: str | None = None) -> exp.Column:
    """An engine's own column (k0, __entity, __s), unquoted."""
    return t.col(n, table, quoted=False)


def _num(x: exp.Expr) -> exp.Expr:
    return t.cast(x, "DOUBLE")


def _flag(cond: exp.Expr) -> exp.Expr:
    """1 where cond holds, else 0 (no boolean in a SELECT: SQL Server, Oracle)."""
    return t.case([(cond, t.lit(1))], t.lit(0))


class _Thresholds(_Core):
    """The corrections of a trimmed or capped part's reading for its threshold's own noise."""

    def threshold_noise(self, got: tuple[Reading, exp.CTE], trim: tuple[str, Inst], outliers: str, rank: Inst, partner: str | None = None,
                        still: frozenset[str] = frozenset(), whole: str | None = None) -> list[exp.CTE]:
        """The CTEs of a part's reading with its trim's (cap's) threshold counted: the reading as written (renamed
        `<cte>0`), the scores of the groups with their flags (`_k`), each group's threshold statistics (`_g`), each
        cell's slope along the threshold (`_c`), and the reading under its own name with a correction row per (cell,
        scored entity). `outliers`: the trim's CTE (its scores `<outliers>s`); `partner`: the other side's trim, whose
        scores the threshold is pooled with (a comparison). Under a cap: `still`, the components it does not move (a count
        of the entities with a value); `whole`, the CTE of the entities' values before it (the reading's keys, __entity, v), for
        values a cap may change in part (a formula per entity)."""
        reading, read = got
        name = reading.cte
        assert read.alias == name, read.alias
        mod = self.m.modifiers[trim[0]]
        capped = mod.kind == "cap"
        ks = self.kept(rank)
        own = list(reading.keys)
        rs = [j for j in own if j in ks]
        out = [t.cte(f"{name}0", read.this)]
        if (alone := ranked(f"{name}_k", ks, mod, partner)) is not None:
            self.tied[name] = alone
        out.append(t.cte(f"{name}_k", self._scored(ks, outliers, partner, mod.upper, mod.drop_below, mod.drop_largest, capped)))
        out.append(t.cte(f"{name}_g", self._groups(name, ks, mod.upper, mod.drop_below, mod.drop_largest is not None, capped)))
        out.append(t.cte(f"{name}_c", self._cells(name, own, rs, reading.columns, mod.upper is not None or mod.drop_largest is not None,
                                                                              mod.drop_below is not None, capped, whole)))
        apart = [c for c in reading.columns if mod.drop_largest is not None and c not in still]
        self.let_in.update(apart)
        as_read: list[Piece] = [t.star(f"{name}0"), *(t.alias(t.cast(t.lit(0), "DOUBLE"), pulls_of(c)) for c in apart)] if apart else [t.star()]
        out.append(t.cte(name, t.union_all([t.select(as_read, t.table(f"{name}0")),
                                                        self._corrections(reading.marks, name, own, rs, ks, reading.columns, mod, still, apart)])))
        return out

    def _same(self, a: str, b: str, js: list[int]) -> exp.Expr | None:
        return self.same_keys_t(a, b, js, keyed=True)

    def _entries(self, ks: list[int], outliers: str, partner: str | None) -> exp.Expr:
        """Every score of the group: the trim's own (`__own` 1), and the partner's when the threshold is pooled."""
        def side(cte: str, mine: int) -> exp.Select:
            return t.select([*(_c(f"k{j}") for j in ks), _c("__entity"), _c("__s"), t.alias(t.lit(mine), "__own", False)], t.table(f"{cte}s"))
        return t.subquery(side(outliers, 1) if partner is None else t.union_all([side(outliers, 1), side(partner, 0)]), "e")

    def _scored(self, ks: list[int], outliers: str, partner: str | None, top: float | None, bottom: float | None, drop_largest: int | None,
                capped: bool) -> exp.Select:
        """Each score of a group: its entity, its side, whether it is above the top threshold (`__hi`) or below the bottom
        one (`__lo`), its rank from the lowest (`__rn`), the scores of the group (`__n`), the thresholds (`__qh`, `__ql`;
        of `drop_largest`, the highest score kept), and whether it is in the band read around a threshold (`__bh`, `__bl`)."""
        part = [_c(f"k{j}", "e") for j in ks]
        rn = t.window(t.func("row_number"), part, [t.ordered(_c("__s", "e")), t.ordered(_c("__own", "e")), t.ordered(_c("__entity", "e"))])
        cols: list[exp.Expr] = [*(t.alias(_c(f"k{j}", "e"), f"k{j}", False) for j in ks), t.alias(_c("__entity", "e"), "__entity", False),
                                t.alias(_c("__s", "e"), "__s", False), t.alias(_c("__own", "e"), "__own", False), t.alias(rn, "__rn", False)]
        joins: list[exp.Join] = []
        if drop_largest is not None:      # the trim's own outliers: the k highest scores (ties as the trim breaks them)
            hit = t.is_null(_c("__hit", "x"))
            on = t.and_(*([s] if (s := self._same("x", "e", ks)) is not None else []), t.compare(_c("__entity", "x"), "=", _c("__entity", "e")))
            joins.append(t.join(t.table(outliers, "x"), on, "LEFT"))
            cols += [t.alias(_flag(t.not_(t.fresh(hit))), "__hi", False), t.alias(t.lit(0), "__lo", False),
                     t.alias(t.window(t.agg("count"), [t.fresh(p) for p in part]), "__n", False),
                     t.alias(t.window(t.agg("max", t.case([(t.fresh(hit), _c("__s", "e"))])), [t.fresh(p) for p in part]), "__qh", False),
                     t.alias(t.cast(exp.Null(), "DOUBLE"), "__ql", False)]
        else:
            qs: list[exp.Expr] = [*(_c(f"k{j}") for j in ks), t.alias(t.agg("count"), "__n", False)]
            qs.append(t.alias(self.d.quantile_t(_c("__s"), top) if top is not None else t.cast(exp.Null(), "DOUBLE"), "__qh", False))
            qs.append(t.alias(self.d.quantile_t(_c("__s"), bottom) if bottom is not None else t.cast(exp.Null(), "DOUBLE"), "__ql", False))
            g = t.subquery(t.select(qs, self._entries(ks, outliers, partner), group_by=[_c(f"k{j}") for j in ks]), "g")
            joins.append(t.join(g, self._same("g", "e", ks), "INNER") if ks else t.join(g, None, "CROSS"))
            above = t.compare(_c("__s", "e"), ">", self.threshold_t(_c("__qh", "g"))) if top is not None else None
            below = t.compare(_c("__s", "e"), "<", self.threshold_t(_c("__ql", "g"))) if bottom is not None else None
            cols += [t.alias(_flag(above) if above is not None else t.lit(0), "__hi", False), t.alias(_flag(below) if below is not None else t.lit(0), "__lo", False),
                     t.alias(_c("__n", "g"), "__n", False), t.alias(self.threshold_t(_c("__qh", "g")), "__qh", False),
                     t.alias(self.threshold_t(_c("__ql", "g")), "__ql", False)]
        inner = t.select(cols, self._entries(ks, outliers, partner), joins=joins)
        n = _num(_c("__n", "k"))
        r = _num(_c("__rn", "k"))
        kept = t.and_(t.compare(_c("__hi", "k"), "=", t.lit(0)), t.compare(_c("__lo", "k"), "=", t.lit(0)))
        flags: list[exp.Expr] = [t.star("k")]
        if capped:       # the band of every score around the cap's rank: the spacing there
            assert top is not None
            mid: exp.Expr = t.plus(t.lit(1), t.times(t.lit(top), t.paren(t.minus(t.fresh(n), t.lit(1)))))
            flags.append(t.alias(_flag(within_t(r, mid, n, bandwidth_cube(top), 0)), "__bh", False))
        else:
            if top is not None or drop_largest is not None:     # the kept scores nearest the top threshold, from below
                center = (t.minus(t.fresh(n), t.lit(drop_largest)) if drop_largest is not None else
                          t.plus(t.lit(1), t.times(t.lit(top or 0.0), t.paren(t.minus(t.fresh(n), t.lit(1))))))
                cube = bandwidth_cube(LARGEST_LEVEL if drop_largest is not None else top or 0.0)
                flags.append(t.alias(_flag(t.and_(t.fresh(kept), within_t(t.fresh(r), center, t.fresh(n), cube, 1))), "__bh", False))
            if bottom is not None:                       # ... nearest the bottom one, from above
                center = t.plus(t.lit(1), t.times(t.lit(bottom), t.paren(t.minus(t.fresh(n), t.lit(1)))))
                flags.append(t.alias(_flag(t.and_(t.fresh(kept), within_t(t.fresh(r), center, t.fresh(n), bandwidth_cube(bottom), -1))), "__bl", False))
        return t.select(flags, t.subquery(inner, "k"))

    def _groups(self, name: str, ks: list[int], top: float | None, bottom: float | None, drop_largest: bool, capped: bool) -> exp.Select:
        """Per group: the share of scores at or below the top threshold (`__ph`; 1 for `drop_largest`, under which nobody kept moves it), below the bottom one (`__pl`), whether
        each is one that cannot move (`__fh`, `__fl`: noise_tied.fixed_t; never of `drop_largest`, whose next entity is let in whatever its score); a trim's
        band at each threshold (`_bands`), a cap's spacing of the scores at its threshold (`__sp`)."""
        k = f"{name}_k"
        n = _num(t.agg("max", _c("__n")))
        cols: list[exp.Expr] = [*(_c(f"k{j}") for j in ks), t.alias(t.agg("max", _c("__qh")), "__qh", False), t.alias(t.agg("max", _c("__ql")), "__ql", False),
                                t.alias(_num(t.lit(1)) if drop_largest else t.minus(t.lit(1), t.div(_num(t.agg("sum", _c("__hi"))), n)), "__ph", False),
                                t.alias(t.div(_num(t.agg("sum", _c("__lo"))), t.fresh(n)), "__pl", False)]
        cols += [t.alias(fixed_t(q, k), fixed, False) for q, fixed in ((top, "__fh"), (bottom, "__fl")) if q is not None]
        if capped:
            band = t.compare(_c("__bh"), "=", t.lit(1))
            spread = t.minus(t.agg("max", t.case([(band, _c("__s"))])), t.agg("min", t.case([(t.fresh(band), _c("__s"))])))
            cols.append(t.alias(t.div(_num(spread), t.func("nullif", _num(t.minus(t.agg("sum", _c("__bh")), t.lit(1))), t.lit(0))), "__sp", False))
        else:
            for side, q, on in (("h", "__qh", top is not None or drop_largest), ("l", "__ql", bottom is not None)):
                if on:
                    cols += self._bands(side, q)
        return t.select(cols, t.table(k), group_by=[_c(f"k{j}") for j in ks])

    def _bands(self, side: str, q: str) -> list[exp.Expr]:
        """A trim's band at one threshold: its scores of both sides (`__nb`), of its own side (`__no`), and the sums of the
        own side's distances to the threshold, plain and squared (`__t1`, `__t2`), for the local linear fit."""
        band = t.compare(_c(f"__b{side}"), "=", t.lit(1))
        mine = t.and_(t.fresh(band), t.compare(_c("__own"), "=", t.lit(1)))
        dist = t.paren(t.minus(_c("__s"), _c(q)))
        return [t.alias(_num(t.agg("sum", _c(f"__b{side}"))), f"__nb{side}", False),
                t.alias(_num(t.agg("sum", t.case([(mine, t.lit(1))], t.lit(0)))), f"__no{side}", False),
                t.alias(t.agg("sum", t.case([(t.fresh(mine), _num(t.fresh(dist)))])), f"__t1{side}", False),
                t.alias(t.agg("sum", t.case([(t.fresh(mine), t.times(_num(t.fresh(dist)), _num(t.fresh(dist))))])), f"__t2{side}", False)]

    def _cells(self, name: str, own: list[int], rs: list[int], columns: tuple[str, ...], high: bool, low: bool, capped: bool, whole: str | None) -> exp.Select:
        """Per cell of the reading, each component's sums over the own side's band entities at each threshold (x, and x
        times its score's distance to the threshold: `hx_`, `ht_`, `lx_`, `lt_`); a cap's, over its capped entities
        (`hx_`: Q times their values' slope along Q: the capped values themselves, Q times x / s, or, of values a cap may
        change in part, (x - u) Q / (Q - s), u the value before the cap: exact where x is linear in what is capped)."""
        on = t.and_(*([s] if (s := self._same("r", "k", rs)) is not None else []), t.compare(_c("__entity", "r"), "=", _c("__entity", "k")),
                    t.compare(_c("__own", "k"), "=", t.lit(1)))
        cols: list[exp.Expr] = [t.alias(_c(f"k{j}", "r"), f"k{j}", False) for j in own]
        for c in columns:
            x = t.col(c, "r")
            if capped:
                moved: exp.Expr = x
                if whole is not None:
                    at, score = _num(_c("__qh", "k")), _num(_c("__s", "k"))
                    moved = t.times(t.paren(t.minus(x, _num(_c("v", "u")))), t.div(at, t.func("nullif", t.paren(t.minus(t.fresh(at), score)), t.lit(0))))
                cols.append(t.alias(t.agg("sum", t.case([(t.compare(_c("__hi", "k"), "=", t.lit(1)), moved)])), f"hx_{c}"))
                continue
            for side, q, on_side in (("h", "__qh", high), ("l", "__ql", low)):
                if not on_side:
                    continue
                band = t.compare(_c(f"__b{side}", "k"), "=", t.lit(1))
                cols += [t.alias(t.agg("sum", t.case([(band, t.fresh(x))])), f"{side}x_{c}"),
                         t.alias(t.agg("sum", t.case([(t.fresh(band), t.times(t.fresh(x), _num(t.paren(t.minus(_c("__s", "k"), _c(q, "k"))))))])), f"{side}t_{c}")]
        joins = [t.join(t.table(f"{name}_k", "k"), on, "INNER")]
        if whole is not None:
            joins.append(t.join(t.table(whole, "u"), t.and_(*([same] if (same := self._same("u", "r", own)) is not None else []),
                                                          t.compare(_c("__entity", "u"), "=", _c("__entity", "r"))), "INNER"))
        return t.select(cols, t.table(f"{name}0", "r"), joins=joins, group_by=[_c(f"k{j}", "r") for j in own])

    def _corrections(self, marks: tuple[str, ...], name: str, own: list[int], rs: list[int], ks: list[int], columns: tuple[str, ...], mod: Modifier,
                     still: frozenset[str], apart: list[str]) -> exp.Select:
        """A row per (cell, entity scored in its group): each component's correction, its slope along each threshold
        times the entity's pull on it, sum over its scores of (p - 1{s <= Q}), 0 on one that cannot move; of the components `apart` a second time, by itself."""
        high, low, capped = mod.upper is not None or mod.drop_largest is not None, mod.drop_below is not None, mod.kind == "cap"

        def pull(of: exp.Expr, fixed: str | None) -> exp.Expr:
            total = t.agg("sum", of)
            return total if fixed is None else t.case([(t.compare(t.agg("max", _c(fixed, "g")), "=", t.lit(0)), total)], t.lit(0))
        pulls = [*(_c(f"k{j}", "k") for j in ks), t.alias(_c("__entity", "k"), "__entity", False),
                 t.alias(pull(t.plus(t.minus(_c("__ph", "g"), t.lit(1)), _c("__hi", "k")), "__fh" if mod.upper is not None else None), "__ah", False),
                 t.alias(pull(t.minus(_c("__pl", "g"), _c("__lo", "k")), "__fl" if low else None), "__al", False)]
        on_g = self._same("g", "k", ks)
        units = t.select(pulls, t.table(f"{name}_k", "k"), joins=[t.join(t.table(f"{name}_g", "g"), on_g, "INNER") if on_g is not None else t.join(t.table(f"{name}_g", "g"), None, "CROSS")],
                         group_by=[*(_c(f"k{j}", "k") for j in ks), _c("__entity", "k")])
        cols: list[exp.Expr] = [*(t.alias(_c(f"k{j}", "c"), f"k{j}", False) for j in own), t.alias(_c("__entity", "u"), "__entity", False)]
        for c in columns:
            corr: exp.Expr
            if c in still or capped and c.endswith("_n"):            # how many values a mean is of: a cap leaves out none
                corr = t.lit(0)
            elif capped:
                slope = t.times(t.div(_num(t.col(f"hx_{c}", "c")), t.func("nullif", _num(_c("__qh", "g")), t.lit(0))), _c("__sp", "g"))
                corr = t.times(slope, _c("__ah", "u"))
            elif not high:
                corr = t.neg(t.times(self._at(c, "l", "__ql"), _c("__al", "u")))
            else:
                corr = t.times(self._at(c, "h", "__qh"), _c("__ah", "u"))
                if low:
                    corr = t.minus(corr, t.times(self._at(c, "l", "__ql"), _c("__al", "u")))
            cols.append(t.alias(_num(t.func("coalesce", corr, t.lit(0))), c))
        found = {c.alias: c for c in cols if isinstance(c, exp.Alias)}
        pulled = [t.alias(t.fresh(found[c].this), pulls_of(c)) for c in apart]
        cols += [t.alias(t.lit(0), c) for c in marks]            # a pull on the threshold is no value of the entity's rows
        cols += pulled
        on_cg = self._same("c", "g", rs)
        on_cu = self._same("c", "u", rs)
        joins = [t.join(t.table(f"{name}_g", "g"), on_cg, "INNER") if on_cg is not None else t.join(t.table(f"{name}_g", "g"), None, "CROSS"),
                 t.join(t.subquery(units, "u"), on_cu, "INNER") if on_cu is not None else t.join(t.subquery(units, "u"), None, "CROSS")]
        return t.select(cols, t.table(f"{name}_c", "c"), joins=joins)

    def _at(self, c: str, side: str, q: str) -> exp.Expr:
        """A trim's slope of component c along one threshold, in the units of an entity's pull: the mean value of x at
        the threshold among the group's entities, a local linear fit of x on the score over the own side's band
        evaluated at the threshold, over the band's entities of both sides: (sum x - b sum t) / n_b, b the fit's slope
        (0 where the band's scores do not spread: ties)."""
        sx, st = t.col(f"{side}x_{c}", "c"), t.col(f"{side}t_{c}", "c")
        n_o, t1, t2, n_b = _c(f"__no{side}", "g"), _c(f"__t1{side}", "g"), _c(f"__t2{side}", "g"), _c(f"__nb{side}", "g")
        spread = t.paren(t.minus(t.fresh(t2), t.div(t.times(t.fresh(t1), t.fresh(t1)), t.func("nullif", t.fresh(n_o), t.lit(0)))))
        slope = t.case([(t.compare(t.fresh(spread), ">", t.times(t.lit(1e-9), t.fresh(t2))),
                         t.div(t.paren(t.minus(st, t.div(t.times(t.fresh(sx), t.fresh(t1)), t.func("nullif", t.fresh(n_o), t.lit(0))))), t.fresh(spread)))],
                       t.lit(0))
        return t.paren(t.div(t.paren(t.minus(t.func("coalesce", t.fresh(sx), t.lit(0)), t.times(slope, t.func("coalesce", t.fresh(t1), t.lit(0))))),
                             t.func("nullif", t.fresh(n_b), t.lit(0))))
