"""Rollups of states: a daily snapshot of what the rows of a fact of intervals hold, the sum and the count per day and
dimension values, read where the measure reads the days (docs/design/rollups.md, "Rollups of states").

A row of the snapshot is a day and the rows in force at the moment each measure reads it: at the end of the day (or at its
`at`) for `closing` and `opening`, at some moment of it for `average` and `each_day`. A state read from it then takes its day's row
(`closing`, `opening`) or adds up the days of a piece (`average`, `each_day`), and the days after the day the snapshot was built are
counted from the fact's rows by the same SELECT that fills it, so the answer equals the one from the rows."""
from __future__ import annotations

import datetime as dt

from sqlglot import exp

from .. import sqltree as t
from ..formula import dimensions_of, fill
from ..model import STATES, Fact, Rollup
from ..resolve import Inst
from ..sqltree import Piece
from .conditions import filled_t
from .rollups import _Rollups
from .sql import count_to_t, dim_col_t


class _StateRollups(_Rollups):
    """Rollups of a fact of intervals: what they hold, when one answers a state, and how it is read."""

    def of_states(self, r: Rollup) -> bool:
        return self.m.facts[r.fact].interval

    # --- what a rollup of states holds
    def rows_counted(self, r: Rollup) -> list[str]:
        """Each measure of a rollup of states counts the rows it reads of each day (`__rows_<measure>`): a day holds a
        row of the answer for a measure only where it has rows of its own."""
        return list(r.measures) if self.of_states(r) else super().rows_counted(r)

    def rollup_select_t(self, r: Rollup, dates: tuple[dt.date | None, dt.date | None], as_of: dt.date | None = None,
                        keep: frozenset[str] | None = None) -> exp.Select:
        if not self.of_states(r):
            return super().rollup_select_t(r, dates, as_of, keep)
        return self.snapshot_t(r, dates, as_of, keep)

    def snapshot_t(self, r: Rollup, dates: tuple[dt.date | None, dt.date | None], as_of: dt.date | None,
                   keep: frozenset[str] | None) -> exp.Select:
        """The daily snapshot of a rollup of states for the days `dates` (an end after as_of: up to as_of): one row per
        day and value of its dimensions that any row holds on, with each measure over the rows in force at its moment."""
        f: Fact = self.m.facts[r.fact]
        xs = [self.m.measures[m] for m in r.measures]
        kept = [x for x in r.dimensions if keep is None or x in keep]
        dims = list(dict.fromkeys([*kept, *self.key_dims(r), *(d for x in xs for d in (*dimensions_of(x.where), *dimensions_of(x.expr))), *dimensions_of(f.latest_end)]))
        first, top = dates[0], min(dates[1] or self.as_of, self.as_of)
        columns = list(dict.fromkeys(c for m in r.measures for c in self.used_columns(Inst(m))))
        rows = self.fact_select(f, dims, columns, False, (None, top), None if first is None else first - dt.timedelta(days=1))

        def start() -> exp.Expr:        # the first day expanded: the row's own, not before `first`
            own = t.col("__date", "r", quoted=False)
            if first is None:
                return own
            return t.case([(t.compare(own, "<", self.d.date_t(first)), self.d.date_t(first))], own)

        def end() -> exp.Expr:          # the last one: the last day the row touches, not after `top`
            def last() -> exp.Expr:
                return self.capped_t(f, "__last")
            return t.case([(t.or_(t.is_null(last()), t.compare(last(), ">", self.d.date_t(top))), self.d.date_t(top))], last())

        day = t.cast(t.plus(start(), t.col("n", "n", quoted=False)), "DATE")
        inner: list[exp.Expr] = [t.alias(day, "__day", quoted=False), *(t.alias(t.col(f"__d_{x}", "r"), f"__d_{x}") for x in kept)]
        measured: list[tuple[str, str, str]] = []        # (column of the value, of the rows, aggregate)
        for n, m in enumerate(r.measures):
            x = self.m.measures[m]
            day_ = t.cast(t.plus(start(), t.col("n", "n", quoted=False)), "DATE")
            first0, last0, eve0 = self.bounds_t(Inst(m))
            until = eve0 if x.on in ("closing", "opening") else last0      # the end of the day read, or some moment of a day
            holds: list[exp.Expr] = [t.compare(day_, ">=", t.fresh(first0)), t.paren(t.or_(t.is_null(t.fresh(until)), t.compare(day_.copy(), "<=", t.fresh(until))))]
            if x.on in ("each_day", "average"):                            # a row capped before it starts holds on no day
                holds.append(t.paren(t.or_(t.is_null(t.fresh(until)), t.compare(t.fresh(until), ">=", t.fresh(first0)))))
            if x.where:
                holds.append(t.paren(filled_t(x.where, dim_col_t)))
            cond = t.and_(*holds)
            expr = x.expr and fill(x.expr, lambda d: f'"__d_{d}"')
            match x.agg:
                case "sum":
                    assert expr
                    value = t.case([(cond, t.paren(expr))])
                case "count":
                    value = t.case([(t.and_(cond.copy(), t.not_(t.is_null(t.paren(expr)))) if expr else cond.copy(), t.lit(1))])
                case _:
                    raise AssertionError(f"a rollup of states holds no {x.agg}")
            inner += [t.alias(value, f"__v{n}", quoted=False), t.alias(t.case([(cond.copy(), t.lit(1))]), f"__c{n}", quoted=False)]
            measured.append((f"__v{n}", f"__c{n}", str(x.agg)))
        source = t.subquery(rows, "r")
        expanded = t.select(inner, source, joins=[self.d.numbers_of_each_t(self.d.days_t(end(), start()))],
                            where=t.compare(end(), ">=", start()))
        keys: list[tuple[str, str]] = [("__day", r.grain), *((f"__d_{x}", x) for x in kept)]
        aggs: list[tuple[exp.Expr, str]] = []
        for m, (value_col, rows_col, agg) in zip(r.measures, measured, strict=True):
            aggs.append((t.agg("sum" if agg == "sum" else "count", t.col(value_col, "e", quoted=False)), m))
            aggs.append((t.agg("count", t.col(rows_col, "e", quoted=False)), f"__rows_{m}"))
        aggs.append((t.agg("count", t.star()), "__rows"))
        grouped = t.select([*(t.aliased(t.col(c, "e"), f"__k{n}") for n, (c, _) in enumerate(keys)),
                            *(t.aliased(e, f"__m{n}") for n, (e, _) in enumerate(aggs))],
                           t.subquery(expanded, "e"), group_by=[t.col(c, "e") for c, _ in keys])
        outer: list[exp.Expr] = [*(t.alias(t.column(f"__k{n}"), c) for n, (_, c) in enumerate(keys)),
                                 *(t.alias(t.column(f"__m{n}"), c) for n, (_, c) in enumerate(aggs)),
                                 *([t.alias(self.d.date_t(as_of), "__as_of")] if as_of else [])]
        return t.select(outer, t.subquery(grouped, "__r"))

    def rollup_heads_t(self, r: Rollup) -> list[exp.CTE]:
        """The CTEs a SELECT that fills the rollup reads: the numbers a snapshot spreads each row's days over."""
        return [t.cte("__n", count_to_t(5))] if self.of_states(r) else []

    # --- which state it answers
    def misfit(self, i: Inst, r: Rollup) -> str | None:
        if not self.of_states(r):
            return super().misfit(i, r)
        if why := self.state_misfit(i):
            return why
        return super().misfit(i, r)

    def state_misfit(self, i: Inst) -> str | None:
        """Why a state is not read from a snapshot of days, apart from what any rollup lacks."""
        if i.window:
            return "a window over a state reads the rows"
        if i.life or self.life_keys(i):
            return "a state on days of each entity's life reads the rows"
        if self.axis_keys(i) or self.on_axes(i):
            return "a state by a second time axis reads the rows"
        if self.stage_keys(i) or self.stage_days(i):
            return "a state by a stage reads the rows"
        if self.uses_anchor(i):
            return "a state counted by cohorts reads the rows"
        return None

    # --- reading it: the days of the pieces of the calendar, as state_cte reads the rows
    def rolled_states_t(self, live: list[Inst], ctes: list[exp.CTE]) -> list[exp.CTE]:
        """CTEs of the states read from rollups: the numbers, the first day of data and the pieces of the calendar they
        need and the statement has none of yet, then each reading of its own."""
        insts = [i for i in live if i in self.rolled and self.state(i)]
        if not insts:
            return []
        have = {c.alias for c in ctes}
        out: list[exp.CTE] = []
        if "__n" not in have:
            out.append(t.cte("__n", count_to_t(5)))
        for name in dict.fromkeys(self.fact(i).name for i in insts):
            if f"lo_{name}" not in have:
                out.append(self.data_start_t(self.m.facts[name]))
        groups: dict[str, list[Inst]] = {}
        for i in insts:
            groups.setdefault(self.origin(i), []).append(i)
        new = []
        for xs in groups.values():
            key = self.piece_key(xs[0])
            if key not in self.pieces:
                self.pieces[key] = name = f"sg_{self.fact(xs[0]).name}_{len(self.pieces)}"
                new.append((name, key))
        out += [self.segments_t(name, self.m.facts[f], g, base, end) for name, (f, g, base, end) in new]
        out += [self.rolled_state_t(name, xs) for name, xs in groups.items()]
        return out

    def rolled_state_t(self, name: str, insts: list[Inst]) -> exp.CTE:
        """The snapshot's days met by the pieces of the answer's calendar: __date the day of the piece the row belongs to
        (its last; the first for an opening); `closing` and `opening` take the day they read, `average` and `each_day` add up the
        days of the piece, an `average` divided by the piece's days (as state_cte weighs a row's days)."""
        i = insts[0]
        r, on = self.rolled[i], self.on(i)
        assert on in STATES
        source = self.rollup_source_t(i)         # not moved: a state reads moved days, its rows stay
        piece = self.pieces[self.piece_key(i)]
        s, e = t.col("s", "sg", quoted=False), t.col("e", "sg", quoted=False)

        def day() -> exp.Expr:
            return t.col("__date", "u", quoted=False)

        def first_day() -> exp.Expr:
            return self.moved_day_t(s.copy(), i, False)

        def last_day() -> exp.Expr:
            return self.moved_end_t(e.copy(), i)

        weight: Piece | None = None
        if on in ("closing", "opening"):
            cond: exp.Expr = t.compare(day(), "=", self.read_day_t(i, s.copy(), e.copy()))
        else:
            cond = t.and_(t.compare(day(), ">=", first_day()), t.compare(day(), "<=", last_day()))
            if on == "average":
                weight = t.paren(t.plus(self.d.days_t(last_day(), first_day()), t.lit(1)))
        read_dims = list(dict.fromkeys([*(x for x in r.dimensions if x in self.needs(i)), *self.key_derived(i, r)]))
        cols: list[exp.Expr] = [t.alias(t.col("s" if on == "opening" else "e", "sg", quoted=False), "__date", quoted=False),
                                *(t.alias(t.col(f"__d_{x}", "u"), f"__d_{x}") for x in read_dims)]
        for m in r.measures:
            value: exp.Expr = t.col(f"__v_{m}", "u")
            if weight is not None:
                value = t.div(t.cast(value, "DOUBLE"), t.fresh(weight))
            cols += [t.alias(value, f"__v_{m}"), t.alias(t.col(f"__rows_{m}", "u"), f"__rows_{m}")]
        cols += [t.alias(t.lit(None), "__entity", quoted=False), t.alias(t.cast(exp.Null(), "DATE"), "__anchor", quoted=False)]
        joined = t.select(cols, t.subquery(source, "u"), where=cond, joins=[t.join(t.table(piece, "sg"), how="CROSS")])
        return t.cte(name, joined)
