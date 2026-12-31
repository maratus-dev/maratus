"""A fact's rows as a CTE: the columns and dates read, joins to dimensions, bridges, shifted copies."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Sequence
from functools import reduce
from typing import TYPE_CHECKING, Literal, cast

from sqlglot import exp

from .. import sqltree as t
from ..allowed import Allowed
from ..dates import LONGEST, _end, _move, _start
from ..each import event_of
from ..filter_tree import lift_every
from ..formula import AS_OF, columns_in, fill, qualify
from ..model import (
    ENTITY,
    FIXED,
    Fact,
    Hop,
    each_of,
    lived_day,
    value_dims,
)
from ..model.counters import counters_read
from ..model.facts import written_at
from ..model.refs import IDENT, TIME_UNITS
from ..model.zones import EAST, WEST, day_start
from ..orphans import fact_joins, fact_orphan_hops, joined
from ..resolve import Inst
from ..savings import saves
from ..sqltree import Piece, duckdb_text
from ..weights import Mode, allocation
from .clock import own_day
from .core import _Core, hop_column
from .later import DAY
from .lookups import Outer, _simple
from .sql import dim_col_t
from .survey import survey_columns

if TYPE_CHECKING:
    from . import _Builder

MOST_APART = 4          # stretches of days a fact's rows are asked for apart: each is two more comparisons a row


class _Facts(_Core):
    """A fact's rows as a CTE: the columns and dates read, joins to dimensions, bridges, shifted copies."""

    def used_columns(self, i: Inst, value: bool = True) -> list[str]:
        """Columns of the fact that the instance's value (unless `value` is false) and conditions read."""
        x, column = self.m.measures[i.measure], '"__d_{}"'.format      # the model's SQL is text
        texts = [fill(x.expr, column) if x.expr and value else None, fill(x.where, column) if x.where else None]
        texts += [fill(w, column) for f in i.filters if (w := self.m.modifiers[f].where)]
        if fn := self.funnel_of(i):
            own = self.fact(i).own_zone(self.fact(i).clock)
            texts += [*((self.fact(i).clock,) if own is None else (own.utc_name, own.zone_name)), *(fill(c, column) for _, c in fn.steps), *(fill(x.where, column) for x in fn.exclude)]
        return list(dict.fromkeys([*(c for text in texts if text for c in columns_in(text) if not c.startswith("__")), *self.hours_column(i), *self.seconds_columns(i), *self.version_read(i), *self.kind_columns(i),
                                   *(survey_columns(self.m, self.q, i) if value else ()),
                                   *(c.fell for c in counters_read(self.fact(i), x.expr if value else None, x.where)), *(self.gap_columns(i) if value else ()),
                                   *([key] if value and (key := self.guest_key(i)) is not None else [])]))

    def gap_columns(self, i: Inst) -> list[str]:
        """The date of the reading before, and the key, of the readings a measure of a counter's growth reads, where a note may say that growth crossed into the answer's period, or
        out of it (statement_warned.py). Not of an instance moved by a shift, nor of one dated by another date than the order of the readings."""
        x, f = self.m.measures[i.measure], self.fact(i)
        read = counters_read(f, x.expr, x.where)
        if not self.gaps_told or not read or i.shift or i.trim or i.window or f.order_by or not (self.days_counted(i)[0] or self.starts_t(i)):
            return []
        return [*f.sequence, *(c.since for c in read)]

    def starts_t(self, i: Inst) -> list[exp.Expr]:
        """The first day of each calendar period of `by` an instance's row is in."""
        return [self.key_t(i, k, j) for j in self.kept(i) if (k := self.by[j]).kind == "date"]

    def dates(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
        """Dates of the fact's column outside which the instance's conditions keep none of its rows (no first day: no
        bound). The last one is as_of at the latest: no row dated after it is read (SEMANTICS section 2), by the day the
        instance counts a row on (moved by a shift) and by the row's own date."""
        if not saves("days_read"):            # every row known: what the request keeps, the conditions say again
            return None, None if self.ahead(i) else self.as_of
        return self.days_counted(i)

    def days_counted(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
        """`dates`, whichever rows the statement reads."""
        lo, last = self._dates(i)
        if i.cut and not i.life and not self.life_keys(i):      # @before, @after cut the rows' own dates
            lo = max(lo or i.cut.first, i.cut.first) if i.cut.first else lo
            last = min(last or i.cut.last, i.cut.last) if i.cut.last else last
        if (days := self.filtered_days(i)) is not None:         # the filters on a month, on a quarter cut them too
            lo, last = max((x for x in (lo, days[0]) if x), default=None), min((x for x in (last, days[1]) if x), default=None)
        if self.state(i):           # a row that started before the period may hold in it: no lower bound on `from`
            lo, last = None, self.as_of if self.in_life(i) else self.cap_day(i)     # days of life: up to as_of
        elif self.on(i) == "ended" or self.arrives(i):   # ... or end in it, or arrive in a cohort on its anchor day
            lo = None
        if self.ahead(i):           # dated ahead: as_of does not cut its rows; shifted, its conditions cut them (a plan is small)
            return (lo, last) if not i.shift else (None, None)
        hi = min(last or self.as_of, self.as_of)
        if not i.shift:
            return lo, hi
        if self.off_the_day(i) or i.life and i.life.hours is not None and self.events_off_the_day():     # nor of the days a shift reads
            return None, self.as_of
        first, end = self.moved_back(i, lo, hi)
        if self.q.cohort and not self.state(i) and self.role(i) != "entity":     # no anchor: its cohort date is the row's own, not moved
            first, end = max(first or self.q.cohort[0], self.q.cohort[0]), min(end, self.q.cohort[1])
        return first, end

    def moved_back(self, i: Inst, lo: dt.date | None, hi: dt.date) -> tuple[dt.date | None, dt.date]:
        """The dates of the rows a shift moves to the days lo..hi."""
        assert i.shift
        by_anchor = i.life or self.life_keys(i)      # its days are counted from another day of the entity: from 22 February 29 days on
        # is 23 March, and 22 March with 29 days on, moved back a month, is the 20th: no exact end, the margin below
        if not (by_anchor or i.shift.whole or i.shift.unit in LONGEST or self.later(i) or self.state(i)):        # the days own_days asks the rows by
            return lo and self.own_day(i, lo - DAY) + DAY, min(self.own_day(i, hi), self.as_of)
        n, unit = i.shift.n, i.shift.unit         # the conditions see the dates moved by -n units: undo it, with a margin for month ends
        cal, gap = self.m.calendar, dt.timedelta(days=3 if unit not in LONGEST and not self.later(i) else 7)     # a retail year's day may land a week from it
        if i.shift.whole:                  # the whole periods the first and the last day move to
            return (lo and _start(unit, _move(lo, n, unit, cal), cal) - gap), min(_end(unit, _move(hi, n, unit, cal), cal) + gap, self.as_of)
        return (lo and _move(lo, n, unit, cal) - gap), min(_move(hi, n, unit, cal) + gap, self.as_of)

    def held_from(self, i: Inst) -> dt.date | None:
        """For a state: a day before the first day the instance reads (None: no bound). A row that no longer holds on it
        holds on none of the days read, and its start and its end cancel out in running totals: it is not read."""
        q = self.q
        if not saves("days_read") or not self.state(i) or not (q.period and self.span(i) or i.window):
            return None
        first = self._dates(i)[0] if i.window or not q.period else q.period[0]      # the earliest piece starts on it, or later (first_piece)
        if first is None:
            return None
        if i.shift:                                                  # the days a shift reads, with a margin for month ends
            first = _move(first, i.shift.n, i.shift.unit, self.m.calendar) - dt.timedelta(days=3 if i.shift.unit not in LONGEST else 7)
            first = _start(i.shift.unit, first, self.m.calendar) if i.shift.whole else first      # ... from the start of its period
            if i.shift.n > 0:          # forward, the days read end on the last day known: a row in force on it is one of the answer
                if self.marked(i):     # ... which the statement reads (the fact's watermark)
                    return None
                first = min(first, self.as_of)
        return first - dt.timedelta(days=1)                         # `opening` reads the eve of a piece

    def undated(self, i: Inst) -> bool:
        """Whether the instance counts the rows without a date: they are after no day, so as_of does not cut them, and
        nothing else needs a date (no `period`, no `cohort`; a life window, a step of life or a funnel's step needs a
        date, a state its days)."""
        return bool(not self.span(i) and not self.q.cohort and not i.life and not self.life_keys(i)
                    and not self.state(i) and not self.funnel_of(i) and self.filtered_days(i) is None)

    def _dates(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
        q, entity, period = self.q, self.role(i) == "entity", self.span(i)
        own = bool(i.shift) and not self.state(i) and not entity         # a fact without an anchor: `dates` cuts its rows' own dates
        cohort = None if own or self.moves_cohort(i) else q.cohort       # a shifted row's own cohort: no bound on its moved dates
        lo: dt.date | None
        hi: dt.date | None
        spans = [s for s in (period, cohort) if s]
        if fn := self.funnel_of(i):     # starts in the period, their next steps up to `within` later, nothing after as_of
            n, unit = fn.within
            if not own_day(self.fact(i)):       # its steps are found by `time`, whatever their dates: a cohort alone is one of days
                return (cohort[0] if entity and cohort else None), None if self.ahead(i) else self.as_of
            reach = dt.timedelta(days=-(-n * {"minute": 1, "hour": 60, "day": 1440}[unit] // 1440) + self.funnel_slack(self.m.facts[fn.fact]))
            lo = max((s[0] for s in spans), default=None) if entity else (period[0] if period else None)
            return lo, min(period[1] + reach, self.as_of) if period else self.as_of
        if i.life:      # cohort days in the period and the cohort window, old enough; an entity's rows on its days first..last
            first, last, _ = i.life
            if i.window:    # cohort days in the windows: back from the earliest last day of a row, up to the last one old enough
                hi = self.window_cap(i)
                lo = self._reach_back(i, period and min(period[0], hi))
                if cohort:
                    lo, hi = max(lo or cohort[0], cohort[0]), min(hi, cohort[1])
            else:
                hi = min([s[1] for s in spans] + [self.as_of - dt.timedelta(days=lived_day(i.life))])
                lo = max((s[0] for s in spans), default=None)
            if not entity or self.m.is_anchor_fact(self.fact(i)):      # the row's date is its cohort date
                return lo, hi
            if self.off_the_day(i) or i.life.hours is not None and self.events_off_the_day():     # its hours are those of `time`: times()
                return None, None if self.ahead(i) else self.as_of
            return lo and lo + dt.timedelta(days=first), self.as_of if last is None else hi + dt.timedelta(days=last)
        if self.life_keys(i):   # cohorts picked by `period` and `cohort`; their rows up to as_of
            return max((s[0] for s in spans), default=None), self.as_of
        lo, hi = period or (None, None)
        if i.window:    # a window ends on a row's last day, not after the period or as_of, and reaches back from it
            hi = self.cap_day(i) if self.ahead(i) else min(hi or self.as_of, self.as_of)     # dated ahead: the end of `period`
            # the earliest last day of a row: as_of may come before the period, and under a shift ahead the last day known is moved back too
            lo = self._reach_back(i, lo and self.first_end(i, lo, min(hi, self.window_cap(i))))
        if cohort:    # an entity's rows are on or after its anchor; a fact without one is cut by its own date
            lo = max(lo or cohort[0], cohort[0])
            hi = hi if entity else min(hi or cohort[1], cohort[1])
        return lo, hi

    def off_the_day(self, i: Inst) -> bool:
        """Whether a window in hours, or a funnel's, finds the instance's rows by a column that is not their date's: `time`, where
        the fact names another one (the moment a row ends is that of the day it is counted on). A date bounds no such row: nothing
        says how far a sale's day in the books is from its time at the till."""
        return bool(i.life and i.life.hours is not None or self.funnel_of(i)) and self.on(i) != "ended" and not own_day(self.fact(i))

    def events_off_the_day(self, anchor: str | None = None) -> bool:
        """Whether the lives start on events (each(M)) whose `time` is another column than their date: `period` picks the date, the
        hours count from the time, so no day of the period says where a window in hours lies. The lives of this statement, or
        those of an instance's `anchor`, which an inner statement counts."""
        each = each_of(anchor) if anchor else self.m.entity and self.m.entity.each
        return bool(each) and not own_day(self.m.facts[str(self.m.measures[event_of(self.own_m, str(each)).measure].fact)])

    def times(self, i: Inst) -> tuple[dt.date | None, dt.date | None]:
        """Days outside which no `time` of the instance's rows lies (open: no bound), where its hours are read from it and not from
        the date, which dates() leaves open there: the days of life that hold the window's hours, from the first to the last anchor
        the instance reads, a day wider for a zone whose clocks jumped (by a day at most). No bound for lives that start on
        events whose moment may be as far from their date, nor for a shift or a window over cohort days."""
        if not saves("days_read") or not self.off_the_day(i) or i.life is None or i.life.last is None or i.shift or i.window or self.events_off_the_day():
            return None, None
        spans = [s for s in (self.span(i), self.q.cohort) if s]
        first, last = max((s[0] for s in spans), default=None), min([s[1] for s in spans] + [self.as_of - dt.timedelta(days=lived_day(i.life))])
        return first and first + dt.timedelta(days=i.life.first - 1), last + dt.timedelta(days=i.life.last + 1)

    def starts(self, i: Inst) -> tuple[dt.date, dt.date, int] | None:
        """For a step of a funnel found by a `time` that is another column than the date: the days its starts are dated on (`period`)
        and the minutes a step may come after its start. None: another instance, or no `period` to bound it."""
        fn, period = self.funnel_of(i), self.span(i)
        if not saves("days_read") or fn is None or period is None or i.shift or not self.off_the_day(i):
            return None
        return *period, fn.within[0] * TIME_UNITS[fn.within[1]] // 60

    def near_starts_t(self, f: Fact, tab: str, starts: tuple[dt.date, dt.date, int]) -> list[exp.Expr]:
        """The rows whose `time` can be a step's: from the first time of a row dated on the days the funnels start on, to the limit
        after the last. Read from the rows themselves, as nothing else says how far a date is from its time."""
        first, last, minutes = starts

        def end(agg: str) -> exp.Expr:
            return t.scalar(t.select([t.agg(agg, t.piece(f.ordered("__p", str(f.time))))], self.rel_t(f.table, "__p"),
                                     where=t.and_(*self.days_of_t(f, "__p", str(f.date), f.start("__p"), (first, last)))))
        return [t.compare(f.ordered(tab, str(f.time)), ">=", end("min")),
                t.compare(f.ordered(tab, str(f.time)), "<=", t.plus(end("max"), t.interval(minutes, "MINUTE")))]

    def fact_cte(self, f: Fact, dims: list[str], columns: list[str], anchor_needed: bool,
                 dates: tuple[dt.date | None, dt.date | None] = (None, None), held: dt.date | None = None, states: bool = False,
                 undated: bool = False, orphan_reads: Collection[str] = (), times: tuple[dt.date | None, dt.date | None] = (None, None),
                 starts: tuple[dt.date, dt.date, int] | None = None, pieces: Sequence[tuple[dt.date | None, dt.date | None]] = ()) -> exp.CTE:
        """`states`: the rows are read as states (held_from gives `held`; their ends are computed once, see the dialect's held_once_t).
        `orphan_reads`: dimensions the answer reads on this fact from its other parts (whose rows a rollup answers): the joins
        whose orphans its flags count, as the fact's CTE would if every part read its rows."""
        rows = self.fact_select(f, dims, columns, anchor_needed, dates, held, undated, orphan_reads=orphan_reads, times=times, starts=starts, pieces=pieces)
        joined(f.name, self.orphan_joins.get(f.name, ()))     # the joins whose orphans the answer counts, or says it does not (ORPHANS_NOT_COUNTED)
        return t.cte(f"f_{f.name}", rows, materialized=self.d.held_once_t if states else self.d.rows_once_t)

    def fact_select(self, f: Fact, dims: list[str], columns: list[str], anchor_needed: bool,
                    dates: tuple[dt.date | None, dt.date | None] = (None, None), held: dt.date | None = None, undated: bool = False,
                    extra_cols: list[tuple[str, exp.Expr]] | tuple[tuple[str, exp.Expr], ...] = (),
                    orphan_reads: Collection[str] = (), times: tuple[dt.date | None, dt.date | None] = (None, None),
                    starts: tuple[dt.date, dt.date, int] | None = None, pieces: Sequence[tuple[dt.date | None, dt.date | None]] = ()) -> exp.Select:
        """The fact's rows with what its instances read: columns, the date, the entity and its anchor, dimensions;
        `dates` (and `times`, the days of their `time`) cut them, but not the rows without a date when `undated` (an instance counts them). `orphan_reads`:
        the dimensions other parts of the answer read on this fact (through a rollup): their joins are made for the
        orphan flags, not for columns of this CTE. `starts`: every instance is a step of a funnel that starts on these days (see starts()).
        `pieces`: the days each instance reads, whose hull `dates` is (days_apart())."""
        applied = self.applied.get(f.name, {d for d, _ in self.q.filters})
        d_, ent, tab = self.d, self.m.entity, f.table
        if (known := self.mark_day(f)) is not None and dates[1] is not None:      # the last day known is one of the request's: a bound as any other
            dates = dates[0], min(dates[1], known)
        # a dimension over dimensions is computed from theirs: they are joined (looked up) as if read, without a column
        read, base_hops = fact_joins(self.m, f, dims)
        hops: list[Hop] = list(base_hops)
        if orphan_reads:
            _, all_hops = fact_joins(self.m, f, [*dims, *orphan_reads])
            hops = list(all_hops)
        all_reads = [*dims, *orphan_reads]
        from_measure = [d for d in read if self.m.dimensions[d].measure or self.m.dimensions[d].take]     # and first or last values
        states = [d for d in read if self.m.dimensions[d].state]
        # dimensions per value of the same `per` over the same rows: one GROUP BY, joined once (__mg<n>), a column each
        groups = self.value_groups([d for d in from_measure if self.m.dimensions[d].per and not self.m.dimensions[d].ranked and _simple(self.m, str(self.m.dimensions[d].measure))])
        shared = {d: f'__mg{n}."__v_{d}"' for n, g in enumerate(x for x in groups if len(x) > 1) for d in g}

        def sql_of(d: str) -> str:              # the dimension's expression on these rows ({as_of}: the request's day)
            if (x := self.m.dimensions[d]).over:
                return fill(x.expr, lambda y: duckdb_text(self.d.date_t(self.as_of)) if y == AS_OF else f"({sql_of(y)})")
            return x.value_of(shared[d]) if d in shared else x.sql_on(f)
        # the tables to join: of the dimensions read, and of the `per` dimension a dimension from a measure is joined on
        plain = list(dict.fromkeys([*(d for d in read if d not in from_measure and d not in states),
                                    *(str(p) for d in [*from_measure, *states] if (p := self.m.dimensions[d].per))]))
        # dimensions reached through a bridge (several rows per key) are not joined here, so the fact keeps one row per row:
        # their values are joined to the rows of the instances that read them (bridged()); here the key the bridge is joined on
        bridged = [d for d in plain if self.m.many(f, self.m.dimensions[d])]
        # the entity's row is joined only when something reads it: the anchor (not the events' days, around.py), the date an
        # axis counts from, or a dimension kept there or behind it
        if anchor_needed and ent and f.entity and ent.table != tab and (ent.each is None or self.axis_names()):
            hops.extend(h for h in self.m.route(f, ent.table) or () if h not in hops)
        join_entity = bool(ent and any(h.to == ent.table for h in hops))
        def entity() -> exp.Expr:
            return t.column(f.entity, tab) if f.entity else t.lit(None)
        around = self.event_joins_t(entity()) if anchor_needed and f.entity else []       # each event of the entity, its day the anchor (around.py)

        def anchor() -> exp.Expr:
            if around:
                return t.column("__at", "__ev")
            day = ent.anchor_at(ent.table) if ent and (join_entity or ent.table == tab) else None      # an entity without one: read by nobody (lifeless)
            return t.cast(t.lit(None), "DATE") if day is None else d_.as_date_t(day)

        def start() -> exp.Expr:
            return t.piece(f.start(tab))
        single = [d for d in dims if d not in bridged]
        cols: list[Piece] = [*(t.aliased(self.fact_column_t(f, c), c) for c in columns), t.aliased(d_.as_date_t(start()), "__date"),
                             t.aliased(entity(), "__entity"), t.aliased(anchor(), "__anchor"), *(t.alias(t.paren(sql_of(d)), f"__d_{d}") for d in single)]
        names = [*columns, "__date", "__entity", "__anchor", *(f'"__d_{d}"' for d in single)]
        if extra_cols:
            cols += [t.aliased(t.fresh(expr), alias) for alias, expr in extra_cols]
            names += [alias for alias, _ in extra_cols]
        axes = self.axes_read(f, bool(ent and (join_entity or ent.table == tab)))
        cols += [t.aliased(e, c) for c, e in axes]
        names += [c for c, _ in axes]
        stages, staged, active = self.lifecycle_t(f, anchor())       # new, returning, resurrecting, dormant: who was active when
        cols += stages
        names += staged
        markers = self.dormant_markers(f)         # the grains whose rows of dormant entities the fact's rows carry (dormant.py)
        cols += [t.aliased(t.col(f"__dm_{g}", tab), f'"__dm_{g}"') for g in markers]
        names += [f'"__dm_{g}"' for g in markers]
        if f.interval:
            ends = self.held_t(f) + ([t.aliased(self.hour_end_t(f), "__tend")] if any(c == "__time" for c, _ in axes) else [])   # hours of the end
            cols += ends
            names += [e.alias for e in ends]
        ended, labels = self.end_labels_t(f, [d for d in states if d not in bridged], entity())     # read at the moment a row ends
        cols += ended
        names += [f'"{e.alias}"' for e in ended]
        if bridged:                # a number per row, so that a row met once per bridge row is counted once per value
            gates: dict[str, Hop] = {}
            for d in bridged:
                if (gate := self.m.gate(f, self.m.dimensions[d].table)) is not None:
                    gates[gate.to] = gate
            cols += [t.aliased(t.window(t.func("row_number")), "__rid"), *(t.alias(hop_column(h.column, h.frm), f"__b_{b}") for b, h in gates.items())]
            names += ["__rid", *(f'"__b_{b}"' for b in gates)]
        self.names[f"f_{f.name}"] = names
        cols += self.orphan_flags(f, hops, all_reads)       # not in `names`: read by the parts that read these rows as they are, nothing else
        joins = [*self.joined_t(hops), *around, *active]
        for d in states:            # the entity's row in force at the time of this row: the latest started by then, while it holds
            per, s = self.m.dimensions[d].per, f"__s_{d}"
            key = self.state_by_t(d, t.paren(self.m.dimensions[per].sql_at(tab)) if per else entity())     # or the row's currency, the report's
            joins.append(t.join(self.lookup_t(self.in_force_t(d), s), t.and_(t.compare(t.column("__k", s), "=", key),
                                self.held_at_t(d, s, f.moment(tab), self.by_days(d), self.moment_of_t(d, f, tab))), "LEFT"))
        joins += labels
        conds: list[Piece] = [a.sql_t(t.paren(sql_of(d)), d_) for d, a in self.q.filters if d in applied and not self.m.many(f, self.m.dimensions[d])]
        done = self.applied_trees.get(f.name, set(range(len(self.q.filter_trees))))
        conds += [w.sql_t(lambda d: t.paren(sql_of(d)), d_) for k, w in enumerate(self.q.filter_trees) if k in done]
        # the dates every instance of this fact keeps, on the bare column, so that an index, a partition or a row group
        # outside them is skipped (CAST(column AS DATE) would hide the column from them)
        span = [*self.span_of_t(f, tab, dates), *self.span_of_time_t(f, tab, times)]
        if span and markers and dates[0] is not None:      # a dormant row is dated on the first day of its period: a span that
            low = [t.paren(t.and_(t.not_(t.is_null(t.col(f"__dm_{g}", tab))),
                                  t.compare(f.start(tab), ">=", self.d.date_t(_start(g, dates[0], self.m.calendar))))) for g in markers]
            span[0] = t.paren(t.or_(span[0], *low))     # cuts that period keeps it (as the conditions of period do)
        if span and undated:                               # an instance counts the rows without a date too
            span = [self.or_undated(f, tab, dates, span)]
        outer = Outer(f, frozenset(applied), tuple(span), dates, undated)

        def value_join(query: exp.Expr, s: str, key: Piece) -> exp.Join:
            return t.join(self.lookup_t(query, s), t.compare(t.column("__k", s), "=", key), "LEFT")
        for d in from_measure:                             # the measure's value per entity (per value of `per`), on its key
            per = self.m.dimensions[d].per
            if not per:                                    # ... or the entity's first (last) value
                joins.append(value_join(self.entity_lookup_t(d), f"__m_{d}", entity()))
                continue
            if self.m.dimensions[d].ranked:                # its group among every value of `per`, not among those these rows have
                joins.append(value_join(self.grouped_t(d, self.per_value_any_t(d)), f"__m_{d}", t.paren(self.m.dimensions[per].sql_at(tab))))
                continue
            simple = _simple(self.m, str(self.m.dimensions[d].measure))
            group = next((g for g in groups if d in g), [d])
            if len(group) > 1 and d == group[0]:
                joins.append(value_join(self.per_value_t(group, outer), shared[d].split(".", 1)[0], t.paren(self.m.dimensions[per].sql_at(tab))))
            elif len(group) == 1:
                each = self.per_value_t([d], outer) if simple else self.per_value_any_t(d)
                joins.append(value_join(each, f"__m_{d}", t.paren(self.m.dimensions[per].sql_at(tab))))
        conds += [t.fresh(c) for c in span] if undated or markers or (parts := self.days_apart(f, tab, pieces)) is None else parts
        conds += self.near_starts_t(f, tab, starts) if starts else []
        if (own := self.m.redated(f)) is not None:        # dated by another of its dates: a row dated after as_of is no row yet, whatever that date
            conds += self.unknown_cut(own, tab)
        if (cut := self.sample_cut_t(f, entity())) is not None:      # the rows of the sampled entities only
            conds.append(cut)
        if self.mark_t(f) is not None:     # nothing is known after the fact's last day of data: its rows there are not read
            # the day as a column of a one-row join, not a subquery under OR: SQL Server computed that one again for each row
            # (23 s on 5 thousand orders, 0.2 s so)
            if known is None:
                joins.append(t.join(t.table(f"wm_{f.name}", "__w"), how="CROSS"))
            if known is None or dates[1] is None:
                conds.append(self.up_to_mark(f, tab, known))
            if own is not None:        # dated by another of its dates: by the row's own date too, as as_of cuts it
                conds.append(self.up_to_mark(own, tab, known))
        if held and f.interval and f.end and f.until != "until_next":    # rows of an interval fact that end before the days read
            def end() -> exp.Expr:
                return d_.moment_t(qualify(str(f.end), tab))
            opened = [t.is_null(end()), *([t.compare(d_.as_date_t(end()), "=", d_.date_t(f.open))] if f.open else [])]
            made = d_.name == "duckdb" and IDENT.fullmatch(f.end) is None        # not a column: asked once, of what it is made from
            still = [d_.bound_or_none_t(d_.as_date_t(end()), ">=", held), *opened[1:]] if made else [*opened, t.compare(d_.as_date_t(end()), ">=", d_.date_t(held))]
            conds.append(t.paren(t.or_(*still)) if len(still) > 1 else still[0])
        source: exp.Expr = self.fact_rows_t(f, columns, [*cols, *joins], conds, dates, undated)
        if markers:      # the fact's rows UNION ALL the rows of its dormant entities (an entity with no row in the period): the
            # columns it reads on its table, from the pieces themselves (measures, joins, dates, dimensions on its own table)
            used = self.dormant_columns(tab, [*cols, *joins, *conds, source], markers)
            source = t.subquery(self.dormant_from_t(f, used, source, tab), tab)
        return t.select(cols, source, joins=joins, where=t.and_(*conds) if conds else None)

    def up_to_mark(self, f: Fact, tab: str, known: dt.date | None = None) -> exp.Expr:
        """The condition that a row of the fact (aliased `tab`) is dated up to the last day of data (`__w`, a one-row join; `known` where it
        needs no reading: mark_day), or not at all."""
        start = f.start(tab)
        if known is not None:
            return self.d.bound_or_none_t(start, "<", known + dt.timedelta(days=1))
        return t.paren(t.or_(t.is_null(start), t.compare(self.d.as_date_t(start), "<=", t.column("__wm", "__w"))))

    def days_apart(self, f: Fact, tab: str, pieces: Sequence[tuple[dt.date | None, dt.date | None]]) -> list[exp.Expr] | None:
        """The condition that keeps the days instances read where they lie apart (this quarter and that of the year before: two of five), so that what is between
        them is not joined and carried to be left out. None where their hull says it as well, and on the other databases, not measured."""
        if self.d.name != "duckdb" or not pieces or not f.date:
            return None
        known, one = self.mark_day(f), dt.timedelta(days=1)
        spans: list[tuple[dt.date, dt.date]] = []
        for first, last in sorted((a, min(b, known or b)) for a, b in pieces if a is not None and b is not None):
            if spans and first <= spans[-1][1] + one:
                spans[-1] = (spans[-1][0], max(last, spans[-1][1]))
            elif first <= last:
                spans.append((first, last))
        if any(a is None or b is None for a, b in pieces) or not 1 < len(spans) <= MOST_APART:
            return None
        if 4 * sum((b - a).days + 1 for a, b in spans) > 3 * ((spans[-1][1] - spans[0][0]).days + 1):
            return None
        return [t.paren(t.or_(*(t.paren(t.and_(*self.span_of_t(f, tab, s))) for s in spans)))]

    def orphan_flags(self, f: Fact, hops: list[Hop], reads: Collection[str]) -> list[exp.Alias]:
        """Per join of the fact's rows by a key the request reads a dimension through (`reads`: the dimensions read on the
        fact's rows), 1 where the row's key is not empty and finds no row (dbt's relationships), else 0: the parts sum them
        in the scan they make (ORPHAN_ROWS, docs/design/data-profile.md). Not for a join read through for no dimension the
        request reads (an anchor, a date, a key only), nor for a table whose orphans the model accepts, nor where the
        dialect would read the parts again to carry the count (`counts_orphans`: the joins are recorded for
        ORPHANS_NOT_COUNTED instead). `fact_orphan_hops` chooses the joins, as for a rollup part."""
        wanted = set(fact_orphan_hops(self.m, f, reads))
        flags = [(f"__orph{n}", h) for n, h in enumerate(hops) if h in wanted]
        self.orphan_joins[f.name] = [h for _, h in flags]
        if not self.d.counts_orphans:
            return []
        self.orphaned[f.name] = flags
        return [t.aliased(t.case([(t.and_(t.not_(t.is_null(hop_column(h.column, h.frm))), t.is_null(hop_column(h.key, h.to))), t.lit(1))], t.lit(0)), c)
                for c, h in flags]

    def unknown_cut(self, f: Fact, tab: str) -> list[exp.Expr]:
        """The condition that leaves out the rows of the fact (aliased `tab`) dated after as_of: nothing after the last
        complete day is known (SEMANTICS section 2). The rows without a date are after no day. None for a fact without a date."""
        dates = (None, self.as_of)
        span = self.span_of_t(f, tab, dates)
        return [self.or_undated(f, tab, dates, span)] if span else []

    def or_undated(self, f: Fact, tab: str, dates: tuple[dt.date | None, dt.date | None], span: Sequence[exp.Expr]) -> exp.Expr:
        """The conditions `span` of the days `dates` (span_of_t), true of a row without a date too."""
        first, last = dates
        if first is None and last is not None and f.date not in f.zoned and f.own_zone(f.date) is None:
            return self.d.bound_or_none_t(f.start(tab), "<", last + dt.timedelta(days=1))
        return t.paren(t.or_(t.is_null(f.start(tab)), t.and_(*span)))

    def span_of_t(self, f: Fact, tab: str, dates: tuple[dt.date | None, dt.date | None]) -> list[exp.Expr]:
        """The conditions that keep the rows of a fact from day dates[0] to dates[1] (either may be open). On a column
        that holds instants, the instants the zone's days start at: `event_time >= TIMESTAMPTZ '2026-02-28 23:00:00+00'`
        rather than its wall clock against a date, which an index or a partition cannot use; with the wall clock too, and
        the instants a day wider, where the clocks go back across midnight near that day (zones.day_start)."""
        if not f.date:                  # a fact without a date: no day to cut its rows by (the instances that need one have no link)
            return []
        return self.days_of_t(f, tab, f.date, f.start(tab), dates)

    def span_of_time_t(self, f: Fact, tab: str, times: tuple[dt.date | None, dt.date | None]) -> list[exp.Expr]:
        """The condition that keeps the rows whose `time` is on the days times[0] to times[1], on the bare column as in span_of_t; a
        row without one, which stands at the midnight of its date, is left to the conditions."""
        if f.time is None or times == (None, None):
            return []
        within = self.days_of_t(f, tab, f.time, f.local(tab, f.time), times)
        return [t.paren(t.or_(t.and_(*within), t.is_null(t.piece(written_at(tab, f.time)))))]

    def days_of_t(self, f: Fact, tab: str, column: str, local: str, dates: tuple[dt.date | None, dt.date | None]) -> list[exp.Expr]:
        """span_of_t's conditions on one column (or SQL) of the fact, whose clock on the wall is `local`."""
        out: list[exp.Expr] = []
        bounds: tuple[tuple[dt.date | None, Literal[">=", "<"]], ...] = ((dates[0], ">="), (dates[1] and dates[1] + dt.timedelta(days=1), "<"))
        for k, (d, op) in enumerate(bounds):
            if d is None:
                continue
            if (own := f.own_zone(column)) is not None and own.held == "instant":      # the bare column, as wide as the days of all zones are apart
                side = -EAST if k == 0 else WEST
                out.append(t.compare(t.column(column, tab), op, self.d.instant_t(dt.datetime.combine(d, dt.time(), dt.UTC) + dt.timedelta(hours=side))))
                out.append(t.compare(local, op, self.d.date_t(d)))
                continue
            if column not in f.zoned or not IDENT.fullmatch(column):
                out.append(self.d.day_bound_t(local, op, d))
                continue
            at, exact = day_start(f.zone, d)
            out.append(t.compare(t.column(column, tab), op, self.d.instant_t(at if exact else at + dt.timedelta(days=2 * k - 1))))
            if not exact:
                out.append(t.compare(local, op, self.d.date_t(d)))
        return out

    def axis_names(self) -> list[str]:
        """The keys of axes the request reads: of `by`, then of its filters, each once (the same SQL every run)."""
        return list(dict.fromkeys([*(k.name for k in self.by if k.kind == "axis"), *(d for d, _ in self.q.on_axes)]))

    def axes_read(self, f: Fact, joined: bool) -> list[tuple[str, exp.Expr]]:
        """(column, expression): the date (or time) each axis of the breakdown counts from, on the entity's row (`joined`),
        and the row's own time when one counts hours; none for a fact without an entity."""
        # in the order of `by`, then of the filters: the same SQL every run
        used = [self.m.axes[k] for k in self.axis_names()]
        hour = [("__wall", self.wall_t(f))] if self.reads_hour() else []     # the hour of the day: the row's time on the wall
        if not used or not f.entity or self.m.entity is None:
            return hour
        out: list[tuple[str, exp.Expr]] = [(f'"__ax_{a.name}"', self.since_t(f, a.name) if joined else t.cast(t.lit(None), "TIMESTAMP"))
                                           for a in dict.fromkeys(a for a, _ in used)]
        return out + self.hour_columns_t(f, joined) + hour     # the row's time on the clock its hours are counted on (elapsed.py); its wall clock for the hour of the day

    def among_t(self, f: Fact, per: str, applied: Collection[str], span: Sequence[exp.Expr]) -> exp.Select | None:
        """The values of `per` the rows of the fact's CTE can have, for a dimension per value to count only those: the
        fact's rows on the CTE's dates that pass the request's filters on plain dimensions (the CTE keeps a part of these
        rows: its other filters read dimensions from measures and states). None without dates (the subquery would read
        every row, as the count itself), or when a row has several values of `per` (a bridge on the way)."""
        dims = self.m.dimensions
        if not span or self.m.many(f, dims[per]) or self.m.route(f, dims[per].table) is None:
            return None
        plain = [(d, a) for d, a in self.q.filters
                 if d in applied and not dims[d].measure and not dims[d].take and not dims[d].state and not self.m.many(f, dims[d]) and self.m.route(f, dims[d].table) is not None]
        hops: list[Hop] = []
        for d in dict.fromkeys([per, *(d for d, _ in plain)]):
            hops.extend(h for h in self.m.route(f, dims[d].table) or () if h not in hops)
        conds = [*(a.sql_t(t.paren(dims[d].sql_at(f.table)), self.d) for d, a in plain), *(t.fresh(c) for c in span)]
        return t.select([dims[per].sql_at(f.table)], self.rel_t(f.table, f.table), joins=self.joined_t(hops), where=t.and_(*conds))

    def source(self, i: Inst) -> str:
        """The CTE an instance reads: its fact's rows (origin), or those rows met once per value of the dimensions it reads
        through a bridge (bridged); a state, its rows read on days (they met the bridges before: state_rows), or, late(),
        those rows met through the bridges after. (One read from a rollup reads no CTE: source_t.)"""
        if self.state(i) and not self.late(i):
            return self.origin(i)
        return self.through(self.origin(i), i)

    def source_t(self, i: Inst, as_: str) -> exp.Expr:
        """The rows an instance reads, in FROM under an alias: its CTE (source), or the rows of its rollup (a state's: a CTE
        of its own, state_rollups.rolled_states_t)."""
        if i not in self.rolled:
            return t.table(self.source(i), as_)
        return t.table(self.origin(i), as_) if self.state(i) else t.subquery(self.rollup_rows_t(i), as_)

    def state_rows(self, i: Inst) -> str:
        """The CTE whose rows a state reads on the days of each answer row: its fact's rows, or those rows met once per value
        of the dimensions it reads through a bridge. A row held on a day is so counted once in each of its values. A state
        that meets the bridges after its days are read (late()) reads its fact's rows."""
        return f"f_{self.fact(i).name}" if self.late(i) else self.through(f"f_{self.fact(i).name}", i)

    def late(self, i: Inst) -> bool:
        """Whether a state meets the bridges it reads after its rows are read on days, not before: when one of its
        conditions read on the rows met through a bridge also reads a dimension of a state. That one is read at the end
        of the day read (SEMANTICS section 10), while the fact's rows carry its value at their start: `segment` b2b or
        `wallet_then` not high reads the wallet of each day read, on each of the customer's segments."""
        if not self.state(i):
            return False
        f, dims = self.fact(i), self.m.dimensions
        return any(any(self.m.many(f, dims[x]) for x in ds) and any(dims[x].state for x in ds) for _, ds in self.tail_t(i))

    def through(self, base: str, i: Inst) -> str:
        """The rows of `base` met through the bridges the instance reads (a CTE of bridged()), or `base` when it reads none."""
        reads = self.bridged_reads(i)
        keep = list(dict.fromkeys([*self.bridged_keys(i), *self.bridged_values(i)]))     # one row per value of these
        if not keep and not reads:
            return base
        weighted = self.allocation(i) == "weighted"
        cut = self.state(i) and self.late(i) and bool(self.parted(i))      # a row in parts: one of them counts per group (once.py)
        conds = [*self.conds_t(i, bridged=True), *(self.part_conds_t(i) if cut else [])]
        key = (base, self.fact(i).name, tuple(keep), tuple(reads), tuple(conds), tuple(c for c, _ in self.everies_t(i)), weighted)
        if key not in self.bridges:
            self.bridges[key] = name = f"{base}_m{len(self.bridges)}"
            if cut:
                self.cut_rows[name] = [*self.grouped_by(i), *(f'"__d_{d}"' for d in keep)]
            self.names[name] = [*self.names[base], *(f'"__d_{d}"' for d in keep), *(["__bw"] if weighted else [])]
        return self.bridges[key]

    def allocation(self, i: Inst) -> Mode | None:
        """The one weighted-bridge rule (weights.allocation): `weighted`, `whole`, `refused`, or None when no weighted
        bridge is read."""
        return allocation(cast("_Builder", self), i)

    def bridged_keys(self, i: Inst) -> list[str]:
        """The dimensions reached through a bridge that the instance's rows are grouped by: its breakdown and its `per`."""
        f = self.fact(i)
        out = [self.by[j].name for j in self.kept(i) if self.by[j].kind == "dimension"] + ([i.per[2]] if i.per and i.per[2] != ENTITY else [])
        return [d for d in dict.fromkeys(out) if self.m.many(f, self.m.dimensions[d])]

    def bridged_values(self, i: Inst) -> list[str]:
        """The dimensions reached through a bridge whose values the instance aggregates (a distinct count of them)."""
        f = self.fact(i)
        return [d for d in value_dims(self.m.measures[i.measure].expr) if self.m.many(f, self.m.dimensions[d])]

    def bridged_reads(self, i: Inst) -> list[str]:
        """The dimensions reached through a bridge that the instance's conditions read."""
        f = self.fact(i)
        return list(dict.fromkeys(d for _, ds in [*self.tail_t(i), *self.everies_t(i)] for d in ds if self.m.many(f, self.m.dimensions[d])))

    def each(self, i: Inst, d: str, a: Allowed) -> bool:
        """Whether a filter of the instance on d is one that each of a row's values must pass: `every`, through a bridge
        (with one value per row it is the plain filter)."""
        return a.every and self.m.many(self.fact(i), self.m.dimensions[d])

    def everies_t(self, i: Inst) -> list[tuple[exp.Expr, list[str]]]:
        """(condition, dimension) of the instance's filters that each value of a row met through a bridge must pass (`every`):
        the request's left to it and its filter modifiers'. Read on all the rows met through the bridges at once (bridged())."""
        applied = self.applied.get(self.fact(i).name, {d for d, _ in self.q.filters})
        mods = [(d, a) for f in i.filters for d, a in self.m.modifiers[f].filters]
        return [(a.sql_t(dim_col_t(d), self.d), [d]) for d, a in [*((d, a) for d, a in self.filters(i) if d not in applied), *mods] if self.each(i, d, a)]

    def bridged_t(self) -> list[exp.CTE]:
        """CTEs: a fact's rows joined to the bridges on the way to the dimensions an instance reads there, its conditions on
        them applied to each joined row, then one row per row of the fact and value of the dimensions it is grouped by
        (DISTINCT over the row's number): a product in two categories is counted in each, once, and under a filter on
        categories once in all; a row whose key has no row in the bridge has empty values, as with any join. A weighted
        bridge carries each joined row's share (`__bw`, 1 where the key has no row in it) and the rows add their shares
        up (`sum(__bw)`) per row of the fact and value, so that the members add up to the total."""
        out: list[exp.CTE] = []
        for (base, fname, keep, reads, conds, alls, allocated), name in self.bridges.items():
            if name in self.written:    # a state's are written before the state reads them (statement_ctes's _intervals)
                continue
            self.written.add(name)
            f, hops = self.m.facts[fname], list[Hop]()
            for d in dict.fromkeys([*keep, *reads]):
                route = self.m.route(f, self.m.dimensions[d].table) or ()
                n = self.m.bridge(f, self.m.dimensions[d].table) or 0
                gate = route[n]
                joined(fname, [gate] if gate.to in self.m.hierarchies else [])      # a key that is no node of it: said (ORPHANS_IN_DATA)
                way = [Hop("r", f'"__b_{gate.to}"', gate.to, gate.key), *route[n + 1:]]
                hops.extend(h for h in way if h not in hops)
            values = [t.alias(t.paren(self.m.dimensions[d].sql), f"__d_{d}") for d in dict.fromkeys([*keep, *reads])]
            weights = [self.share_t(h) for h in hops if h.to in self.m.bridge_weights] if allocated else []
            if weights:
                values.append(t.alias(reduce(t.times, weights), "__bw"))
            inner = t.select([t.star("r"), *values], t.table(base, "r"), joins=self.joined_t(hops))
            lifted, flags = lift_every(conds, "r")
            conds = tuple(lifted)
            if alls:               # each value of the row passes: every row met through the bridges, before any is cut
                flags = {"__every": t.and_(*(t.paren(c) for c in alls)), **flags}
                conds = (*conds, t.compare(t.column("__every", "r"), "=", t.lit(1)))
            if flags:
                windows = [t.aliased(self.all_pass_t(c, t.column("__rid", "r")), name) for name, c in flags.items()]
                inner = t.select([t.star("r"), *windows], t.subquery(inner, "r"))
            read = [*self.names[base], *(f'"__d_{d}"' for d in keep)]
            cols = [t.aliased(t.column(c, "r"), c) for c in read]
            where = t.and_(*conds) if conds else None
            if weights:            # the share of each row of the bridge, added over the rows with the same values
                share = t.aliased(t.agg("sum", t.column("__bw", "r")), "__bw")
                rows = t.select([*cols, share], t.subquery(inner, "r"), where=where, group_by=[t.column(c, "r") for c in read])
            else:
                rows = t.select(cols, t.subquery(inner, "r"), where=where, distinct=True)
                if by := self.cut_rows.get(name):
                    rows = self.first_part_t(rows, self.names[name], by, [])
            out.append(t.cte(name, rows))
        return out

    def all_pass_t(self, cond: exp.Expr, row: exp.Expr) -> exp.Expr:
        """1 when every one of the rows with the same `row` passes the condition (one that is not true fails), else 0."""
        return t.window(t.agg("min", t.case([(cond, t.lit(1))], t.lit(0))), [row])

    def share_t(self, h: Hop) -> exp.Expr:
        """The share of a row of a weighted bridge joined by `h`: its weight, 1 where the key has no row in the bridge."""
        none = t.is_null(t.piece(f"{h.to}.{h.key}"))
        weight = t.cast(t.piece(f"{h.to}.{self.m.bridge_weights[h.to]}"), "DOUBLE")
        return t.paren(t.paren(t.case([(none, t.cast(t.lit(1), "DOUBLE"))], weight)))

    def origin(self, i: Inst) -> str:
        """The CTE of an instance's rows before the bridges: its fact's; the rows of an interval fact on the days of each
        answer row (read on the days a shift reads), on the day each ends, or its starts with the arrivals of a cohort; a
        copy with the dates moved."""
        if self.state(i):
            return self.readings.setdefault(self.reading(i), f"f_{self.fact(i).name}_{self.on(i)}{len(self.readings)}")
        return self.unshifted(i) + (f"_shift_{'p' if i.shift[0] > 0 else 'm'}{abs(i.shift[0])}_{i.shift[1]}" if i.shift else "")

    def unshifted(self, i: Inst) -> str:
        return f"f_{self.fact(i).name}" + ("_end" if self.on(i) == "ended" else "_in" if self.arrives(i) else "")

    def moved_day_t(self, day: Piece, i: Inst, end: bool) -> exp.Expr:
        """The day a state shifted by n units reads instead of `day`: n units away; for months, quarters and years the end
        of a piece moves to the day the shift reads (30 November, a month back: 31 October), as a window's end, and its
        first day to the day after the one its day before moves to (30 March, a month back: 1 March, after 28 February),
        so the days a piece reads are those whose rows move into it, as a flow's rows are moved (SEMANTICS section 10)."""
        if not i.shift:
            return t.piece(day)
        d, m, unit = self.d, i.shift.n, i.shift.unit
        if i.shift.whole:             # the whole period the day moves to: its first day, or its last
            start = d.trunc_t(unit, d.shift_t(day, m, unit))
            return d.period_last_t(start, unit) if end else start
        if unit in FIXED:
            return d.shift_t(day, m, unit)
        # the first day: after the day before it moves, so a day the shift finds no day for (30 March, a month back) reads no
        # day (1 March after 28 February): a row's states and its flows read the days that move into it
        beside = 1 if end else -1
        return t.func("greatest", d.shift_t(day, m, unit), d.shift_t(d.shift_t(d.shift_t(t.fresh(day), beside, "day"), m, unit), -beside, "day"))

    def shifted_cte(self, i: Inst, dims: list[str], columns: list[str], own_cohort: bool = False) -> exp.CTE:
        """`own_cohort`: the copy keeps the anchor before the move too (__anchor0), for an instance that reads the rows'
        own cohorts (core.moves_cohort: a shift moves a row's dates, not its cohort)."""
        assert i.shift
        n, unit = i.shift.n, i.shift.unit                                  # last month's rows (n = -1) are counted in this month
        moved = [t.aliased(self.d.shift_t(t.column(c), -n, unit), c) for c in ("__date", "__anchor")]
        # __date0: the date a window reads; qualified, as ClickHouse would read the alias __date defined below
        base = self.unshifted(i)
        have = self.names.get(base)        # the fact's own rows; the end of an interval fact's rows has every dimension
        kept = [*columns, "__entity", *(f'"__d_{d}"' for d in dims if have is None or f'"__d_{d}"' in have)]
        carried = [c for c in have or () if c in ("__rid", "__time", "__wall", "__own") or c.startswith(('"__b_', '"__ax_', '"__lc_', '"__eh_', '"__dm_'))]
        own = [t.aliased(t.column("__date", base), "__date0"), *([t.aliased(t.column("__anchor", base), "__anchor0")] if own_cohort else [])]
        self.names[self.origin(i)] = [*kept, *(x.alias for x in own), *carried, "__date", "__anchor"]
        return t.cte(self.origin(i), t.select([*(t.column(c) for c in kept), *own, *(t.column(c) for c in carried), *moved], t.table(base)))
