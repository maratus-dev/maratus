"""Which rows of the answer hold a whole observation of a measure: every day the row counts is known. What a forecast
is fitted on, what a score is given to and reads, what a series keeps (SEMANTICS 5, "whole")."""
from __future__ import annotations

import datetime as dt

from sqlglot import exp

from .. import sqltree as t
from ..dates import _start
from ..model import Unit, lived_day
from ..resolve import Inst
from .core import _Core
from .sql import most_t


class _Observed(_Core):
    """The rows whose value is whole for an instance, and the first period that is not."""

    def whole_day(self, i: Inst) -> tuple[dt.date, int]:
        """(The last day the instance's rows are all counted up to, as the request's dates say; how many days before its
        fact's last day of data that day is at the latest): the end of `period`, not after as_of; over a life window the
        last cohort day old enough for it, not after the end of `period` and `cohort`; of what is dated ahead (a plan) the end of `period`, none
        (date.max) without it."""
        if not i.life:
            if self.planned(i):                 # known before its days: `period` alone ends it
                return span[1] if (span := self.span(i)) else dt.date.max, 0
            return min(self.cap_day(i), self.as_of), 0
        back, old = lived_day(i.life), self.old_enough(i)
        assert old is not None
        cohort = self.q.cohort and (self.moved_to(i, self.q.cohort[1]) if self.later(i) else self.q.cohort[1])
        return min([*([span[1]] if (span := self.span(i)) else []), *([cohort] if cohort else []), old]), back

    def planned(self, i: Inst) -> bool:
        """Whether every fact the instance is counted on is dated ahead: its rows after as_of are known. A nested measure that reads a fact known up to as_of too is
        known where both are."""
        return i.anchor is None and all(f.ahead for f in self.facts_of(i))

    def ends_with(self, insts: list[Inst]) -> dt.date:
        """The last day a series of these instances may hold a value on, as the request's dates say: the end of `period`, not after as_of but for a plan's."""
        return self.q.period[1] if self.q.period and insts and all(self.planned(i) for i in insts) else self.cap_day()

    def whole_until_t(self, i: Inst) -> exp.Expr:
        """SQL of that day, by the instance's fact's own last day of data where it comes earlier."""
        return self.last_read_t(i, self.whole_day(i)[0])

    def whole_t(self, i: Inst, only: int | None = None) -> list[exp.Expr]:
        """SQL conditions over an answer row's keys (k<j>) that hold where the instance's value is whole: every cohort of
        the row has lived its life window (complete), or the period of each calendar key of the row the instance is
        counted by lies in the days counted: it ends by the end of `period`, as_of and the fact's last day of data, and
        does not start before `period` does; shifted forward, the period read is over by then too. None: every row.
        `only`: of the periods of the key at that position of `by` alone (by year and month a run goes along the months: July is whole in a year that is not), or of a period its keys tell together, by its position after them."""
        if i.life:
            done = self.complete_t(i)
            return [] if done == t.lit(True) else [done]
        d, out, span, planned = self.d, [], self.span(i), self.planned(i)
        cal, named, ends = self.calendar(i), None, self.whole_day(i)[0] != dt.date.max
        if only is not None and only >= len(self.by):        # a period two keys tell together: by both, or by the longer one where the instance keeps that alone
            x, start = self.told_together()[only - len(self.by)]
            if x.key.kind == "date" and x.of <= set(self.kept(i)):
                named = (start, x.key.grain)
            only = min((j for j in x.of if self.by[j].kind == "date"), default=None)
        last = self.whole_until_t(i) if cal and ends else None
        if (fine := self.clock_keys(i)) and not cal and ends:       # an hour is whole once its day is (as_of is counted to its end)
            last = self.whole_until_t(i)
        out += [t.compare(self.key_day_t(j, t.column(f"k{j}")), "<=", t.fresh(last)) for j in fine if last is not None]
        if i.shift and i.shift[0] > 0 and not planned:
            out += [t.compare(self.moved_day_t(self.key_day_t(j, t.column(f"k{j}")), i, True), "<=", self.known_of_t(i)) for j in fine]
        periods: list[tuple[exp.Expr, Unit]] = [named] if named is not None else [(t.column(f"k{j}"), self.by[j].grain) for j in cal if only is None or j == only]
        for k, grain in periods:
            if last is not None:
                out.append(t.compare(d.period_last_t(t.fresh(k), grain), "<=", t.fresh(last)))
            if span and not i.windowed and not self.state(i) and _start(grain, span[0], self.m.calendar) != span[0]:
                out.append(t.compare(t.fresh(k), ">", d.date_t(span[0])))
            if i.shift and i.shift[0] > 0 and not planned:     # the row shows a later period: over by the last day known
                out.append(t.compare(self.moved_day_t(d.period_last_t(t.fresh(k), grain), i, True), "<=", self.known_of_t(i)))
        return out

    def first_open_t(self, insts: list[Inst], grain: Unit) -> tuple[exp.Expr, dt.date | None]:
        """SQL of the first day of the first period of `grain` that is not whole for these instances together: the period
        that holds the day after the last day all of them are counted up to (with none, the end of `period`, not after
        as_of); and that day as a date, when the request's dates alone say it (no fact's last day of data is read)."""
        days = [day for i in insts if (day := self.whole_day(i)[0]) != dt.date.max]
        days = days or [self.q.period[1] if insts and self.q.period else self.cap_day()]          # a plan that ignores `period`: the rows go to its end
        if not any(self.marked(i) for i in insts):
            first = _start(grain, min(days) + dt.timedelta(days=1), self.m.calendar)
            return self.d.date_t(first), first
        last = most_t("least", list(dict.fromkeys(self.whole_until_t(i) for i in insts)))
        return self.d.trunc_t(grain, self.d.shift_t(last, 1, "day")), None
