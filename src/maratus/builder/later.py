"""A shift forward over cohorts and windows (`arpu@D7@shift(1, month)`, a step of life, `@last(7, day)@shift(1, month)`):
judged by the rows' own dates, as the unshifted measure is in the later row (SEMANTICS section 4). The shift moves the
rows back, so a day of the answer's row is read n units later: a cohort is old enough by its own anchor, a window ends on
the last day known at the latest, a step of life is lived by the later cohorts. `own` below: a day of the rows as they
are; `moved`: the same day as the answer's row dates it. A shift back stays judged by the moved dates (the same days of
the period before, as DAX's DATEADD over the days up to the last complete day)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlglot import exp

from .. import sqltree as t
from ..dates import _move
from ..model import FIXED, Shift, lived_day
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core

DAY = dt.timedelta(days=1)


class _Later(_Core):
    """What a shift forward reads of cohorts and windows, in own days and in moved ones."""

    def later(self, i: Inst) -> Shift | None:
        """The shift of an instance judged by its rows' own dates: forward, over a life window, a step of life or a window
        over dates; None for any other (a plain measure is empty where its days start after as_of, calcs._known; a state
        reads the days a shift reads; `parallel` is refused there)."""
        if not i.shift or i.shift.n <= 0 or i.shift.whole or self.state(i) or self.ahead(i):
            return None
        return i.shift if i.life or i.windowed or self.life_keys(i) else None

    def dated(self, i: Inst) -> str:
        """The column of the day a row is judged by over a life window or a step of life: its own under a shift forward."""
        return "__date0" if self.later(i) else "__date"

    def back(self, i: Inst) -> int:
        """Days a cohort must have lived after its anchor day for the instance's life window (0 without one)."""
        return lived_day(i.life) if i.life else 0

    def own_day(self, i: Inst, day: dt.date) -> dt.date:
        """The last own day of the rows whose moved day is `day` or before (31 March, a month ahead: 30 April)."""
        assert i.shift is not None
        n, unit, cal = i.shift.n, i.shift.unit, self.m.calendar
        return _move(day, n, unit, cal) if unit in FIXED else max(_move(day, n, unit, cal), _move(day + DAY, n, unit, cal) - DAY)

    def moved_to(self, i: Inst, own: dt.date) -> dt.date:
        """The last day of the answer's dates that reads no own day after `own` (30 April, a month ahead: 31 March)."""
        assert i.shift is not None
        n, unit, cal = -i.shift.n, i.shift.unit, self.m.calendar
        return _move(own, n, unit, cal) if unit in FIXED else max(_move(own, n, unit, cal), _move(own + DAY, n, unit, cal) - DAY)

    def moved_to_t(self, i: Inst, own: Piece) -> exp.Expr:
        """moved_to in SQL."""
        assert i.shift is not None
        d, n, unit = self.d, -i.shift.n, i.shift.unit
        if unit in FIXED:
            return d.shift_t(own, n, unit)
        return t.func("greatest", d.shift_t(t.fresh(own), n, unit), d.shift_t(d.shift_t(d.shift_t(t.fresh(own), 1, "day"), n, unit), -1, "day"))

    def own_last(self, i: Inst) -> dt.date:
        """The last own day the instance reads by as_of: of its cohorts over a life window, of its rows without one."""
        return self.as_of - dt.timedelta(days=self.back(i))

    def own_last_t(self, i: Inst) -> exp.Expr:
        """own_last in SQL, by the fact's own last day of data where that comes before as_of."""
        return self.known_of_t(i, self.own_last(i), self.back(i))

    def last_read_t(self, i: Inst, day: dt.date) -> exp.Expr:
        """SQL: the last day of the answer's dates the instance reads, `day` as the request's dates say it or, when that is
        earlier, as its fact's last day of data does (moved back by a shift forward)."""
        if not (self.later(i) and self.marked(i)):
            return self.known_of_t(i, day, self.back(i))
        return t.func("least", self.d.date_t(day), self.moved_to_t(i, self.own_last_t(i)))

    def complete_later_t(self, i: Inst) -> exp.Expr:
        """complete_t of a life window under a shift forward: the row's last cohort day, moved forward, is old enough."""
        d, span, cohort, last = self.d, self.span(i), self.q.cohort, self.own_last(i)
        marked = self.marked(i)
        ends = [*([self.own_day(i, span[1])] if span else []), *([cohort[1]] if cohort else []), self.as_of]
        if not marked and min(ends) <= last:
            return t.lit(True)

        def own() -> exp.Expr:
            return self.own_last_t(i)

        def end(j: int) -> exp.Expr:
            day = d.period_last_t(t.col(f"k{j}", quoted=False), self.by[j].grain)
            return day if self.by[j].kind == "cohort" else self.moved_day_t(day, i, True)
        terms = [t.compare(d.date_t(min(ends)), "<=", own())] if marked else []
        keys = self.cohort_keys(i)
        terms += [t.compare(end(j), "<=", own()) for j in keys]
        terms += [t.compare(self.moved_day_t(d.period_last_t(start, x.key.grain), i, True), "<=", own()) for x, start in self.told_together()
                  if x.key.kind == "date" and x.of <= set(self.kept(i)) and x.of & set(keys)]
        return t.paren(t.or_(*terms)) if terms else t.lit(False)

    def lived_later_t(self, i: Inst, cohorts: Sequence[int]) -> list[exp.Expr]:
        """Over an answer row's keys (k<j>): the cohorts the instance reads there, moved forward, have lived the row's step
        of life; `cohorts`: the keys read from the cohort date. The row may be there for another measure."""
        d, span, cohort = self.d, self.span(i), self.q.cohort
        ends = [*([self.own_day(i, span[1])] if span else []), *([cohort[1]] if cohort else []), self.as_of]
        last = self.known_of_t(i, min(ends))
        for j in cohorts:
            day = d.period_last_t(t.col(f"k{j}", quoted=False), self.by[j].grain)
            last = t.func("least", day if self.by[j].kind == "cohort" else self.moved_day_t(day, i, True), last)
        return [self.step_lived_t(j, t.col(f"k{j}", quoted=False), self.known_of_t(i), last) for j in self.life_keys(i)]
