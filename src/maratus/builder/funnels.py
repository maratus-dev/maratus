"""Funnels: the steps of a journey per key, found greedily in time."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

from sqlglot import exp

from .. import sqltree as t
from ..formula import fill
from ..model import (
    ENTITY,
    Funnel,
)
from ..model.refs import TIME_UNITS
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core
from .elapsed import START_ZONE
from .sql import dim_col_t


@dataclass(frozen=True, slots=True)
class _Gap:
    """No row of exclusion `x` strictly between the times of steps `a` and `b` (numbered from 1)."""
    a: int
    b: int
    x: int


def _gaps(fn: Funnel) -> list[_Gap]:
    """The gaps a journey must keep clear. An exclusion is one between its two steps; a strict order makes one of every row
    between each step and the next (the exclusion numbered after the model's); in any order an exclusion stands between
    the first step and each later one."""
    n = len(fn.steps)
    match fn.order:
        case "ordered":
            return [_Gap(*x.between, e) for e, x in enumerate(fn.exclude)]
        case "strict":
            return [*(_Gap(*x.between, e) for e, x in enumerate(fn.exclude)), *(_Gap(k - 1, k, len(fn.exclude)) for k in range(2, n + 1))]
        case "any":
            return [_Gap(1, k, e) for e in range(len(fn.exclude)) for k in range(2, n + 1)]


def _dim(d: str) -> str:
    """dim_col_t in the text of a model's expression."""
    return f'"__d_{d}"'


class _Funnels(_Core):
    """Funnels: the steps of a journey per key, found greedily in time."""

    def funnel_rows_t(self, p: str, members: list[Inst], insts: dict[Inst, str], keys: Sequence[tuple[int, exp.Expr]], conds: Sequence[exp.Expr],
                      source: exp.Expr, detail: bool = False, detail_columns: tuple[str, ...] = ()) -> tuple[exp.CTE, exp.Subquery]:
        """(CTE, FROM item) of a funnel's instances. The CTE: the rows of any step, each with the time of the next row of
        every later step at or after it (rows at the same time count in either order; with `hold`, rows of the same held
        value only, and a row without one is no step). The item: per key, the start
        (a row of the first step in the period whose window ends by as_of) that reaches the furthest step, the earliest
        among those; its keys are the answer's keys, and v<instance> is 1 when it reached the instance's step.
        The next steps are found greedily: from a start, the earliest row of step 2, then the earliest row of step 3
        at or after that one, and so on, which reaches as far as any choice can.
        With exclusions (or a strict order) the CTE also counts, per row, the excluded rows up to its time (__le) and
        before it (__lt), and for each next step the count before that step's row (__q): a gap between steps a and b is
        clear when the count before b's row is no more than the count up to a's. In any order a step's row is the
        earliest at or after the start, whatever the other steps. A time to convert is the time between two steps of
        the path; among starts that tie as the best, the shortest."""
        fn = self.funnel_of(members[0])
        assert fn
        gaps, n = _gaps(fn), len(fn.steps)
        rows = self._funnel_rows_sql(fn, gaps, keys, conds, source, detail, detail_columns)
        if not detail and self._levels_only(fn, members, keys):
            return t.cte(f"{p}_s", rows), self._funnel_levels(p, fn, members, insts, keys)
        cte = t.cte(f"{p}_s", self._funnel_steps(fn, gaps, rows))
        times: list[tuple[str, str]] = [("s", "__n2")]
        joins: list[exp.Join] = []
        if fn.order == "any":       # each step's earliest row at or after the start
            times = [("s", f"__n{k}") for k in range(2, n + 1)]
        for k in range(3, n + 1) if fn.order != "any" else ():     # the next step's time, looked up at the time the previous step was reached
            extra = [*(f"__q{k}_{g.x}" for g in gaps if g.b == k), *(f"__le{g.x}" for g in gaps if g.a == k - 1)]
            join_cols = ["__key", "__h", "__t", f"__n{k}", *dict.fromkeys(extra)]
            distinct = t.select([t.col(c, quoted=False) for c in join_cols], t.table(f"{p}_s"), distinct=True)
            alias = f"l{k}"
            prev = times[-1]
            on = t.and_(
                t.compare(t.col("__key", alias, quoted=False), "=", t.col("__key", "s", quoted=False)),
                t.compare(t.col("__h", alias, quoted=False), "=", t.col("__h", "s", quoted=False)),
                t.compare(t.col("__t", alias, quoted=False), "=", t.col(prev[1], prev[0], quoted=False)),
            )
            joins.append(t.join(t.subquery(distinct, alias), on, "LEFT"))
            times.append((alias, f"__n{k}"))
        at: list[tuple[str, str]] = [("s", "__t"), *times]                      # the time of step k is at[k - 1]

        def at_col(pair: tuple[str, str]) -> exp.Column:
            return t.col(pair[1], pair[0], quoted=False)

        def before(g: _Gap) -> exp.Expr:                 # the count of excluded rows before step b's row
            return t.col(f"__q{g.b}_{g.x}", "s" if fn.order == "any" or g.b == 2 else f"l{g.b}", quoted=False)

        def upto(g: _Gap) -> exp.Expr:                   # ... up to step a's row
            return t.col(f"__le{g.x}", "s" if g.a == 1 else f"l{g.a + 1}", quoted=False)

        def limit() -> exp.Expr:
            return self._funnel_limit(fn, "s")

        terms: list[exp.Expr] = []
        for k in range(2, n + 1):
            reached = [t.compare(at_col(at[m - 1]), "<=", limit()) for m in (range(2, k + 1) if fn.order == "any" else [k])]
            terms.append(t.and_(*reached, *(t.compare(before(g), "<=", upto(g)) for g in gaps if g.b <= k)))
        level: exp.Expr = t.lit(1)
        for term in terms:
            level = t.plus(level, t.case([(term, t.lit(1))], t.lit(0)))
        start = self._funnel_start(fn, members[0], "s")
        # a key through a bridge has several values on one start: every start that ties as the best (the furthest, the
        # earliest, the smallest other keys) counts the key once in each of its values
        many = {j for j, _ in keys if self.by[j].name in self.bridged_keys(members[0])}
        best: list[exp.Expr] = [level, t.col("__t", "s", quoted=False), *(t.col(f"k{j}", "s", quoted=False) for j, _ in keys if j not in many)]
        best_order: list[exp.Ordered] = [t.ordered(t.fresh(best[0]), desc=True), t.ordered(t.fresh(best[1])),
                                         *(t.ordered(t.fresh(b), desc=None, nulls_last=True) for b in best[2:])]
        ks = [f"k{j}" for j, _ in keys]
        durations = self._funnel_times(fn, members, at, best)
        details = ["__fdate", "__fanch", *(f"__fdc{q}" for q in range(len(detail_columns))), *(f"__ft{k}" for k in range(1, n + 1))] if detail else []
        inner_cols: list[exp.Expr] = [
            *(t.alias(t.col(k, "s", quoted=False), k, quoted=False) for k in ks),
            t.alias(t.col("__entity", "s", quoted=False), "__entity", quoted=False),
            *([t.alias(t.col("__key", "s", quoted=False), "__key", quoted=False)] if many or detail else []),
            t.alias(t.fresh(level), "__level", quoted=False),
            *durations,
            *([t.alias(t.col("__date", "s", quoted=False), "__fdate", quoted=False), t.alias(t.col("__anchor", "s", quoted=False), "__fanch", quoted=False)]
              if detail else []),
            *([t.alias(t.col(f"__dc{q}", "s", quoted=False), f"__fdc{q}", quoted=False) for q in range(len(detail_columns))] if detail else []),
            *([t.alias(t.case([(t.compare(t.fresh(level), ">=", t.lit(k)),
                                     t.col(at[k - 1][1], at[k - 1][0], quoted=False))]), f"__ft{k}", quoted=False) for k in range(1, n + 1)]
              if detail else []),
        ]
        rn = t.window(t.func("rank") if many else t.func("row_number"), partition=[t.col("__key", "s", quoted=False)], order=best_order)
        inner_cols.append(t.alias(rn, "__rn", quoted=False))
        inner = t.select(inner_cols, t.table(f"{p}_s", "s"), joins=joins, where=t.and_(*start))
        spans = [f"__d{m}" for m in range(len(durations))]
        if many:
            tokens = [*ks, "__entity", "__key", "__level", *spans, *details]
            cols = [*(t.alias(t.col(c, "r", quoted=False), c, quoted=False) for c in tokens), t.alias(t.lit(1), "__rn", quoted=False)]
            inner = t.select(cols, t.subquery(inner, "r"), where=t.compare(t.col("__rn", "r", quoted=False), "=", t.lit(1)), distinct=True)
        vals: list[exp.Expr] = []
        m = 0
        for i in members:
            step = self.m.measures[i.measure].funnel[1]   # type: ignore[index]
            if fn.time(i.measure):
                vals.append(t.alias(t.case([(t.compare(t.col("__level", "r", quoted=False), ">=", t.lit(step)), t.col(f"__d{m}", "r", quoted=False))]), f"v{insts[i]}"))
                m += 1
            else:
                vals.append(t.alias(t.case([(t.compare(t.col("__level", "r", quoted=False), ">=", t.lit(step)), t.lit(1))]), f"v{insts[i]}"))
        outer_cols: list[exp.Expr] = [*(t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in ks),
                                      t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False), *vals,
                                      *([t.alias(t.col("__key", "r", quoted=False), "__key", quoted=False)] if many or detail else []),
                                      *([t.alias(t.col(c, "r", quoted=False), c, quoted=False) for c in details] if detail else [])]
        outer = t.select(outer_cols, t.subquery(inner, "r"), where=t.compare(t.col("__rn", "r", quoted=False), "=", t.lit(1)))
        return cte, t.subquery(outer, "r")

    def _funnel_limit(self, fn: Funnel, a: str) -> exp.Expr:
        """The end of the window of a start (a row aliased `a`)."""
        within, unit = fn.within
        return t.plus(t.col("__t", a, quoted=False), t.interval(within, unit.upper()))

    def _funnel_start(self, fn: Funnel, i: Inst, a: str) -> list[exp.Expr]:
        """The conditions on a start (a row aliased `a`): a row of the first step whose window is over by as_of, in the
        period (@ignore(period): every start up to as_of)."""
        d, period = self.d, self.span(i)
        f = self.fact(i)                                   # a window over by as_of (or by the last day of data)
        over: exp.Expr = d.shift_t(self.known_t(f), 1, "day") if self.knows(i) else d.date_t(self.as_of + dt.timedelta(days=1))
        start = [t.col("__s1", a, quoted=False), t.compare(self._funnel_limit(fn, a), "<=", self.funnel_over_t(f, over, a))]
        if period:
            start.append(t.between(t.col("__date", a, quoted=False), d.date_t(period[0]), d.date_t(period[1])))
        return start

    def _funnel_rows_sql(self, fn: Funnel, gaps: list[_Gap], keys: Sequence[tuple[int, exp.Expr]], conds: Sequence[exp.Expr], source: exp.Expr,
                         detail: bool = False, detail_columns: tuple[str, ...] = ()) -> exp.Select:
        """The rows of a funnel: of any step (or exclusion; every row in a strict order), with the answer's keys, the
        key, the held value, the time, the date and a flag per step (__s<k>) and exclusion (__x<e>)."""
        steps = [t.func("coalesce", t.paren(fill(c, _dim)), t.lit(False)) for _, c in fn.steps]
        xs = [t.func("coalesce", t.paren(fill(x.where, _dim)), t.lit(False)) for x in fn.exclude] + ([t.lit(True)] if fn.order == "strict" else [])

        def key() -> exp.Expr:
            return t.col("__entity", quoted=False) if fn.per == ENTITY else dim_col_t(fn.per)

        def held() -> exp.Expr:     # the same value at every step: a journey per key and held value
            return dim_col_t(fn.hold) if fn.hold else t.lit(0)

        fact = self.m.facts[fn.fact]
        rows: list[exp.Expr] = [*(t.alias(t.fresh(e), f"k{j}", quoted=False) for j, e in keys), t.col("__entity", quoted=False),
                                t.alias(key(), "__key", quoted=False), t.alias(held(), "__h", quoted=False),
                                t.alias(self.funnel_clock_t(fact), "__t", quoted=False), t.col("__date", quoted=False),
                                *([t.alias(t.col(own.zone_name, fact.table, quoted=False), START_ZONE, quoted=False)] if (own := fact.own_zone(fact.clock)) is not None else []),
                                *([t.col("__anchor", quoted=False)] if detail else []),
                                *(t.alias(s, f"__s{k}", quoted=False) for k, s in enumerate(steps, start=1)),
                                *(t.alias(x, f"__x{e}", quoted=False) for e, x in enumerate(xs) if gaps),
                                *([t.alias(t.col(f"__d_{c}", fact.table), f"__dc{q}", quoted=False) for q, c in enumerate(detail_columns)] if detail else [])]
        step_where = [t.fresh(s) for s in steps]
        x_where = [t.fresh(x) for x in xs]
        terms: list[exp.Expr] = [t.fresh(c) for c in conds]
        terms.append(t.not_(t.is_null(t.col("__date", quoted=False))))      # a step has a date; the rows may hold others for a measure beside it
        terms.append(t.not_(t.is_null(key())))
        if fn.hold:
            terms.append(t.not_(t.is_null(held())))
        if fn.order != "strict":                      # a strict order reads every row: one between two steps breaks it
            terms.append(t.paren(t.or_(*step_where, *(x_where if gaps else []))))
        return t.select(rows, source, where=t.and_(*terms))

    def _funnel_steps(self, fn: Funnel, gaps: list[_Gap], rows_sql: Piece) -> exp.Select:
        """The query of the funnel's CTE: its rows, each with the time of the next row of every later step (__n<k>) and,
        for the gaps, the counts of excluded rows (see funnel_rows)."""

        def part() -> list[exp.Expr]:
            return [t.col("__key", "r", quoted=False), t.col("__h", "r", quoted=False)]

        def order() -> list[exp.Ordered]:
            return [t.ordered(t.col("__t", "r", quoted=False))]

        nexts = [t.alias(t.framed(t.agg("min", t.case([(t.col(f"__s{k}", "r", quoted=False), t.col("__t", "r", quoted=False))])),
                                         part(), order(), t.REST, "RANGE"), f"__n{k}", quoted=False)
                 for k in range(2, len(fn.steps) + 1)]
        if not gaps:
            return t.select([t.star("r"), *nexts], t.subquery(rows_sql, "r"))
        used = sorted({g.x for g in gaps})

        def count_x(x: int, windowed: bool) -> exp.Expr:
            agg = t.agg("count", t.case([(t.col(f"__x{x}", "r", quoted=False), t.lit(1))]))
            return (t.framed(agg, part(), order(), t.RUNNING, "RANGE") if windowed
                    else t.window(agg, partition=[*part(), t.col("__t", "r", quoted=False)]))

        counts: list[exp.Expr] = [c for x in used for c in (
            t.alias(count_x(x, True), f"__le{x}", quoted=False),
            t.alias(t.minus(count_x(x, True), count_x(x, False)), f"__lt{x}", quoted=False))]
        # the count of excluded rows before the earliest row of step k at or after a row: the least such count among
        # those rows, as it only grows with time
        befores = [t.alias(t.framed(t.agg("min", t.case([(t.col(f"__s{b}", "r", quoted=False), t.col(f"__lt{x}", "r", quoted=False))])),
                                          part(), order(), t.REST, "RANGE"), f"__q{b}_{x}", quoted=False)
                   for b, x in sorted({(g.b, g.x) for g in gaps})]
        inner = t.select([t.star("r"), *counts], t.subquery(rows_sql, "r"))
        return t.select([t.star("r"), *nexts, *befores], t.subquery(inner, "r"))

    def _levels_only(self, fn: Funnel, members: list[Inst], keys: Sequence[tuple[int, exp.Expr]]) -> bool:
        """Whether the database's own aggregate can answer: an ordered funnel without exclusions or times to convert, whose
        answer keys do not come from the start row (none, or attributes of the entity it is counted per)."""
        if not self.d.window_funnel or fn.order != "ordered" or fn.exclude or any(fn.time(i.measure) for i in members):
            return False
        entity = self.m.entity.table if self.m.entity else None
        bridged = self.bridged_keys(members[0])
        fact = self.m.facts[fn.fact]

        def of_entity(j: int) -> bool:
            k = self.by[j]
            dim = self.m.dimensions.get(k.name) if k.kind == "dimension" else None
            if dim is None or dim.measure or dim.take or dim.state or dim.pick or k.name in bridged or fn.per != ENTITY:
                return False
            hops = self.m.route(fact, dim.table)
            return dim.table == entity or bool(hops and any(h.to == entity for h in hops))
        return all(of_entity(j) for j, _ in keys)

    def _funnel_levels(self, p: str, fn: Funnel, members: list[Inst], insts: dict[Inst, str], keys: Sequence[tuple[int, exp.Expr]]) -> exp.Subquery:
        """The FROM item of funnel_rows from the database's own aggregate over the rows in {p}_s: each key's furthest step
        from a start (the best over its held values), with its keys, the same for all its rows."""
        within, unit = fn.within
        start = t.and_(*self._funnel_start(fn, members[0], "r"))
        conds: list[Piece] = [start, *(t.col(f"__s{k}", "r", quoted=False) for k in range(2, len(fn.steps) + 1))]
        level = self.d.funnel_level_t(within * TIME_UNITS[unit], t.col("__t", "r", quoted=False), conds)
        ks = [f"k{j}" for j, _ in keys]
        group: list[tuple[exp.Expr, str]] = [(t.col("__key", "r", quoted=False), "__key"), *[(t.col(k, "r", quoted=False), k) for k in ks]]
        group_cols = [t.alias(t.fresh(e), a, quoted=False) for e, a in group]
        first = t.select([*group_cols, t.alias(t.agg("min", t.col("__entity", "r", quoted=False)), "__entity", quoted=False),
                          t.alias(level, "__level", quoted=False)],
                         t.table(f"{p}_s", "r"), group_by=[*(e for e, _ in group), t.col("__h", "r", quoted=False)])
        if fn.hold:                 # the furthest over the held values
            sql = t.select([*(t.alias(t.col(a, "r", quoted=False), a, quoted=False) for _, a in group),
                            t.alias(t.agg("min", t.col("__entity", "r", quoted=False)), "__entity", quoted=False),
                            t.alias(t.agg("max", t.col("__level", "r", quoted=False)), "__level", quoted=False)],
                           t.subquery(first, "r"), group_by=[t.col(a, "r", quoted=False) for _, a in group])
        else:
            sql = first
        vals = [t.alias(t.case([(t.compare(t.col("__level", "r", quoted=False), ">=", t.lit(self.m.measures[i.measure].funnel[1])),   # type: ignore[index]
                                 t.lit(1))]), f"v{insts[i]}") for i in members]
        cols: list[exp.Expr] = [*(t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in ks),
                                t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False), *vals]
        final = t.select(cols, t.subquery(sql, "r"), where=t.compare(t.col("__level", "r", quoted=False), ">=", t.lit(1)))
        return t.subquery(final, "r")

    def _funnel_times(self, fn: Funnel, members: list[Inst], at: list[tuple[str, str]], best: list[exp.Expr]) -> list[exp.Alias]:
        """The columns __d<m> of the times to convert among the members, in their order: the time from one step's row to a
        later one's (in any order, from the start to the latest row of the steps up to the later one), in the time's
        unit. With `hold`, starts that tie as the best may have other paths (other products): each gets the shortest."""
        out: list[exp.Alias] = []

        def at_col(idx: int) -> exp.Column:
            alias, name = at[idx]
            return t.col(name, alias, quoted=False)
        for i in members:
            tm = fn.time(i.measure)
            if tm is None:
                continue
            end: exp.Expr = at_col(tm.end - 1) if fn.order != "any" or tm.end == 2 else t.func("greatest", *[at_col(j) for j in range(1, tm.end)])
            value: exp.Expr = t.div(t.cast(self.d.seconds_t(end, at_col(tm.start - 1)), "DOUBLE"), t.lit(TIME_UNITS[tm.unit]))
            if fn.hold:
                value = t.window(t.agg("min", value), partition=[t.col("__key", "s", quoted=False), *(t.fresh(b) for b in best)])
            out.append(t.alias(value, f"__d{len(out)}", quoted=False))
        return out
