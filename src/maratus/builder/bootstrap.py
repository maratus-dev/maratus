"""The Poisson bootstrap in one statement (`intervals` with `bootstrap`; docs/design/noise.md, step 3).

Each unit of a cell (an entity, or a row without one) is weighted in replicate r by w_ur, a Poisson(1) count drawn
from its key's md5 and r: two numbers a_u, b_u below P = 2^31 - 1 from the md5's first 16 hex digits (once per unit),
u_ur = (a_u + r * b_u) mod P (for r ≠ r' the pair (u_ur, u_ur') is uniform on the pairs: a pairwise independent
family), and w_ur the number of the Poisson(1) distribution function's thresholds (times P, rounded down) at or below
u_ur: integers only, the same on every database. A measure's value in replicate r is its formula over the replicate's
values: a total sum_u w_ur x_uj (an average: their sum over their count), a quantile, a standard
deviation of the rows each repeated w times (the weight of its unit). Its interval is the
replicates' order statistics at the level's two tails, ranked, not read from a quantile function, so that every
database picks the same replicate."""
from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sqlglot import exp

from .. import sqltree as t
from ..model import ENTITY, Model
from ..model.refs import quantile_of
from ..model.survey import weighted_under
from ..request import HIGH, LOW
from ..resolve import Inst
from ..slopes import taken
from ..sqltree import Piece
from .blocks import found_t, numbered_t, picked_t, sums_t
from .core import _Core
from .noise_few import Stood, bare_t, marked_units
from .noise_kinds import MERGED, NOTHING_READ, READ_BEFORE, THERE, Reading, key_sets, mark_of, noise_kind, other_values, pulls_of, pulls_t, read_before, unread
from .poisson import ROWED, unit_hash_t, weight_t, weighted_agg_t
from .refitted import RowsAgain
from .sql import ADDITIVE_EMPTY, Source, count_to_t
from .survey import changed_t

if TYPE_CHECKING:
    from ..survival import Chain, Chains

RANK_SLACK = 1e-9      # taken off n (1 - L) / 2 before it is rounded up: in floats 200 * 0.025 may be 5.000000000000004, whose ceil is 6
CHAINED = re.compile(r"__s(\d+)[a-z0-9]+")     # a column of a survival chain's CTEs (survival.py): __s<n><what>


def _stack_t(keys: list[str], readings: list[Reading], makers: frozenset[str] = frozenset(), apart: Collection[str] = ()) -> exp.Expr:
    """The readings of one key set stacked, each with every reading's component columns (empty where not its own) and marks (0 there); with
    `makers` (the readings of the parts that make the rows), THERE too, 1 for a unit of theirs; `apart`: noise_kinds.pulls_t."""
    every = [c for rd in readings for c in rd.columns]
    marks = [c for rd in readings for c in rd.marks]
    parts = []
    for rd in readings:
        columns: list[Piece] = [t.col(k, quoted=False) for k in keys]
        columns.append(t.col("__entity", quoted=False))
        columns += [t.col(c) if c in rd.columns else t.alias(t.cast(t.lit(None), "DOUBLE"), c) for c in every]
        columns += [t.col(c) if c in rd.marks else t.alias(t.lit(0), c) for c in marks]
        columns += pulls_t(rd, apart)
        if makers:
            columns.append(t.alias(t.lit(1 if rd.cte in makers else 0), THERE))
        parts.append(t.select(columns, t.table(rd.cte)))
    return t.union_all(parts)


def _named_col(name: str, table: str, quoted: bool) -> exp.Column:
    return t.col(name, table, quoted=quoted)


def _named_alias(x: Piece, name: str, quoted: bool) -> exp.Alias:
    return t.alias(x, name, quoted=quoted)


def by_rows(model: Model, i: Inst) -> bool:
    """Whether the bootstrap reads an instance from its rows, each repeated by its unit's weight: a quantile, a
    standard deviation, of a fact of the entity read from its rows (as noise_kind's totals are); not a minimum or a maximum (noise_kinds.EXTREMES)."""
    x = model.measures[i.measure]
    if (survey := weighted_under(model, i.measure)) is not None and survey.replicates:      # weighted sums per entity: not drawn again as the design is
        return False
    if i.trim is not None:      # of the rows a trim keeps: its outliers ranked again per replicate (reranked.py)
        return False
    if i.per:      # a nested measure per entity: each entity's value one row (a quantile, a standard deviation of the entities' values)
        agg = i.per[1]
        return (i.per[2] == ENTITY and i.window is None and i.anchor is None and not i.framed and not i.rolling and model.entity is not None
                and (x.nested or bool(model.facts[str(x.fact)].entity)) and (agg in ROWED or quantile_of(agg) is not None))
    if x.nested or not model.facts[str(x.fact)].entity:
        return False
    if i.window is not None or i.anchor is not None or x.funnel or x.on not in (None, "started", "ended"):
        return False
    return noise_kind(model, i) == "none" and (x.agg in ROWED or quantile_of(x.agg) is not None)


@dataclass(frozen=True, slots=True)
class Replicated:
    """The requested measures' interval columns, the CTEs they read, the join of their last CTE to the answer's rows, and
    the measures with an interval, exact ones, and those without one (with why). `select`: a replicates statement's
    SELECT (`values`), None when no measure has an interval."""
    columns: list[exp.Alias]
    ctes: list[exp.CTE]
    joins: list[exp.Join]
    ranged: list[str]
    exact: list[str]
    without: list[tuple[str, str]]
    select: exp.Select | None = None
    thin: tuple[str, ...] = ()       # those with one only in the cells where enough entities lie beyond a quantile they read (beyond.py)


