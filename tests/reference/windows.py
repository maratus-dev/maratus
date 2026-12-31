"""Measures over a window around each answer row, and shifts by whole periods (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .calendars import last_day, moved, part_value, trunc, whole_units
from .nodes import deep
from .request_words import aggregate
from .trim_rules import cap_factors, outlier_set, trim_key
from .vocabulary import FIXED, GRAINS, PARTS, Inst, Refused, day_reached


class Windows:
    # --- the rows of the answer a window makes (SEMANTICS section 5): the keys it holds rows for
    def windowed_keys(self, node) -> set[tuple]:
        """The keys a measure with a window over dates (an instance, or a nested measure with a window on it or in its formula) has rows for,
        for the windows that end in each period of the calendar keys: those the days of `period` are in, else those from its first row up to as_of."""
        if (under := self.anchored(node)) is not None:       # its rows are those of its inner answer, under its own anchor
            return under[0].windowed_keys(under[1])
        cal = [j for j, d in enumerate(self.by) if d in GRAINS]
        parts = [j for j, d in enumerate(self.by) if d in PARTS and d != "hour_of_day"]
        days = self.end_days(node)
        ends = {tuple(trunc(self.by[j], day) for j in cal) for day in days}
        undated = {(None,) * len(cal)} if node[0] == "nest" and cal and not self.period else set()    # no window, but a measure of the formula without one
        if node[0] == "inst":
            if self.is_empty(node[1]):
                return set()
            keys = self.window_groups(node[1], (ends, cal))
            found = {k for k, (_, has) in zip(keys, self.windowed(node[1], keys, True), strict=True) if has}
        else:
            rows = [tuple(e[cal.index(j)] if j in cal else None for j in range(len(self.by))) for e in ends | undated]
            found = set(self.nest_values(node, rows))
        if cal and parts:          # by month and day_of_month: the 30 January in the window of February is no 30th of February
            real = {tuple(trunc(self.by[j], day) if j in cal else part_value(self.by[j], day, None) for j in [*cal, *parts]) for day in days}
            real |= {(None,) * len([*cal, *parts])} if undated else set()
            found = {k for k in found if tuple(k[j] for j in [*cal, *parts]) in real}
        return found

    def end_days(self, node) -> list[dt.date]:
        """The days a window of the measure may end on, whatever it holds."""
        if self.period and not self.lifted and not self.free:
            first, last = self.period[0], min(self.period[1], self.as_of)
        else:                      # a day before every row and every anchor under it, those a shift moves back too
            insts = deep(node) if node[0] == "nest" else [node[1]]
            dates = [d for f in self.data.m.facts for r in self.data.facts(f) for d in (r["date"], r["anchor"]) if d is not None and d <= self.as_of]
            shifts = {s for i in insts for s in (i.shift,) if s and s[0] > 0}
            first, last = min(dates, default=self.as_of), self.as_of
            for n, unit in shifts:
                first = moved(first, -n, unit) - dt.timedelta(days=31)
        return [first + dt.timedelta(days=n) for n in range((last - first).days + 1)]

    def in_whole(self, i: Inst, r: dict) -> bool:
        """For a measure shifted by whole periods (`parallel`): whether a moved row's own date is in the whole periods of
        the shift's unit that the days of the answer row it moves to (its periods of the calendar keys, of `period`, up
        to the last day known) move to: DAX's PARALLELPERIOD of the row's dates."""
        n, unit = i.shift
        if r["date"] is None:
            return self.span(i) is None
        period, s, e = self.span(i), None, self.known(i)
        for j in self.kept(i):
            if self.by[j] in GRAINS:
                g = self.by[j]
                s, e = max(filter(None, [s, trunc(g, r["date"])])), min(e, last_day(g, trunc(g, r["date"])))
        if period:
            s, e = max(filter(None, [s, period[0]])), min(e, period[1])
        if s is not None and e < s:
            return False
        lo = None if s is None else trunc(unit, moved(s, n, unit))
        return (lo is None or r["date0"] >= lo) and r["date0"] <= last_day(unit, trunc(unit, moved(e, n, unit)))

    def parallel_refused(self, i: Inst) -> None:
        """Whole periods are read by calendar keys made of whole periods of the shift's unit only, and not by a step of life."""
        if not i.parallel:
            return
        unit = i.shift[1]
        if self.life_keys(i) or any(k in GRAINS and not whole_units(unit, k) for k in self.by):      # every key of the request
            raise Refused("whole periods by a key that is not made of them, or by a step of life")

    def window_of(self, i: Inst, k: tuple) -> tuple[dt.date | None, dt.date, bool] | None:
        """The first (None: no limit) and the last day of the window of the answer row k, and whether they are the rows' own days, before a shift moves
        them; None as in_window()."""
        kept = self.kept(i)               # among the groups of a nested measure, the periods of the answer's rows only
        cal = [j for j in kept if self.by[j] in GRAINS and (self.frame is None or j in self.frame[1])]
        back = day_reached(i.life) if i.life else 0
        cap = min(self.span(i)[1], self.as_of) if self.span(i) else self.as_of
        cap = self.known_under(("inst", i), min(cap, self.as_of - dt.timedelta(days=back)), back)    # by its fact's last day of data too
        own = None
        if self.later(("inst", i)):
            own, cap = self.last_old(("inst", i), i.life, self.span(i))
        starts = [k[j] for j in cal]
        if any(s is not None and s > cap for s in starts) or (self.span(i) and self.period[0] > cap):
            return None
        if any(s is None for s in starts):                             # a row without a date has no window
            return dt.date.max, dt.date.min, False
        end = min([cap] + [last_day(self.by[j], k[j]) for j in cal])
        kind = i.window[0]
        if kind == "last":
            start = moved(end, -i.window[1], i.window[2]) + dt.timedelta(days=1)
            if i.window[2] not in FIXED:      # a window ending on a month end is whole months
                start = max(start, moved(end + dt.timedelta(days=1), -i.window[1], i.window[2]))
        else:
            start = trunc(i.window[1], end) if i.window[1] else None
        if i.shift and i.shift[1] not in FIXED and not self.state(i):   # the window of the day the shift reads, over the rows' own dates
            # (a state's rows are not moved: its days are read shifted, its rows dated by the day of the answer)
            n, unit = i.shift
            end = max(moved(end, n, unit), moved(end + dt.timedelta(days=1), n, unit) - dt.timedelta(days=1))
            end = min(end, own) if own else end          # shifted forward: not after the last day known
            if kind == "last":
                starts = [moved(end, -i.window[1], i.window[2]) + dt.timedelta(days=1)]
                if i.window[2] not in FIXED:
                    starts.append(moved(end + dt.timedelta(days=1), -i.window[1], i.window[2]))
                start = max(starts)
            else:
                start = trunc(i.window[1], end) if i.window[1] else None
            return start, end, True
        return start, end, False

    def in_window(self, i: Inst, k: tuple) -> list[tuple[dict, Any]] | None:
        """The instance's rows on the days of the window of the answer row k (its other keys equal): over a life window,
        rows whose cohort date is in it. None: the row starts after the last day read (the end of `period`, as_of, the
        last cohort day old enough for the life window), nothing is known there."""
        if (window := self.window_of(i, k)) is None:
            return None
        start, end, own = window
        if start is not None and start > end:         # the row without a date: no rows are looked up for it, or they would be kept by a day that is not the window's
            return []
        kept = self.kept(i)
        cal = [j for j in kept if self.by[j] in GRAINS and (self.frame is None or j in self.frame[1])]
        other = [p for p, j in enumerate(kept) if j not in cal]           # positions in the instance's own key
        if own:
            on = (lambda r: self.cohort_date(i, {"date": r["date0"], "anchor": r["anchor0"]})) if i.life else (lambda r: r["date0"])
        else:
            on = lambda r: self.cohort_date(i, r) if i.life else r["date"]
        mine = tuple(k[j] for j in kept if j not in cal)
        if self.state(i) and self.m.measures[i.measure].on == "closing":     # ranking a trim: a state read on one day is read on the
            start = end                                                   # window's last day, never added up over its days
        return [(r, v) for day, r, v in self.window_index(i, other, on).get(mine, []) if day <= end and (start is None or day >= start)]

    def window_index(self, i: Inst, other: list[int], on) -> dict[tuple, list[tuple[Any, dict, Any]]]:
        """The instance's rows with a date to read, by their other keys (positions `other` of the instance's key): (date
        read, row, value) in the order of rows(); once per answer, as `on` and `other` follow from the instance."""
        memo = getattr(self, "memo", None)
        if memo is not None and ("window", i) in memo:
            return memo[("window", i)]
        index: dict[tuple, list[tuple[Any, dict, Any]]] = {}
        for key, r, v in self.rows(i):
            if (day := on(r)) is not None:
                index.setdefault(tuple(key[p] for p in other), []).append((day, r, v))
        if memo is not None:
            memo[("window", i)] = index
        return index

    def windowed(self, i: Inst, keys: list[tuple], rows: bool = False) -> list[Any]:
        """Per answer row: the instance's rows on the days of its window, the days up to the row's last day; with a trim,
        without the outliers of that window (ranked on the ranking measure's rows in the same window). `rows`: each
        value with whether the window has rows (once its outliers are out)."""
        x = self.m.measures[i.measure]
        outer = i.per[1] if i.per else x.agg
        zero = 0 if outer in ("sum", "count", "count_distinct", "covered time") else None
        agg = x.agg
        out, has = [], []
        for k in keys:
            sel = self.in_window(i, k)
            has.append(bool(sel))
            if sel is None:
                out.append(None)          # a row that starts after the period or as_of: nothing is known there, not 0
                continue
            if i.trim and sel:
                mod = self.m.modifiers[i.trim[0]]
                scores = self.window_scores(i, k)     # without the steps of life, as without a window: a whale is out of every step of its life
                if mod.kind == "cap":     # every entity stays; one above the threshold is scaled down to it
                    f = cap_factors(mod, *scores)
                    sel = [(r, None if v is None else v * f.get(trim_key(mod, r), 1)) for r, v in sel]
                    agg = "sum"
                else:
                    drop = outlier_set(mod, *scores)
                    sel = [(r, v) for r, v in sel if (mod.unranked == "keep" and trim_key(mod, r) is None) or (trim_key(mod, r) is not None and trim_key(mod, r) not in drop)]
                    has[-1] = bool(sel)
            if not sel:
                out.append(zero)
            elif i.per:
                groups: dict[Any, list] = {}
                for r, v in sel:
                    p = r["entity"] if i.per[2] == "entity" else r["dims"].get(i.per[2])
                    if p is not None:
                        groups.setdefault(p, []).append(v)
                out.append(aggregate(outer, [aggregate(agg, vs, empty=None) for vs in groups.values()]) if groups else zero)
                has[-1] = bool(groups)          # rows without a value of `per` are in no group: a window that holds only such has no row
            else:
                value = aggregate(agg, [v for _, v in sel])
                out.append(0 if value is None and agg != x.agg else value)     # a capped count is never empty
        return list(zip(out, has)) if rows else out
