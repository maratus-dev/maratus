"""The rows of a fact of intervals as a state reads them: the days of a piece or of life it covers, the CTE of a state's
rows (states.py says how a state is read)."""
from __future__ import annotations

import datetime as dt

from sqlglot import exp

from .. import sqltree as t
from ..derived import carrying
from ..model import (
    FIXED,
    Fact,
    Unit,
    before_anchor,
    life_name,
)
from ..resolve import Inst
from ..sqltree import Piece
from .calendar_steps import period_t, step_days_t
from .core import _Core
from .durations import CLIPPED, ROW
from .moments import _alias, _col
from .once import SAME
from .sql import most_t


class _StateRows(_Core):
    """The CTE of a state's rows: each row on the days it is read on."""

    def day_spans_t(self, name: str, at: int | None = None) -> exp.Expr:
        """(__k, __df, __dt, __v): the days [__df, __dt] at whose end (at whose time `at`) the dimension of a state has the
        value __v for the entity (an empty end: without bound), from the spans of in_force with its gaps; a span holding
        no day's end is left out."""
        d = self.d
        first, after = ("__fw", "__tw") if self.in_utc(name) else ("__f", "__t")         # days are those of the clock on the wall

        def df() -> exp.Expr:
            if at is None:
                return d.as_date_t(t.col(first, "__i", quoted=False))
            if self.m.dimensions[name].before:     # just before the time of day: from after the span's start to its end
                return self.census_before_t(t.col(first, "__i", quoted=False), 0 if self.by_days(name) else at, True)
            return self.census_t(t.col(first, "__i", quoted=False), at, True)

        def dt_() -> exp.Expr:
            if at is None:
                return d.shift_t(d.as_date_t(t.col(after, "__i", quoted=False)), -1, "day")
            if self.m.dimensions[name].before:
                return self.census_before_t(t.col(after, "__i", quoted=False), 0 if self.by_days(name) else at, False)
            return self.census_t(t.col(after, "__i", quoted=False), at, False)

        cols = [t.alias(t.col("__k", "__i", quoted=False), "__k", quoted=False), t.alias(df(), "__df", quoted=False),
                t.alias(dt_(), "__dt", quoted=False), t.alias(t.col("__v", "__i", quoted=False), "__v", quoted=False)]
        where = t.or_(t.or_(t.is_null(t.col(first, "__i", quoted=False)), t.is_null(t.col(after, "__i", quoted=False))),
                      t.compare(df(), "<=", dt_()))
        return t.select(cols, self.lookup_t(self.in_force_t(name, True), "__i"), where=where)

    def keyed_t(self, f: Fact, per: str) -> exp.Select:
        """The rows of an interval fact with __key, their value of the dimension `per` (the currency of a rate)."""
        table, dim = f.table, self.m.dimensions[per]      # on a table the fact reaches, not through a bridge (checked at load)
        cols = [t.star(table), t.alias(t.paren(dim.sql_at(table)), "__key", quoted=False)]
        return t.select(cols, self.valued_rel_t(f, table), joins=self.joined_t(self.m.route(f, dim.table) or ()))

    def data_start_t(self, f: Fact) -> exp.CTE:
        """CTE: the first day of the fact's data, before any filter (a state before it is not known, not 0): its
        `observed_from`, else the earliest `from`; of a fact of changes, the earliest moment of the source rows it is derived
        from, so that the statement derives it only for its rows (docs/design/facts-of-changes.md)."""
        name = f"lo_{f.name}"
        if f.observed_from:
            body = t.select([t.alias(self.d.date_t(f.observed_from), "lo", quoted=False)])
        elif f.changes is not None:
            src = self.m.facts[f.changes.of]
            start = self.d.as_date_t(t.piece(src.moment(src.table)))
            body = t.select([t.alias(t.func("min", start), "lo", quoted=False)], self.rel_t(src.table, src.table),
                            where=t.piece(" AND ".join(carrying(f, src))))
        else:
            start = self.d.as_date_t(t.piece(f.start(f.table)))
            body = t.select([t.alias(self.d.first_day_t(start), "lo", quoted=False)], self.rel_t(f.table, f.table))
        return t.cte(name, body)

    def segments_t(self, name: str, f: Fact, grains: tuple[Unit, ...], base: exp.Expr, end: dt.date) -> exp.CTE:
        """CTE (s, e): the days from `base` (the start of the data, of `period`) to `end` (the end of `period` or as_of),
        cut into the periods of every grain: each piece lies in one period of each, so it is one row of the answer."""
        d = self.d

        def trunc(g: Unit) -> exp.Expr:
            return d.trunc_t(g, t.col("d", "x", quoted=False))

        days = t.select([t.alias(t.cast(t.plus(t.col("lo", "b", quoted=False), t.col("n", "n", quoted=False)), "DATE"), "d", quoted=False),
                         t.alias(t.col("lo", "b", quoted=False), "lo", quoted=False)],
                        t.table("__n", "n"),
                        joins=[t.join(t.subquery(t.select([t.alias(base, "lo", quoted=False)], t.table(f"lo_{f.name}", "l")), "b"), how="CROSS")],
                        where=t.compare(t.col("n", "n", quoted=False), "<=", d.days_t(d.date_t(end), t.col("lo", "b", quoted=False))))
        # counted, not added: ClickHouse's Date wraps past 2149
        starts: list[Piece] = [t.col("lo", "x", quoted=False), *(trunc(g) for g in grains)]
        ends: list[Piece] = [self.known_t(f, end), *(d.period_last_t(trunc(g), g) for g in grains)]   # by its own last day of data too
        mid = t.select([t.alias(t.col("d", "x", quoted=False), "d", quoted=False),
                        t.alias(most_t("greatest", starts), "s", quoted=False), t.alias(most_t("least", ends), "e", quoted=False)],
                       t.subquery(days, "x"))
        outer = t.select([t.alias(t.col("s", "y", quoted=False), "s", quoted=False), t.alias(t.col("e", "y", quoted=False), "e", quoted=False)],
                         t.subquery(mid, "y"), where=t.compare(t.col("d", "y", quoted=False), "=", t.col("e", "y", quoted=False)))
        return t.cte(name, outer, materialized=self.d.once_t)

    def in_life(self, i: Inst) -> bool:
        """Whether a state is read on days of each entity's life (a life window, a step of life), not on the days of the
        answer's calendar."""
        return self.state(i) and bool(i.life or self.life_keys(i))

    def life_refused(self, i: Inst) -> str | None:
        """Why a state cannot be read by the steps of life of the request (None: it can): one step of life, with no life
        window, no calendar key (a step's days may lie in two of its periods) and no shift. A window before the anchor by
        a step of life is not built for any measure: its days before the anchor lie in no step."""
        if i.life is not None and before_anchor(i.life) and (before := self.life_keys(i)):
            return (f"a window before the anchor ({life_name(i.life)}) by a step of life ({', '.join(self.by[j].name for j in before)}) is not built: "
                    f"the days before the anchor lie in no step; break it down by a cohort or calendar key")
        steps = self.life_keys(i) if self.state(i) else []
        names = ", ".join(self.by[j].name for j in steps)
        if not steps:
            return None
        if len(steps) > 1:
            return f"a state by two steps of life ({names}) is not built"
        if i.life:
            return f"a state in a life window ({life_name(i.life)}) by a step of life ({names}) is not built: give one of them"
        if cal := self.calendar(i):
            return (f"a state by a step of life ({names}) and a calendar key ({', '.join(self.by[j].name for j in cal)}) is not built: "
                    f"the days of a step may lie in two periods; use a cohort key (cohort_month)")
        if i.shift:
            return f"a state by a step of life ({names}) with a shift is not built"
        return None

    def life_days_t(self, i: Inst) -> tuple[list[exp.Join], exp.Expr, exp.Expr]:
        """For a state read on days of each entity's life: (the joins that give each row r of the fact the steps it may be
        read in, the first and the last day of life read; SQL over r). A life window: its days a..b (an open one up to
        as_of). A step of life of n days, or of a period of the calendar: the steps from the one of the row's first day (the
        anchor's, before it) to the one after the day it last holds, or after as_of. Brackets of days: each bracket (an open one up to as_of)."""
        d = self.d

        def anchor() -> exp.Expr:
            return t.col("__anchor", "r", quoted=False)

        def as_of() -> exp.Expr:
            return self.known_t(self.fact(i))

        def day(n: Piece) -> exp.Expr:
            return t.cast(t.plus(anchor(), t.cast(t.fresh(n), "INTEGER")), "DATE")

        if i.life:
            a, b, _ = i.life
            return [], day(t.lit(a)), as_of() if b is None else day(t.lit(b))
        (j,) = self.life_keys(i)
        spec = self.m.steps[self.by[j].name]
        if not isinstance(spec, tuple):     # the steps k of the days the row may be read on: lo .. lo + n.n
            first, last, _ = self.bounds_t(i)

            def start() -> exp.Expr:
                return t.fresh(first)

            def last_() -> exp.Expr:
                return t.fresh(last)

            def since(days: exp.Expr, day: exp.Expr) -> exp.Expr:      # the step of a day, `days` after the anchor
                return (t.minus(period_t(spec, day), period_t(spec, anchor())) if isinstance(spec, str)
                        else t.cast(t.func("floor", t.div(days, t.lit(spec))), "INTEGER"))

            def lo() -> exp.Expr:
                return t.case([(t.compare(start(), "<", anchor()), t.lit(0))], since(d.days_t(start(), anchor()), start()))

            def end() -> exp.Expr:
                return t.case([(t.or_(t.is_null(last_()), t.compare(last_(), ">", as_of())), as_of())], last_())

            def hi() -> exp.Expr:
                return since(t.paren(t.plus(d.days_t(end(), anchor()), t.lit(1))), d.shift_t(end(), 1, "day"))

            def k() -> exp.Expr:
                return t.paren(t.plus(t.col("n", "n", quoted=False), lo()))

            numbers = [d.numbers_to_t(t.minus(hi(), t.paren(lo())))]
            if isinstance(spec, str):
                return numbers, *step_days_t(d, spec, anchor(), k())
            return (numbers, day(t.times(k(), t.lit(spec))), day(t.plus(t.times(k(), t.lit(spec)), t.lit(spec - 1))))
        rows = t.union_all([t.select([t.alias(t.lit(a), "__la", quoted=False), t.alias(t.lit(-1 if b is None else b), "__lb", quoted=False)]) for a, b in spec])

        def lb() -> exp.Expr:
            return t.col("__lb", "ls", quoted=False)

        return ([t.join(t.subquery(rows, "ls"), how="CROSS")], day(t.col("__la", "ls", quoted=False)),
                t.case([(t.compare(lb(), "=", t.lit(-1)), as_of())], day(lb())))

    def read_day_t(self, i: Inst, s: Piece, e: Piece) -> exp.Expr:
        """The day at whose end a state is read, for a piece from s to e: its last day; for `opening` the day before its first
        (the opening is the close of the day before, as DAX's OPENINGBALANCEMONTH), moved as a shift reads."""
        if self.on(i) == "opening":
            eve = self.d.shift_t(self.moved_day_t(t.fresh(s), i, False), -1, "day")
            return t.func("least", eve, self.known_t(self.fact(i))) if i.shift and i.shift.n > 0 else eve
        return self.moved_end_t(e, i)

    def moved_end_t(self, e: Piece, i: Inst) -> exp.Expr:
        """The last day a state reads for a piece that ends on e, moved as a shift reads (moved_day), not after the last
        day known: shifted forward, February's piece as of 20 March reads up to 20 March, not the close of 31 March
        (SEMANTICS section 2: a shift forward moves no day past as_of; a piece whose moved days start after it is empty)."""
        moved = self.moved_day_t(t.fresh(e), i, True)
        if not i.shift or i.shift.n <= 0:
            return moved
        return t.func("least", moved, self.known_t(self.fact(i)))

    def bounds_t(self, i: Inst) -> tuple[exp.Expr, exp.Expr, exp.Expr]:
        """SQL over a row r of the fact's CTE: its first day, the last day it touches, the last day it holds at the end of
        (both capped); read at a time of day (`at`), the first and the last day it holds at that time, for all three."""
        f, at = self.fact(i), self.m.measures[i.measure].at
        if at is None:
            return t.col("__date", "r", quoted=False), self.capped_t(f, "__last"), self.capped_t(f, "__eve")
        return (t.col(f"__c0_{at}", "r", quoted=False), self.capped_t(f, f"__c1_{at}"), self.capped_t(f, f"__c1_{at}"))

    def state_cte_t(self, insts: list[Inst], dims: list[str], columns: list[str]) -> exp.CTE:
        """The rows of an interval fact that hold on the days of each piece of the answer's calendar: at the end of the day
        read (`closing`, `opening`), or on any of its days; __date is the piece's day the row belongs to, __w the days touched
        (or their share of the piece's days). A dimension of a state is read at the end of the day read, as the state.
        Summed (summed()): the groups of rows of summed_rows() instead of the rows."""
        i = insts[0]
        d, on = self.d, self.on(i)
        rows_name = self.state_rows(i)
        own: list[exp.Expr] = []
        if self.in_life(i):             # the days of each entity's life instead, dated by the last of them (its cell)
            joins, ps0, pe0 = self.life_days_t(i)
            from0: exp.Expr = t.table(rows_name, "r")
            cell_pe = True
        elif self.axis_state(i):        # ... or of each step of an axis of the entity (axis_states.py): rows once per step
            from0, ps0, pe0, own = self.axis_days_t(i, rows_name)
            joins = []
            cell_pe = True
        else:                           # the pieces of the answer's calendar
            piece_name = self.pieces[self.piece_key(i)]
            from0, ps0, pe0, joins = t.table(rows_name, "r"), t.col("s", "sg", quoted=False), t.col("e", "sg", quoted=False), \
                [t.join(t.table(piece_name, "sg"), how="CROSS")]
            cell_pe = False

        def ps() -> exp.Expr:
            return t.fresh(ps0)

        def pe() -> exp.Expr:
            return t.fresh(pe0)

        def cell() -> exp.Expr:
            return pe() if cell_pe else t.col("s" if on == "opening" else "e", "sg", quoted=False)

        def s_base() -> exp.Expr:
            return self.moved_day_t(ps(), i, False)    # the days read: a shift reads others

        def s() -> exp.Expr:
            if not born:
                return s_base()
            if i.shift:                                # shifted: the days read (moved) from the anchor on, the cohort as on those days
                return t.case([(t.compare(t.col("__anchor", "r", quoted=False), ">", s_base()), t.col("__anchor", "r", quoted=False))], s_base())
            inner = t.case([(t.compare(t.col("__anchor", "r", quoted=False), ">", ps()), t.col("__anchor", "r", quoted=False))], ps())
            return self.moved_day_t(inner, i, False)

        def e() -> exp.Expr:
            return self.moved_end_t(pe(), i)

        def piece() -> exp.Expr:
            return s_base()

        def whole() -> exp.Expr:                           # the piece's days: what `average` divides by
            return t.paren(t.plus(d.days_t(e(), s_base()), t.lit(1)))

        born = self.from_anchor(i)      # the cohort's days only: the piece from the entity's anchor on (then moved, as the piece)
        sum_bounds = self.summed(i)
        first0, last0, eve0 = self.bounds_t(i)

        def first() -> exp.Expr:
            return t.col("__f", "r", quoted=False) if sum_bounds else t.fresh(first0)

        def last() -> exp.Expr:
            return t.col("__l", "r", quoted=False) if sum_bounds else t.fresh(last0)

        def eve() -> exp.Expr:
            return t.col("__l", "r", quoted=False) if sum_bounds else t.fresh(eve0)

        def rd() -> exp.Expr:
            return self.read_day_t(i, ps(), pe()) if on in ("closing", "opening") else e()

        if on in ("closing", "opening"):     # held at the end of the day read: one balance per account, the census at midnight
            cond = t.and_(t.compare(first(), "<=", rd()), t.paren(t.or_(t.is_null(eve()), t.compare(eve(), ">=", rd()))))
        else:                           # held at some moment of a day of the piece; a row capped before it starts: on none
            inner = t.paren(t.and_(t.compare(last(), ">=", s()), t.compare(last(), ">=", first())))
            cond = t.and_(t.compare(first(), "<=", e()), t.paren(t.or_(t.is_null(last()), inner)))
        if self.in_life(i) or own:      # a step (an open one ends on as_of) the entity has not reached by as_of has no day
            cond = t.and_(cond, t.compare(ps(), "<=", pe()), *[t.fresh(c) for c in own])
        if born:                        # a piece that ends before the anchor has no day of the cohort
            cond = t.and_(cond, t.paren(t.or_(t.is_null(t.col("__anchor", "r", quoted=False)),
                                              t.compare(t.col("__anchor", "r", quoted=False), "<=", e() if i.shift else pe()))))
        # on several days, no day read: shifted forward, days past as_of are read on none (the cohort's from its anchor too;
        # one day is read up to as_of, a trim in a window ranks on it); by months, a piece whose days the shift finds none for
        moved = i.shift is not None and (i.shift.n > 0 or (i.shift.unit not in FIXED and not i.shift.whole))
        if moved and on not in ("closing", "opening"):
            cond = t.and_(cond, t.compare(s(), "<=", e()))

        def lower() -> exp.Expr:
            return t.case([(t.compare(first(), "<", s()), s())], first())

        def upper() -> exp.Expr:
            return t.case([(t.or_(t.is_null(last()), t.compare(last(), ">", e())), e())], last())

        def held() -> exp.Expr:
            return t.plus(d.days_t(upper(), lower()), t.lit(1))

        def weight() -> exp.Expr:
            if on == "each_day":
                return held()
            if on == "average":
                return t.div(t.cast(held(), "DOUBLE"), whole())
            return t.lit(1)

        dims = [x for x in dims if f'"__d_{x}"' in self.names[rows_name]]
        axes: list[str] = []
        if sum_bounds:
            summed_query, dims, columns = self.summed_rows_t(insts, dims, columns)
            from0 = t.subquery(summed_query, "r")
        else:
            # a second time axis counts from the entity's date: to the day read, in hours to the row's own moment; the keys
            # the bridges are joined on, for a state that meets them after its days are read (late())
            axes = [c for c in self.names.get(rows_name, []) if c.startswith('"__ax_') or c == "__time" or self.late(i) and c.startswith('"__b_')]
        row = ["__rr"] if self.recounted(i) and "__rid" in self.names[rows_name] else []      # the row's own number, whatever bridges it was met through
        extra = ["__d0", *(c for c in self.names.get(rows_name, []) if c.startswith('"__lc_'))] if self.drilling else []
        names = [*columns, "__entity", *(f'"__d_{x}"' for x in dims), *axes, "__anchor", "__date", *extra, *row, "__w"]
        keep = [*(_alias(_col(c, "r"), c) for c in columns),
                t.alias(t.col("__entity", "r", quoted=False), "__entity", quoted=False),
                *(t.alias(t.col(f"__d_{x}", "r"), f"__d_{x}", quoted=True) for x in dims),
                *(_alias(_col(c, "r"), c) for c in axes),
                t.alias(t.col("__anchor", "r", quoted=False), "__anchor", quoted=False),
                t.alias(cell(), "__date", quoted=False),
                *([t.alias(t.col("__date", "r", quoted=False), "__d0", quoted=False)] if self.drilling else []),
                *(_alias(_col(c, "r"), c) for c in extra if c.startswith('"__lc_')),
                *(t.alias(t.col("__rid", "r", quoted=False), c, quoted=False) for c in row),
                t.alias(weight(), "__w", quoted=False), t.alias(rd(), "__rd", quoted=False),
                t.alias(lower(), "__a", quoted=False),              # the days of the piece the row touches
                t.alias(upper(), "__b", quoted=False), t.alias(piece(), "__ps", quoted=False), t.alias(e(), "__pe", quoted=False)]
        sql: Piece = t.select(keep, from0, where=cond, joins=joins)
        parts = self.parted(i)
        own_parts = on == "touching" and self.m.measures[i.measure].agg not in SAME      # cut by what this instance reads only
        if parts or any(self.stages_merged(x) for x in insts):
            sql, names = self.row_numbers_t(t.piece(sql)), [*names[:-1], "__rid", "__w"]
        cut = bool(self.stage_days(i) or any(self.m.dimensions[x].state for x in dims))
        if cut and any(self.longest_row(m) for m in insts):      # the longest a row holds is that of its parts put together
            self.whole_rows.add(self.origin(i))
            sql, names = self.number_rows_t(t.piece(sql)), [*names[:-1], ROW, "__w"]
        if grains := self.stage_days(i):     # the days of each stage of the entity: a row split by them
            sql, names = self.split_stages_t(sql, names, grains, str(on)), [*names[:-1], "__sd", "__w"]
        looked = [x for x in dims if self.m.dimensions[x].state and (not own_parts or x in parts)]
        if looked and on not in ("closing", "opening"):     # the days of each value in force at the end of a day: a row split by them
            sql = self.split_days_t(sql, looked, names, str(on), self.m.measures[i.measure].at)
            if parts and not self.late(i):      # ... counted once in each group (late(): once its bridges are met)
                sql = self.one_part_t(i, sql, names)
        shown = names                   # the columns the instances read
        if on == "each_day" and self.m.measures[i.measure].agg == "count_distinct":     # each day of the row apart: a value once a day
            sql = t.select([*(_alias(_col(c, "q"), c) for c in names),
                            t.alias(t.cast(t.plus(t.col("__a", "q", quoted=False), t.col("n", "n", quoted=False)), "DATE"), "__day", quoted=False)],
                           t.subquery(t.piece(sql), "q"),
                           joins=[d.numbers_to_t(d.days_t(t.col("__b", "q", quoted=False), t.col("__a", "q", quoted=False)))])
            shown = [*names, "__day"]
        elif self.reads_day(i) and on in ("each_day", "average"):     # {day}: each day of the row apart, the value of that day
            sql = self.by_day_t(sql, names)
            shown = [*names, "__day"]
        elif self.reads_day(i) or (i.shift and on in ("closing", "opening")):     # {day}, or the cohort of a shifted row: the day read
            names.append("__rd")
        if on == "duration":            # the weight of a row: the time it holds inside its days, not their number
            sql, shown = self.clipped_t(self.fact(i), sql, names), [*names, *CLIPPED]
        if looked and on not in ("closing", "opening"):
            apart = bool({"__a", "__day", CLIPPED[0]} & {*shown})         # the parts of a row's days are told apart: by the day, by the seconds held
            return self.numbered_t(i, sql, [*shown, "__a"] if row and not apart else shown)
        if looked:                      # the value in force at the end of the day read, not at the row's own start
            if self.drilling:
                names.extend(c for c in ("__a", "__b") if c not in names)
            at = self.m.measures[i.measure].at

            def after(x: str) -> exp.Expr:
                midnight = d.shift_t(t.col("__rd", "q", quoted=False), 1, "day")
                return self._utc_t(midnight) if self.in_utc(x) else midnight

            def col_expr(c: str) -> exp.Expr:
                x = next((y for y in looked if c == f'"__d_{y}"'), None)
                if x is not None:
                    return t.alias(self.held_value_t(x, f"__s_{x}", self.state_key_t(x)), f"__d_{x}", quoted=True)
                return _alias(_col(c, "q"), c)

            def holds(x: str) -> exp.Expr:
                if at is None:              # in force at the end of the day: from before its end, still at its end
                    return t.and_(t.compare(t.col("__f", f"__s_{x}", quoted=False), "<", after(x)),
                                  t.paren(t.or_(t.is_null(t.col("__t", f"__s_{x}", quoted=False)),
                                                t.compare(t.col("__t", f"__s_{x}", quoted=False), ">=", after(x)))))
                moment = d.at_minutes_t(t.col("__rd", "q", quoted=False), at)
                return self.held_at_t(x, f"__s_{x}", moment, self.by_days(x))

            joins = [t.join(self.lookup_t(self.in_force_t(x), f"__s_{x}"),
                            t.and_(t.compare(t.col("__k", f"__s_{x}", quoted=False), "=", self.state_key_t(x)), holds(x)), "LEFT")
                     for x in looked]
            sql = t.select([col_expr(c) for c in names], t.subquery(t.piece(sql), "q"), joins=joins)
        return self.numbered_t(i, sql, shown)
