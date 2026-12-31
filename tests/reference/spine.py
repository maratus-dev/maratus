"""The rows an answer adds (periods, steps of life, keys of an axis) and which cells the cohorts have lived (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
import itertools
import zoneinfo

from .calendars import clock_value, last_day, moved, moved_end, part_value, times_of, trunc
from .nodes import last_of, step_of
from .request_words import passes
from .vocabulary import CLOCKS, GRAINS, PARTS, PER_GRAIN, Inst, day_reached


class Spine:
    def filled(self) -> tuple | None:
        """The days whose periods fill adds rows for by a date key: `period`, up to `fill_to` when that is later."""
        p = self.period
        return p if p is None or self.fill_to is None or self.fill_to <= p[1] else (p[0], self.fill_to)

    def spine(self, keys: set[tuple], beyond: bool = False) -> set[tuple]:
        """Keys the answer adds: every period a day of `period` (of `cohort`, else `period`, for a cohort dimension) falls in,
        the calendar keys of one date together (month and week: the combinations a day makes, not every month with every
        week), every step of life found, crossed with the other keys found; a cell of a step only once its cohort has
        lived it (`beyond`: once its cohort has lived the first step, the cells a projection fills)."""
        axes: list[tuple[list[int], list[tuple]]] = []       # positions of `by` filled together, and the values they take
        dated: dict[bool, list[int]] = {}
        for p, d in enumerate(self.by):
            cohort = d.startswith("cohort_") and d[7:] in GRAINS
            if p in self.clocks():
                if self.period and self.period[0] <= self.as_of:
                    dated.setdefault(False, []).append(p)
                continue
            if d in PARTS and self.period and self.period[0] <= self.as_of:    # the values the days of `period` known by as_of have
                dated.setdefault(False, []).append(p)
            elif (self.filled() if d in GRAINS else (self.cohort or self.period) if cohort else None):
                dated.setdefault(cohort, []).append(p)
            elif d in self.steps:           # every step from the first up to the largest found
                top = max((k[p] for k in keys if k[p] is not None), default=-1)
                spec = self.steps[d]
                if beyond and top >= 0 and not isinstance(spec, tuple):     # a tail: its steps past the largest one found
                    top += self.tail
                axes.append(([p], [(n,) for n in (range(top + 1) if not isinstance(spec, tuple) else [a for a, _ in spec if a <= top])]))
        for cohort, ps in dated.items():    # the periods a day of the span is in: of each key of that date at once
            span = (self.cohort or self.period) if cohort else self.filled() if any(self.by[p] in GRAINS for p in ps) else self.period
            units = {self.by[p].removeprefix("cohort_") for p in ps if self.by[p] not in PARTS and p not in self.clocks()}
            if any(len({trunc(unit, span[0] + dt.timedelta(days=n)) for n in range((span[1] - span[0]).days + 1)}) > 10_000 for unit in units):
                continue                    # a key of more periods, however few of them a filter or as_of leaves: no key of that date is filled
            if not cohort and self.fill_to is not None:                # a forecast: every day its periods reach
                span = self.filled()
            elif not cohort and any(self.by[p] in PARTS or p in self.clocks() for p in ps):     # a part of the date: the days known by as_of
                span = (span[0], min(span[1], self.as_of))
            days = [span[0] + dt.timedelta(days=n) for n in range((span[1] - span[0]).days + 1)]
            if not cohort:                  # the days (hours) the filters on parts and periods of the date keep
                days = [day for day in days if all(passes(spec, part_value(f, day, None)) for f, spec in self.filters.items() if f in self.on_date() and f != "hour_of_day")]
            if not cohort and (fine := self.clocks(ps)):
                if (found := self.clock_spine(ps, days, min(CLOCKS[self.by[p]] for p in fine))) is not None:
                    axes.append((ps, found))
                continue
            hours = [h for h in range(24) if all(passes(spec, h) for f, spec in self.filters.items() if f == "hour_of_day")]

            def of(p: int, day: dt.date, hours: list[int] = hours) -> list:
                d = self.by[p]
                return hours if d == "hour_of_day" else [part_value(d, day, None)] if d in PARTS else [trunc(d.removeprefix("cohort_"), day)]
            found = sorted({combo for day in days for combo in itertools.product(*(of(p, day) for p in ps))})
            axes.append((ps, found))
        added = self.axis_spine(keys)       # `keys`: the declared values among them (with_declared)
        if not axes:
            return added
        rest = [p for p in range(len(self.by)) if not any(p in ps for ps, _ in axes)]
        combos = {tuple(k[p] for p in rest) for k in keys} if rest else {()}
        if rest and all(p in self.declared for p in rest):       # every other key is filled from the request alone: there without any data
            combos |= set(itertools.product(*(self.declared[p] for p in rest)))
        out = set()
        for combo in combos:
            for chosen in itertools.product(*(values for _, values in axes)):
                key: list = [None] * len(self.by)
                for p, v in zip(rest, combo):
                    key[p] = v
                for (ps, _), values in zip(axes, chosen):
                    for p, v in zip(ps, values):
                        key[p] = v
                if self.one_life(key) and self.cell_lived(tuple(key), beyond):
                    out.add(tuple(key))
        return out | added

    def one_life(self, key: list) -> bool:
        """Whether each two of the row's steps of life are the steps of one day: counted in days, a day of life both hold; by the calendar, a day of a life
        that starts in the row's cohort, where its period lies in one month (quarter) of the finer step, else on some day of a year."""
        steps = [(self.steps[d], key[p]) for p, d in enumerate(self.by) if d in self.steps]
        for (a, x), (b, y) in itertools.combinations(steps, 2):
            if isinstance(a, str) and isinstance(b, str):
                (short, m), (long, q) = sorted([(a, x), (b, y)], key=lambda s: ("month", "quarter", "year").index(s[0]))
                start = next((key[p] for p, d in enumerate(self.by) if d.startswith("cohort_") and d[7:] in GRAINS
                              and self.lies_in(d[7:], short)), None)
                born = [start] if start is not None else [dt.date(2026, n, 1) for n in range(1, 13)]
                if not any(step_of(long, moved(trunc(short, day), m, short), day) == q for day in born):
                    return False
            elif not isinstance(a, str) and not isinstance(b, str):
                held = [set(range(k * s, k * s + s)) if isinstance(s, int) else next(set(range(f, (max(f, 40_000) if e is None else e) + 1)) for f, e in s if f == k) for s, k in ((a, x), (b, y))]
                if not held[0] & held[1]:
                    return False
        return True

    def lies_in(self, grain: str, unit: str) -> bool:
        """Whether every period of `grain` lies in one period of `unit`."""
        if (grain, unit, "inside") not in self.says:
            days = (dt.date(2024, 1, 1) + dt.timedelta(days=n) for n in range(1500))
            self.says[grain, unit, "inside"] = all(trunc(unit, trunc(grain, day)) == trunc(unit, last_day(grain, trunc(grain, day))) for day in days)
        return self.says[grain, unit, "inside"]

    def declared_values(self, named: object) -> dict[int, list]:
        """Per position of `by` a dimension that a list in `fill` names: its declared values that some row passing the filters
        of the request may have, a condition on another dimension taken to hold."""
        def may(node: dict, d: str, v: object) -> bool:
            return (all(may(part, d, v) for part in node.get("and", [])) and ("or" not in node or any(may(part, d, v) for part in node["or"]))
                    and (d not in node or passes(node[d] if isinstance(node[d], dict) else {"in": node[d]}, v)))
        out = {}
        for p, d in enumerate(self.by):
            if isinstance(named, list) and d in named:
                kept = [v for v in dict.fromkeys(self.m.dimensions[d].values)
                        if (d not in self.filters or passes(self.filters[d], v)) and all(may(w, d, v) for w in self.request_trees)]
                if kept:
                    out[p] = kept
        return out

    def with_declared(self, keys: set[tuple]) -> set[tuple]:
        """The keys found and the declared values taken as found, one dimension after the other: each with every combination of the
        other keys; alone in `by`, there without any data."""
        out = set(keys)
        for p, values in self.declared.items():
            out |= {(*k[:p], v, *k[p + 1:]) for k in out for v in values}
        if len(self.declared) == len(self.by):
            out |= set(itertools.product(*(self.declared[p] for p in range(len(self.by)))))
        return out

    def clock_spine(self, ps: list[int], days: list[dt.date], size: int) -> list[tuple] | None:
        """The values the keys at `ps` take together at the times of these days, one of the clock among them: every period of
        `size` minutes a filter on hour_of_day keeps, but those the zone's clocks skip (rows at instants), and those after now
        when as_of is today; None for more than 10 000 (without these two cuts)."""
        keeps = lambda at: all(passes(spec, at.hour) for f, spec in self.filters.items() if f == "hour_of_day")
        if sum(keeps(at) for day in days for at in times_of(day, size, None)) > 10_000:
            return None
        now = dt.datetime.now(zoneinfo.ZoneInfo(self.m.timezone) if self.m.timezone else None).replace(tzinfo=None)

        def of(d: str, at: dt.datetime) -> object:
            return clock_value(d, at.date(), at) if d in CLOCKS and d not in self.m.dimensions else part_value(d, at.date(), at) if d in PARTS else trunc(d, at.date())
        times = [at for day in days for at in times_of(day, size, self.m.timezone if self.instants else None) if keeps(at)]
        return sorted({tuple(of(self.by[p], at) for p in ps) for at in times if self.as_of != now.date() or at <= now})

    def axis_spine(self, keys: set[tuple]) -> set[tuple]:
        """The keys the spine adds for each key of an axis in `by`: with the other keys of each row found, every value from
        the smallest to the largest found with them, and the values its filters bound it to on both sides (with every
        combination of the other keys found; alone, with none); only the values its filters keep."""
        out: set[tuple] = set()
        if sum(d in GRAINS or d in self.steps or d in self.m.axes or d in PARTS for d in self.by) + len(self.clocks()) > 1:    # next to another key of the row's time: not filled
            return out
        for p, d in enumerate(self.by):
            if d not in self.m.axes:
                continue
            specs = [spec for f, spec in self.filters.items() if f == d]
            groups: dict[tuple, list] = {}
            for k in keys:
                groups.setdefault(k[:p] + k[p + 1:], []).append(k[p])
            values = {o: set(range(min(f), max(f) + 1)) if (f := [v for v in vs if v is not None]) else set() for o, vs in groups.items()}
            listed = lambda spec: spec["in"] if isinstance(spec["in"], list) else [spec["in"]]
            lows = [x for spec in specs for x in (min(listed(spec)) if "in" in spec else None, (spec.get("between") or [None])[0],
                                                  spec["gt"] + 1 if "gt" in spec else None, spec.get("gte")) if x is not None]
            highs = [x for spec in specs for x in (max(listed(spec)) if "in" in spec else None, (spec.get("between") or [None, None])[1],
                                                   spec["lt"] - 1 if "lt" in spec else None, spec.get("lte")) if x is not None]
            if lows and highs and max(lows) <= min(highs) and min(highs) - max(lows) < 10_000:
                for o in (set(groups) if len(self.by) > 1 else {()}):
                    values.setdefault(o, set()).update(range(max(lows), min(highs) + 1))
            out |= {(*o[:p], v, *o[p:]) for o, vs in values.items() for v in vs if all(passes(spec, v) for spec in specs)}
        return out

    def cell_lived(self, key: tuple, first: bool = False, day: dt.date | None = None, dated: bool = False) -> bool:
        """Whether the cohort of a row has lived its step of life (with `first`, the first step) by as_of: the last day of
        its cohort period (of `period`, `cohort`, as_of) plus the step's last day of life is not after as_of.
        `dated`: for an instance whose plain calendar keys are read from the cohort date (a life window, the anchor fact)."""
        known = day or self.lived_by or self.as_of
        last = min([s[1] for s in (self.period, self.cohort) if s] + [known])
        for p, d in enumerate(self.by):
            if d.startswith("cohort_") and d[7:] in GRAINS and key[p] is not None:
                last = min(last, last_day(d[7:], key[p]))
            elif dated and d in GRAINS and key[p] is not None:
                last = min(last, last_day(d, key[p]))
        step = lambda d, k: (self.steps[d][0][0] if isinstance(self.steps[d], tuple) else 0) if first else k
        return all(last_of(self.steps[d], step(d, key[p]), last) <= known for p, d in enumerate(self.by) if d in self.steps)

    def lived(self, i: Inst, key: tuple, anchor_fact: bool, coh: dt.date | None = None) -> bool:
        """Whether the cohort of the row's cell has lived through the cell's step of life by as_of. A cohort key of the
        answer the instance leaves out (@total(cohort_month)) is of the cell too, read from the row's cohort date `coh`: the
        cohorts together are those that have lived the step, each judged on its own."""
        kept, shift = self.kept(i), self.later(("inst", i))
        end = lambda d: moved_end(d, *shift) if shift else d         # shifted forward: the later cohorts' own days
        last = min([*([end(self.span(i)[1])] if self.span(i) else []), *([self.cohort[1]] if self.cohort else []), self.known(i)])
        for d in self.left_cohorts(kept) if coh is not None else ():
            last = min(last, last_day(d[7:], trunc(d[7:], coh)))
        for p, j in enumerate(kept):
            d = self.by[j]
            if d.startswith("cohort_") and d[7:] in GRAINS:
                last = min(last, last_day(d[7:], key[p]))
            elif d in GRAINS and (i.life or anchor_fact):
                last = min(last, end(last_day(d, key[p])))
        return all(last_of(self.steps[self.by[j]], key[p], last) <= self.known(i) for p, j in enumerate(kept) if self.by[j] in self.steps)

    def group_lived(self, i: Inst, key: tuple) -> bool:
        """Whether the cohort a row's group is (a cohort key of a nested measure's `per`: the average cohort) has all lived
        the instance's life window by as_of: the last day of its cohort keys (of `period`, `cohort`, as_of) plus the
        window's days, minus one, is not after as_of. A cohort a part of which has is no group yet. True for any other row."""
        kept = self.kept(i)
        if not any(self.by[j] in self.mature for j in kept):
            return True
        shift, span = self.later(("inst", i)), None if i.window else self.span(i)
        end = lambda d: moved_end(d, *shift) if shift else d
        last = min([*([end(span[1])] if span else []), *([self.cohort[1]] if self.cohort else []), self.known(i)])
        for p, j in enumerate(kept):         # the keys read from the cohort date: a cohort key, a period of a life window
            grain = self.by[j].removeprefix("cohort_").removeprefix(PER_GRAIN)
            if grain in GRAINS and key[p] is not None:
                last = min(last, last_day(grain, key[p]) if self.by[j].startswith("cohort_") else end(last_day(grain, key[p])))
        return last + dt.timedelta(days=day_reached(i.life)) <= self.known(i)

    def left_cohorts(self, kept: list[int]) -> list[str]:
        """The cohort keys of the answer that a measure broken down by the keys at `kept` leaves out: of this answer's
        `by`, and of the answers around it."""
        return [*(d for j, d in enumerate(self.by) if j not in kept and d.startswith("cohort_") and d[7:] in GRAINS), *self.cells]
