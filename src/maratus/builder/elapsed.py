"""Elapsed time across a change of the clocks (SEMANTICS section 15, docs/design/time-axes.md section 4).

A duration counts elapsed time when one of its two ends is an instant: a column a table lists in `zoned`, named alone
(its wall clock in UTC: `local_time(x, 'UTC')`). Its other end, a wall-clock time, is read in the zone the request reads
and moved to UTC (`Dialect.utc_clock`). Two wall-clock times keep the difference of their clocks, as PostgreSQL's
`timestamp - timestamp`. The durations: the hours of an axis (a row's time, the moment it ends) and a funnel's window
and times to convert. Days stay local.
"""
from __future__ import annotations

from dataclasses import replace

from sqlglot import exp

from .. import sqltree as t
from ..formula import qualify
from ..model import Fact
from ..model.reached import fills_empty
from ..model.refs import IDENT
from ..model.zones import UTC, local_time, utc_time
from ..sqltree import Piece, duckdb_text
from .core import _Core

START_ZONE = "__zone"        # of a row of a funnel whose steps are on clocks of their own: its zone


def own_utc_t(x: Piece, zone: str) -> exp.Expr:
    """A wall-clock time (a date at its midnight) of a zone that is a column, as the wall clock in UTC."""
    return t.piece(utc_time(duckdb_text(t.piece(x)), zone))


