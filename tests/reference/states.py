"""Facts of intervals: the rows that hold on the days read, by a calendar key, a step of life or a key of an axis
(SEMANTICS section 10)."""
from __future__ import annotations

import datetime as dt
import itertools
from typing import Any

from maratus.model import Fact

from .calendars import Span, as_date, at_end, at_time, days, instant, last_day, moved, moved_end, moved_start, stage_of, touches, trunc, utc_of
from .nodes import last_of, step_of
from .row_order import placed
from .vocabulary import GRAINS, PLACEHOLDER, STAGE, STATES, Inst


class States:
    def interval_or_funnel(self, i: Inst) -> bool:
        return bool(self.m.facts[self.m.measures[i.measure].fact].interval or self.m.measures[i.measure].funnel)

    # facts of intervals: a row holds from its `from` until its end (SEMANTICS.md, states)
    def state(self, i: Inst) -> bool:
        return self.m.measures[i.measure].on in STATES

    def spans(self, fact: Fact) -> dict[int, tuple]:
        """rowid -> (from, to, cap) as instants and a day: to is the first moment it no longer holds (None: open)."""
        k = ("spans", fact.name, self.as_of)
        if k in self.data.cache:
            return self.data.cache[k]
        raw = {r["__rid"]: r for r in self.data.table(fact.table)}
        after: dict[int, int] = {}               # rowid -> the next row of its key
        if fact.until == "until_next":           # the next row of the same key, by from (then time)
            groups: dict[Any, list] = {}
            for r in raw.values():
                groups.setdefault(r[fact.end], []).append(r)
            to, at = {}, placed(self.data, fact, list(raw.values()))
            groups.pop(None, None)               # a row without a value of the key is of no key: no row comes after it
            for rs in groups.values():
                rs.sort(key=lambda r: at[r["__rid"]])
                to.update({a["__rid"]: instant(b[fact.date]) for a, b in itertools.pairwise(rs)})
                after.update({a["__rid"]: b["__rid"] for a, b in itertools.pairwise(rs)})
        elif fact.until:
            col = self.data.column(fact.table, fact.table, fact.end)
            to = {rid: None if v is None or (fact.open and as_date(v) == fact.open)
                  else instant(as_date(v) + dt.timedelta(days=1)) if fact.until == "last_day" else instant(v) for rid, v in col.items()}
        else:
            to = {}
        rows = self.facts(fact.name)
        caps = dict(zip((r["__rid"] for r in rows), self.values_of(fact.name, fact.latest_end))) if fact.latest_end else {}
        out = {rid: Span((instant(r[fact.date]), to.get(rid), as_date(caps.get(rid)))) for rid, r in raw.items()}
        if self.by_instants(fact):
            source, date = self.m.source(fact.table), (self.m.unzoned or self.m).facts.get(fact.name, fact).date
            for rid, span in out.items():
                a = self.data.instant_of(source, rid, date) if self.data.is_instant(fact.table, date) else utc_of(span[0], self.m.timezone or "UTC")
                span.moments = (a, self.data.instant_of(source, after[rid], date) if rid in after else self.ended_at(fact, rid, span[1]))
        self.data.cache[k] = out
        return out

    def by_instants(self, fact: Fact) -> bool:
        """Whether the time of the fact's rows is elapsed time: `from` or `to` is an instant, and the clocks of the zone may change."""
        own = (self.m.unzoned or self.m).facts.get(fact.name, fact)
        return (self.m.timezone or "UTC") != "UTC" and (self.data.is_instant(fact.table, own.date) or (fact.until == "to" and self.data.is_instant(fact.table, own.end)))

    def ended_at(self, fact: Any, rid: int, t: Any) -> dt.datetime | None:
        """The moment a row ends (its `to`, before the `latest_end`) in UTC: the instant when `to` is one, else its wall clock
        moved from the zone of these rows."""
        base = self.m.unzoned or self.m
        end = base.facts[fact.name].end if fact.name in base.facts else None
        if fact.until == "to" and self.data.is_instant(fact.table, end):
            return self.data.instant_of(self.m.source(fact.table), rid, end)
        return utc_of(t, self.m.timezone or "UTC") if t is not None else None

    def arrivals(self, fact: Any, frows: list) -> list:
        """The rows of an interval fact that arrive in their entity's cohort: started before the anchor day and held at
        the end of the day before it, as `opening` reads an eve. Each once more, dated by the anchor day, with its own
        values and labels (SEMANTICS section 10: by a cohort the opening plus the starts less the ends is the closing)."""
        spans = self.spans(fact)
        return [{**r, "date": r["anchor"]} for r in frows
                if r["date"] is not None and r["anchor"] is not None and r["date"] < r["anchor"]
                and at_end(spans[r["__rid"]], r["anchor"] - dt.timedelta(days=1))]

    def read(self, i: Inst, frows: list, values: list, keep: list, from_anchor: bool = False) -> tuple[list, list, list]:
        """The rows of an interval instance: one per (row, piece of the answer's calendar) where the row holds (at the end
        of the piece's last day, at the start of its first, on any of its days: dated by the day read, the value times
        the days touched, or their share of the piece); `ended`: each row on the last day it touches. `from_anchor`: the
        instance counts cohorts (`cohort`, a cohort key), so of a piece's days only those from the entity's anchor on
        are read: a day before it belongs to no cohort (SEMANTICS section 10)."""
        x, fact = self.m.measures[i.measure], self.m.facts[self.m.measures[i.measure].fact]
        spans = self.spans(fact)
        out_r, out_v, out_k = [], [], []
        if x.on == "ended":           # on the first day at whose end the row no longer holds: the day of `to`, after the `latest_end`
            looked = [d for d, dim in self.m.dimensions.items() if dim.state and self.m.reachable(fact, dim)]
            for r, v, k in zip(frows, values, keep):
                f, t, cap = spans[r["__rid"]]
                own = t is not None and (cap is None or t <= instant(cap + dt.timedelta(days=1)))    # ended on its own, a tie too
                if x.ended_by is not None and own != (x.ended_by == "itself"):
                    continue
                gone = t.date() if t is not None else None
                ended = self.ended_at(fact, r["__rid"], t)
                if cap is not None:
                    gone = cap + dt.timedelta(days=1) if gone is None else min(gone, cap + dt.timedelta(days=1))
                    t = instant(cap + dt.timedelta(days=1)) if t is None else min(t, instant(cap + dt.timedelta(days=1)))
                if gone is not None and f is not None:      # a dimension of a state read at the moment it ends: what ended it
                    labels = {d: self.data.in_force(d, r["dims"].get(p) if (p := self.m.dimensions[d].per) else r["entity"], t,
                                                       at_end_of_own=self.m.dimensions[d].state == fact.name) for d in looked}
                    # its hour on an axis: the moment it ends, not before it starts
                    clock = r.get("clock")
                    if clock is not None:       # elapsed hours: the moment it ends in UTC (before the midnight after its cap), not before it starts
                        capped = utc_of(instant(cap + dt.timedelta(days=1)), clock["zone"]) if cap is not None else None
                        end = min(e for e in (ended, capped) if e is not None)
                        clock = {**clock, "time": max(end, clock["time"])}
                    out_r.append({**r, "date": max(gone, f.date()), "time": max(t, f), "dims": {**r["dims"], **labels}, "clock": clock})
                    out_v.append(v)
                    out_k.append(k)
            return out_r, out_v, out_k
        looked = [d for d, dim in self.m.dimensions.items() if dim.state and self.m.reachable(fact, dim)]
        by_day = x.on in ("each_day", "average") and "day" in PLACEHOLDER.findall(x.expr or "")     # {day}: the day read, day by day
        life, axis = self.in_life(i), self.axis_state(i)
        if life:          # the days of each entity's life: a row is in the cell of the last of them
            pairs = [(p, r, v, k) for r, v, k in zip(frows, values, keep) for p in self.life_pieces(i, r)]
        elif axis:        # ... or of each step of an axis of the entity: in the cell of the last day read
            pairs = [(p, r, v, k) for r, v, k in zip(frows, values, keep) for p in self.axis_pieces(i, r)]
        else:
            pairs = [(p, r, v, k) for p in self.pieces(i) for r, v, k in zip(frows, values, keep)]
        several = x.on in ("touching", "each_day", "average", "duration")
        # by a stage, each day read on several days by the entity's own stage on it (not in a life, on an axis, shifted
        # or in a window: the answer row's): its days of each stage apart, the stage read on the last of them
        staged = ([STAGE[self.by[j]] for j in self.kept(i) if self.by[j] in STAGE]
                  if several and not life and not axis and not i.shift and not i.window else [])
        for (s0, e0), r, v, k in pairs:
            s, e = (moved_start(s0, *i.shift), moved_end(e0, *i.shift)) if i.shift else (s0, e0)    # the days a shift reads
            if i.parallel:                   # ... whole: from the first day of the period s0 moves to, to the last of e0's
                s, e = trunc(i.shift[1], moved(s0, *i.shift)), last_day(i.shift[1], trunc(i.shift[1], moved(e0, *i.shift)))
            whole = ((min(e, self.known(i)) if i.shift and i.shift[0] > 0 else e) - s).days + 1     # the days of the piece, forward those known: what `average` divides by
            if from_anchor and several and not life and i.shift:
                if r["anchor"] is not None and r["anchor"] > s:
                    if r["anchor"] > e:
                        continue             # shifted: the days read (moved) before the anchor, the cohort as on them
                    s = r["anchor"]
            elif from_anchor and several and not life and r["anchor"] is not None and r["anchor"] > s0:
                if r["anchor"] > e0:
                    continue                 # the whole piece is before the anchor
                s = r["anchor"]              # its days from the anchor on (unshifted: the branch above takes a shift)
            if i.shift and i.shift[0] > 0:   # shifted forward: the days read end on the last day known (SEMANTICS section 2)
                e = min(e, self.known(i))
                if s > e and several:
                    continue                 # ... none of them is known yet (a row read on one day: on the last day known)
            day = s - dt.timedelta(days=1) if x.on == "opening" else e       # `opening`: the close of the day before
            day = min(day, self.known(i)) if i.shift and i.shift[0] > 0 else day
            span = spans[r["__rid"]]
            # the days read, by the values of the dimensions of a state at the end of each (one day for last and first);
            # read at a time of day, the days at whose time the row holds, labelled at that time
            if x.at is not None:
                holds = lambda d, span=span: at_time(span, d, x.at)
            elif x.on in ("closing", "opening"):
                holds = lambda d, span=span: at_end(span, d)
            else:
                holds = lambda d, span=span: touches(span, d)
            held = ([day] if holds(day) else []) if x.on in ("closing", "opening") else [d for d in days(s, e) if holds(d)]
            labels: dict[tuple, int] = {}
            last: dict[tuple, dt.date] = {}          # the last day of each label: its stage is read on it
            on_days: dict[tuple, list[dt.date]] = {}       # ... and every day of it, whose time a duration adds up
            for d in held:
                moment = None if x.at is None else instant(d) + dt.timedelta(minutes=x.at)
                label = tuple(self.data.in_force(dim, r["dims"].get(p) if (p := self.m.dimensions[dim].per) else r["entity"], moment,
                                                   None if moment else d) for dim in looked)
                label += tuple(stage_of(g, d, r["anchor"]) for g in staged)
                labels[label] = labels.get(label, 0) + 1
                last[label] = d
                on_days.setdefault(label, []).append(d)
                on_day = {**({"stage_day": d} if staged else {}), **({"read": e} if i.shift and not life and not axis else {})}
                if x.on == "each_day" and x.agg == "count_distinct":    # each value once a day: (day, value) pairs, distinct
                    out_r.append({**r, "date": e0, "dims": {**r["dims"], **dict(zip(looked, label))}, "__w": 1, "__day": d, **on_day})
                    out_v.append(None if v is None else (d, v))
                    out_k.append(k)
                elif by_day:                                         # {day}: each day apart, with the value of that day
                    w = 1 if x.on == "each_day" else 1 / whole
                    out_r.append({**r, "date": e0, "dims": {**r["dims"], **dict(zip(looked, label)), "day": d}, "__w": w, **on_day})
                    out_v.append(v)
                    out_k.append(k)
            for label, n in labels.items() if not (x.on == "each_day" and x.agg == "count_distinct") and not by_day else ():
                w = 1 if x.on in ("closing", "opening", "touching", "duration") else n if x.on == "each_day" else n / whole
                opening = x.on == "opening" and not life and not axis      # dated by the row's first day; its cohort decided on the eve
                out_r.append({**r, "date": s0 if opening else e0, "dims": {**r["dims"], **dict(zip(looked, label)), "day": day}, "__w": w,
                              **({"stage_day": last[label]} if staged else {}), **({"opening": True} if opening else {}),
                              **({"read": day if x.on in ("closing", "opening") else e} if i.shift and not life and not axis else {})})
                if x.on == "duration":       # the time held on the days of the label; a union's row without its key is in none
                    v = self.held_time(x, fact, r, span, on_days[label])
                    v.key = r["entity"] if x.merge_overlaps == "entity" else out_r[-1]["dims"].get(x.merge_overlaps) if x.merge_overlaps else r["__rid"]
                out_v.append(v if v is None or w == 1 else v * w)     # a count of a value (a time) reads it as it is
                out_k.append(k and not (x.merge_overlaps and v.key is None))
        return out_r, out_v, out_k

    def in_life(self, i: Inst) -> bool:
        """A state read on days of each entity's life: in a life window, or by a step of life."""
        return self.state(i) and bool(i.life or self.life_keys(i))

    def axis_keys(self, i: Inst) -> list[int]:
        return [j for j in self.kept(i) if self.by[j] in self.m.axes]

    def axis_unbuilt(self, i: Inst) -> bool:
        """A state by a key of an axis is read on the entity's own steps with one key of an axis in days or weeks, no step
        of life or life window, no calendar key, no shift, no window over dates."""
        keys = self.axis_keys(i)
        if not self.state(i) or not keys:
            return False
        return (len(keys) > 1 or self.m.axes[self.by[keys[0]]][1] == "hour" or bool(i.life) or bool(self.life_keys(i))
                or any(self.by[j] in GRAINS for j in self.kept(i)) or bool(i.shift) or bool(i.window))

    def axis_state(self, i: Inst) -> bool:
        return self.state(i) and bool(self.axis_keys(i)) and not self.axis_unbuilt(i)

    def axis_refused(self, i: Inst) -> bool:
        """A state by a key of an axis in a shape not built, or under a filter on a key of an axis that is not the key it
        is broken down by or a coarser one of the same axis (a day lies in one week)."""
        filtered = [d for d in self.own_filters(i) if d in self.m.axes]
        if not self.state(i) or not (self.axis_keys(i) or filtered):
            return False
        if self.axis_unbuilt(i) or not self.axis_keys(i):
            return True
        axis, unit = self.m.axes[self.by[self.axis_keys(i)[0]]]
        order = ["hour", "day", "week"]
        return any(self.m.axes[d][0].name != axis.name or order.index(self.m.axes[d][1]) < order.index(unit) for d in filtered)

    def axis_pieces(self, i: Inst, r: dict) -> list[tuple[dt.date, dt.date]]:
        """The days of each step of the axis a row's entity is read on (first and last): step k is the days S + n*k ..
        S + n*k + n - 1 from the day of its `since` S, those in `period` and from the data start, up to the end of
        `period` or as_of; a step the entity has not lived by as_of is not read, nor (`opening`) one whose eve is before
        the data start. Without S: the days read without the key, one piece."""
        x, fact = self.m.measures[i.measure], self.m.facts[self.m.measures[i.measure].fact]
        lo = self.data_start(fact)
        if lo is None:
            return []
        period, cap, asof = self.span(i), self.cap(i), self.known(i)
        base = max(lo, period[0]) if period else lo
        axis, unit = self.m.axes[self.by[self.axis_keys(i)[0]]]
        n = 7 if unit == "week" else 1
        since = r["axes"].get(axis.name)
        if since is None:
            pieces = [(base, cap)]
        else:
            s = as_date(since)
            pieces = []
            for k in range((base - s).days // n, (cap - s).days // n + 1):
                a, b = s + dt.timedelta(days=n * k), s + dt.timedelta(days=n * k + n - 1)
                if b <= asof:
                    pieces.append((max(a, base), min(b, cap)))
        return [(a, b) for a, b in pieces if a <= b and (x.on != "opening" or a > lo)]

    def life_refused(self, i: Inst) -> bool:
        """A state by a step of life is read with one step only, no life window, no calendar key and no shift; a window
        before the anchor is read by no step of life."""
        steps = self.life_keys(i)
        if not steps or self.is_empty(i):
            return False
        if i.life and i.life[0] < 0:
            return True
        if not self.state(i):
            return False
        return len(steps) > 1 or bool(i.life) or bool(i.shift) or any(self.by[j] in GRAINS for j in self.kept(i))

    def life_pieces(self, i: Inst, r: dict) -> list[tuple[dt.date, dt.date]]:
        """The days of life a row of an entity is read on (first and last day): a life window's days (an open one to as_of),
        or every step of life that starts by as_of (a bracket open at the end: up to as_of)."""
        a, asof = r["anchor"], self.known(i)
        if a is None:
            return []
        day = lambda n: a + dt.timedelta(days=n)       # day n of life
        if i.life:
            return [(day(i.life[0]), asof if i.life[1] is None else day(i.life[1]))]
        (j,) = self.life_keys(i)
        spec = self.steps[self.by[j]]
        if isinstance(spec, str):          # its periods from the anchor's own on, the first from the anchor's day
            return [(a if k == 0 else last_of(spec, k - 1, a) + dt.timedelta(days=1), last_of(spec, k, a)) for k in range(step_of(spec, max(asof, a), a) + 1)]
        if isinstance(spec, int):
            return [(day(k * spec), day(k * spec + spec - 1)) for k in range((asof - a).days // spec + 1)]
        return [(day(f), asof if b is None else day(b)) for f, b in spec if day(f) <= asof]

    def cap(self, i: Inst) -> dt.date:
        """The last day a state of the instance reads: the end of `period` (none with @ignore(period)), not after the last
        day known."""
        period = self.span(i)
        return min(period[1], self.known(i)) if period else self.known(i)

    def pieces(self, i: Inst) -> list[tuple[dt.date, dt.date]]:
        """The days from the start of the data (of `period`) to the end of `period` or as_of, cut into the periods of the
        instance's calendar keys."""
        base = self.data_start(self.m.facts[self.m.measures[i.measure].fact])
        if base is None:
            return []
        period, cap = self.span(i), self.cap(i)
        if i.window:                                       # a window reaches back before the period: every day known; shifted
            base = moved(base, -i.shift[0], i.shift[1]) if i.shift and i.shift[0] > 0 else base    # forward, a day reads a later one
        elif period and i.shift and i.shift[0] > 0:        # a shift forward reads later days: from the start of the period
            base = period[0]
        elif i.shift and i.shift[0] > 0:                   # ... without one, from n units before the data (that row reads its first days)
            base = moved(base, -i.shift[0], i.shift[1])
        elif period:
            base = max(base, period[0])
        grains = ["day"] if i.window else [self.by[j] for j in self.kept(i) if self.by[j] in GRAINS]
        out = []
        for d in days(base, cap):
            piece = (max([base, *(trunc(g, d) for g in grains)]), min([cap, *(last_day(g, trunc(g, d)) for g in grains)]))
            if piece not in out:
                out.append(piece)
        return out

    def unknown(self, i: Inst, keys: list[tuple], values: list[Any]) -> list[Any]:
        """A state is empty where nothing can be known: a row of a period after the end of `period` or as_of, a day read
        before its fact's data starts."""
        if not self.state(i) or self.is_empty(i) or self.in_life(i):     # days of life: as any life window
            return values
        cap, kept, period = self.cap(i), self.kept(i), self.span(i)
        if self.axis_state(i):           # each entity's own steps: a step not known is not read; `period` after as_of: none
            return [None if period and period[0] > cap else v for v in values]
        start = self.data_start(self.m.facts[self.m.measures[i.measure].fact])
        cal = [(p, self.by[j]) for p, j in enumerate(kept) if self.by[j] in GRAINS]
        out = []
        for k, v in zip(keys, values):
            mine = self.project(i, k)
            if (period and period[0] > cap) or any(mine[p] is not None and mine[p] > cap for p, _ in cal):
                out.append(None)
                continue
            if self.m.measures[i.measure].on == "opening":
                if not period and all(mine[p] is None for p, _ in cal):   # the day before the data starts: unknown
                    out.append(None)
                    continue
                firsts = [*([period[0]] if period else []), *(mine[p] for p, _ in cal)]
                day = max(firsts) if firsts else None
            else:
                day = min([cap, *(last_day(g, mine[p]) for p, g in cal if mine[p] is not None)])
            if day is not None and i.shift and i.parallel:
                day = trunc(i.shift[1], moved(day, *i.shift))
                day = day if self.m.measures[i.measure].on == "opening" else last_day(i.shift[1], day)
            elif day is not None and i.shift:
                day = moved(day, *i.shift) if self.m.measures[i.measure].on == "opening" else moved_end(day, *i.shift)
            if i.shift and i.shift[0] > 0:   # shifted forward: the row's first day moved, after the last day known: empty
                firsts = [*([period[0]] if period else []), *(mine[p] for p, _ in cal if mine[p] is not None)]
                first = None if not firsts else trunc(i.shift[1], moved(max(firsts), *i.shift)) if i.parallel else moved_start(max(firsts), *i.shift)
                if first is not None and first > self.known(i):
                    out.append(None)
                    continue
                day = day if day is None or self.m.measures[i.measure].on == "opening" else min(day, self.known(i))
            if day is not None and self.m.measures[i.measure].on == "opening":
                day -= dt.timedelta(days=1)
            out.append(None if day is not None and start is not None and day < start else v)
        return out
