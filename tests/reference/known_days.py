"""What is known by as_of and a fact's last day of data: complete and young cohorts, empty rather than 0, shifts forward
(SEMANTICS sections 2 and 7)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from maratus.model import Fact

from .calendars import as_date, last_day, moved, moved_end, trunc
from .nodes import cohorts_inside, deep, instances, last_of, nests, windowed_nest
from .vocabulary import FIXED, GRAINS, PER_OWN, Inst, Refused, day_reached


class KnownDays:
    def complete(self, nodes: list, keys: list[tuple]) -> list[Any]:
        """Whether each row is complete for every life window of the instances: the earliest of the end of `period`, of
        `cohort` and as_of is old enough, or a cohort or calendar key's period ends on or before the last cohort day old
        enough (as_of - (b - 1)); empty where the row has no value of such a key."""
        out: list[Any] = [True] * len(keys)
        for x in nodes:
            if not self.traits(x)[0]:
                continue
            for n, k in enumerate(keys):
                here = self.complete_row(x, k)
                out[n] = here if out[n] is True else (False if here is False or out[n] is False else None)
        return out

    def complete_row(self, x, key: tuple) -> bool | None:
        """complete() of one instance (or nested measure over a formula) with a life window in one row: old enough by the
        last day known, the earlier of as_of and its facts' last day of data."""
        life, span, kept = self.traits(x)[:3]
        back = day_reached(life)
        old = self.known_under(x, self.as_of - dt.timedelta(days=back), back)
        full = self.with_told([tuple(key[:len(self.by)])])[0]          # with the periods two of the keys tell together
        both = [None if full[j] is None else last_day(self.names()[j], full[j]) for j in range(len(self.by), len(full)) if self.made_of(j) <= set(kept) and self.names()[j] in GRAINS]
        if shift := self.later(x):       # the later cohorts the row reads, by their own days
            if min([*([moved_end(span[1], *shift)] if span else []), *([self.cohort[1]] if self.cohort else []), self.as_of]) <= old:
                return True
            ends = [None if key[j] is None else last_day(self.by[j][7:], key[j]) <= old if self.by[j].startswith("cohort_")
                    else moved_end(last_day(self.by[j], key[j]), *shift) <= old for j in kept if self.by[j] in GRAINS or self.by[j].startswith("cohort_")]
            ends += [None if end is None else moved_end(end, *shift) <= old for end in both]
            return True if True in ends else None if None in ends else False
        # `cohort` and a cohort_ key read the rows' own cohorts, which a shift back does not move: the last one old enough by its moved day
        own = moved_end(old, *x[1].shift) if x[0] == "inst" and x[1].shift and not self.state(x[1]) else old
        if min([*([span[1]] if span else []), self.as_of]) <= old or (self.cohort and self.cohort[1] <= own):
            return True
        dated = [j for j in kept if self.by[j] in GRAINS or self.by[j].startswith("cohort_")]
        ends = [None if key[j] is None else last_day(self.by[j].removeprefix("cohort_"), key[j]) <= (own if self.by[j].startswith("cohort_") else old) for j in dated]
        ends += [None if end is None else end <= old for end in both]
        return True if True in ends else None if None in ends else False      # SQL's OR over the keys

    def average(self, values: list[Any], weights: list[Any] | None, whole: list[Any], keys: list[tuple]) -> list[Any]:
        """The average of the values over the rows with the same other keys, those of every cohort_ key of `by` dropped (of
        every calendar key when `by` has no cohort_ key), weighted, of the rows where value (and weight) are known and the
        row is complete. By cohort_month and cohort_week at once, the average goes over both keys."""
        if not self.by or self.total:
            return [None] * len(keys)
        if self.clocks():
            raise Refused("average over cohorts by hour or minute")
        cohort = next((kinds for kinds in ("cohort", "date")
                       if any(d.startswith("cohort_") and d[7:] in GRAINS if kinds == "cohort" else d in GRAINS for d in self.by)), None)
        if cohort is None:
            if self.level:
                return [None] * len(keys)
            raise Refused("average without a cohort or calendar key in by")
        at = {j for j, d in enumerate(self.by) if (d.startswith("cohort_") and d[7:] in GRAINS if cohort == "cohort" else d in GRAINS)}
        at |= {j for j, d in enumerate(self.names()) if j >= len(self.by) and cohort == "date"}         # the periods they tell with a part
        at |= {j for j in range(len(self.by)) if any(self.told(a, j) for a in at)}         # and their labels: a month's number in the year
        sums: dict[tuple, list[float]] = {}
        for n, k in enumerate(keys):
            w = 1 if weights is None else weights[n]
            if values[n] is not None and w is not None and whole[n] is True:
                s = sums.setdefault(tuple(v for j, v in enumerate(k) if j not in at), [0.0, 0.0, 0])
                s[0], s[1], s[2] = s[0] + values[n] * w, s[1] + w, s[2] + 1
        out: list[Any] = []
        for k in keys:
            s = sums.get(tuple(v for j, v in enumerate(k) if j not in at))
            out.append(None if s is None or s[1] == 0 else s[0] / s[1])
        return out

    def data_start(self, fact: Fact) -> dt.date | None:
        if fact.observed_from:
            return fact.observed_from
        return min((as_date(r[fact.date]) for r in self.data.table(fact.table) if r[fact.date] is not None), default=None)

    # what is known: up to as_of, or up to a fact's own last day of data (its watermark) where that comes earlier
    # (SEMANTICS section 2): every rule below reads that day where it would read as_of
    def known(self, x: Inst | str) -> dt.date:
        """The last day an instance's fact (or the fact of that name) is known on."""
        mark = self.mark(x if isinstance(x, str) else self.m.measures[x.measure].fact)
        return self.as_of if mark is None else min(self.as_of, mark)

    def later(self, x) -> tuple | None:
        """The (n, unit) of a shift forward over a life window, a step of life or a window over dates (an instance's or a
        nested measure's node; None for any other): what it counts in a row is judged by the rows' own dates, as the measure
        without the shift is in the later row."""
        i = x[1] if x[0] == "inst" else x[2]
        if not i.shift or i.shift[0] <= 0 or i.parallel or (x[0] == "inst" and self.state(i)):
            return None
        kept = self.kept(i) if x[0] == "inst" else self.nest_kept(i)
        window = i.window if x[0] == "inst" else windowed_nest(x)
        return i.shift if i.life or window or any(self.by[j] in self.steps for j in kept) else None

    @staticmethod
    def moved_back(own: dt.date, shift: tuple) -> dt.date:
        """The last day of the answer's dates whose day `shift` forward is not after `own`, day by day."""
        day = moved(own, -shift[0], shift[1]) + dt.timedelta(days=4)
        while moved(day, *shift) > own:
            day -= dt.timedelta(days=1)
        return day

    def last_old(self, x, life, span) -> tuple[dt.date, dt.date]:
        """The last day a life window (a window over dates) reads: as the rows' own cohort dates have it, and as the answer's
        rows date it (moved back by a shift forward), there not after the end of `period`."""
        back = day_reached(life) if life else 0
        own = self.known_under(x, self.as_of - dt.timedelta(days=back), back)
        read = self.moved_back(own, s) if (s := self.later(x)) else own
        return own, min(read, span[1]) if span else read

    def old_cohorts(self, x, life, span) -> tuple[dt.date, dt.date]:
        """last_old() of a life window shifted forward: the last cohort day it counts is not after the end of `period` in the
        rows' own dates either, the end of the later period the row comes from (SEMANTICS section 4)."""
        own, read = self.last_old(x, life, span)
        return min(own, moved_end(span[1], *self.later(x))) if span else own, read

    def marks(self, node) -> list[dt.date]:
        """The last days of data of the facts a node is counted on (its nested measures' too) that have one."""
        return list(dict.fromkeys(w for i in deep(node) if (w := self.mark(self.m.measures[i.measure].fact)) is not None))

    def known_under(self, node, day: dt.date | None = None, back: int = 0) -> dt.date:
        """`day` (as_of when not given), or `back` days before the earliest last day of data of the node's facts, when earlier."""
        return min([self.as_of if day is None else day, *(w - dt.timedelta(days=back) for w in self.marks(node))])

    def reads(self, node) -> list:
        """The instances and the nested measures over a formula a node reads, each as a node."""
        return [("inst", i) for i in instances(node)] + nests(node)

    def traits(self, x) -> tuple:
        """Of an instance or a nested measure over a formula (a node): its life window, `period` as it cuts it, the keys of
        `by` it keeps, its window, whether it is a state, its shift, whether an inner answer counts it."""
        if x[0] == "inst":
            i = x[1]
            return i.life, self.span(i), self.kept(i), i.window, self.state(i), i.shift, self.moved_anchor(i.anchor) is not None
        ctx = x[2]
        return ctx.life, None if "period" in ctx.ignore else self.period, self.nest_kept(ctx), ctx.window or windowed_nest(x) or None, False, ctx.shift, True

    def planned(self, x) -> bool:
        """Whether all x is counted on is dated ahead: as_of does not end what is known of it."""
        return all(self.m.facts[self.m.measures[i.measure].fact].ahead for i in deep(x))

    def last_counted(self, reads: list) -> dt.date:
        """The end of `period`, not after as_of but for a plan's."""
        return self.period[1] if reads and all(self.planned(r) for r in reads) else min(self.as_of, self.period[1])

    def whole_until(self, x) -> dt.date:
        """The last day x's rows are all counted up to: the end of `period`, not after as_of or its facts' last day of
        data; over a life window the last cohort day old enough for it by then (not after the end of `period`, `cohort`)."""
        life, span = self.traits(x)[:2]
        if self.planned(x):                  # no as_of for it: none (the last date there is) without `period`
            return span[1] if span else dt.date.max
        if not life:
            return self.known_under(x, min(span[1], self.as_of) if span else self.as_of)
        if shift := self.later(x):
            return min(self.last_old(x, life, span)[1], *([self.moved_back(self.cohort[1], shift)] if self.cohort else [dt.date.max]))
        back = day_reached(life)
        return self.known_under(x, min([s[1] for s in (span, self.cohort) if s] + [self.as_of - dt.timedelta(days=back)]), back)

    def whole(self, x, key: tuple, only: int | None = None) -> bool:
        """Whether x's value in the row is whole: every day the row counts is known. Over a life window: the row is
        complete. Else each date key the row is counted by names a period that ends by whole_until() and does not start
        before `period` does (a window and a state read the days before it); shifted forward, the period read is over too.
        `only`: asked of the period of that key of `by` alone."""
        life, span, kept, window, state, shift, _ = self.traits(x)
        if life:
            return self.complete_row(x, key) is True
        last, planned = self.whole_until(x), self.planned(x)
        if only is not None and only >= len(self.by):        # a period two keys tell together: by both, else by the longer one kept alone
            only = only if self.made_of(only) <= set(kept) and self.names()[only] in GRAINS else next((j for j in sorted(self.made_of(only)) if self.by[j] in GRAINS), None)
        for j in kept if only is None else [only] if only >= len(self.by) else [j for j in kept if j == only]:
            grain = self.names()[j]
            if grain not in GRAINS:
                continue
            if key[j] is None or (end := last_day(grain, key[j])) > last:
                return False
            if span and not window and not state and trunc(grain, span[0]) != span[0] and key[j] <= span[0]:
                return False
            if shift and shift[0] > 0 and not planned and moved_end(end, *shift) > self.known_under(x):
                return False
        for j in self.clocks(kept):          # an hour is known once its day is; `period` starts on a day
            if key[j] is None or key[j].date() > last or (shift and shift[0] > 0 and not planned and moved_end(key[j].date(), *shift) > self.known_under(x)):
                return False
        return True

    def too_young(self, i: Inst, keys: list[tuple], values: list[Any]) -> list[Any]:
        """A life window (without a window over dates) is empty in a row whose cohorts are all too young for it: its
        cohort or calendar key (a cohort date over a life window) starts after the last cohort day old enough, or
        `period` or `cohort` does. Nothing is known about them yet: not 0."""
        if not i.life or i.window:
            return values
        back = day_reached(i.life)
        cap = min(self.span(i)[1], self.as_of) if self.span(i) else self.as_of
        cap = self.known_under(("inst", i), min(cap, self.as_of - dt.timedelta(days=back)), back)    # by its fact's last day of data too
        # `cohort` and a cohort_ key read the rows' own cohorts, which a shift does not move: the day old enough moves by it
        own = moved_end(cap, *i.shift) if i.shift and not self.state(i) else cap
        if self.later(("inst", i)):
            own, cap = self.old_cohorts(("inst", i), i.life, self.span(i))
        if (self.span(i) and self.period[0] > cap) or (self.cohort and self.cohort[0] > own):
            return [None] * len(values)
        dated = [(p, own if self.by[j].startswith("cohort_") else cap) for p, j in enumerate(self.kept(i)) if self.by[j] in GRAINS or self.by[j].startswith("cohort_")]
        return [None if any(self.project(i, k)[p] is not None and self.project(i, k)[p] > c for p, c in dated) else v for k, v in zip(keys, values)]

    def past_known(self, node, keys: list[tuple], values: list[Any]) -> list[Any]:
        """A measure is empty, not 0, where nothing of it is known (SEMANTICS section 2): in a row one of whose calendar
        or cohort keys (those it is broken down by) starts after its last day known (as_of, or the earliest last day of
        data of its facts when before), and in every row when `period`, `cohort` or its own cut (`@after`) starts after that day. Every kind
        of measure. One shifted forward and counted on its rows' days shows rows dated later than the row's days: it is
        judged by the first day they are dated on (moved by the shift; the start of its unit for whole periods); `cohort` and
        a cohort_ key by the rows' own cohorts, which a shift does not move."""
        span, kept = self.traits(node)[1:3]
        last = self.known_under(node)
        read = lambda day: day
        if node[0] == "inst" and (i := node[1]).shift and i.shift[0] > 0 and not (self.state(i) and not i.life):
            n, unit = i.shift
            read = (lambda day: trunc(unit, moved(day, n, unit))) if i.parallel else (lambda day: moved(day, n, unit))
        cut = node[1].cut if node[0] == "inst" else node[2].cut   # @after(d): the days asked for start on d (a nested measure's too)
        if any(read(day) > last for day in [s[0] for s in (span,) if s] + ([cut[0]] if cut and cut[0] else [])) or (self.cohort and self.cohort[0] > last):
            return [None] * len(values)
        dated = [(j, read if self.by[j] in GRAINS else lambda day: day) for j in kept
                 if self.by[j] in GRAINS or (self.by[j].startswith("cohort_") and self.by[j][7:] in GRAINS)]
        fine = self.clocks(kept)             # an hour, by the day it is in
        # a period before the shift: by the day the shift moves its first day to, by that first day itself when that is the later one
        shift, whole = (node[1] if node[0] == "inst" else node[2]).shift, (node[1] if node[0] == "inst" else node[2]).parallel
        shown = (lambda day: day) if not shift or shift[0] > 0 else (lambda day: trunc(shift[1], moved(day, -shift[0], shift[1])) if whole else moved(day, -shift[0], shift[1]))
        before = [j for j in kept if self.by[j].startswith(PER_OWN)]
        return [None if any(k[j] is not None and r(k[j]) > last for j, r in dated) or any(k[j] is not None and read(k[j].date()) > last for j in fine)
                or any(k[j] is not None and shown(k[j]) > last for j in before) else v
                for k, v in zip(keys, values)]

    def lived_cells(self, node, keys: list[tuple], values: list[Any]) -> list[Any]:
        """A measure by a step of life is empty in a cell its own fact has not lived by its last day of data, where another
        fact of the request has (the row is there for that one)."""
        shift = self.later(node)
        if not any(d in self.steps for d in self.by) or not (self.marks(node) or shift):
            return values
        if node[0] == "inst" and not self.life_keys(node[1]) and self.moved_anchor(node[1].anchor) is None:
            return values
        if (node[0] == "inst" and self.inside) or self.cells:    # an inner answer (of another anchor, without a cohort key of
            return values                            # the answer): the answer judges the cell by its own row (its cohort keys)
        if cohorts_inside(node):         # the average cohort: each cohort is judged in its own cell, in the inner answer
            return values
        day, dated = self.known_under(node), False
        if node[0] == "inst":            # the last cohort day of the cell, for this instance (SEMANTICS 4): its plain calendar keys too
            fact = self.m.facts[self.m.measures[node[1].measure].fact]
            ent = self.m.entity
            dated = bool(node[1].life) or bool(ent and fact.table == ent.table and fact.date == ent.anchor and not fact.interval and self.each is None)
        if shift:                        # the later cohorts of the cell, by their own days
            span, kept = self.traits(node)[1:3]
            if not any(self.by[j] in self.steps for j in kept):
                return values if not self.marks(node) else [v if self.cell_lived(k, day=day, dated=dated) else None for k, v in zip(keys, values)]
            def here(k: tuple) -> bool:
                ends = [*([moved_end(span[1], *shift)] if span else []), *([self.cohort[1]] if self.cohort else []), day]
                ends += [last_day(d[7:], v) for d, v in zip(self.by, k) if d.startswith("cohort_") and d[7:] in GRAINS and v is not None]
                ends += [moved_end(last_day(self.by[j], k[j]), *shift) for j in kept if dated and self.by[j] in GRAINS and k[j] is not None]
                return all(last_of(self.steps[d], v, min(ends)) <= day for d, v in zip(self.by, k) if d in self.steps)
            return [v if here(k) else None for k, v in zip(keys, values)]
        return [v if self.cell_lived(k, day=day, dated=dated) else None for k, v in zip(keys, values)]

    def no_day_before(self, i: Inst, keys: list[tuple], values: list[Any]) -> list[Any]:
        """Shifted by months, quarters or years and broken down by day: empty on a day the shift finds no day for (30
        March, a month back). Not by cohort day: a cohort key reads the row's own cohort, which a shift does not move."""
        if not i.shift or i.shift[1] in FIXED:
            return values
        n, unit = i.shift
        days = [j for j in self.kept(i) if self.by[j] == "day"]
        days += self.clocks(self.kept(i))
        return [None if self.no_day(k, days, (n, unit)) or self.no_day(told, self.told_days(self.kept(i)), (n, unit)) else v for k, told, v in zip(keys, self.with_told(keys), values)]

    def told_days(self, kept: list[int]) -> list[int]:
        """The places (of with_told) of the days two of the keys `kept` tell together: the month and the day in it."""
        return [j for j in range(len(self.by), len(self.names())) if self.names()[j] == "day" and self.made_of(j) <= set(kept)]

    def no_day(self, key: tuple, days: list[int], shift: tuple) -> bool:
        """Whether the shift finds no day for one of the key's `days`."""
        n, unit = shift
        return any(key[j] is not None and moved(moved(as_date(key[j]), n, unit), -n, unit) != as_date(key[j]) for j in days)
