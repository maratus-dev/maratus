"""A life window in hours around a moment (`songs@anchor(cancelled)@life(-24, -1, hour)`: the 24 hours before the
cancellation; docs/design/windows-before-an-event.md). Hour 0 starts at the anchor's moment, hour -1 ends there. The
cohort is still a day: the anchor's day dates it, and it is old enough when the last hour of the window has passed for
an anchor at any time of that day, so the days of life that hold the hours (Life.first, Life.last) say everything but
which rows are kept. That reads the seconds from the anchor's moment to the row's, a column of the fact's rows: a
shift moves the days a row is counted on, not the time that passed. Elapsed time where a column holds instants
(elapsed.py), the clock on the wall otherwise."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..formula import qualify
from ..model import Fact
from ..model.refs import IDENT
from ..model.zones import UTC, local_time
from ..resolve import Inst
from .around import EVENT_DAY, MOMENT
from .core import _Core
from .durations import SECONDS_HELD

HOUR = 3600
FROM_ANCHOR = {"__since_start": False, "__since_end": True}     # the column of a fact's rows -> whether it is counted to the row's end


class _Hours(_Core):
    """Life windows in hours: the seconds from the anchor to a row, and the rows they keep."""

    def hours_column(self, i: Inst) -> list[str]:
        """The column the instance's window in hours reads, none for any other: to the row's time, or to its end."""
        if i.life is None or i.life.hours is None:
            return []
        return ["__since_end" if self.on(i) == "ended" else "__since_start", *([EVENT_DAY] if self.events_off_the_day() else [])]

    def fact_column_t(self, f: Fact, column: str) -> exp.Expr:
        """SQL of a column the instances read on a row of the fact's table (used_columns): its own, or the seconds since
        the anchor, which this module writes, or an event's time (around.py)."""
        if column == MOMENT:
            return self.moment_column_t(f)
        if column == EVENT_DAY:
            return self.event_day_t(f)
        if column in SECONDS_HELD:
            return self.held_second_t(f, column)
        return self.since_anchor_t(f, FROM_ANCHOR[column]) if column in FROM_ANCHOR else t.column(column, f.table)

    def anchor_moment_t(self) -> tuple[exp.Expr, bool]:
        """(the anchor's moment on the entity's row, whether it is an instant's wall clock in UTC)."""
        ent = self.m.entity
        assert ent is not None
        if ent.each is not None:
            return self.event_moment_t()
        day = ent.anchor_at(ent.table)
        assert ent.anchor is not None and day is not None        # a life window without one is refused (lifeless)
        if IDENT.fullmatch(ent.anchor) and ent.anchor in ent.zoned:
            return t.piece(local_time(f"{ent.table}.{ent.anchor}", UTC)), True
        return t.piece(day), False

    def since_anchor_t(self, f: Fact, ended: bool) -> exp.Expr:
        """Whole seconds from the anchor's moment to the row's time (`ended`: to the moment it ends, as an axis in hours
        reads it: the earlier of its end and the midnight after the day of its `latest_end`, not before the row starts)."""
        d = self.d
        since, instant = self.anchor_moment_t()
        at = self._moment_at_t(f)
        elapsed = instant or self._whole(f)

        def clock(x: exp.Expr) -> exp.Expr:            # a clock on the wall, on the clock the seconds are counted on
            return self._utc_t(x) if elapsed else x

        def seconds(x: exp.Expr) -> exp.Expr:
            return d.seconds_t(x, t.fresh(since) if instant else clock(t.fresh(since)))
        start = seconds(at if at is not None else clock(self.wall_t(f)))
        if not ended:
            return start
        own = self._end_at_t(f)
        end = seconds(own if own is not None else clock(self.uncapped_end_t(f)))
        if f.latest_end:
            day = d.as_date_t(t.piece(qualify(f.latest_end, f.table)))
            cap = seconds(clock(d.shift_t(day, 1, "day")))
            sooner = t.and_(t.not_(t.is_null(t.fresh(day))), t.paren(t.or_(t.is_null(end), t.compare(t.fresh(cap), "<", t.fresh(end)))))
            end = t.case([(sooner, cap)], t.fresh(end))
        return t.case([(t.compare(t.fresh(end), "<", start), t.fresh(start))], t.fresh(end))

    def in_hours_t(self, i: Inst) -> exp.Expr:
        """The rows whose time is in the window: hour n holds the moments from n hours after the anchor's, up to n + 1."""
        assert i.life is not None and i.life.hours is not None
        first, last = i.life.hours
        column = self.hours_column(i)[0]
        return t.and_(t.compare(t.column(column), ">=", t.lit(first * HOUR)), t.compare(t.column(column), "<", t.lit((last + 1) * HOUR)))
