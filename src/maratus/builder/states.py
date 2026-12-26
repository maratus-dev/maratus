"""Facts of intervals: rows that hold from `from` until their end, read as states on days or as flows."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from sqlglot import exp

from .. import sqltree as t
from ..dates import _move, _start
from ..formula import dimensions_of, fill, qualify
from ..model import (
    FIXED,
    Fact,
    Unit,
)
from ..model.days_only import dated
from ..resolve import Inst
from ..row_order import order_t
from ..sqltree import Piece
from .core import _Core
from .durations import NEXT_AT


class _States(_Core):
    """Facts of intervals: rows that hold from `from` until their end, read as states on days or as flows."""

    def reading(self, i: Inst) -> tuple[Any, ...]:
        """What tells one state's rows from another's: the fact, how it reads, the pieces it reads on, a shift, whether it
        is read as running totals, whether day by day (a distinct count of each day), the rows it reads (through bridges)."""
        x = self.m.measures[i.measure]
        daily = x.on == "each_day" and x.agg == "count_distinct"
        life: tuple[Any, ...] | None = (i.life, tuple(self.by[j].name for j in self.life_keys(i))) if self.in_life(i) else None   # days of life
        life = ("axis", self.axis_step(i)) if self.axis_state(i) else life                                 # ... of its steps of an axis
        rows = self.state_rows(i)
        return (*self.piece_key(i), i.shift, self.on(i), self.running(i), self.summed(i), daily, x.at, life,
                *([rows] if rows != f"f_{self.fact(i).name}" else []), *(["day"] if self.reads_day(i) else []),
                *(["from_anchor"] if self.from_anchor(i) else []), *(["late"] if self.late(i) else []), *self.stage_days(i), *self.parts_key(i),
                *([("rollup", self.rolled[i].name)] if i in self.rolled else []))

    def from_anchor(self, i: Inst) -> bool:
        """Whether a state read on several days (`touching`, `each_day`, `average`) counts cohorts (`cohort`, a cohort key): then,
        of the days of a piece, it reads those from the entity's anchor on. A day before the anchor belongs to no cohort,
        as a row dated before it: the days of a piece that ends after the anchor are not all the cohort's, and by day they
        are not counted either (4 ticket-days by day were 17 without a calendar key). Days of life start at the anchor."""
        return (self.on(i) in ("touching", "each_day", "average", "duration") and self.role(i) == "entity" and bool(self.q.cohort or self.cohort_by(i))
                and not self.in_life(i))

    def piece_key(self, i: Inst) -> tuple[str, tuple[Unit, ...], exp.Expr, dt.date]:
        """The pieces of the calendar the instance reads: its fact, the grains of its calendar keys, its first day and its
        last (the end of `period`, as_of with @ignore(period))."""
        return self.fact(i).name, self.grains(i), self.first_piece_t(i), self.cap_day(i)

    def running(self, i: Inst) -> bool:
        """Whether the instance is a sum or a count of the rows held at the end of one day (`closing`, `opening`): then it is the
        running total of the rows' starts minus their ends, read on the day of each piece, not every row met on every day
        it holds. Not when a dimension of a state labels the rows (its value changes while a row holds), nor nested, nor
        under `intervals` (which read each entity's rows)."""
        x = self.m.measures[i.measure]
        return (self.on(i) in ("closing", "opening") and x.agg in ("sum", "count") and not i.per and not i.trim and not i.window and self.q.intervals is None
                and not self.uses_anchor(i) and not any(self.m.dimensions[d].state for d in self.dims(i)) and not self.reads_day(i) and self.together(i)
                and not self.drilling)

    def summed(self, i: Inst) -> bool:
        """Whether the instance adds up the days its rows hold (`each_day`, `average`) of a sum, by keys and conditions that read
        no dimension of a state: then the rows are summed up per group of what they read and per first and last day before
        they meet the pieces of the calendar, as a hand-written query sums a snapshot per day before it joins the days.
        Not under `intervals` (which read each entity's rows)."""
        x = self.m.measures[i.measure]
        return (self.on(i) in ("each_day", "average") and x.agg == "sum" and not i.per and not i.trim and not i.window and self.q.intervals is None
                and not self.uses_anchor(i) and not any(self.m.dimensions[d].state for d in self.dims(i)) and not self.reads_day(i) and self.together(i)
                and not self.drilling)

    def together(self, i: Inst) -> bool:
        """Whether the instance's rows may be added up across entities before they meet the days read: not when it ranks
        entities for a trim or a cap, nor when it is broken down by the entity (each entity's own value), nor when it is
        cut to one stratum of a sample (stratum_t reads each row's entity), nor when a merge of groups counts its rows once (recounted)."""
        return i not in self.ranked and not self.recounted(i) and i.stratum is None and not any(self.by[j].kind == "entity" for j in self.kept(i))

    def first_piece_t(self, i: Inst) -> exp.Expr:
        """SQL over l.lo (the first day of the fact's data): the first day the pieces of the calendar start on. The data's
        first day, not before `period`; a window reaches back before it; a shift forward reads later days from `period` on."""
        d = self.d

        def lo() -> exp.Expr:
            if i.shift and i.shift.n > 0:
                return d.shift_t(t.col("lo", "l", quoted=False), -i.shift.n, i.shift.unit)
            return t.col("lo", "l", quoted=False)

        if i.window:      # (ranking a trim: shifted forward, a day reads a later one, known from that many units before the data's first day)
            reach = self._dates(i)[0]
            if reach is None:
                return lo()
            return t.case([(t.compare(lo(), "<", d.date_t(reach)), d.date_t(reach))], lo())
        period = self.span(i)
        if not period:      # shifted forward, the piece n units before the data's first day reads that day (the close of
            return lo()     # December in November's row)
        if i.shift and i.shift[0] > 0:
            return d.date_t(period[0])
        return t.case([(t.compare(t.col("lo", "l", quoted=False), "<", d.date_t(period[0])), d.date_t(period[0]))], t.col("lo", "l", quoted=False))

    def grains(self, i: Inst) -> tuple[Unit, ...]:
        """The grains of the calendar keys the instance is broken down by: its answer rows are cut into their periods. A
        windowed state is read day by day, and the window adds the days up."""
        if i.window:
            return ("day",)
        return tuple(dict.fromkeys(self.by[j].grain for j in self.calendar(i)))

    def cap_day(self, i: Inst | None = None) -> dt.date:
        """The last day a row of the answer reads: the end of `period`, not after as_of."""
        period = self.q.period if i is None else self.span(i)
        if period and i is not None and self.ahead(i):      # dated ahead: the end of `period` (a window over it needs one)
            return period[1]
        return min(period[1], self.as_of) if period else self.as_of

    def window_cap(self, i: Inst) -> dt.date:
        """The last day a window (or a state) of the instance reads: the end of `period`, not after as_of; over a life
        window, whose dates are cohort days, not after the last cohort day old enough for it (as_of - (b - 1)); shifted
        forward, the last day whose days, moved forward, are known (later.py)."""
        if (old := self.old_enough(i)) is not None:
            return min(self.cap_day(i), old)
        return min(self.cap_day(i), self.moved_to(i, self.as_of)) if self.later(i) else self.cap_day(i)

    def _reach_back(self, i: Inst, end: dt.date | None) -> dt.date | None:
        """The earliest day a window ending on `end` can read (a day early for last(n, ...): a bound, not the start), as the
        instance's conditions see its rows' dates. Shifted by months, quarters or years, a window reads the rows' own dates
        back from the day the shift reads (window_frame), and to_date starts where that day's period starts: on 2 May, a
        month ahead, to_date(year) reads 1 January - 2 June, not from 1 February. Then the earlier of the two starts, the
        second moved as the rows are."""
        kind, n, unit = i.window or ("", None, None)
        if end is None or unit is None:
            return None
        cal, day = self.m.calendar, dt.timedelta(days=1)

        def start(e: dt.date) -> dt.date:
            return _move(e, -int(n or 0), unit, cal) if kind == "last" else _start(unit, e, cal)
        if not i.shift or i.shift.unit in FIXED or self.state(i):
            return start(end)
        m, by = i.shift.n, i.shift.unit
        read = max(_move(end, m, by, cal), _move(end + day, m, by, cal) - day)
        return min(start(end), _move(start(read), -m, by, cal))

    def held_t(self, f: Fact) -> list[exp.Alias]:
        """Columns of an interval fact's rows besides __date (the day of `from`): __last, the last day a row touches;
        __eve, the last day it holds at the end of. A row ends at `to` (not included), after its `last_day`, at the next
        row of its key; it is open (none) while the end is empty or `open`; __cap, the day it holds to the end at most
        (capped()). With dates only, __eve = __last."""
        d, table = self.d, f.table
        has_end = bool(f.until == "until_next" or f.end)

        def start() -> exp.Expr:
            return t.piece(f.start(table))

        def raw_end() -> exp.Expr:
            if f.until == "until_next":
                return t.col("__next", table, quoted=False)
            assert f.end is not None
            return d.moment_t(qualify(f.end, table))

        def midnight() -> exp.Expr:      # in x's own time zone (ClickHouse would cast a date to its server's)
            return t.compare(t.func("date_trunc", t.lit("day"), raw_end()), "=", raw_end())

        def null_date() -> exp.Expr:
            return t.cast(exp.Null(), "DATE")

        def day() -> exp.Expr:
            return d.as_date_t(raw_end())

        def opened() -> exp.Expr:
            if f.open:
                return t.or_(t.is_null(raw_end()), t.compare(d.as_date_t(raw_end()), "=", d.date_t(f.open)))
            return t.is_null(raw_end())

        def before() -> exp.Expr:
            return d.day_before_t(day())

        def touched() -> exp.Expr:
            if f.end and dated(f.end):
                return before()
            return t.case([(midnight(), before())], day())

        def last() -> exp.Expr:
            if not has_end:
                return null_date()
            if f.until == "last_day":
                return t.case([(opened(), exp.Null())], day())
            # the day before `to` at midnight (a date is its midnight), else the day of `to`; a row that ends when it
            # starts touches no day. A day back from a date without an interval, and no midnight to test when `to` is
            # written as a date: this runs on every row
            return t.case([(opened(), exp.Null()),
                           (self.no_time_t(f) or t.compare(raw_end(), "<=", start()), d.day_before_t(d.as_date_t(start())))], touched())

        def eve() -> exp.Expr:
            if not has_end:
                return null_date()
            if f.until == "last_day":
                return t.case([(opened(), exp.Null())], day())
            return t.case([(opened(), exp.Null())], before())

        def until_expr() -> exp.Expr:
            if f.until == "last_day":
                return t.case([(opened(), exp.Null())], d.shift_t(day(), 1, "day"))
            return t.case([(opened(), exp.Null())], raw_end())

        def cap() -> exp.Expr:
            assert f.latest_end is not None
            value = qualify(fill(f.latest_end, lambda x: f"({self.m.dimensions[x].sql_at(f.table)})"), table)
            return d.as_date_t(d.moment_t(value))

        out: list[exp.Alias] = [t.alias(last(), "__last", quoted=False), t.alias(eve(), "__eve", quoted=False)]
        if f.latest_end:
            out.append(t.alias(cap(), "__cap", quoted=False))
        # read at a time of day: the first and the last day at whose time the row holds (from <= the day + the time < its end)
        ats = sorted({m.at for m in self.m.measures.values() if m.fact == f.name and m.at is not None})
        for n in ats:
            out.append(t.alias(self.census_t(t.piece(f.start(table)), n, True), f"__c0_{n}", quoted=False))
            out.append(t.alias(null_date() if not has_end else self.census_t(until_expr(), n, False), f"__c1_{n}", quoted=False))
        if f.latest_end and any(m.fact == f.name and m.ended_by for m in self.m.measures.values()):
            out.append(t.alias(self.own_end_t(f), "__own", quoted=False))
        return out

    def own_end_t(self, f: Fact) -> exp.Expr:
        """SQL on a row of a fact with a `latest_end`: 1 when the row ends on its own (its end, without it, is not after the
        midnight that ends the day of its `latest_end`: a withdrawal), 0 when that ends it first or it is still open (a course run
        over). A tie is its own end: the data says when it ended. `ended_by` picks the rows by it."""
        d = self.d

        def end() -> exp.Expr:
            return self.uncapped_end_t(f)

        def cap() -> exp.Expr:
            assert f.latest_end is not None
            value = qualify(fill(str(f.latest_end), lambda x: f"({self.m.dimensions[x].sql_at(f.table)})"), f.table)
            return t.cast(d.shift_t(d.as_date_t(d.moment_t(value)), 1, "day"), "TIMESTAMP")

        def end_ts() -> exp.Expr:
            return t.cast(end(), "TIMESTAMP")

        return t.case([(t.and_(t.not_(t.is_null(end())), t.paren(t.or_(t.is_null(cap()), t.compare(end_ts(), "<=", cap())))), t.lit(1))], t.lit(0))

    def census_t(self, x: Piece, minutes: int, first: bool) -> exp.Expr:
        """For a moment x: the first day whose time `minutes` is not before x (`first`), else the last day whose time is
        before x. A row holds at that time of day d when the first for its start <= d <= the last for its end."""
        d = self.d

        def moved() -> exp.Expr:
            return d.minutes_before_t(t.fresh(x), minutes)

        def day() -> exp.Expr:
            return d.as_date_t(moved())

        def exact() -> exp.Expr:
            return t.compare(t.func("date_trunc", t.lit("day"), moved()), "=", moved())

        if first:
            return t.case([(exact(), day())], d.shift_t(day(), 1, "day"))
        return t.case([(exact(), d.shift_t(day(), -1, "day"))], day())

    def uncapped_end_t(self, f: Fact) -> exp.Expr:
        """SQL on a row of the fact's table: the moment the row ends before its `latest_end` (end_moment without it), NULL
        while it is open. An hour of an axis reads it (axis_ends), and the latest end apart."""
        return self.end_moment_t(replace(f, latest_end=None), f.table) or t.cast(exp.Null(), "TIMESTAMP")

    def axis_ends_t(self, f: Fact) -> list[exp.Expr]:
        """Columns of the rows that end (end_cte): for each axis in hours the request reads, the hour of the moment the row
        ends there: the earlier of its end and the midnight after the day of its `latest_end`, not before it starts (a row that ends
        before it starts ends when it starts, as its day of ending is the day it starts). Whole seconds from the axis's
        date to each, compared as numbers: a date and a moment are not compared as values (ClickHouse would put a
        date's midnight in the server's time zone)."""
        d = self.d
        out: list[exp.Expr] = []
        for a in dict.fromkeys(a for a, u in (self.m.axes[k] for k in self.axis_names()) if u == "hour"):
            axis = a.name

            def since(axis: str = axis) -> exp.Expr:
                return t.col(self.hour_since_t(f, axis).name, "r", quoted=False)          # __time, __tend and the cap on the axis's clock (elapsed.py)

            def start(axis: str = axis) -> exp.Expr:
                return d.seconds_t(self.hour_at_t(f, axis, "r.__time"), since())

            def base_end(axis: str = axis) -> exp.Expr:
                return d.seconds_t(self.hour_at_t(f, axis, "r.__tend"), since())

            def cap(axis: str = axis) -> exp.Expr:
                wall = d.shift_t(t.col("__cap", "r", quoted=False), 1, "day")
                return d.seconds_t(self.hour_clock_t(f, axis, wall), since())

            def end() -> exp.Expr:
                if not f.latest_end:
                    return base_end()
                return t.case([(t.and_(t.not_(t.is_null(t.col("__cap", "r", quoted=False))),
                                       t.paren(t.or_(t.is_null(t.col("__tend", "r", quoted=False)), t.compare(cap(), "<", base_end())))),
                                cap())], base_end())

            def span() -> exp.Expr:
                return t.case([(t.compare(end(), "<", start()), start())], end())

            hour = t.cast(t.func("floor", t.div(t.paren(span()), t.lit(3600.0))), "INTEGER")
            out.append(t.alias(hour, f"__eh_{a.name}", quoted=True))
        return out

    def capped_t(self, f: Fact, x: Piece) -> exp.Expr:
        """r.__last or r.__eve, not after the row's `latest_end` (an open row stops there)."""
        def col() -> exp.Expr:
            if isinstance(x, str):
                return t.col(x, "r", quoted=False)
            return t.fresh(x)

        def cap() -> exp.Expr:
            return t.col("__cap", "r", quoted=False)

        if not f.latest_end:
            return col()
        return t.case([(t.and_(t.not_(t.is_null(cap())), t.paren(t.or_(t.is_null(col()), t.compare(col(), ">", cap())))), cap())], col())

    def in_force_t(self, name: str, gaps: bool = False) -> exp.Expr:
        """(__k, __f, __t, __v): for each entity, spans of time [__f, __t) (an empty __t: open) that do not overlap, and the
        dimension's value in each: of the row that holds then, the one started latest (the greater value on a tie). The
        spans run between every start and end of the entity's rows, so an earlier row that still holds when a later
        one ends is the one in force again. With `gaps`, the spans where none holds too (empty __v), from the beginning
        of time (an empty __f): every moment of an entity with rows is in one span. Where a row starts or ends at an instant
        the spans are of instants, in UTC (in_utc), those with `gaps` with what the clock shows beside them (__fw, __tw), whose days are read."""
        dim, d, at = self.m.dimensions[name], self.d, self.in_utc(name)
        f = self.m.facts[str(dim.state)]
        y, z = "__y", "__z"

        def base_rel(alias: str) -> exp.Expr:
            if dim.per:
                return t.subquery(self.keyed_t(f, dim.per), alias)
            return self.valued_rel_t(f, alias)

        def rel_cap(alias: str) -> exp.Expr:
            if not (f.latest_end and dimensions_of(f.latest_end)):
                return base_rel(alias)
            tbl = f.table
            ways = [self.m.route(f, self.m.dimensions[x].table) or () for x in dimensions_of(f.latest_end)]
            hops = list(dict.fromkeys(h for w in ways for h in w))
            value = d.moment_t(qualify(fill(f.latest_end, lambda x: f"({self.m.dimensions[x].sql_at(f.table)})"), tbl))
            inner = t.select([t.star(tbl), t.alias(t.paren(value), "__capv", quoted=False)], base_rel(tbl), joins=self.joined_t(hops))
            return t.subquery(inner, alias)

        def rel_next(alias: str) -> exp.Expr:
            if f.until != "until_next":
                return rel_cap(alias)
            assert f.end is not None
            if at:
                return t.subquery(t.select([t.star(y), *self.next_row_t(f, y)], rel_cap(y)), alias)
            lead = t.window(t.func("lead", t.piece(f.start(y))), partition=[t.col(f.end, y, quoted=False)], order=order_t(f, y))
            inner = t.select([t.star(y), t.alias(lead, "__next", quoted=False)], rel_cap(y))
            return t.subquery(inner, alias)

        def raw() -> exp.Expr:
            assert f.end is not None
            return d.moment_t(qualify(f.end, z))

        def opened() -> exp.Expr:
            if f.open:
                return t.or_(t.is_null(raw()), t.compare(d.as_date_t(raw()), "=", d.date_t(f.open)))
            return t.is_null(raw())

        has_base, has_cap = f.until is not None, bool(f.latest_end)

        def in_utc(x: exp.Expr, utc: bool) -> exp.Expr:
            return self._utc_t(x) if utc else x

        def base_end(utc: bool) -> exp.Expr:
            assert f.until is not None
            if f.until == "until_next":
                return t.col(NEXT_AT if utc else "__next", z, quoted=False)
            if utc and (instant := f.ended(z)) is not None:
                return t.case([(opened(), exp.Null())], t.piece(instant))
            if f.until == "last_day":
                value: exp.Expr = d.shift_t(d.as_date_t(raw()), 1, "day")
            else:
                value = raw()
            return t.case([(opened(), exp.Null())], in_utc(value, utc))

        def cap(utc: bool) -> exp.Expr:
            assert f.latest_end is not None
            if dimensions_of(f.latest_end):
                capped: exp.Expr = t.col("__capv", z, quoted=False)
            else:
                capped = d.moment_t(qualify(f.latest_end, z))
            return in_utc(d.shift_t(d.as_date_t(capped), 1, "day"), utc)

        def end(utc: bool) -> exp.Expr:
            if has_base and has_cap:             # the earlier end of the two (an empty one is no end)
                return t.case([(t.is_null(base_end(utc)), cap(utc)),
                               (t.or_(t.is_null(cap(utc)), t.compare(base_end(utc), "<", cap(utc))), base_end(utc))], cap(utc))
            if has_base:
                return base_end(utc)
            if has_cap:
                return cap(utc)
            return t.lit(None)

        route = self.m.route(f, dim.table) or ()             # a table the interval's row reaches: the department's name
        walls = at and gaps

        def rows_query() -> exp.Select:
            value = dim.found(qualify(dim.expr, dim.table)) if route else qualify(dim.expr, z)
            cols = [t.alias(t.col("__key" if dim.per else str(f.entity), z, quoted=False), "k", quoted=False),
                    t.alias(self._start_at_t(f, z) if at else t.piece(f.start(z)), "f", quoted=False), t.alias(end(at), "t", quoted=False),
                    t.alias(t.paren(value), "v", quoted=False),
                    *([t.alias(t.piece(f.start(z)), "fw", quoted=False), t.alias(end(False), "tw", quoted=False)] if walls else [])]
            return t.select(cols, rel_next(z), joins=self.joined_t(route, {f.table: z}))

        def points_query() -> exp.Expr:
            if walls:           # one row a moment, with what the clock shows then
                every = t.union([t.select([t.col("k", quoted=False), t.alias(t.col(p, quoted=False), "p", quoted=False), t.alias(t.cast(t.col(w, quoted=False), "TIMESTAMP"), "w", quoted=False)],
                                          t.subquery(rows_query(), alias), where=t.not_(t.is_null(t.col(p, quoted=False)))) for p, w, alias in (("f", "fw", "__a"), ("t", "tw", "__b"))])
                return t.select([t.col("k", quoted=False), t.col("p", quoted=False), t.alias(t.func("min", t.col("w", quoted=False)), "w", quoted=False)],
                                t.subquery(every, "__w"), group_by=[t.col("k", quoted=False), t.col("p", quoted=False)])
            return t.union([
                t.select([t.col("k", quoted=False), t.alias(t.col("f", quoted=False), "p", quoted=False)], t.subquery(rows_query(), "__a")),
                t.select([t.col("k", quoted=False), t.alias(t.col("t", quoted=False), "p", quoted=False)], t.subquery(rows_query(), "__b"),
                         where=t.not_(t.is_null(t.col("t", quoted=False)))),
            ])

        def spans_query() -> exp.Select:
            def lead(c: str) -> exp.Expr:
                return t.window(t.func("lead", t.col(c, quoted=False)), partition=[t.col("k", quoted=False)], order=[t.ordered(t.col("p", quoted=False))])
            shown = [t.alias(t.col("w", quoted=False), "sw", quoted=False), t.alias(lead("w"), "ew", quoted=False)] if walls else []
            return t.select([t.col("k", quoted=False), t.alias(t.col("p", quoted=False), "s", quoted=False), t.alias(lead("p"), "e", quoted=False), *shown],
                            t.subquery(points_query(), "__p"))

        def pick_query() -> exp.Select:
            rn = t.window(t.func("row_number"), partition=[t.col("k", "__g", quoted=False), t.col("s", "__g", quoted=False)],
                          order=[t.ordered(t.col("f", "__r", quoted=False), desc=True),
                                 t.ordered(t.col("v", "__r", quoted=False), desc=True, nulls_last=True)])
            on = t.and_(t.and_(t.compare(t.col("k", "__r", quoted=False), "=", t.col("k", "__g", quoted=False)),
                               t.compare(t.col("f", "__r", quoted=False), "<=", t.col("s", "__g", quoted=False))),
                        t.paren(t.or_(t.is_null(t.col("t", "__r", quoted=False)), t.compare(t.col("t", "__r", quoted=False), ">", t.col("s", "__g", quoted=False)))))
            cols = [t.alias(t.col("k", "__g", quoted=False), "__k", quoted=False), t.alias(t.col("s", "__g", quoted=False), "__f", quoted=False),
                    t.alias(t.col("e", "__g", quoted=False), "__t", quoted=False), t.alias(t.col("v", "__r", quoted=False), "__v", quoted=False),
                    t.alias(rn, "__n", quoted=False),
                    *([t.alias(t.col("sw", "__g", quoted=False), "__fw", quoted=False), t.alias(t.col("ew", "__g", quoted=False), "__tw", quoted=False)] if walls else [])]
            return t.select(cols, t.subquery(spans_query(), "__g"),
                            joins=[t.join(t.subquery(rows_query(), "__r"), on, "LEFT" if gaps else "JOIN")])

        if dim.held:
            return _held_t(rows_query, gaps, walls)
        clocks = [t.col("__fw", quoted=False), t.col("__tw", quoted=False)] if walls else []
        out: exp.Expr = t.select([t.col("__k", quoted=False), t.col("__f", quoted=False), t.col("__t", quoted=False), t.col("__v", quoted=False), *clocks],
                                 t.subquery(pick_query(), "__q"), where=t.compare(t.col("__n", quoted=False), "=", t.lit(1)))
        if gaps:
            tail = t.select([t.alias(t.col("k", quoted=False), "__k", quoted=False), t.alias(t.lit(None), "__f", quoted=False),
                             t.alias(t.func("min", t.col("p", quoted=False)), "__t", quoted=False), t.alias(t.lit(None), "__v", quoted=False), *_before_all(walls, "w")],
                            t.subquery(points_query(), "__p"), group_by=[t.col("k", quoted=False)])
            out = t.union_all([out, tail])
        return out


def _before_all(walls: bool, shown: str) -> list[exp.Expr]:
    """The clock's columns of the span before a key's first moment."""
    return [t.alias(t.cast(t.lit(None), "TIMESTAMP"), "__fw", quoted=False), t.alias(t.func("min", t.col(shown, quoted=False)), "__tw", quoted=False)] if walls else []


def _held_t(rows: Callable[[], exp.Select], gaps: bool, walls: bool) -> exp.Expr:
    """in_force's spans with how many of the key's rows (k, f, t) are in force in each: +1 where one starts, -1 where it
    ends, added up along the key's moments (a row that ends when it starts is never in force). The rows are read twice
    and no two of them are joined. A moment before the key's first row is in no span (held_value_t: 0), with `gaps` in one
    without a start. `walls`: with what the clock shows at each moment."""
    def col(name: str) -> exp.Expr:
        return t.col(name, quoted=False)

    def shown(of: Callable[[], exp.Expr], name: str = "w") -> list[exp.Expr]:
        return [t.alias(of(), name, quoted=False)] if walls else []

    def steps(at: str, n: int, ends: exp.Expr) -> exp.Select:
        return t.select([col("k"), t.alias(col(at), "p", quoted=False), t.alias(t.lit(n), "n", quoted=False), *shown(lambda: t.cast(col(f"{at}w"), "TIMESTAMP"))], t.subquery(rows(), "__r"),
                        where=t.and_(t.not_(t.is_null(col("k"))), t.not_(t.is_null(col("f"))), ends))

    holds = t.compare(col("t"), ">", col("f"))
    def every() -> exp.Expr:
        return t.union_all([steps("f", 1, t.paren(t.or_(t.is_null(col("t")), t.fresh(holds)))), steps("t", -1, t.fresh(holds))])

    moments = t.select([col("k"), col("p"), t.alias(t.agg("sum", col("n")), "n", quoted=False), *shown(lambda: t.func("min", col("w")))], t.subquery(every(), "__m"), group_by=[col("k"), col("p")])

    order = [t.ordered(col("p"))]
    out = t.select([t.alias(col("k"), "__k", quoted=False), t.alias(col("p"), "__f", quoted=False),
                     t.alias(t.window(t.func("lead", col("p")), partition=[col("k")], order=order), "__t", quoted=False),
                     t.alias(t.cast(t.window(t.agg("sum", col("n")), partition=[col("k")], order=[o.copy() for o in order], frame="running"), "BIGINT"), "__v", quoted=False),
                     *shown(lambda: col("w"), "__fw"), *shown(lambda: t.window(t.func("lead", col("w")), partition=[col("k")], order=[o.copy() for o in order]), "__tw")], t.subquery(moments, "__q"))
    if not gaps:
        return out
    return t.union_all([out, t.select([t.alias(col("k"), "__k", quoted=False), t.alias(t.lit(None), "__f", quoted=False),
                                       t.alias(t.func("min", col("p")), "__t", quoted=False), t.alias(t.lit(0), "__v", quoted=False), *_before_all(walls, "w")],
                                      t.subquery(every(), "__m"), group_by=[col("k")])])