class _Bootstrap(_Core):
    """The replicates' weights, totals and formulas, and the order statistics of each measure."""

    def bootstrap_rows_t(self, p: str, src: Source, own: list[str], members: list[Inst], insts: dict[Inst, str]) -> tuple[exp.CTE, list[Inst]] | None:
        """The CTE of a part's rows for its members read by_rows: the keys, the entity, their values; None without any."""
        rowed = [i for i in members if not i.raw and not i.square and by_rows(self.m, i)]
        if not rowed:
            return None
        picked: list[Piece] = [t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in own]
        picked.append(t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False))
        picked += [t.alias(t.col(f"v{insts[i]}", "r"), f"v{insts[i]}") for i in rowed]
        return t.cte(f"{p}_q", src.select(picked)), rowed

    def bootstrap_intervals_t(self, exprs: dict[str, exp.Expr], insts: dict[Inst, str], read: dict[Inst, Reading], rows: dict[Inst, str],
                              merged: bool, final: str, as_sql: Callable[[str, exp.Expr], exp.Expr], replicates: int, level: float,
                              values: bool = False, hidden: dict[str, exp.Expr] | None = None,
                              chains: Chains | None = None, again: RowsAgain | None = None) -> Replicated:
        """The percentile intervals of the requested measures over `bootstrap` replicates (see the module). `values`: a
        replicates statement instead (a difference's intervals, difference_boot.py): per row of the answer (k0 ...) and replicate
        (`__r`), each measure's value in it (`__x0` ..., empty for one exact or without an interval), no order statistics.
        `hidden`: the columns a payback computes over the rows a step before (its running sums, its targets), by name:
        computed again over each replicate's rows (`bh`); a replicate without a payback in the rows counts as later than
        every key of them, so it is ranked last and not left out. `chains`: the statement's survival curves, computed again
        over each replicate's rows (`bc`, their own CTEs over the replicates' values, `bv`). `again`: what a forecast or a
        projection needs to be fitted again to each replicate's rows (refitted.py)."""
        hidden = hidden or {}
        calls = {c.n: c for c in chains.calls} if chains is not None else {}
        linked: dict[int, Chain] = {}       # the survival curves the measures read, computed per replicate
        keys = [f"k{j}" for j in range(len(self.by))]
        names = {a: i for i, a in insts.items()}
        f = self.fraction
        scale = None if f is None else 1 / f
        ranged: list[str] = []
        exact: list[str] = []
        without: list[tuple[str, str]] = []
        formulas: list[exp.Expr] = []            # each measure with an interval: its value in a replicate
        out: list[exp.Alias] = []
        rowed: dict[Inst, str] = {}         # an instance read by its rows -> its CTE of the replicates' values
        steps_before: list[str] = []        # the hidden columns the measures read, computed per replicate
        reranks: list[Inst] = []
        refits: list[str] = []              # the measures fitted again to each replicate's rows (refitted.py)
        ranked: set[str] = set()            # the CTEs of the trims ranked again per replicate, each once
        beyond: dict[Inst, str] = {}        # a quantile read from its rows -> the CTE of the entities beyond it (beyond.py)
        stands: dict[int, exp.Expr] = {}                # a formula that reads a count of values or groups -> whether nobody is alone with one (noise_few.bare_t)
        gated: list[tuple[list[Inst], bool]] = []       # per measure with an interval: the quantiles it reads, whether over the answer's rows
        censored: list[int] = []            # the formulas that read them (a payback): a replicate without one ranked last
        sets = key_sets(dict.fromkeys(read.values()))      # the readings by the keys they keep: each set's units weighted apart
        every = tuple(range(len(self.by)))
        others = [k for k in sets if k != every]
        suffix = {every: "", **{k: str(n) for n, k in enumerate(others, 1)}}      # the CTEs' names: bs for the answer's keys, bs1, bs2 ...
        totals = {i: f"bs{suffix[r.keys]}" for i, r in read.items()}
        for m in self.q.measures:
            e = exprs[m]
            before = sorted({c.name for c in e.find_all(exp.Column) if not c.table and c.name in hidden})
            if any(read_before(hidden[h], names, len(self.by)) for h in before):      # one that reads another computed a step before
                before = []
            curves = _curves(e, calls, names, len(self.by))
            chained = [c.name for c in e.find_all(exp.Column) if not c.table and CHAINED.fullmatch(c.name)] if curves else []
            used = list(dict.fromkeys(names[c.name] for x in (e, *(hidden[h] for h in before), *(y for k in curves for y in _parts(k)))
                                      for c in x.find_all(exp.Column) if not c.table and c.name in names and not names[c.name].raw))
            refit = again is not None and again.fits(m) and read_before(e, [*names, *before, *chained], len(self.by))
            if refit:
                assert again is not None
                before, curves = [], []
                used = list(dict.fromkeys(names[c.name] for c in again.formulas[m].find_all(exp.Column) if not c.table and c.name in names and not names[c.name].raw))
            why = self._why_not(used, read, rows, merged)
            if why is None and not refit and read_before(e, [*names, *before, *chained], len(self.by)):
                why = f"{READ_BEFORE}, not again per replicate"
            if why is None and all(self.kind_of(i) == "exact" for i in used):
                est = as_sql(m, e)
                out += [t.alias(t.fresh(est), f"{m}{LOW}"), t.alias(t.fresh(est), f"{m}{HIGH}")]
                exact.append(m)
            elif why is not None:
                without.append((m, why))
                empty = self.d.empty_t()
                out += [t.alias(t.fresh(empty), f"{m}{LOW}"), t.alias(t.fresh(empty), f"{m}{HIGH}")]
            else:
                for i in used:
                    if i in self.reranked and i not in self.replicated:       # its outliers ranked again in each replicate
                        self.replicated[i] = f"bt{len(self.replicated)}"
                        reranks.append(i)
                rowed.update({i: f"bw{len(rowed) + n}" for n, i in enumerate(dict.fromkeys(i for i in used if i in rows and i not in rowed))})
                steps_before += [h for h in before if h not in steps_before]
                censored += [len(formulas)] if before else []
                linked.update({k.n: k for k in curves})
                refits += [m] if refit else []
                formulas.append(t.col(f"v{refits.index(m)}", "be", quoted=False) if refit else
                                self._replicate_t(e, insts, rowed, totals, final, scale, {**dict.fromkeys(hidden, "bh"), **dict.fromkeys(chained, "bc")}))
                beyond.update({i: f"bm{len(beyond) + n}" for n, i in enumerate(i for i in used if (i in rowed or i in reranks) and i not in beyond
                                                                              and self.quantile_of_rows(i) is not None)})
                gated.append(([i for i in used if i in beyond or i in self.thin], refit or bool(before or curves) or e.find(exp.Window) is not None))
                ranged.append(m)
                at, low, high = len(formulas) - 1, t.col(f"lo{len(formulas) - 1}", "bq"), t.col(f"hi{len(formulas) - 1}", "bq")
                ends: list[exp.Expr] = [low, high]
                if not values and (counts := [self._stood(e, i, insts[i], totals[i], final) for i in used if i in read and mark_of(insts[i]) in read[i].marks]):
                    stands[at] = t.case([(bare_t(counts), t.lit(1))], t.lit(0))
                    if gated[-1][1]:             # over the answer's rows: one such row leaves them all without
                        stands[at] = t.window(t.agg("max", stands[at]), partition=[t.col("n", "x", quoted=False)])
                    still = t.and_(t.compare(t.col(f"z{at}", "bq"), "=", t.lit(1)), t.compare(t.fresh(low), "=", t.fresh(high)))
                    ends = [t.case([(t.fresh(still), self.d.null_of_t("DOUBLE"))], end) for end in ends]
                out += [t.alias(ends[0], f"{m}{LOW}"), t.alias(ends[1], f"{m}{HIGH}")]
        if not formulas:
            return Replicated(out, [], [], ranged, exact, without)
        digits = len(str(replicates - 1))
        bn = t.cte("bn", t.select([t.alias(t.col("n", "x", quoted=False), "n", quoted=False)],
                                  t.subquery(count_to_t(digits), "x"),
                                  where=t.compare(t.col("n", "x", quoted=False), "<", t.lit(replicates))))
        ctes: list[exp.CTE] = [bn]
        makers, drawn = self._drawn(insts, read, rowed, every)
        for k, rs in sets.items():
            ctes += self._totals_t([f"k{j}" for j in k], rs, suffix[k], makers if k == every else frozenset())
        for i, cte in rowed.items():
            ctes += self._rowed_t([f"k{j}" for j in self.kept(i)], i, insts[i], rows[i], cte)
        for i in reranks:
            ctes += self.reranked_t(i, self.replicated[i], ranked)
        kept = [*((f"bs{suffix[k]}", [f"k{j}" for j in k]) for k in sets), *((cte, [f"k{j}" for j in self.kept(i)]) for i, cte in rowed.items()),
                *((cte, [f"k{j}" for j in self.kept(i)]) for i, cte in self.replicated.items())]
        joins = [t.join(t.table("bn", "x"), how="CROSS")]
        for table, ks in kept:
            conditions = [self.d.same_t(t.col(k, table, quoted=False), t.col(k, final, quoted=False)) for k in ks]
            conditions.append(t.compare(t.col("__r", table, quoted=False), "=", t.col("n", "x", quoted=False)))
            joins.append(t.join(t.table(table), t.and_(*conditions), "LEFT"))

        def joins_t() -> list[exp.Join]:
            return [j.copy() for j in joins]

        def key_prefix(table: str) -> list[Piece]:
            return [t.alias(t.col(k, table, quoted=False), k, quoted=False) for k in keys]
        if steps_before:       # a payback's running sums and targets over each replicate's rows, then the first key where one reaches the other
            computed = [t.alias(self._replicate_t(hidden[h], insts, rowed, totals, final, scale), h) for h in steps_before]
            cols: list[Piece] = [*key_prefix(final), t.alias(t.col("n", "x", quoted=False), "__r", quoted=False), *computed]
            ctes.append(t.cte("bh", t.select(cols, t.table(final), joins=joins_t())))
            conditions = [self.d.same_t(t.col(k, "bh", quoted=False), t.col(k, final, quoted=False)) for k in keys]
            conditions.append(t.compare(t.col("__r", "bh", quoted=False), "=", t.col("n", "x", quoted=False)))
            joins.append(t.join(t.table("bh"), t.and_(*conditions), "LEFT"))
        if linked:             # a survival curve over each replicate's rows: its CTEs over the replicates' values, each replicate a curve of its own
            assert chains is not None and chains.axes is not None
            read_by = sorted({c.name for k in linked.values() for y in _parts(k) for c in y.find_all(exp.Column) if not c.table and c.name in names})
            valued = [t.alias(self._replicate_t(exp.column(a, quoted=True), insts, rowed, totals, final, scale), a) for a in read_by]
            cols = [*key_prefix(final), t.alias(t.col("n", "x", quoted=False), "__r", quoted=False), *valued]
            ctes.append(t.cte("bv", t.select(cols, t.table(final), joins=joins_t())))
            curves_again = type(chains)(chains.est, chains.d)
            curves_again.calls, curves_again.axes = list(linked.values()), replace(chains.axes, others=(*chains.axes.others, "__r"))
            more, last = curves_again.ctes_t("bv", "bsv")
            ctes += more
            conditions = [self.d.same_t(t.col(k, "bc", quoted=False), t.col(k, final, quoted=False)) for k in keys]
            conditions.append(t.compare(t.col("__r", "bc", quoted=False), "=", t.col("n", "x", quoted=False)))
            joins.append(t.join(t.table(last, "bc"), t.and_(*conditions), "LEFT"))
        if refits:             # a forecast, a projection: fitted again to each replicate's rows, all of its steps over them
            assert again is not None
            valued_: list[Piece] = []
            for c in again.have:
                a = c.strip('"')
                if a in names and not names[a].raw and self._read_again(names[a], read, rowed):      # empty where the answer's value is
                    there = t.not_(t.is_null(t.col(a, final)))
                    valued_.append(t.alias(t.case([(there, self._replicate_t(exp.column(a, quoted=True), insts, rowed, totals, final, scale))]), a))
                else:
                    valued_.append(t.alias(t.col(a, final, quoted=c != a), a, quoted=c != a))
            ctes.append(t.cte("ba", t.select([*valued_, t.alias(t.col("n", "x", quoted=False), "__r", quoted=False)], t.table(final), joins=joins_t())))
            steps, last, recursive, fitted = again.run(refits, "ba")
            cols = [*(t.col(k, quoted=False) for k in keys), t.col("__r", quoted=False), *(t.alias(fitted[m], f"v{j}", quoted=False) for j, m in enumerate(refits))]
            ctes.append(t.cte("be", t.with_(t.select(cols, t.table(last)), *steps, recursive=recursive)))
            conditions = [self.d.same_t(t.col(k, "be", quoted=False), t.col(k, final, quoted=False)) for k in keys]
            conditions.append(t.compare(t.col("__r", "be", quoted=False), "=", t.col("n", "x", quoted=False)))
            joins.append(t.join(t.table("be"), t.and_(*conditions), "LEFT"))
        for i, cte in beyond.items():
            rows_of, value = (rows[i], t.col(f"v{insts[i]}", "r")) if i in rowed else (self.reranked[i].kept, t.col("v", "r", quoted=False))
            ctes.append(self.beyond_t(cte, rows_of, i, value))
            conditions = [self.d.same_t(t.col(f"k{j}", cte, quoted=False), t.col(f"k{j}", final, quoted=False)) for j in self.kept(i)]
            joins.append(t.join(t.table(cte), t.and_(*conditions), "LEFT") if conditions else t.join(t.table(cte), how="CROSS"))

        def enough(i: Inst) -> exp.Expr:
            if i in beyond:
                return self.beyond_enough_t(beyond[i], i)
            return t.not_(t.is_null(t.col("t", self.replicated[i], quoted=False)))
        formulas = [self.enough_t(v, [(i, insts[i], enough(i)) for i in reads], final, over) for v, (reads, over) in zip(formulas, gated)]
        thin = tuple(m for m, (reads, _) in zip(ranged, gated) if reads)
        replicated = [*(t.alias(v, f"v{j}") for j, v in enumerate(formulas)), *(t.alias(x, f"z{j}") for j, x in stands.items())]
        numbered = [t.alias(t.col("n", "x", quoted=False), "__r")] if values else []
        ctes.append(t.cte("bf", t.select([*key_prefix(final), *numbered, *replicated], t.table(final), joins=joins_t(), where=drawn)))
        if values:
            xs: list[exp.Expr] = [t.col(f"v{ranged.index(m)}", "bf") if m in ranged else self.d.null_of_t("DOUBLE") for m in self.q.measures]
            cols = [*key_prefix("bf"), t.alias(t.col("__r", "bf"), "__r"),
                    *(t.alias(x, f"__x{j}") for j, x in enumerate(xs))]
            select = t.select(cols, t.table("bf"))
            return Replicated(out, ctes, [], ranged, exact, without, select, thin)

        def partition() -> list[exp.Expr]:
            return [t.col(k, "bf", quoted=False) for k in keys]
        ranks: list[Piece] = []
        for j in range(len(formulas)):
            rn = t.window(t.func("row_number"), partition=partition(), order=[t.ordered(t.col(f"v{j}", "bf"))])
            cnt = t.window(t.agg("count") if j in censored else t.agg("count", t.col(f"v{j}", "bf")), partition=partition())
            ranks += [t.alias(rn, f"r{j}"), t.alias(cnt, f"n{j}")]
        cols = [*key_prefix("bf"), *(t.alias(t.col(f"v{j}", "bf"), f"v{j}") for j in range(len(formulas))), *(t.alias(t.col(f"z{j}", "bf"), f"z{j}") for j in stands), *ranks]
        ctes.append(t.cte("br", t.select(cols, t.table("bf"))))
        tail = round((1 - level) / 2, 12)

        def pick(j: int, high: bool) -> exp.Expr:
            def lo() -> exp.Expr:
                rank = t.cast(t.func("ceil", t.minus(t.times(t.col(f"n{j}", "br"), t.lit(tail)), t.lit(RANK_SLACK))), "BIGINT")
                return t.case([(t.compare(rank, "<", t.lit(1)), t.lit(1))], t.fresh(rank))

            def at() -> exp.Expr:
                return t.minus(t.plus(t.col(f"n{j}", "br"), t.lit(1)), t.paren(lo())) if high else lo()
            cond = t.and_(t.not_(t.is_null(t.col(f"v{j}", "br"))), t.compare(t.col(f"r{j}", "br"), "=", at()))
            return t.agg("max", t.case([(cond, t.col(f"v{j}", "br"))]))
        picks: list[Piece] = []
        for j in range(len(formulas)):
            picks += [t.alias(pick(j, False), f"lo{j}"), t.alias(pick(j, True), f"hi{j}")]
        picks += [t.alias(t.agg("max", t.col(f"z{j}", "br")), f"z{j}") for j in stands]
        cols = [*[t.alias(t.col(k, "br", quoted=False), f"bk{k[1:]}", quoted=False) for k in keys], *picks]
        ctes.append(t.cte("bq", t.select(cols, t.table("br"), group_by=[t.col(k, "br", quoted=False) for k in keys])))
        if keys:
            conditions = [self.d.same_t(t.col(k, final, quoted=False), t.col(f"bk{k[1:]}", "bq", quoted=False)) for k in keys]
            answer_join = t.join(t.table("bq"), t.and_(*conditions), "LEFT")
        else:
            answer_join = t.join(t.table("bq"), how="CROSS")
        return Replicated(out, ctes, [answer_join], ranged, exact, without, thin=thin)

    def _read_again(self, i: Inst, read: dict[Inst, Reading], rowed: dict[Inst, str]) -> bool:
        """Whether a replicate has a value of the instance: its totals, its rows or its groups' are read."""
        return self.kind_of(i) in ("total", "mean") and i in read or i in rowed or i in self.replicated

    def _drawn(self, insts: dict[Inst, str], read: dict[Inst, Reading], rowed: dict[Inst, str], every: tuple[int, ...]) -> tuple[frozenset[str], exp.Expr | None]:
        """In an inner statement asked for its replicates (statement_groups.py): (the CTEs of the readings that make its
        rows, the condition of a row that is there in a replicate: a unit that makes it is drawn). A row none of whose units
        is drawn is no group in that replicate, not a group of 0. No condition in the answer's own statement, whose rows
        stay, nor where an instance without an entity makes rows (they are there whatever is drawn)."""
        if not self.grouped:
            return frozenset(), None
        rows = [i for i in insts if not i.raw and self.makes_rows(i) and (self.nest(i) or not self.missing(i)[1])]
        making = [i for i in rows if i in read or i in rowed or i in self.replicated]
        if any(self.kind_of(i) == "exact" for i in rows):
            return frozenset(), None
        makers = frozenset(read[i].cte for i in making if i in read and read[i].keys == every)
        there = [t.compare(t.col(f"t_{THERE}", "bs"), ">", t.lit(0))] if makers else []
        for i in making:
            if (cte := rowed.get(i) or self.replicated.get(i)) is not None:
                there.append(t.not_(t.is_null(t.col("t", cte, quoted=False))))
        return makers, t.or_(*there) if there else None

    def _totals_t(self, keys: list[str], readings: list[Reading], suffix: str = "", makers: frozenset[str] = frozenset()) -> list[exp.CTE]:
        """The CTEs of the units (their components summed over the parts' readings, a row without an entity a unit of its
        own, numbered by its values) with their hash, and of each replicate's totals per keys (`bs`), for the readings
        of one key set (`suffix`: the set's mark on the names, none for the answer's own keys; `makers`: _drawn)."""
        every = [*(c for rd in readings for c in rd.columns), *([THERE] if makers else [])]
        marks = [c for rd in readings for c in rd.marks]        # (noise_kinds.mark_of; their units and the values alone with one are summed unweighted)
        apart = [c for rd in readings for c in rd.columns if c in self.let_in]        # pulls that do not sum to 0: taken off the totals, unweighted
        pulls = [pulls_of(c) for c in apart]
        a, b = unit_hash_t(t.col("__h", "h", quoted=False))
        cols = [*keys, *every, *marks, *pulls]

        def grouped() -> exp.Select:
            columns: list[Piece] = [t.alias(t.col(k, "s", quoted=False), k, quoted=False) for k in keys]
            columns.append(t.alias(t.col("__entity", "s", quoted=False), "__entity", quoted=False))
            columns += [t.alias(t.func("coalesce", t.agg("sum", t.col(c, "s")), t.lit(0)), c) for c in every]
            columns += [t.alias(t.agg("max", t.col(c, "s")), c) for c in marks]
            columns += [t.alias(t.agg("sum", t.col(c, "s")), c) for c in pulls]
            group_by: list[Piece] = [t.col(k, "s", quoted=False) for k in keys]
            group_by.append(t.col("__entity", "s", quoted=False))
            return t.select(columns, t.subquery(_stack_t(keys, readings, makers, apart), "s"),
                            where=t.not_(t.is_null(t.col("__entity", "s", quoted=False))), group_by=group_by)

        def numbered() -> exp.Select:
            columns: list[Piece] = [t.alias(t.col(k, "s", quoted=False), k, quoted=False) for k in keys]
            columns += [t.alias(t.func("coalesce", t.col(c, "s"), t.lit(0)), c) for c in every]
            columns += [t.alias(t.col(c, "s"), c) for c in (*marks, *pulls)]
            rn = t.window(t.func("row_number"), partition=[t.col(k, "s", quoted=False) for k in keys],
                          order=[t.ordered(t.col(c, "s")) for c in every])
            columns.append(t.alias(rn, "__rn", quoted=False))
            return t.select(columns, t.subquery(_stack_t(keys, readings, makers, apart), "s"), where=t.is_null(t.col("__entity", "s", quoted=False)))

        def cols_of(table: str) -> list[Piece]:
            names = [(c, True) for c in (*every, *marks, *pulls)]
            return [*[_named_alias(_named_col(k, table, False), k, False) for k in keys],
                    *[_named_alias(_named_col(c, table, q), c, q) for c, q in names]]

        hashed = t.union_all([
            t.select([*cols_of("g"), t.alias(t.func("md5", t.cast(t.col("__entity", "g", quoted=False), "VARCHAR")), "__h", quoted=False)],
                     t.subquery(grouped(), "g")),
            t.select([*cols_of("t"), t.alias(t.func("md5", t.concat(t.lit("~"), t.cast(t.col("__rn", "t", quoted=False), "VARCHAR"))), "__h", quoted=False)],
                     t.subquery(numbered(), "t")),
        ])
        units_query = t.select([*cols_of("h"), t.alias(a, "__a", quoted=False), t.alias(b, "__b", quoted=False)], t.subquery(hashed, "h"))
        units, join = self._kept_t(units_query, [*cols, "__a", "__b"], "u", frozenset([*every, *marks, *pulls]))
        weighted_cols: list[Piece] = [t.alias(t.col(k, "u", quoted=False), k, quoted=False) for k in keys]
        weighted_cols += [t.alias(t.col("n", "x", quoted=False), "__r", quoted=False),
                          t.alias(weight_t("u", t.plus(t.col("n", "x", quoted=False), t.lit(1))), "__w", quoted=False)]
        weighted_cols += [t.alias(t.col(c, "u"), c) for c in (*every, *marks, *pulls)]
        weighted = t.select(weighted_cols, t.table(f"bu{suffix}", "u"), joins=[join])
        totals: list[Piece] = []
        for c in every:
            drawn: exp.Expr = t.cast(t.col("__w", "z", quoted=False), "DOUBLE")
            if c in self.centred:      # a component that is a change of the value: 0 for a unit drawn once
                drawn = t.paren(t.minus(drawn, t.lit(1)))
            arg = t.times(drawn, t.col(c, "z"))
            total = t.agg("sum", arg)
            totals.append(t.alias(t.minus(total, t.agg("sum", t.col(pulls_of(c), "z"))) if c in apart else total, f"t_{c}"))
        totals += [t.alias(t.agg("sum", t.col(c, "z")), marked_units(c)) for c in marks]
        totals += [t.alias(t.agg("sum", t.col(c, "z")), f"nz_s_{c}") for c in every if marks and c in self.centred]
        bs_cols: list[Piece] = [t.alias(t.col(k, "z", quoted=False), k, quoted=False) for k in keys]
        bs_cols += [t.alias(t.col("__r", "z", quoted=False), "__r", quoted=False), *totals]
        bs_group: list[Piece] = [t.col(k, "z", quoted=False) for k in keys]
        bs_group.append(t.col("__r", "z", quoted=False))
        bs = t.select(bs_cols, t.table(f"bz{suffix}", "z"), group_by=bs_group)
        once = self.d.computed_once_t
        bu, bz = f"bu{suffix}", f"bz{suffix}"
        return [t.cte(bu, units, materialized=once), t.cte(bz, weighted, materialized=once),
                t.cte(f"bs{suffix}", bs)]

    def _rowed_t(self, keys: list[str], i: Inst, alias: str, rows: str, cte: str) -> list[exp.CTE]:
        """The CTE of an instance read by its rows: per keys and replicate, its aggregate over the rows, each repeated by its
        unit's weight (a row without an entity a unit of its own, numbered by its value among the cell's rows, before the entities' of the
        same value: the number is the rows' alone, not the order they are read in)."""
        agg = i.per[1] if i.per else str(self.m.measures[i.measure].agg)      # a nested measure's: over its entities' values
        a, b = unit_hash_t(t.col("__h", "q", quoted=False))

        def keys_of(table: str) -> list[Piece]:
            return [t.alias(t.col(k, table, quoted=False), k, quoted=False) for k in keys]

        numbered_cols: list[Piece] = [*keys_of("q0"), t.alias(t.col("__entity", "q0", quoted=False), "__entity", quoted=False),
                                        t.alias(t.col(f"v{alias}", "q0"), "v", quoted=False)]
        rn = t.window(t.func("row_number"), partition=[t.col(k, "q0", quoted=False) for k in keys],
                      order=[t.ordered(t.col(f"v{alias}", "q0")), t.ordered(t.case([(t.is_null(t.col("__entity", "q0", quoted=False)), t.lit(0))], t.lit(1)))])
        numbered_cols.append(t.alias(rn, "__rn", quoted=False))
        numbered = t.select(numbered_cols, t.table(rows, "q0"), where=t.not_(t.is_null(t.col(f"v{alias}", "q0"))))
        md5_query = t.select(
            [*keys_of("w"), t.alias(t.col("v", "w", quoted=False), "v", quoted=False),
             t.alias(t.func("md5", t.case(
                 [(t.is_null(t.col("__entity", "w", quoted=False)),
                   t.concat(t.lit("~"), t.cast(t.col("__rn", "w", quoted=False), "VARCHAR")))],
                 t.cast(t.col("__entity", "w", quoted=False), "VARCHAR"))), "__h", quoted=False)],
            t.subquery(numbered, "w"))
        rows_hashed_query = t.select(
            [*keys_of("q"), t.alias(t.col("v", "q", quoted=False), "v", quoted=False),
             t.alias(a, "__a", quoted=False), t.alias(b, "__b", quoted=False)],
            t.subquery(md5_query, "q"))
        if self.d.sorted_blocks and (q := 0.5 if agg == "median" else quantile_of(agg)) is not None:
            return self._quantiles_t(keys, self.kept(i), q, rows_hashed_query, cte)
        rows_hashed, join = self._kept_t(rows_hashed_query, [*keys, "v", "__a", "__b"], "h")
        once = self.d.computed_once_t
        hashed = t.cte(f"{cte}h", rows_hashed, materialized=once)
        weighted_cols: list[Piece] = [*keys_of("h"), t.alias(t.col("n", "x", quoted=False), "__r", quoted=False),
                                       t.alias(t.col("v", "h", quoted=False), "v", quoted=False),
                                       t.alias(weight_t("h", t.plus(t.col("n", "x", quoted=False), t.lit(1))), "w", quoted=False)]
        weighted = t.cte(f"{cte}z", t.select(weighted_cols, t.table(f"{cte}h", "h"), joins=[join]), materialized=once)

        final = t.cte(cte, weighted_agg_t(agg, [*keys, "__r"], t.table(f"{cte}z", "z")))
        return [hashed, weighted, final]

    def _quantiles_t(self, keys: list[str], at: list[int], q: float, hashed: exp.Expr, cte: str) -> list[exp.CTE]:
        """The CTEs of a quantile per keys (the breakdown's at `at`) and replicate, from one sort of the rows (blocks.py)."""
        once = self.d.computed_once_t
        rows, sums, picked = f"{cte}h", f"{cte}b", f"{cte}p"
        replicates = (t.join(t.table("bn", "x"), t.compare(t.col("__n", "h", quoted=False), ">", t.lit(0)), "INNER") if self.d.sorted_once else
                      t.join(t.table("bn", "x"), how="CROSS"))
        return [t.cte(rows, numbered_t(keys, hashed), materialized=once), t.cte(sums, sums_t(keys, rows, replicates)), t.cte(picked, picked_t(q, keys, sums)),
                t.cte(cte, found_t(keys, rows, picked, lambda a, b: self.same_keys_t(a, b, at)))]

    def _kept_t(self, select: exp.Expr, cols: list[str], alias: str, quoted: frozenset[str] = frozenset()) -> tuple[exp.Expr, exp.Join]:
        """The units' SELECT and its join to the replicates, numbered in the order of their hashes where the database computes a
        column where it is read (`sorted_once`; `alias`: the units' alias; `quoted`: the columns named quoted)."""
        if not self.d.sorted_once:
            return select, t.join(t.table("bn", "x"), how="CROSS")
        numbered = t.select(
            [*(_named_alias(_named_col(c, "o", c in quoted), c, c in quoted) for c in cols),
             t.alias(t.window(t.func("row_number"), order=[t.ordered(t.col("__a", "o", quoted=False)),
                                                           t.ordered(t.col("__b", "o", quoted=False))]), "__o", quoted=False)],
            t.subquery(select, "o"))
        join = t.join(t.table("bn", "x"), t.compare(t.col("__o", alias, quoted=False), ">", t.lit(0)), "INNER")
        return numbered, join

    def _why_not(self, used: list[Inst], read: dict[Inst, Reading], rows: dict[Inst, str], merged: bool) -> str | None:
        if not used:
            return NOTHING_READ
        for i in used:
            kind = self.kind_of(i)
            if i in self.replicated or i in self.reranked and not merged:
                continue
            if merged and kind == "none" and i not in self.whynot and (i.per or self.nest(i) or other_values(self.m, i)):
                return MERGED
            if kind == "none" and i not in rows and (i in self.whynot or not by_rows(self.m, i)):
                return self.why_not(i)
            if kind != "exact" and merged:
                return MERGED
            if kind != "exact" and i not in read and i not in rows:
                return unread(i)
        return None

    def _stood(self, e: exp.Expr, i: Inst, alias: str, totals: str, final: str) -> Stood:
        """What the count of values or groups `alias` of a measure stands on, for the replicates' rows; `e`: the measure (one that does not read it
        itself, but by a step before, does in every row)."""
        reads = taken(e, alias) if any(c.name == alias and not c.table for c in e.find_all(exp.Column)) else t.lit(1)
        return Stood(totals, marked_units(mark_of(alias)), f"nz_s_c_{alias}", t.col(alias, final), self._replicate_t(reads, {i: alias}, {}, {}, final, None))

    def _replicate_t(self, e: exp.Expr, insts: dict[Inst, str], rowed: dict[Inst, str], totals: dict[Inst, str], final: str,
                     scale: float | None, elsewhere: dict[str, str] | None = None) -> exp.Expr:
        """The measure's value in a replicate: each instance column replaced by its replicate's value (a total, an
        average's sum over its count: from `totals`, the CTE of its key set; an aggregate of the rows); an exact one, and
        any column a condition reads (a guard's), the answer row's own value; a column computed a step before per
        replicate (`elsewhere`: a payback's, a survival curve's), from the CTE named there."""
        names = {a: i for i, a in insts.items()}

        def value(alias: str) -> exp.Expr:
            i = names[alias]
            if i in self.redrawn:          # a replicate weight of a sample design: the value, and its change (none where the sample has no row)
                return changed_t(exp.column(alias, table=final, quoted=True), self.redrawn[i])
            if i in rowed:                 # empty where the answer's value is: a unit of one row drawn twice has a spread of 0
                own = exp.column(alias, table=final, quoted=True)
                return t.paren(t.case([(t.not_(t.is_null(own)), exp.column("t", table=rowed[i]))]))
            if i in self.replicated:       # its groups' values per replicate; empty where the answer's value is
                there: exp.Expr = exp.column("t", table=self.replicated[i])
                if (i.per[1] if i.per else self.m.measures[i.measure].agg) in ADDITIVE_EMPTY:
                    there = t.func("coalesce", there, t.lit(0))
                if scale is not None and self.kind(i) == "scaled":
                    there = t.times(there, t.lit(scale))
                own = exp.column(alias, table=final, quoted=True)
                return t.paren(t.case([(t.not_(t.is_null(own)), there)], self.d.null_of_t("DOUBLE")))
            match self.kind_of(i):
                case "mean":
                    return t.paren(t.div(t.col(f"t_c_{alias}_s", totals[i]),
                                         t.func("nullif", t.col(f"t_c_{alias}_n", totals[i]), t.lit(0))))
                case "total":
                    amount: exp.Expr = t.func("coalesce", t.col(f"t_c_{alias}", totals[i]), t.lit(0))
                    if scale is not None:
                        amount = t.times(amount, t.lit(scale))
                    if f"c_{alias}" in self.centred:
                        amount = t.plus(t.cast(exp.column(alias, table=final, quoted=True), "DOUBLE"), amount)
                    # empty where the answer's value is (a dormant row, a day after as_of), not a total of 0
                    return t.paren(t.case([(t.not_(t.is_null(exp.column(alias, table=final, quoted=True))), amount)]))
                case "exact" | "none":
                    return exp.column(alias, table=final, quoted=True)

        def visit(node: exp.Expr, valued: bool) -> exp.Expr:
            if isinstance(node, exp.Window):     # a calculation over the answer's rows (running, rank ...): over each replicate's rows
                win = node.copy()
                for k in ("this", "order"):
                    if isinstance(node.args.get(k), exp.Expr):
                        win.set(k, visit(node.args[k], valued))
                win.set("partition_by", [exp.column("n", table="x"), *(visit(x, valued) for x in node.args.get("partition_by") or [])])
                return win
            if isinstance(node, exp.Column) and not node.table:
                if node.name in (elsewhere or {}):  # a payback's running sum or target, a curve's product: the replicate's
                    return exp.column(node.name, table=(elsewhere or {})[node.name], quoted=True)
                if node.name not in names:          # another column (a key a condition reads): the answer row's
                    return exp.column(node.name, table=final, quoted=node.this.quoted)
                return value(node.name) if valued and not names[node.name].raw else exp.column(node.name, table=final, quoted=True)
            if isinstance(node, exp.Query):      # a query of its own (the day a state's data start): its columns are its tables'
                return node.copy()
            if isinstance(node, exp.If):
                return exp.If(this=visit(node.this, False), true=visit(node.args["true"], valued))
            new = node.copy()
            for k, v in node.args.items():
                if isinstance(v, exp.Expr):
                    new.set(k, visit(v, valued))
                elif isinstance(v, list):
                    new.set(k, [visit(x, valued) if isinstance(x, exp.Expr) else x for x in v])
            return new
        return visit(e, True)

def _parts(c: Chain) -> list[exp.Expr]:
    """The expressions a survival curve reads over the answer's rows: x, n, and when a row counts."""
    return [exp.maybe_parse(x, dialect="duckdb") for x in (c.x, c.start, c.known) if x]


def _curves(e: exp.Expr, calls: dict[int, Chain], names: dict[str, Inst], keys: int) -> list[Chain]:
    """The survival curves a measure reads that the bootstrap computes again per replicate: none when one of them is not
    (a projection, a window inside x, a column computed a step before), so the measure keeps its note."""
    ns = sorted({int(m.group(1)) for c in e.find_all(exp.Column) if not c.table and (m := CHAINED.fullmatch(c.name))})
    found = [calls[n] for n in ns if n in calls]
    if len(found) < len(ns) or any(c.kind != "survival" or any(y.find(exp.Window) or read_before(y, names, keys) for y in _parts(c)) for c in found):
        return []
    return found
