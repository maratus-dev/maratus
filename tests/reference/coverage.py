"""How a fact's rows cover its days: a period in which a fact with `gaps: empty` has no row at all (SEMANTICS section 2, "No
data is not zero"), and a fact whose row stands for a whole period (`grain`, section 1)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .calendars import as_date, last_day, moved, trunc, whole_units
from .nodes import deep, over_dates, step_of
from .vocabulary import GRAINS, PER_GRAIN, PER_OWN, Refused, day_reached

ONE = dt.timedelta(days=1)


def refuse_days(fact, ctx) -> None:
    """A row that stands for a whole period is on no one day of it: refused with a modifier that reads its day."""
    g = fact.grain
    if g is None:
        return
    whole = lambda first, last: (first is None or trunc(g, first) == first) and (last is None or trunc(g, last + ONE) == last + ONE)
    if ctx.life:
        raise Refused("a life window of a fact of whole periods")
    if ctx.shift and not whole_units(g, ctx.shift[1]):
        raise Refused("a shift that is not of whole periods of the fact")
    if ctx.window and ctx.window[-1] is not None and not whole_units(g, ctx.window[-1]):
        raise Refused("a window that is not of whole periods of the fact")
    if ctx.cut and not whole(*ctx.cut):
        raise Refused("before or after inside a period of the fact")


class Coverage:
    def ahead_refused(self, i) -> None:
        """What a measure of a fact dated ahead is not read with: a life, cohorts, a funnel, a window that ends on no day of `period`."""
        keys = [self.by[j] for j in self.kept(i)]
        if i.life or self.cohort or i.trim and self.lifeless(i.trim[1]) or any(k.startswith(("cohort_", "stage_", "lifecycle_")) or k in self.steps or k in self.m.axes for k in keys):
            raise Refused("a life of a fact dated ahead")
        if i.window:
            raise Refused("a window over dates of a fact dated ahead: not read by this evaluator")

    def nest_ahead(self, node) -> bool:
        """Whether a nested measure goes over groups of a fact dated ahead, there after as_of too. Refused: from another anchor, in windows over
        dates, and a sum or a count of what is known up to as_of beside it in an answer that goes past that day."""
        ahead = {self.m.facts[self.m.measures[i.measure].fact].ahead for i in deep(node)}
        if True not in ahead:
            return False
        span = None if "period" in node[2].ignore else self.period
        if self.other_anchor(node) or over_dates(node):
            raise Refused("a nested measure over a fact dated ahead, from another anchor or in windows over dates")
        if False in ahead and node[1][1] in ("sum", "count") and (span is None or span[1] > self.as_of):
            raise Refused("a sum or a count of groups of a fact dated ahead and one known up to as_of, past that day")
        return True

    def mark(self, fact: str) -> dt.date | None:
        """The last day a fact is known on, when it may come before as_of: its last day of data (`watermark`), and for a
        fact of whole periods the end of the last one that is over by as_of and by that day (`watermark: true`: the latest
        row's period is over)."""
        f, day = self.m.facts[fact], self.data.mark(fact)
        if f.grain is None or f.ahead:
            return day
        if day is not None and f.latest:
            day = last_day(f.grain, trunc(f.grain, day))
        return trunc(f.grain, min(self.as_of, day or self.as_of) + ONE) - ONE

    def on_no_day(self, i, fact, kept: list[int], entity: bool) -> bool:
        """Whether the instance reads the days inside a period one row of the fact stands for: a key, a part of a date or an
        axis finer than it, the entity's life, or a `period` (`cohort`) that cuts one before as_of."""
        g = fact.grain
        if g is None:
            return False

        def cut(span: tuple) -> bool:
            return trunc(g, span[0]) != span[0] or ((span[1] < self.as_of or fact.ahead) and trunc(g, span[1] + ONE) != span[1] + ONE)
        for d in [self.by[j].removeprefix(PER_GRAIN).removeprefix(PER_OWN) for j in kept] + [d for d in self.own_filters(i) if d not in self.m.dimensions]:
            if d in self.m.dimensions or d == "__entity":
                continue
            if d == "month_of_year":
                if not whole_units(g, "month"):
                    return True
            elif not ((d in GRAINS or (d.startswith("cohort_") and d[7:] in GRAINS and not entity)) and whole_units(g, d.removeprefix("cohort_"))):
                return True
        span = self.span(i)
        return bool((span and cut(span)) or (self.cohort and (entity or cut(self.cohort))))

    def nest_on_no_day(self, node, i) -> bool:
        """on_no_day() of a measure under a nested one, by the keys the nested one keeps: its groups have no value there."""
        fact = self.m.facts[self.m.measures[i.measure].fact]
        return fact.grain is not None and self.on_no_day(node[2], fact, self.nest_kept(node[2]), self.role(i) == "entity")

    def nest_is_empty(self, node) -> bool:
        """Is a nested measure empty in every row, as `period` or a key cuts the whole periods the rows of all it reads stand for?"""
        return all(self.nest_on_no_day(node, i) for i in deep(node))

    def in_gaps(self, node, keys: list[tuple], values: list[Any]) -> list[Any]:
        """Empty in a row none of the node's facts, all with `gaps: empty`, has a row of its table in: on a day the row counts,
        whatever the filters, the conditions and the other keys."""
        if node[0] == "nest" and self.nest_is_empty(node):
            return [None] * len(values)
        names = list(dict.fromkeys(self.m.measures[i.measure].fact for i in deep(node)))
        if any(self.m.facts[n].gaps != "empty" for n in names):
            return values
        life, span, kept, window, _, shift, _ = self.traits(node)
        if life or window or (node[0] == "nest" and over_dates(node)) or any(self.by[j] in self.steps for j in kept):      # not counted on the days of the row
            if node[0] == "nest" or node[1].parallel or self.m.measures[node[1].measure].funnel or self.m.measures[node[1].measure].nested:
                return values
            return [v if self.reads_a_row(node[1], names[0], k) else None for k, v in zip(keys, values)]
        i = node[1] if node[0] == "inst" else node[2]
        dated = [j for j in kept if self.by[j] in GRAINS]
        clocks, before = self.clocks(kept), [j for j in kept if self.by[j].startswith(PER_OWN)]
        found: dict[tuple, bool] = {}
        out = []
        for k, v in zip(keys, values):
            at = tuple(k[j] for j in dated) + tuple(as_date(k[j]) for j in clocks) + tuple(k[j] for j in before)
            if None in at:                      # the rows without a date: no period, so no gap
                out.append(v)
                continue
            if at not in found:
                days = [(k[j], last_day(self.by[j], k[j])) for j in dated] + [(as_date(k[j]), as_date(k[j])) for j in clocks]
                days += [span] if span else []
                days += [(i.cut[0] or dt.date.min, i.cut[1] or dt.date.max)] if i.cut else []
                found[at] = any(self.has_row(n, max((a for a, _ in days), default=dt.date.min), min((b for _, b in days), default=dt.date.max), shift, i.parallel,
                                             [(k[j], last_day(self.by[j].removeprefix(PER_OWN), k[j])) for j in before])
                                for n in names)
            out.append(v if found[at] else None)
        return out

    def has_row(self, fact: str, first: dt.date, last: dt.date, shift: tuple | None, whole: bool, own: list[tuple[dt.date, dt.date]]) -> bool:
        """Whether the fact has a row the days first..last show: dated on one of them, moved by the shift, known by then; `own`: spans its date before the shift is in."""
        known, ahead = self.known(fact), self.m.facts[fact].ahead
        for day in {r["date"] for r in self.data.facts(fact, states=False)} - {None}:
            if (not ahead and day > known) or not all(a <= day <= b for a, b in own):
                continue
            shown = moved(day, -shift[0], shift[1]) if shift else day
            if whole:                           # the whole units of the shift the row's days are in
                if shown is not None and trunc(shift[1], first) <= trunc(shift[1], shown) <= last and trunc(shift[1], shown) <= known:
                    return True
            elif first <= shown <= last and (ahead or shown <= known):
                return True
        return False

    def reads_a_row(self, i, fact: str, k: tuple) -> bool:
        """Whether the fact has a row on a day from the first to the last the answer row reads of an instance over a life window, a step of life or
        a window over dates; true of a row that reads no day, or is of no period. Every cohort day of the row is gone through, one by one."""
        said = tuple((j, k[j]) for j in self.kept(i) if self.by[j] in GRAINS or self.by[j] in self.steps or self.by[j].startswith((PER_OWN, PER_GRAIN, "cohort_")) or j in self.clocks())
        if any(v is None for _, v in said):
            return True
        memo = getattr(self, "memo", None)                    # of this answer alone: another evaluator's period, cohorts or anchor read other days
        if memo is None:
            return self._reads_a_row(i, fact, k, [j for j, _ in said])
        at = ("reads_a_row", i, said, None if self.frame is None else tuple(self.frame[1]))
        if at not in memo:
            memo[at] = self._reads_a_row(i, fact, k, [j for j, _ in said])
        return memo[at]

    def _reads_a_row(self, i, fact: str, k: tuple, said: list[int]) -> bool:
        f, ent, known = self.m.facts[fact], self.m.entity, self.known(fact)
        have = sorted({r["date"] for r in self.data.facts(fact, states=False)} - {None})
        anchor_fact = bool(ent and f.table == ent.table and not f.interval and f.date == (self.moved_anchor(i.anchor) or (ent.anchor if self.each is None else None)))
        no_cohorts = not i.life and not self.cohort and not any(self.by[j] in self.steps or self.by[j].startswith("cohort_") for j in said)
        alone = self.role(i) == "event" or anchor_fact or no_cohorts            # a row is a life of its own, on its day; or no life is asked for
        steps = [j for j in said if self.by[j] in self.steps]
        forward, span, cohorts = self.later(("inst", i)), self.span(i), bool(i.life or steps)
        shown = (lambda day: moved(day, -i.shift[0], i.shift[1])) if i.shift else (lambda day: day)
        window = self.window_of(i, k) if i.window else None
        ends = [j for j in said if i.window and self.by[j] in GRAINS and (self.frame is None or j in self.frame[1])]
        if i.window and window is None:                           # a row after the last day known has no window
            return True

        def dated(day: dt.date) -> bool:
            """Whether a day of the rows (a cohort day over a life window) is one of the row's calendar keys and in its window."""
            for j in said:
                if j in ends or j in steps or self.by[j].startswith("cohort_"):
                    continue
                grain = self.by[j].removeprefix(PER_GRAIN).removeprefix(PER_OWN)
                mine = trunc(grain, day) if self.by[j].startswith(PER_OWN) else shown(day) if j in self.clocks() else trunc(grain, shown(day))
                if mine != (as_date(k[j]) if j in self.clocks() else k[j]):
                    return False
            if window is None:
                return True
            at = day if window[2] else shown(day)
            return (window[0] is None or window[0] <= at) and at <= window[1]

        def asked(day: dt.date) -> bool:
            """Whether `period` and the measure's own cut hold the day."""
            at = shown(day)
            return not (span and not i.window and not span[0] <= at <= span[1]) and not (i.cut and ((i.cut[0] and at < i.cut[0]) or (i.cut[1] and at > i.cut[1])))

        def of_cohort(day: dt.date) -> bool:
            if any(self.by[j].startswith("cohort_") and trunc(self.by[j][7:], day) != k[j] for j in said) or (self.cohort and not self.cohort[0] <= day <= self.cohort[1]):
                return False
            back = day_reached(i.life) if i.life else 0
            return not cohorts or (day if forward else shown(day)) <= self.known_under(("inst", i), self.as_of - dt.timedelta(days=back), back)

        def counted(day: dt.date) -> bool:
            closed = i.life and i.life[1] is not None
            return f.ahead or (day <= known and (closed or not i.shift or i.shift[0] > 0 or shown(day) <= known))
        first, last = min(have, default=known) - dt.timedelta(days=500), max(known, *have) if f.ahead else known
        read: list[dt.date] = []
        ages = (i.life[0], i.life[1]) if i.life else (0, None)
        for j in steps:                                           # of a step of whole days only its own days are gone through: the others are in none
            spec = self.steps[self.by[j]]
            if not isinstance(spec, str):
                start = k[j] * spec if isinstance(spec, int) else k[j]
                end = start + spec - 1 if isinstance(spec, int) else next(y for x, y in spec if x == k[j])
                ages = max(ages[0], start), min((x for x in (ages[1], end) if x is not None), default=None)
        for n in range((last - first).days + 1):
            c = first + dt.timedelta(days=n)
            if not of_cohort(c) or not (asked(c) if cohorts or alone else True) or not (dated(c) if i.life or alone else True):
                continue
            if alone:
                read += [c] if counted(c) else []
                continue
            a, b = ages
            days = [c + dt.timedelta(days=x) for x in range(a, (last - c).days + 1 if b is None else min(b, (last - c).days) + 1)]
            if b is None and not steps and read:          # an older cohort has read every day this one does
                break
            read += [x for x in days if counted(x) and all(step_of(self.steps[self.by[j]], x, c) == k[j] for j in steps)
                     and (i.life or dated(x)) and (cohorts or asked(x))]
        return not read or any(min(read) <= x <= max(read) for x in have)
