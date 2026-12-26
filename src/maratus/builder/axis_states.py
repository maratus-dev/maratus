"""A state by a key of a second time axis: read on each entity's own days of each step of the axis (the balance on each
day of a course), as a state by a step of life reads each entity's days of each step of its life."""
from __future__ import annotations

from typing import assert_never

from sqlglot import exp

from .. import sqltree as t
from ..model import AxisUnit
from ..resolve import Inst
from .core import _Core

FINER: dict[AxisUnit, tuple[AxisUnit, ...]] = {"hour": (), "day": ("hour",), "week": ("hour", "day")}   # the units a step of each unit is cut into


class _AxisStates(_Core):
    """A state by a key of a second time axis: the days of each entity's steps of the axis instead of the pieces of the
    answer's calendar (docs/design/time-axes.md, "A state by an axis key")."""

    def axis_state(self, i: Inst) -> bool:
        """Whether a state is read on the days of each entity's own steps of an axis: broken down by one key of an axis, in
        days or weeks, in a shape that is built (axis_refused). Any other state reads the days of the answer's calendar."""
        return self.state(i) and bool(self.axis_keys(i)) and self._unbuilt(i) is None

    def axis_step(self, i: Inst) -> tuple[str, int]:
        """(the axis's name, the days of one step) of the key of an axis a state by an axis key is broken down by."""
        (j,) = self.axis_keys(i)
        axis, unit = self.m.axes[self.by[j].name]
        match unit:
            case "day":
                return axis.name, 1
            case "week":
                return axis.name, 7
            case "hour":
                raise AssertionError("a state by hours of an axis is refused")
            case _:
                assert_never(unit)

    def axis_refused(self, i: Inst) -> str | None:
        """Why a state cannot be read by the request's keys of axes or under its filters on them (None: it can, or it is
        no state). Built: one key of an axis in days or weeks, with cohort keys and dimensions; a filter on a key of the
        same axis whose unit is not finer than the key's (a day lies in one week, a week in seven days)."""
        if not self.state(i) or not (self.axis_keys(i) or self.on_axes(i)):
            return None
        q, keys = self.q, self.axis_keys(i)
        names = ", ".join(q.by[j] for j in keys)
        if keys and (why := self._unbuilt(i)):
            return why
        filtered = [d for d, _ in self.on_axes(i)]
        if not keys:
            return (f"a state (read: {self.on(i)}) with a filter on {', '.join(filtered)} is read on the axis only when broken down by that key "
                    f"(by: [{filtered[0]}]): without it, each entity would be read on several days, and a state is not added up over days")
        axis, unit = self.m.axes[self.by[keys[0]].name]
        for d in filtered:
            other, u = self.m.axes[d]
            if other.name != axis.name or u in FINER[unit]:
                return (f"a state (read: {self.on(i)}) by {names} with a filter on {d} is not built: a step of {names} is read on its own days, "
                        f"which {'lie on another axis' if other.name != axis.name else f'are in several values of {d}'}; filter on {names} itself")
        return None

    def _unbuilt(self, i: Inst) -> str | None:
        """Why a state by a key of an axis is not built in the instance's shape (None: it is): one key of an axis, in days
        or weeks; no step of life, life window, calendar key, shift or window over dates."""
        keys = self.axis_keys(i)
        names = ", ".join(self.by[j].name for j in keys)
        what = f"a state (read: {self.on(i)}) by {names}"
        if len(keys) > 1:
            return f"{what}: a state by two keys of axes is not built"
        if self.m.axes[self.by[keys[0]].name][1] == "hour":
            return f"{what} is not built: a state is read at the end of a day (or at its time of day), not of each hour; break it down by days or weeks of the axis"
        if i.life or self.life_keys(i):
            return f"{what} and a step of life or a life window is not built: give one of them"
        if cal := self.calendar(i):
            return (f"{what} and a calendar key ({', '.join(self.by[j].name for j in cal)}) is not built: a step of the axis is read on each "
                    f"entity's own days, which may lie in two periods; a cohort key (cohort_month) goes with it")
        if i.shift:
            return f"{what} with a shift is not built"
        if i.window:
            return f"{what} in a window over dates is not built"
        return None

    def axis_days_t(self, i: Inst, rows: str) -> tuple[exp.Expr, exp.Expr, exp.Expr, list[exp.Expr]]:
        """For a state by a key of an axis: (the rows of the fact `rows` once per step of the axis each may be read in, as
        `r`; the first and the last day of the step read; the conditions on them). Step k of an entity whose axis starts
        on the date S (the day of `since`) is the days S + n*k .. S + n*k + n - 1 (n: 1 for days, 7 for weeks), negative
        before S; of them, the days in `period` and from the fact's data start (a piece of it, as the pieces of the
        calendar are cut), up to the end of `period`. A step is read for an entity once it has lived the whole of it by
        as_of (the fact's last day of data, when before), and `opening` reads the close of the day before its first day only
        from the data start on (before it nothing is known). An entity without S: one piece, the days the request reads
        without the key (the empty row of the key, as its events)."""
        d, f = self.d, self.fact(i)
        name, n = self.axis_step(i)

        def since() -> exp.Expr:
            return d.as_date_t(t.col(f"__ax_{name}", "r"))

        first, last, _ = self.bounds_t(i)
        known, cap = self.known_t(f), self.known_t(f, self.cap_day(i))
        span = self.span(i)

        def start() -> exp.Expr:
            if span is None:
                return t.fresh(first)
            return t.case([(t.compare(t.fresh(first), "<", d.date_t(span[0])), d.date_t(span[0]))], t.fresh(first))

        def end() -> exp.Expr:
            return t.case([(t.or_(t.is_null(t.fresh(last)), t.compare(t.fresh(last), ">", t.fresh(cap))), t.fresh(cap))], t.fresh(last))

        def step(x: exp.Expr) -> exp.Expr:          # the step a day lies in: floored, also below 0
            days = d.days_t(x, since())
            return days if n == 1 else t.cast(t.func("floor", t.div(t.cast(days, "DOUBLE"), t.lit(n))), "INTEGER")

        # the steps from that of the row's first day read to that of the day after its last (`opening` reads the eve of a step)
        lo, hi = step(start()), step(d.shift_t(end(), 1, "day"))

        def k() -> exp.Expr:
            return t.paren(t.plus(t.col("n", "n", quoted=False), lo.copy()))

        def step_first() -> exp.Expr:
            return d.plus_t(since(), k() if n == 1 else t.times(k(), t.lit(n)))

        def step_last() -> exp.Expr:
            return step_first() if n == 1 else d.plus_t(since(), t.plus(t.times(k(), t.lit(n)), t.lit(n - 1)))

        base = self.first_piece_t(i)                 # over l.lo: the first day read, not before the data, nor `period`

        def kps() -> exp.Expr:
            return t.case([(t.or_(t.is_null(since()), t.compare(step_first(), "<", base.copy())), base.copy())], step_first())

        def kpe() -> exp.Expr:
            return t.case([(t.or_(t.is_null(since()), t.compare(step_last(), ">", cap.copy())), cap.copy())], step_last())

        def klived() -> exp.Expr:
            return t.case([(t.or_(t.is_null(since()), t.compare(step_last(), "<=", known.copy())), t.lit(1))], t.lit(0))

        cols = [t.alias(kps(), "__kps", quoted=False), t.alias(kpe(), "__kpe", quoted=False),
                t.alias(klived(), "__klived", quoted=False), t.alias(t.col("lo", "l", quoted=False), "__klo", quoted=False)]
        numbers = d.numbers_to_t(t.func("coalesce", t.minus(hi, lo), t.lit(0)))
        inner = t.select([t.star("r"), *cols], t.table(rows, "r"),
                         joins=[t.join(t.table(f"lo_{f.name}", "l"), how="CROSS"), numbers])
        conds = [t.compare(t.col("__klived", "r", quoted=False), "=", t.lit(1))]                 # a step the entity has lived by as_of
        if self.on(i) == "opening":                  # the eve of the step is known: from the data start on
            conds.append(t.compare(t.col("__kps", "r", quoted=False), ">", t.col("__klo", "r", quoted=False)))
        return t.subquery(inner, "r"), t.col("__kps", "r", quoted=False), t.col("__kpe", "r", quoted=False), conds
