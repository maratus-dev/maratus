"""Rollups: an instance read from a pre-aggregated table when that gives the same numbers as its rows."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from sqlglot import exp

from .. import sqltree as t
from ..dates import _coarser, _end, _move, _next_start, _start
from ..formula import dimensions_of
from ..kept import Built
from ..model import (
    DAYS_IN,
    LIFECYCLE,
    PART_OF,
    UNIT_OF,
    Rollup,
    value_dims,
)
from ..model.over import with_as_of
from ..model.params import reads
from ..model.zones import built_zone
from ..recorded import record
from ..request import Query, RollupUse, RollupVerdict, chosen
from ..resolve import Inst, _show
from ..sqltree import Piece
from .conditions import filled_t
from .rollup_keys import _RollupKeys
from .sql import REAGG, agg_t, dim_col_t

Column = tuple[str, str, str]        # (aggregate, expression over the fact's rows, column of the rollup)
ONE_DAY = dt.timedelta(days=1)


def partition_key(name: str, month: dt.date) -> str:
    """The key of a partition of a rollup among the days it was built as of: `orders_daily@2026-04`."""
    return f"{name}@{month:%Y-%m}"


def grand_mean_t(n: Piece, v: Piece, partition: Callable[[], list[exp.Expr]]) -> exp.Expr:
    """The weighted grand mean of a standard deviation's groups, SUM(n * mean) / SUM(n) over the part's keys (a window,
    a fresh partition for each of the two windows)."""
    num = t.window(t.agg("sum", t.times(t.fresh(n), t.fresh(v))), partition=partition())
    den = t.func("nullif", t.window(t.agg("sum", t.fresh(n)), partition=partition()), t.lit(0))
    return t.div(num, den)


class _Rollups(_RollupKeys):
    """Rollups: an instance read from a pre-aggregated table when that gives the same numbers as its rows."""

    # --- what a rollup holds: written by rollup_sql, and for the rows after the day it was built as of (lambda)
    def rollup_values_t(self, r: Rollup) -> list[tuple[str, exp.Expr, str]]:
        """The value columns of a rollup: each measure (its `where` inside); for an average its sum under its name and
        the count of its values, `__n_<measure>` (Looker's average from a sum and a count); for a standard deviation its
        count `__n_<measure>`, mean under its name and sum of squares of deviations `__m2_<measure>`; `__rows`; and for
        a measure with `where` the rows it counts, `__rows_<measure>`."""
        out: list[tuple[str, exp.Expr, str]] = []
        for m in r.measures:
            x = self.m.measures[m]
            v = self.value_t(Inst(m))
            e = t.case([(t.paren(filled_t(x.where, dim_col_t)), t.fresh(v))]) if x.where else v
            agg = x.agg
            match agg:
                case "avg":
                    out += [("sum", t.fresh(e), m), ("count", e, f"__n_{m}")]
                case "stddev":
                    out += [("sn", t.fresh(e), f"__n_{m}"), ("sm", t.fresh(e), m), ("sq", e, f"__m2_{m}")]
                case "sum" | "count" | "min" | "max":
                    out.append((agg, e, m))
                case _:
                    raise AssertionError(f"a rollup holds no {agg}")
        out.append(("count", t.star(), "__rows"))
        out += [("count", t.case([(t.paren(filled_t(x.where, dim_col_t)), t.lit(1))]), f"__rows_{m}") for m in r.measures if (x := self.m.measures[m]).where]
        return out

    def rollup_select_t(self, r: Rollup, dates: tuple[dt.date | None, dt.date | None], as_of: dt.date | None = None,
                        keep: frozenset[str] | None = None) -> exp.Select:
        """The rows of a rollup computed from its fact's rows on `dates` (with an open start, the rows without a date
        too; none dated after the builder's as_of, as in any answer), under the names of its table's columns; `as_of`:
        with the column `__as_of`, the day it is built as of; `keep`: only these dimensions (and the anchor day if
        "__anchor" is in it)."""
        f = self.m.facts[r.fact]
        xs = [self.m.measures[m] for m in r.measures]
        kept = [x for x in r.dimensions if keep is None or x in keep]
        anchor = r.cohort and (keep is None or "__anchor" in keep)
        key_dims = list(self.key_dims(r))
        dims = list(dict.fromkeys([*kept, *key_dims, *(d for x in xs for d in (*dimensions_of(x.where), *value_dims(x.expr)))]))
        upto = (dates[0], min(dates[1] or self.as_of, self.as_of))
        columns = list(dict.fromkeys(c for m in r.measures for c in self.used_columns(Inst(m))))
        std = [m for m in r.measures if str(self.m.measures[m].agg) == "stddev"]
        extra: list[tuple[str, exp.Expr]] = self.orphan_extra(r)
        rows = self.fact_select(f, dims, columns, anchor, upto, undated=dates[0] is None, extra_cols=extra,
                                orphan_reads=tuple(self.orphan_routes(r)))
        keys: list[tuple[exp.Expr, str]] = [
            (self.d.trunc_t(r.grain, t.col("__date", quoted=False)) if r.grain != "day" else t.col("__date", quoted=False), r.grain),
            *([(t.col("__anchor", quoted=False), "cohort_day")] if anchor else []),
            *((t.col(f"__d_{x}"), x) for x in kept)]
        values = self.rollup_values_t(r)
        if std:
            std_exprs = {m: self.stddev_value_t(m) for m in std}
            wrap: list[exp.Expr] = [t.star("__f")]
            for m in std:
                e = std_exprs[m]
                wrap.append(t.aliased(t.fresh(e), f"__ru_e_{m}"))
                part = [t.fresh(k) for k, _ in keys]
                wrap.append(t.aliased(t.window(t.agg("avg", t.fresh(e)), partition=part), f"__ru_mu_{m}"))
            source: exp.Expr = t.subquery(t.select(wrap, t.subquery(rows, "__f")), f.table)
            std_cols = {f"__n_{m}": m for m in std} | {m: m for m in std} | {f"__m2_{m}": m for m in std}
            aggs: list[tuple[exp.Expr, str]] = []
            for a, e, c in values:
                if a == "sn":
                    m = std_cols[c]
                    agg: exp.Expr = t.agg("count", t.col(f"__ru_e_{m}"))
                elif a == "sm":
                    m = std_cols[c]
                    agg = t.agg("avg", t.col(f"__ru_e_{m}"))
                elif a == "sq":
                    m = std_cols[c]
                    diff = t.paren(t.minus(t.col(f"__ru_e_{m}"), t.col(f"__ru_mu_{m}")))
                    agg = t.agg("sum", t.times(t.fresh(diff), t.fresh(diff)))
                else:
                    agg = agg_t(a, e, self.d)
                aggs.append((agg, c))
        else:
            source = t.subquery(rows, f.table)
            aggs = [(agg_t(a, e, self.d), c) for a, e, c in values]
        aggs += self.orphan_aggs(r)
        # named outside, so that a name never shadows a column (ClickHouse)
        inner = [*(t.aliased(e, f"__k{n}") for n, (e, _) in enumerate(keys)), *(t.aliased(e, f"__m{n}") for n, (e, _) in enumerate(aggs))]
        outer: list[exp.Expr] = [*(t.alias(t.column(f"__k{n}"), c) for n, (_, c) in enumerate(keys)),
                                 *(t.alias(t.column(f"__m{n}"), c) for n, (_, c) in enumerate(aggs)),
                                 *([t.alias(self.d.date_t(as_of), "__as_of")] if as_of else [])]
        grouped = t.select(inner, source, group_by=[t.fresh(e) for e, _ in keys])
        return t.select(outer, t.subquery(grouped, "__r"))

    def stddev_value_t(self, m: str) -> exp.Expr:
        """The value of a standard deviation measure on a row of its fact (its `where` inside), as a DOUBLE so that
        the mean and M2 are floating on every database (an integer average truncates on SQL Server)."""
        x = self.m.measures[m]
        v = self.value_t(Inst(m))
        e: exp.Expr = t.case([(t.paren(filled_t(x.where, dim_col_t)), t.fresh(v))]) if x.where else v
        return t.cast(e, "DOUBLE")

    # --- reading a rollup
    def rows_counted(self, r: Rollup) -> list[str]:
        """The measures of a rollup with a column `__rows_<measure>`: the rows it counts in a row of the rollup."""
        return [m for m in r.measures if self.m.measures[m].where]

    def rollup_names(self, r: Rollup) -> list[tuple[str, str]]:
        """(column of the rollup, name the conditions and keys read)."""
        return [(r.grain, "__date"), *([("cohort_day", "__anchor")] if r.cohort else []), *((x, f'"__d_{x}"') for x in r.dimensions),
                *((m, f'"__v_{m}"') for m in r.measures), *([("__rows", '"__rows"')] if self.key_dims(r) else []),
                *((f"__rows_{m}", f'"__rows_{m}"') for m in self.rows_counted(r)),
                *((f"__n_{m}", f'"__n_{m}"') for m in r.measures if str(self.m.measures[m].agg) in ("avg", "stddev")),
                *((f"__m2_{m}", f'"__m2_{m}"') for m in r.measures if str(self.m.measures[m].agg) == "stddev"),
                *((col, f'"{col}"') for col, *_ in self.orphan_columns(r))]

    def rollup_rows_t(self, i: Inst) -> exp.Expr:
        """The rows of the instance's rollup under the names the conditions and keys read (__date, __anchor,
        "__d_<dimension>", "__v_<measure>"); when it was built before the last day the instance reads, its periods up to
        that day and the fact's rows from then on, grouped as it is (Cube's lambda pre-aggregation, Looker's union of
        fresh data); with a shift, the dates moved as a fact's copy's."""
        src = self.rollup_source_t(i)
        if not i.shift:
            return src
        r, n, unit = self.rolled[i], i.shift.n, i.shift.unit                   # last month's rows (n = -1) are counted in this month
        names = self.source_names(i, r)

        def moved(name: str) -> exp.Expr:
            return self.d.shift_t(t.col(name, "u", quoted=False), -n, unit) if name in ("__date", "__anchor") else t.column(name, "u")
        cols = [t.aliased(moved(n), n) for _, n in names]
        cols.append(t.aliased(t.col("__date", "u", quoted=False), "__date0"))                   # __date0: the date a window reads
        if r.cohort:
            cols.append(t.aliased(t.col("__anchor", "u", quoted=False), "__anchor0"))           # __anchor0: the row's own cohort (core.own_coh)
        return t.select(cols, t.subquery(src, "u"))

    def rollup_source_t(self, i: Inst) -> exp.Expr:
        """The rows of the instance's rollup, not moved by a shift: completed by the fact's rows where it holds none, and
        joined to the tables of the keys it is grouped by for the dimensions read through them."""
        r = self.rolled[i]
        return self.key_source(self.rollup_source_base_t(i), i, r)

    def rollup_source_base_t(self, i: Inst) -> exp.Expr:
        """The rows of the instance's rollup itself, before the joins of the key dimensions it answers through."""
        r = self.rolled[i]
        names = self.rollup_names(r)

        def pick() -> list[exp.Expr]:
            return [t.aliased(t.col(c, "r"), n) for c, n in names]

        def source(where: exp.Expr | None = None) -> exp.Select:
            return t.select(pick(), t.relation(f"{self.tables.get(r.table, r.table)} AS r"), where=where)

        def date() -> exp.Expr:
            return t.col(r.grain, "r")

        if (day := self.lambdas.get(i)) is not None:      # its whole periods up to its day (and its rows without a date), the rows from then on
            cut, keep = self.cut(r, day), self.tails.get(r.name, frozenset())
            later = self.later_held(r, cut)              # partitions built later than the days before them
            unread = {*(x for x in r.dimensions if x not in keep), *(["cohort_day"] if "__anchor" not in keep else [])}
            # a column no instance completed from it reads is empty in the rows after it (a bare NULL takes the type of the rollup's column)
            fresh = [t.aliased(t.lit(None), n) if c in unread else t.aliased(t.col(c, "r"), n) for c, n in names]
            held = [t.paren(t.and_(t.compare(date(), ">=", self.d.date_t(a)), t.compare(date(), "<=", self.d.date_t(b)))) for a, b in later]
            where = t.paren(t.or_(t.is_null(date()), t.compare(date(), "<", self.d.date_t(cut)), *held))
            tails = [t.select(fresh, t.subquery(self.rows_from_t(r, lo, hi), "r")) for lo, hi in self.gaps(cut, later)]
            return t.union_all([source(where), *tails])
        if (top := self.newest(r)) is not None and top > self.as_of:     # built later: its periods after as_of are not read
            return source(t.paren(t.or_(t.is_null(date()), t.compare(date(), "<=", self.d.date_t(self.as_of)))))
        return source()

    # --- the days a rollup holds: the whole table is built as of one day; a partitioned one, a day per month
    def held_days(self, r: Rollup) -> tuple[dt.date | None, tuple[tuple[dt.date, dt.date], ...]]:
        """(the last day up to which the rollup holds every day; the ranges of days it holds after that, from partitions
        built later than the ones before them). A partition is a calendar month, held up to the day it was built as of
        (`name@YYYY-MM` among the days given), a rollup of months only when that is its last day; a month without a partition
        is held as of the oldest one, the day given under the rollup's name."""
        top = self.built.get(r.name)
        if top is None or not r.partition:
            return top, ()
        later: list[tuple[dt.date, dt.date]] = []
        for month, day in self.partitions(r):
            end = _next_start(month, "month", self.m.calendar) - ONE_DAY
            last = min(day, end)
            if last <= top or (r.grain == "month" and last < end):
                continue
            if month <= top + ONE_DAY:
                top = last
            elif later and month <= later[-1][1] + ONE_DAY:
                later[-1] = (later[-1][0], last)
            else:
                later.append((month, last))
        return top, tuple(later)

    def partitions(self, r: Rollup) -> list[tuple[dt.date, dt.date]]:
        """(month, the day it was built as of) of a partitioned rollup, the earliest first."""
        prefix = f"{r.name}@"
        return sorted((dt.date.fromisoformat(f"{k.removeprefix(prefix)}-01"), v) for k, v in self.built.items() if k.startswith(prefix) and v is not None)

    def newest(self, r: Rollup) -> dt.date | None:
        """The latest day any of the rollup's rows were built as of."""
        top = self.built.get(r.name)
        if top is None or not r.partition:
            return top
        return max([top, *(day for _, day in self.partitions(r))])

    def later_held(self, r: Rollup, cut: dt.date) -> list[tuple[dt.date, dt.date]]:
        """The ranges of days held after `cut`, none after as_of (a rollup of months only whole months up to it)."""
        out = []
        for a, b in self.held_days(r)[1]:
            if b > self.as_of:
                if r.grain == "month":
                    continue
                b = self.as_of
            if max(a, cut) <= b:
                out.append((max(a, cut), b))
        return out

    def gaps(self, cut: dt.date, later: list[tuple[dt.date, dt.date]]) -> list[tuple[dt.date, dt.date | None]]:
        """The ranges of days from `cut` on that no range of `later` holds: read from the fact (the last one has no end)."""
        out: list[tuple[dt.date, dt.date | None]] = []
        for a, b in later:
            if a > cut:
                out.append((cut, a - ONE_DAY))
            cut = b + ONE_DAY
        if not later or cut <= self.as_of:
            out.append((cut, None))
        return out

    def cut(self, r: Rollup, day: dt.date) -> dt.date:
        """The first day a rollup built as of `day` is not read for: the start of the period of its grain after that day
        (the rows of a later day it may hold, there when it was built, are read from the fact with those after them)."""
        return _next_start(day, r.grain, self.m.calendar) if r.grain == "day" else _start(r.grain, day + dt.timedelta(days=1), self.m.calendar)

    def rows_from_t(self, r: Rollup, day: dt.date, upto: dt.date | None = None) -> exp.Expr:
        """The rows of the rollup's fact dated on or after `day` (up to `upto`), grouped as the rollup holds them: built by a builder of
        their own, which applies no filter of the request (the instance's conditions read the rollup's columns); only the
        dimensions (and the anchor day) the instances completed from it read, the others empty, so that the rows join
        no table they do not need (a dimension from a measure: none of them reads it)."""
        sub = type(self)(self.m, Query(r.measures, as_of=self.as_of), self.tables, self.d)
        sql = sub.rollup_select_t(r, (day, upto), keep=self.tails.get(r.name, frozenset()))
        head = [*sub.mark_ctes_t(), *sub.lookup_ctes_t()]          # (the numbers of a snapshot are the statement's own __n)
        return t.with_(sql, *head) if head else sql

    def reagg_t(self, i: Inst, v: Piece, n: Piece, q: Piece | None = None, mg: Piece | None = None) -> exp.Expr:
        """The aggregate of a rollup's values `v` of the instance: added up again; an average, the sum of its sums over
        the sum of its counts `n` (empty over no values); a standard deviation, its groups merged by Chan, Golub and
        LeVeque's formula from `n`, their means `v`, sums of squares `q` and grand mean `mg`."""
        agg = str(self.m.measures[i.measure].agg)
        if agg == "avg":
            return t.div(t.cast(t.agg("sum", v), "DOUBLE"), t.func("nullif", t.agg("sum", n), t.lit(0)))
        if agg == "stddev":
            assert q is not None and mg is not None, "a standard deviation from a rollup merges its n, mean and M2"
            inside = t.plus(t.piece(q), t.times(t.fresh(n), t.times(t.paren(t.minus(t.fresh(v), t.fresh(mg))), t.paren(t.minus(t.fresh(v), t.fresh(mg))))))
            return t.case([(t.compare(t.agg("sum", t.fresh(n)), ">", t.lit(1)),
                            t.sqrt(t.div(t.cast(t.agg("sum", inside), "DOUBLE"), t.paren(t.minus(t.agg("sum", t.fresh(n)), t.lit(1))))))])
        return agg_t(REAGG[agg], v, self.d)

    def stats_of(self, i: Inst) -> tuple[tuple[str, str], ...]:
        """The extra columns of a rollup an instance reads next to its value, as (column of the rollup, suffix of the
        part's own column): an average its count (`n`), a standard deviation its count (`n`) and M2 (`q`)."""
        if i not in self.rolled:
            return ()
        agg = str(self.m.measures[i.measure].agg)
        if agg == "avg":
            return ((f"__n_{i.measure}", "n"),)
        if agg == "stddev":
            return ((f"__n_{i.measure}", "n"), (f"__m2_{i.measure}", "q"))
        return ()

    def rolled_stddev(self, i: Inst) -> bool:
        """Whether the instance is a standard deviation read from a rollup (its groups merge by Chan's formula)."""
        return i in self.rolled and str(self.m.measures[i.measure].agg) == "stddev"

    # --- which rollup answers an instance
    def needs(self, i: Inst) -> list[str]:
        """The model dimensions the instance is broken down or cut by: its breakdown, the request's filters, its filter modifiers'."""
        need = [self.by[j].name for j in self.kept(i) if self.by[j].kind == "dimension"] + [d for d, _ in self.filters(i)]
        need += [d for f in i.filters for d in self.m.modifiers[f].dims]
        need += [d for _, w in self.filter_trees(i) for d in w.dims()]
        return list(dict.fromkeys(need))

    def measured(self, i: Inst) -> list[str]:
        """The dimensions whose values change with as_of (from measures, first or last values, over them) the instance is
        broken down or cut by: a rollup holds their values as of its day."""
        return [d for d in self.needs(i) if with_as_of(self.m.dimensions, d)]

    def _reads_parameters(self, i: Inst) -> list[str]:
        """The parameters the instance's SQL reads (`{report_currency}` in its measure, a modifier, a dimension): a
        rollup holds their defaults."""
        w = self.m.unbound
        if w is None:
            return []
        x = w.measures.get(i.measure)
        texts = [*((x.expr, x.where) if x else ()), *(w.modifiers[f].where for f in i.filters if f in w.modifiers),
                 *(w.dimensions[d].expr for d in self.dims(i) if d in w.dimensions)]
        return [p for t in texts for p in reads(t)]

    def misfit(self, i: Inst, r: Rollup) -> str | None:
        """Why the rollup, which holds the instance's measure, does not answer it with the numbers of its rows; None when
        it does (Cube's and Looker's matching): every dimension the instance is broken down or filtered by is a column of
        it, every calendar key is its grain or coarser (a week only from days), and `period` (`cohort` of a fact without
        an entity) starts and ends on its periods. The anchor day, when the instance reads it (cohorts, life windows,
        steps of life, stages), comes from a rollup with `cohort` of the anchor in use. A trim, a cap or a nested
        measure reads the rows; a window over dates reads days; a shift moves dates by whole periods of the grain."""
        assert i.measure in r.measures
        if (zone := built_zone(self.m)) is not None:       # its days are those of the model's zone
            return f"it holds the days of {zone}, the request's are those of {self.m.timezone}"
        axes = bool(self.axis_keys(i) or self.on_axes(i))
        cycle = any(self.by[j].name.startswith(LIFECYCLE) for j in self.stage_keys(i)) or bool(self.q.on_lifecycles)   # who had rows the period before
        for kind, given in (("a window around each event", self.m.entity and self.m.entity.each and self.uses_anchor(i)), ("a life window in hours", i.life and i.life.hours), ("a trim or a cap", i.trim), ("a nested measure", i.per), ("a breakdown by or a filter on a second time axis", axes),
                            ("a breakdown by or a filter on the lifecycle", cycle),
                            ("@before or @after", i.cut)):
            if given:
                return f"{kind} reads the rows"
        if lack := [d for d in self.needs(i) if d not in r.dimensions and self.key_join(i, r, d) is None]:
            keys = list(self.key_dims(r))
            return f"it has no {', '.join(lack)}" + (f" (no key it holds, {', '.join(keys)}, answers {'them' if len(lack) > 1 else 'it'})" if keys else "")
        if why := next((why for j in self.key_derived(i, r).values() if (why := self.key_unique_why(j.table)) is not None), None):
            return why
        for p in dict.fromkeys([*(str(x.pick) for d in self.dims(i) if (x := self.m.dimensions[d]).pick), *self._reads_parameters(i)]):
            if (v := chosen(self.m, self.q, p)) != self.m.parameters[p].default:   # it is built for the default, as rollup_sql writes it
                return f"it holds {p} {self.m.parameters[p].default}, the request's is {v}"
        anchor = (self.m.entity.anchor or "") if self.m.entity else None
        # the anchor day: from a rollup with `cohort` built for the anchor in use (a request's `anchor` may choose another)
        if self.uses_anchor(i) and not r.cohort:
            return "it has no cohort day, and the measure reads the anchor day"
        if (self.uses_anchor(i) or self.measured(i)) and r.anchor != anchor:
            return f"its {'anchor day is' if self.uses_anchor(i) else ', '.join(self.measured(i)) + ' is counted from'} {r.anchor}, the request's anchor is {anchor}"
        if coarse := [self.by[j].name for j in self.kept(i) if (self.by[j].calendar or self.by[j].kind == "own") and not _coarser(r.grain, self.by[j].grain, self.m.calendar)]:
            return f"its grain, {r.grain}, does not make {', '.join(coarse)}"
        if fine := [self.by[j].name for j in self.clock_keys(i)]:
            return f"{fine[0]} reads the time of each row, and it holds days"
        parts = list(dict.fromkeys([*(self.by[j].name for j in self.part_keys(i)), *(p for p, _ in self.on_parts(i))]))
        if "hour_of_day" in parts:
            return "hour_of_day reads the time of each row, and it holds days"
        made = [p for p in parts if (p == "month_of_year" and r.grain == "month") or (p not in PART_OF and _coarser(r.grain, UNIT_OF[p], self.m.calendar))]
        if parts and r.grain != "day" and made != parts:    # the day of the week of a month: none
            return f"its grain, {r.grain}, does not make {', '.join(parts)}"
        if i.shift and i.shift.whole:
            return "it is shifted by whole periods (parallel), read from the fact's rows"
        if i.shift and not _coarser(r.grain, i.shift[1], self.m.calendar):
            return f"its grain is {r.grain}, and a shift by {i.shift[1]}s does not move whole {r.grain}s"
        if i.shift and r.grain != "day":       # as_of cuts the source dates of the shift, maybe inside one of its periods
            c = _move(self.as_of, i.shift.n, i.shift.unit, self.m.calendar)
            e = _end(i.shift.unit, c, self.m.calendar)
            if _move(e, -i.shift.n, i.shift.unit, self.m.calendar) <= self.as_of:
                c = e
            if _end(r.grain, c, self.m.calendar) != c:
                return f"its grain is {r.grain}, and the shift cuts {c} inside one (as_of {self.as_of} moved back by {i.shift.unit}s)"
        if r.grain == "day":
            return None
        if i.window:
            return f"a window over dates reads days, and its grain is {r.grain}"
        if i.life:
            return f"a life window counts days, and its grain is {r.grain}"
        for what, s in (("period", self.q.period), ("cohort", self.q.cohort)):
            if s and not (s[0] == _start(r.grain, s[0], self.m.calendar) and s[1] == _next_start(s[1], r.grain, self.m.calendar) - dt.timedelta(days=1)):
                return f"its grain is {r.grain}, and {what} {s[0]} .. {s[1]} is not made of whole {r.grain}s"
        return None

    def reads_to(self, i: Inst) -> dt.date:
        """The last day whose rows the instance reads: the end of what its conditions keep, else as_of."""
        hi = self.dates(i)[1]
        return self.as_of if hi is None else hi

    def fresh(self, i: Inst, r: Rollup) -> bool:
        """Whether the rollup holds every row the instance reads, and nothing after as_of in the periods it reads: built
        as of its last day or later, and as of the request's day when the instance reads a dimension from a measure (a
        value that changes with as_of)."""
        day, later = self.held_days(r)
        if day is None or (self.measured(i) and day != self.as_of) or self.overhangs(i, r):
            return False
        lo = self.dates(i)[0]
        return self.reads_to(i) <= day or (lo is not None and any(a <= lo and self.reads_to(i) <= b for a, b in later))

    def overhangs(self, i: Inst, r: Rollup) -> bool:
        """Whether the rollup holds days after as_of in a period the instance reads: built as of a later day, with a
        grain coarser than a day, as_of inside one of its periods. That period is then read from the fact's rows."""
        day, cal = self.newest(r), self.m.calendar
        if day is None or day <= self.as_of or r.grain == "day" or _next_start(self.as_of, r.grain, cal) == self.as_of + dt.timedelta(days=1):
            return False
        return self.reads_to(i) >= _start(r.grain, self.as_of, cal)

    def held_to(self, i: Inst, r: Rollup) -> dt.date | None:
        """The day the rollup is read up to for the instance: the day it was built as of, not after as_of where it holds
        days after as_of in a period the instance reads (overhangs); None when it is not built."""
        day = self.held_days(r)[0]
        return min(day, self.as_of) if day is not None and self.overhangs(i, r) else day

    def unions(self, i: Inst, r: Rollup) -> bool:
        """Whether the rollup, built before the last day the instance reads (or holding days after as_of in the period of
        as_of), is read up to its day and the fact's rows after it added (Cube's lambda, Looker's union of fresh data):
        it holds a day the instance reads, and the instance reads no dimension from a measure (the rows after the day
        would have the values of another day)."""
        day, lo = self.held_to(i, r), self.dates(i)[0]
        late = day is not None and (day < self.reads_to(i) or self.overhangs(i, r))
        if day is None or not late or self.measured(i):
            return False
        return lo is None or lo < self.cut(r, day) or any(b >= lo for _, b in self.later_held(r, self.cut(r, day)))

    def route(self, insts: list[Inst], ranking: tuple[Inst, ...] = ()) -> None:
        """Every instance a fresh rollup answers is read from the smallest such (Looker's rule; the size told by the
        keys: without the anchor day first, then the coarser grain, then fewer dimensions, then the order of the model).
        Else from the one that fits and holds the latest whole period, with the fact's rows after it added (the
        smallest of those that hold the same). A rollup that fits but was built after the instance's last day, or not
        built, is not read: the rows give the same numbers, so the answer has no note (Looker falls back to the raw
        table silently); `used` says, for every rollup that holds the measure, whether it is read and why not (Looker's
        comments in its SQL tab). `ranking`: asked-for instances that also rank a trim's outliers, read from the rows;
        `used` says that of them."""
        order = list(self.m.rollups)

        def size(r: Rollup) -> tuple[bool, int, int, int]:
            return r.cohort, -DAYS_IN[r.grain], len(r.dimensions), order.index(r.name)
        for i in [*insts, *ranking]:
            held = sorted((r for r in self.m.rollups.values() if i.measure in r.measures), key=size)
            built = self.built if isinstance(self.built, Built) else None
            why = {r.name: self.misfit(i, r) or ("it ranks the outliers of a trim, which reads the rows" if i in ranking else None)
                   or (built.doubt(r.name) if built is not None and built.get(r.name) is not None else None) for r in held}
            fit = [r for r in held if why[r.name] is None]
            fresh = [r for r in fit if self.fresh(i, r)]
            late = sorted(((day, r) for r in fit if self.unions(i, r) and (day := self.held_to(i, r)) is not None),
                          key=lambda x: (-self.cut(x[1], x[0]).toordinal(), size(x[1])))     # the fewest rows added first
            read = fresh[0] if fresh else late[0][1] if late else None
            if read is not None:
                self.rolled[i] = read
                for table in built.told(read.name) if built is not None else ():
                    record(table)            # what is said of its keys is said of the rollup's
            if late and not fresh:
                self.lambdas[i] = late[0][0]
            for r in held:
                self.used.append(RollupUse(_show(i), r.name, *self.verdict(i, r, why[r.name], read)))
        for i in self.lambdas:      # what the rows after a rollup's day are grouped by: what the instances completed from it read
            name = self.rolled[i].name
            self.tails[name] = self.tails.get(name, frozenset()) | {*self.needs(i), *self.key_dims_used(i, self.rolled[i]), *(["__anchor"] if self.uses_anchor(i) else [])}

    def verdict(self, i: Inst, r: Rollup, misfit: str | None, read: Rollup | None) -> tuple[RollupVerdict, str]:
        """Whether a rollup that holds the instance's measure is read for it, and why not."""
        if r is read:
            day = self.lambdas.get(i)
            return "read", "" if day is None else f"up to {self.cut(r, day) - dt.timedelta(days=1)}, and the rows of {r.fact} from {self.cut(r, day)}"
        if misfit is not None:
            return "not_fit", misfit
        if r.name not in self.built:
            return "not_built", "not among the rollups the engine may read"
        if (day := self.held_days(r)[0]) is None:
            return "not_built", "not built"
        if (measured := self.measured(i)) and day != self.as_of:
            return "stale", f"it holds {', '.join(measured)} as of {day}, and the request is as of {self.as_of}"
        if self.reads_to(i) > day:
            lo = self.dates(i)[0]
            if lo is not None and lo >= self.cut(r, day):
                return "stale", (f"built as of {day}, before the first day the request reads, {lo}" if r.grain == "day" else
                                 f"built as of {day}, and it holds no whole {r.grain} from {lo}, the first day the request reads")
            return "stale", f"built as of {day}, and the request reads up to {self.reads_to(i)}"
        if self.overhangs(i, r):       # and no whole period before it to read (unions)
            return "not_fit", (f"its grain is {r.grain}, and built as of {day} it holds the days after as_of, {self.as_of}, "
                               f"of the {r.grain} the request reads up to it")
        assert read is not None
        return "smaller_read", f"{read.name} answers it too, and is smaller"