class _Elapsed(_Core):
    """The clocks the durations of a request are counted on."""

    def _zone(self) -> str:
        """The zone the request reads (the model's, or the request's `timezone`): a wall-clock time is a time there."""
        return self.m.timezone or UTC

    def _utc_t(self, x: Piece) -> exp.Expr:
        return self.d.utc_clock_t(x, self._zone())

    def midnight_utc_t(self, f: Fact, midnight: exp.Expr) -> exp.Expr:
        """The midnight of a row's day (on the fact's table) as the wall clock in UTC: of the row's own zone when it has one."""
        own = f.own_zone(f.date) or f.own_zone(f.time)
        return self._utc_t(midnight) if own is None else own_utc_t(midnight, f"{f.table}.{own.zone_name}")

    def _hour_axes(self) -> list[str]:
        """The axes the request reads by hours, each once, in the order of axis_names."""
        return list(dict.fromkeys(a.name for a, u in (self.m.axes[k] for k in self.axis_names()) if u == "hour"))

    def _moment_at_t(self, f: Fact) -> exp.Expr | None:
        """The row's time (`time`, else `date`) on the fact's table as its wall clock in UTC, when it is an instant (a row
        without one: placed_t)."""
        at = f.utc(f.table, f.time or f.date)
        return None if at is None else self.placed_t(f, t.piece(at), True)

    def _end_at_t(self, f: Fact) -> exp.Expr | None:
        """The moment the row ends before its `latest_end`, its wall clock in UTC, when `to` is an instant (the column as written,
        read in UTC: SQL over it was converted to the zone when the model was loaded)."""
        if (end := f.ended(f.table)) is None:
            return None
        node = self.end_moment_t(replace(f, latest_end=None, end=end), f.table)
        return t.piece("NULL") if node is None else node

    def since_t(self, f: Fact, axis: str) -> exp.Expr:
        """The `since` of the axis on the entity's row a row of the fact is joined to. SQL with a value over empty columns (`coalesce(born, DATE '2026-01-01')`)
        has none where the join finds no entity, as a dimension's (model/reached.py); the entity's own rows are there."""
        ent, base = self.m.entity, (self.m.unzoned or self.m).entity
        assert ent is not None and base is not None
        since = t.piece(qualify(ent.axes[axis].since, ent.table))
        if f.table == ent.table or not fills_empty(base.axes[axis].since):
            return t.paren(since)
        return t.case([(t.not_(t.is_null(t.column(ent.key, ent.table))), since)])

    def _since_at_t(self, axis: str) -> exp.Expr | None:
        """The `since` of the axis on the entity's row as its wall clock in UTC, when it is an instant."""
        ent, base = self.m.entity, (self.m.unzoned or self.m).entity
        if ent is None or base is None:
            return None
        since = base.axes[axis].since
        return t.piece(local_time(f"{ent.table}.{since}", UTC)) if IDENT.fullmatch(since) and since in ent.zoned else None

    def _whole(self, f: Fact) -> bool:
        """Whether every hour of the fact's rows counts elapsed time: its time or the moment it ends is an instant, so
        that both, and the `since` of every axis, are on one clock, UTC."""
        return self._moment_at_t(f) is not None or bool(f.interval and self._end_at_t(f) is not None)

    def elapsed_hours(self, f: Fact, axis: str) -> bool:
        """Whether the hours of the axis on the fact's rows count elapsed time: one of the moments they are counted
        between is an instant (the row's time, its end, the axis's `since`). Without an instant the clocks of the wall,
        as before. Per axis, so that an axis's hours do not depend on the other axes of the request."""
        return bool(f.entity) and (self._whole(f) or self._since_at_t(axis) is not None)

    def hour_columns_t(self, f: Fact, joined: bool) -> list[tuple[str, exp.Expr]]:
        """(column, expression) of the fact's CTE the hours of axes are counted from: the `since` in UTC of each axis
        whose hours count elapsed time (`"__ax_at_<axis>"`, beside `"__ax_<axis>"`, whose day the axis's days and weeks
        read) and the row's time (`__time`), in UTC when every hour of the fact's rows is elapsed; none when no axis is
        read by hours."""
        hours = self._hour_axes()
        if not hours:
            return []
        ent = self.m.entity
        assert ent is not None
        since = [(f'"__ax_at_{a}"', (self._since_at_t(a) or self._utc_t(self.since_t(f, a)))
                  if joined else t.cast(t.lit(None), "TIMESTAMP")) for a in hours if self.elapsed_hours(f, a)]
        time = (self._moment_at_t(f) or self._utc_t(self.wall_t(f))) if f.entity and self._whole(f) else self.wall_t(f)
        return [*since, ("__time", time)]

    def hour_end_t(self, f: Fact) -> exp.Expr:
        """SQL on a row of the fact's table: the moment it ends before its `latest_end` (`__tend`), on the clock of `__time`."""
        if not (f.entity and self._whole(f)):
            return self.uncapped_end_t(f)
        end = self._end_at_t(f)
        return end if end is not None else self._utc_t(self.uncapped_end_t(f))

    def hour_since_t(self, f: Fact, axis: str) -> exp.Column:
        return t.col(f"__ax_at_{axis}" if self.elapsed_hours(f, axis) else f"__ax_{axis}")

    def hour_at_t(self, f: Fact, axis: str, moment: Piece) -> exp.Expr:
        return self._utc_t(moment) if self.elapsed_hours(f, axis) and not self._whole(f) else t.piece(moment)

    def hour_clock_t(self, f: Fact, axis: str, wall: Piece) -> exp.Expr:
        return self._utc_t(wall) if self.elapsed_hours(f, axis) else t.piece(wall)

    def funnel_clock_t(self, f: Fact) -> exp.Expr:
        if (own := f.own_zone(f.clock)) is not None:
            return t.col(own.utc_name, f.table, quoted=False)
        if (at := f.utc(f.table, f.clock)) is not None:
            return t.piece(at)
        return t.col(f.clock, f.table, quoted=False) if IDENT.fullmatch(f.clock) else t.piece(f.clock)

    def funnel_over_t(self, f: Fact, over: Piece, a: str) -> exp.Expr:
        """The midnight that ends as_of on the clock of the funnel's steps; for a start (a row aliased `a`) on a clock of its own, the midnight there."""
        if f.own_zone(f.clock) is not None:
            return own_utc_t(over, f"{a}.{START_ZONE}")
        return self._utc_t(over) if f.utc(f.table, f.clock) is not None else t.piece(over)

    def funnel_slack(self, f: Fact) -> int:
        """Days the rows of a funnel's later steps are read past its window's reach in days: one where the window is
        elapsed time in a zone whose clocks change (its end may be an hour or so later by the clock)."""
        return 1 if f.own_zone(f.clock) is not None or f.utc(f.table, f.clock) is not None and self._zone() != UTC else 0
