"""The rows an instance counts: its keys, conditions, entity conditions and bridges, and the values read from them
(SEMANTICS section 4)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from maratus.model import Fact, Measure

from .calculator import calc
from .calendars import as_date, axis_value, clock_value, moved, part_value, trunc
from .moments import own_columns
from .nodes import step_of
from .request_words import every_calls, passes, tree_dims, tree_holds, tree_without
from .vocabulary import CLOCKS, LIFECYCLE, ON_DATE, PARTS, PER_GRAIN, PER_OWN, PLACEHOLDER, STAGE, STATES, Inst, day_reached


class InstanceRows:
    # the breakdown and the filters an instance keeps
    def kept(self, i: Inst) -> list[int]:
        fact, ent = self.m.facts[self.m.measures[i.measure].fact], self.m.entity
        # the anchor fact of the instance's own anchor: under anchor(signup) the table dated by the first order is an ordinary fact
        anchor_fact = bool(ent and fact.date and fact.table == ent.table and fact.date == (self.moved_anchor(i.anchor) or (ent.anchor if self.each is None else None)))
        return [j for j, d in enumerate(self.by) if not i.every and (i.whole is None or d not in i.whole) and (i.keep is None or d in i.keep)
                and not (anchor_fact and d in self.steps)]          # cohort size repeats in every step of life

    def on_date(self) -> tuple[str, ...]:
        """The names of filters read on a row's date: parts of it and calendar keys (a dimension of that name is itself)."""
        return tuple(d for d in ON_DATE if d not in self.m.dimensions)

    def own_filters(self, i: Inst) -> dict:
        return {d: spec for d, spec in self.filters.items() if d not in i.ignore}

    def own_trees(self, ignore) -> list:
        return [w for c in self.request_trees if (w := tree_without(c, ignore)) is not None]

    def makes_rows(self, i: Inst) -> bool:
        return (len(self.kept(i)) == len(self.by) and len(self.own_filters(i)) == len(self.filters) and self.own_trees(i.ignore) == self.request_trees
                and (self.frame is not None or ((self.lifted or self.span(i) == self.period) and not (i.window and (self.merges or self.windowless)))))      # beside a window, one that lifts `period` too

    def span(self, i: Inst) -> tuple | None:
        """`period` as it cuts the instance: none with @ignore(period)."""
        return None if "period" in i.ignore else self.period

    def project(self, i: Inst, key: tuple) -> tuple:
        return tuple(key[j] for j in self.kept(i))

    # one instance: is it empty, and its rows grouped by key
    def role(self, i: Inst) -> str:
        x = self.m.measures[i.measure]
        return "entity" if self.m.facts[x.fact].entity and x.life else "event"

    def needed(self, i: Inst) -> list[str]:
        x = self.m.measures[i.measure]
        out = [self.by[j] for j in self.kept(i) if self.by[j] in self.m.dimensions]
        out += [d for d in self.own_filters(i) if d not in self.m.axes and d not in self.on_date() and d not in LIFECYCLE] + PLACEHOLDER.findall(x.where or "")
        out += [d for d in PLACEHOLDER.findall(x.expr or "") if d != "day"]      # {day}: the day a state is read on, no dimension
        out += [d for w in self.own_trees(i.ignore) for d in tree_dims(w)]
        for f in i.filters:
            mod = self.m.modifiers[f]
            out += [d for d, _ in mod.filters] + PLACEHOLDER.findall(mod.where or "")
        if i.per and i.per[2] != "entity":
            out.append(i.per[2])
        if x.merge_overlaps and x.merge_overlaps != "entity":
            out.append(x.merge_overlaps)
        if x.funnel:
            fn = self.m.funnels[x.funnel[0]]
            out += [d for c in [*(c for _, c in fn.steps), *(x.where for x in fn.exclude)] for d in PLACEHOLDER.findall(c)] + ([] if fn.per == "entity" else [fn.per])
        return [d for d in out if d != "as_of"]        # {as_of}: the request's day, no dimension

    def life_keys(self, i: Inst) -> list[int]:
        return [j for j in self.kept(i) if self.by[j] in self.steps]

    def is_empty(self, i: Inst) -> bool:
        """Empty in every row: no link to a key or a dimension it reads. (One a sample cannot estimate is empty in the
        answer too, but makes its rows of the sample: scaled() empties its values.)"""
        return self._is_empty(i)

    def _is_empty(self, i: Inst) -> bool:
        fact = self.m.facts[self.m.measures[i.measure].fact]
        no_life = self.role(i) == "event" or self.m.measures[i.measure].funnel
        if no_life and (self.life_keys(i) or any(self.by[j] in STAGE or self.by[j] in LIFECYCLE for j in self.kept(i))):   # no day of life
            return True
        if not fact.entity and any(self.by[j] == "__entity" for j in self.kept(i)):
            return True
        if self.on_no_day(i, fact, self.kept(i), not no_life):
            return True
        if not fact.date and (self.span(i) or self.cohort or any(self.by[j] not in self.m.dimensions and self.by[j] != "__entity" for j in self.kept(i))
                              or any(d in self.m.axes or d in self.on_date() for d in self.own_filters(i))):    # its rows are on no day
            return True
        if (not fact.entity or self.m.measures[i.measure].funnel) and (any(self.by[j] in self.m.axes for j in self.kept(i))
                                                                       or any(d in self.m.axes for d in self.own_filters(i))):   # on no axis
            return True
        if any((not self.m.reachable(fact, x)) if (x := self.m.dimensions[d]).state or x.take or x.over or x.of_facts else self.m.route(fact, x.table) is None
               for d in self.needed(i)):
            return True
        return bool(i.trim and self._is_empty(i.trim[1]))

    def cohort_date(self, i: Inst, row: dict, stage: bool = False) -> dt.date | None:
        if self.role(i) == "event":
            return row["date"]
        a = row["anchor"]
        if i.life and i.life[2:] and not stage:  # in hours: the row's time decides, which may lie on another day than its date
            return a if row["date"] is not None else None
        if "read" in row and not stage:          # a shifted state's row: in a cohort as on the day it reads (moved)
            return a if a is not None and row["read"] is not None and row["read"] >= a else None
        # in a life window that reaches before the anchor day (life(-28, -1)), a row of its days before the anchor has it too
        first = i.life[0] if i.life and i.life[0] < 0 else 0
        if row.get("opening") and not stage:     # the opening of a row is the close of its eve: in a cohort when the eve is not
            first = 1                            # before the anchor (the row is dated by its first day; a stage is that day's)
        if not stage and "date0" in row and (i.life or self.life_keys(i)):      # shifted: its days of life are those of its own dates
            return a if a is not None and row["date0"] is not None and (row["date0"] - row["anchor0"]).days >= first else None
        return a if a is not None and row["date"] is not None and (row["date"] - a).days >= first else None

    def own_cohort(self, i: Inst, row: dict) -> dt.date | None:
        """The cohort date of a row as it is, before a shift moved it: a shift moves the dates a row is read by, not the
        cohort it is in (DAX's DATEADD moves the date filter only), so a cohort_ key and `cohort` read this."""
        if "anchor0" not in row:
            return self.cohort_date(i, row)
        return self.cohort_date(i, {**row, "date": row["date0"], "anchor": row["anchor0"]})

    def key(self, i: Inst, row: dict) -> tuple:
        return self.keyer(i)(row)

    def keyer(self, i: Inst) -> Callable[[dict], tuple]:
        """The key of a row in the keys of `by` the instance keeps."""
        reads = [self.reader(i, self.by[j]) for j in self.kept(i)]
        return lambda row: tuple([read(row) for read in reads])

    def reader(self, i: Inst, d: str) -> Callable[[dict], Any]:
        """How a key of `by` reads its value of a row."""
        if d == "__entity":
            return lambda row: row["entity"]
        if d in self.m.dimensions:
            return lambda row: row["dims"][d]
        if d in self.steps:
            step = self.steps[d]
            # shifted: the day of life of the row's own dates
            return lambda row: step_of(step, row.get("date0", row["date"]), row.get("anchor0", row["anchor"]))
        if d in self.m.axes:
            return lambda row: axis_value(self.m.axes[d], row)
        if d in PARTS:                                   # of the date a calendar key reads: the cohort date over a life window
            return lambda row: part_value(d, self.cohort_date(i, row) if i.life else row["date"], row["time"])
        if d in CLOCKS:                                  # the day a calendar key reads, at the hour of the row's time
            return lambda row: clock_value(d, row["date"], row["time"])
        if d in STAGE:
            return lambda row: self.stage_of(i, STAGE[d], row)
        if d in LIFECYCLE:
            return lambda row: self.lifecycle_of(i, LIFECYCLE[d], row)
        if d.startswith("cohort_"):
            return lambda row: trunc(d[7:], self.own_cohort(i, row))
        if d.startswith(PER_OWN):                        # ... of its date before the shift
            return lambda row: trunc(d.removeprefix(PER_OWN), self.own_cohort(i, row) if i.life else row.get("date0", row["date"]))
        grain = d.removeprefix(PER_GRAIN)                # a period; PER_GRAIN: the period a nested measure with a window groups by
        return lambda row: trunc(grain, self.cohort_date(i, row) if i.life else row["date"])

    def parts_refused(self, i: Inst) -> bool:
        """A state by (or with a filter on) a part of a date; the hour of the day of a life window or of a row's end: not built."""
        parts = {self.by[j] for j in self.kept(i) if self.by[j] in PARTS} | {d for d in self.own_filters(i) if d in self.on_date()}
        on = self.m.measures[i.measure].on
        return bool(parts) and (self.state(i) or "hour_of_day" in parts and (bool(i.life) or on == "ended"))

    def clocks(self, kept: list[int] | None = None) -> list[int]:
        """The keys of the clock (hour, minute) in `by`, or of those at `kept`: a dimension of the model of that name is none."""
        return [j for j in (range(len(self.by)) if kept is None else kept) if self.by[j] in CLOCKS and self.by[j] not in self.m.dimensions]

    def clock_refused(self, i: Inst) -> bool:
        """By a key of the clock: a state, the rows that end, a life window, a window over dates (they are read on days); and in
        a request with one, the whole periods of `parallel`."""
        read = self.state(i) or self.m.measures[i.measure].on == "ended" or bool(i.life) or bool(i.window)
        return bool(self.clocks(self.kept(i))) and read or bool(i.parallel) and bool(self.clocks())

    def lifecycle_refused(self, i: Inst) -> bool:
        """A fact of intervals by a lifecycle (a key of `by` or a filter): not built."""
        if i.trim and not self.is_empty(i) and self.lifecycle_refused(i.trim[1]):     # outliers ranked by a state in each lifecycle row
            return True
        keyed = any(self.by[j] in LIFECYCLE for j in self.kept(i)) or any(d in LIFECYCLE for d in self.own_filters(i))
        return self.m.facts[self.m.measures[i.measure].fact].interval and keyed and not self.is_empty(i)

    def where(self, fact: str, cond: str) -> list[bool]:
        """A condition with {dimension} placeholders (and the fact's own columns) over every row of the fact."""
        k = ("where", fact, cond, self.as_of, None if self.plain else self.periods())
        if k not in self.data.cache:
            self.data.cache[k] = self._where(fact, cond)
        return self.data.cache[k]

    def _where(self, fact: str, cond: str, rows: list[dict] | None = None) -> list[bool]:
        rows = self.facts(fact) if rows is None else rows
        cond = cond.replace("{as_of}", f"DATE '{self.known(fact).isoformat()}'")      # the request's day, or the fact's last day of data
        cond, calls = every_calls(cond)
        dims = list(dict.fromkeys(PLACEHOLDER.findall(" ".join([cond, *calls]))))
        names = [f"__p{j}" for j in range(len(dims))]
        fill = lambda text: PLACEHOLDER.sub(lambda mm: names[dims.index(mm[1])], text)
        raw = {r["__rid"]: r for r in self.data.table(self.m.facts[fact].table)}
        raw.update({r["__rid"]: r["__cols"] for r in rows if "__cols" in r})      # the dormant rows: their own columns
        cols = own_columns(raw[rows[0]["__rid"]]) if rows else []
        data = [(*(raw[r["__rid"]][c] for c in cols), *(r["dims"].get(d) for d in dims)) for r in rows]
        # `every(c)`: true for a row when c is true with each of the values it reaches (the rows here that are one row read)
        one = [(r["__rid"], r.get("__day"), r.get("date"), r.get("event")) for r in rows]
        whole = []
        for inner in calls:
            ok: dict = {}
            for k, v in zip(one, calc(self.con, fill(inner), [*cols, *names], data), strict=True):
                ok[k] = ok.get(k, True) and v is True
            whole.append([ok[k] for k in one])
        extra = [f"__every{n}" for n in range(len(calls))]
        data = [(*d, *(w[j] for w in whole)) for j, d in enumerate(data)]
        return [v is True for v in calc(self.con, fill(cond), [*cols, *names, *extra], data)]

    def rows(self, i: Inst) -> list[tuple[tuple, dict, Any]]:
        """(key, row, value) for every row the instance counts, before trimming; once per answer (`memo` is new for each)."""
        memo = getattr(self, "memo", None)
        if memo is None:
            return self.sampled(i, self._rows(i))
        if ("rows", i) not in memo:
            memo[("rows", i)] = self.sampled(i, self._rows(i))
        return memo[("rows", i)]

    def _rows(self, i: Inst) -> list[tuple[tuple, dict, Any]]:
        self.parallel_refused(i)
        x, fact = self.m.measures[i.measure], self.m.facts[self.m.measures[i.measure].fact]
        frows, period = self.around(self.facts(fact.name)), self.span(i)
        asof = self.known(i)             # the last day known of the fact: as_of, or its own last day of data
        if fact.ahead:                   # rows known before their day: cut by no as_of (SEMANTICS section 2)
            asof = dt.date.max
            self.ahead_refused(i)
        if fact.versions is not None:
            frows = self.of_version(i, fact, frows)
        if fact.stored_totals or fact.needs_one:
            frows = self.of_kind(i, fact, frows)
        cohort_by = any(self.by[j].startswith("cohort_") for j in self.kept(i) if self.by[j] not in self.m.dimensions)
        if x.on == "started" and self.role(i) == "entity" and (self.cohort or cohort_by) and not i.life and not self.life_keys(i):
            frows = [*frows, *self.arrivals(fact, frows)]     # starts by a cohort: the rows held when the anchor day comes too
        bridged = self.bridged(i)
        if bridged:          # a row once per combination of the rows met through the bridges, deduplicated below
            frows = [{**r, "dims": {**r["dims"], **v}} for r in frows for v in self.data.variants(fact, r, bridged)]
        if x.expr is not None and PLACEHOLDER.search(x.expr):     # read through dimensions: once the rows are read (below)
            values = [None] * len(frows)
        elif x.expr is not None:
            col = self.data.column(fact.table, fact.table, x.expr)
            values = [col[r["__rid"]] for r in frows]
        else:
            values = [1] * len(frows)
        if vrows := self.dormant_rows(i, fact):       # the rows of the dormant entities (dormant_entities): a row of a dormant entity
            if bridged:                                # counts once per combination of its values of the bridged dimensions
                vrows = [{**r, "dims": {**r["dims"], **v}} for r in vrows for v in self.data.variants(fact, r, bridged)]
            if x.expr is not None and not PLACEHOLDER.search(x.expr):
                cols_v = list(vrows[0]["__cols"])
                vvalues = calc(self.con, x.expr, cols_v, [tuple(r["__cols"].get(c) for c in cols_v) for r in vrows])
            else:
                vvalues = [None if x.expr is not None else 1] * len(vrows)
            frows, values = [*frows, *vrows], [*values, *vvalues]
        reached: dict[Any, dict[str, set]] = {}      # row -> every value it reaches, per dimension behind a bridge (for `every`)
        for r in frows if bridged else ():
            for d in bridged:
                reached.setdefault(r["__rid"], {}).setdefault(d, set()).add(r["dims"].get(d))
        specs = [(d, spec) for d, spec in self.own_filters(i).items() if d not in self.on_date()]
        on_parts = [(d, spec) for d, spec in self.own_filters(i).items() if d in self.on_date()]     # read on the date a key reads (moved, a cohort's)
        conds = [x.where] if x.where else []
        for f in sorted(i.filters):
            mod = self.m.modifiers[f]
            specs += [(d, a.spec() if isinstance(a.spec(), dict) else {"in": a.spec()}) for d, a in mod.filters]
            if mod.where:
                conds.append(mod.where)
        keep = [True] * len(frows)
        interval = x.on in (*STATES, "ended")      # its conditions read a dimension of a state on the day read: once the rows are read
        own = [r["__rid"] for r in self.facts(fact.name)]
        for c in conds if not interval else ():
            if bridged:
                oks = self._where(fact.name, c, frows)
            else:        # by the row's id: an arrival is its row once more, with the row's own labels
                hit = dict(zip(own, self.where(fact.name, c), strict=True))
                virt = [r for r in frows if "__cols" in r]
                vhit = dict(zip((r["__rid"] for r in virt), self._where(fact.name, c, virt))) if virt else {}
                oks = [hit[r["__rid"]] if "__cols" not in r else vhit[r["__rid"]] for r in frows]
            keep = [k and ok for k, ok in zip(keep, oks, strict=True)]
        alls = [(d, spec) for d, spec in specs if spec.get("every") and d in bridged]
        if alls:             # `every` through a bridge: each of the row's values passes, all the rows met there at once
            bad = {r["__rid"] for r in frows if not all(passes(spec, r["dims"].get(d)) for d, spec in alls)}
            keep = [k and r["__rid"] not in bad for k, r in zip(keep, frows)]
            specs = [(d, spec) for d, spec in specs if (d, spec) not in alls]
        anchor_fact = bool(self.m.entity and fact.date and fact.table == self.m.entity.table and fact.date == self.m.entity.anchor and not fact.interval and self.each is None)
        if interval:                       # an interval's rows: on the days of each piece of the answer, or on the day it ends
            frows, values, keep = self.read(i, frows, values, keep, self.role(i) == "entity" and bool(self.cohort or cohort_by))
            for c in conds:
                keep = [k and ok for k, ok in zip(keep, self._where(fact.name, c, frows))]
        if x.expr is not None and PLACEHOLDER.search(x.expr):
            # the value of each row with its dimensions: a state's as read on the day read (`closing`, `opening`); times its days
            values = [None if v is None else (r["__day"], v) if "__day" in r else v * w     # a distinct count a day: (day, value)
                      for v, w, r in zip(self.through(fact.name, x.expr, frows), self.weights(frows, x), frows)]
        # filters of dimensions after the reading: a dimension of a state is read on the day a state is read
        wheres = self.own_trees(i.ignore)
        def value(d: str, r: dict) -> Any:      # a key of an axis: where the row lies; a lifecycle key: who was active when
            return axis_value(self.m.axes[d], r) if d in self.m.axes else self.lifecycle_of(i, LIFECYCLE[d], r) if d in LIFECYCLE else r["dims"].get(d)
        keep = [k and all(passes(spec, value(d, r)) for d, spec in specs) and all(tree_holds(w, r["dims"], reached.get(r["__rid"])) for w in wheres)
                for k, r in zip(keep, frows)]
        out = []
        state, by_entity, forward, steps_at = self.state(i), self.role(i) == "entity", self.later(("inst", i)), self.life_keys(i)
        steps = [self.steps[self.by[j]] for j in steps_at]
        at_steps = [p for p, j in enumerate(self.kept(i)) if self.by[j] in self.steps]
        key_of, lived, group_lived = self.keyer(i), {}, {}
        # shifted back, a closed window of days of a cohort old enough on the moved dates: lived through, whatever day its last ones move to
        whole_life = by_entity and i.shift and i.shift[0] < 0 and i.life and i.life[1] is not None and not i.life[2:]
        inside = lambda s, d: d is not None and s[0] <= d <= s[1]
        for r, v, k in zip(frows, values, keep):
            if not k:
                continue
            if i.shift and not state:    # last month's row (n = -1) is counted as if it happened this month
                r = {**r, "date": moved(r["date"], -i.shift[0], i.shift[1]), "anchor": moved(r["anchor"], -i.shift[0], i.shift[1]), "date0": r["date"],
                     "anchor0": r["anchor"]}
            if i.parallel and not state:
                if not self.in_whole(i, r):
                    continue                 # outside the whole periods the row's days move to
            elif not state and r["date"] is not None and r["date"] > asof and not whole_life:
                continue                     # counted on a day after as_of (moved there by a shift; a refund, an end not yet known)
            if i.shift and i.shift[0] > 0 and not state and r.get("date0") is not None and r["date0"] > asof:
                continue                     # moved back from a day after as_of (an end, an arrival: not cut by their start)
            coh = self.cohort_date(i, r)
            own = self.own_cohort(i, r) if "anchor0" in r else coh       # the cohort date read, the row's own (a shift moves the first)
            if "anchor0" in r and by_entity and cohort_by and not self.cohort and own is None:
                continue                     # a shifted row in no cohort of its own
            if i.life:
                first, last, *hours = i.life
                if coh is None or (period and not i.window and not inside(period, coh)) or (self.cohort and not inside(self.cohort, own)):
                    continue                 # a window over cohort days reaches back before the period
                read = own if forward else coh       # shifted forward: by the cohort's own days
                if read is None or read > asof - dt.timedelta(days=day_reached((first, last))):     # an open window: the cohort lived its first day
                    continue
                if hours and not anchor_fact:         # hour h: from h hours after the anchor's moment up to h + 1 hours after it
                    at = lambda v: v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time())
                    now, born = r["time"], r["born"]
                    if (clock := r.get("clock")) is not None and clock["lived"]:      # elapsed time: both in UTC (section 15)
                        now, born = clock["time"], clock["born"]
                    if now is None or born is None:
                        continue             # a row without a date, or without the moment its life starts, is in no hour
                    if "event" in r:                  # an event is old enough by the day of its own time too, not by its date alone
                        day = as_date(r["born"])
                        day = day if forward or not i.shift else moved(day, -i.shift[0], i.shift[1])
                        if day > asof - dt.timedelta(days=day_reached((first, last))):
                            continue
                    apart = at(now) - at(born)
                    if not dt.timedelta(hours=hours[0][0]) <= apart < dt.timedelta(hours=hours[0][1] + 1):
                        continue
                    if steps_at and by_entity and r.get("date0", r["date"]) < r.get("anchor0", r["anchor"]):
                        continue             # a step of life is one of dates, and the days before the anchor lie in none
                elif by_entity and not anchor_fact:
                    day = (r.get("date0", r["date"]) - r.get("anchor0", r["anchor"])).days
                    if day < first or (last is not None and day > last) or (last is None and r["date"] > asof):
                        continue
            elif steps_at:          # about cohorts: the period picks cohort days
                if coh is None or coh > asof or (period and not inside(period, coh)) or (self.cohort and not inside(self.cohort, own)):
                    continue
            else:
                if period and not i.window and not x.funnel and not i.parallel:     # a window reaches back before the period
                    if r.get("dormant"):            # a dormant row is dated on the first day of its period: a period that cuts that period keeps it
                        if not trunc(r["dormant"], period[0]) <= r["date"] <= period[1]:
                            continue
                    elif not inside(period, r["date"]):
                        continue
                if self.cohort and not inside(self.cohort, own):
                    continue
                if not self.cohort and by_entity and cohort_by and own is None:
                    continue
            if any(not passes(spec, part_value(d, coh if i.life else r["date"], r["time"])) for d, spec in on_parts):
                continue
            if i.cut:                        # @before, @after: the days `period` cuts (cohort days for cohorts)
                day = coh if i.life or steps_at else r["date"]
                if day is None or (i.cut[0] and day < i.cut[0]) or (i.cut[1] and day > i.cut[1]):
                    continue
            key = key_of(r)
            if steps_at and any(key[p] is None for p in at_steps):
                continue                     # a day of life in no bracket
            if any(isinstance(sp, tuple) and sp[-1][1] is None for sp in steps) and r["date"] > asof:
                continue                     # an open bracket (30+): the rows up to as_of
            if steps_at:                     # one answer per cell and cohort date, not per row
                if (key, own) not in lived:
                    lived[key, own] = self.lived(i, key, anchor_fact, own)
                if not lived[key, own]:
                    continue
            if i.life:
                if key not in group_lived:
                    group_lived[key] = self.group_lived(i, key)
                if not group_lived[key]:
                    continue
            out.append((key, r, v))
        if bridged:          # one row per row of the fact and values it is grouped by (the bridges' rows are not counted)
            # a row once per value it is broken down by, and per value counted (a distinct count of a dimension behind a bridge)
            counted = PLACEHOLDER.findall(x.expr or "")
            grouped = [d for d in bridged if d in [self.by[j] for j in self.kept(i)] or (i.per and d == i.per[2]) or d in counted]
            seen, once = set(), []
            for key, r, v in out:   # a state's row read on a day, a day of it, a part of its days under one value of a state; a row around each event
                read = (r["date"], r.get("__day"), r.get("__w"), r.get("event"), tuple(sorted((d, x) for d, x in r["dims"].items() if d not in bridged)))
                k = (r["__rid"], key, tuple(r["dims"].get(d) for d in grouped), read)
                if k not in seen:
                    seen.add(k)
                    once.append((key, r, v))
            out = once
        if x.on == "touching":    # a row held on any of the days counts once in a group, however many of its values it had there
            first: dict[tuple, tuple] = {}
            for key, r, v in out:
                grouped = [d for d in [i.per and i.per[2], i.trim and self.m.modifiers[i.trim[0]].per, *PLACEHOLDER.findall(x.expr or "")]
                           if d in self.m.dimensions]
                first.setdefault((r["__rid"], r["date"], key, tuple(r["dims"].get(d) for d in grouped)), (key, r, v))
            out = list(first.values())
        return out

    def entity_own(self, fact: Fact, d: str) -> bool:
        """The dimension is the entity's own: on the entity table or reached through it (not a row's own)."""
        ent, x = self.m.entity, self.m.dimensions[d]
        route = self.m.route(fact, x.table)
        if ent is None or not fact.entity or x.measure or x.state or x.take or x.over or route is None:
            return False
        return fact.table == ent.table or any(h.to == ent.table for h in route)

    def entity_kept(self, i: Inst) -> set | None:
        """The entities the instance's conditions on the entity's own dimensions keep (None: it has no such condition),
        read on the entity's row of the fact on the entity table (through bridges: one of the rows met passes)."""
        import sqlglot
        x = self.m.measures[i.measure]
        fact = self.m.facts[x.fact]
        specs, conds = [], []
        for f in sorted(i.filters):
            mod = self.m.modifiers[f]
            specs += [(d, a.spec() if isinstance(a.spec(), dict) else {"in": a.spec()}) for d, a in mod.filters if self.entity_own(fact, d)]
            conds += [mod.where] if mod.where else []
        day = f"DATE '{self.known(i).isoformat()}'"          # {as_of}: the request's day, or the fact's last day of data
        conds = [c for c in (c.replace("{as_of}", day) for c in ([x.where] if x.where else []) + conds)
                 if (ds := PLACEHOLDER.findall(c)) and all(self.entity_own(fact, d) for d in ds)
                 and not [c2 for c2 in sqlglot.parse_one(PLACEHOLDER.sub(lambda mm: "__p_" + mm[1], c)).find_all(sqlglot.exp.Column)
                          if not c2.name.startswith("__p_")]]
        if not specs and not conds:
            return None
        dims = list(dict.fromkeys([d for d, _ in specs] + [d for c in conds for d in PLACEHOLDER.findall(c)]))
        bridged = [d for d in dims if self.m.many(fact, self.m.dimensions[d])]
        cand = self.entity_values_of(fact, dims)
        alls = [(d, spec) for d, spec in specs if spec.get("every") and d in bridged]
        specs = [(d, spec) for d, spec in specs if (d, spec) not in alls]
        bad = {e for e, vals in cand if not all(passes(spec, vals.get(d)) for d, spec in alls)}     # `every`: each value passes
        ok = [e not in bad and all(passes(spec, vals.get(d)) for d, spec in specs) for e, vals in cand]
        for c in conds:
            c, calls = every_calls(c)
            ds = list(dict.fromkeys(PLACEHOLDER.findall(" ".join([c, *calls]))))
            names = [f"__p{j}" for j in range(len(ds))]
            fill = lambda text, ds=ds, names=names: PLACEHOLDER.sub(lambda mm: names[ds.index(mm[1])], text)
            data = [tuple(vals.get(d) for d in ds) for _, vals in cand]
            whole = []
            for inner in calls:           # `every(c)`: c true with each of the values the entity's row reaches
                met: dict = {}
                for (e, _), v in zip(cand, calc(self.con, fill(inner), names, data), strict=True):
                    met[e] = met.get(e, True) and v is True
                whole.append([met[e] for e, _ in cand])
            extra = [f"__every{n}" for n in range(len(calls))]
            got = calc(self.con, fill(c), [*names, *extra], [(*row, *(w[j] for w in whole)) for j, row in enumerate(data)])
            ok = [a and b is True for a, b in zip(ok, got)]
        return {e for (e, _), k in zip(cand, ok) if k and e is not None}

    def entity_values_of(self, fact: Fact, dims: list[str]) -> list[tuple[Any, dict]]:
        """(entity, the values of its own dimensions): for every row of the entity table, one per combination of the rows met
        on the way there (the fact's route from the entity's row on), so through a bridge once per value."""
        m, ent = self.m, self.m.entity
        ways = {}
        for d in dims:
            route = m.route(fact, m.dimensions[d].table)
            start = next((n + 1 for n, h in enumerate(route) if h.to == ent.table), 0)      # on the entity table: from its own row
            ways[d] = route[start:]
        hops = list(dict.fromkeys(h for way in ways.values() for h in way))
        cols = {d: self.data.own_values(m.dimensions[d]) for d in dims}
        out = []
        for key, erow in self.data.by_key(ent.table).items():
            combos = [{ent.table: erow}]
            for h in hops:
                combos = [{**c, h.to: t} for c in combos for t in self.data.follow(c.get(h.frm), h)]
            out += [(key, {d: None if (t := c.get(m.dimensions[d].table)) is None else cols[d].get(t["__rid"]) for d in dims}) for c in combos]
        return out

    def merged_rows(self, i: Inst, rows: list[tuple[tuple, dict, Any]]) -> list[tuple[tuple, dict, Any]]:
        """The rows of the small groups in the row of their other keys, a row in several small groups once there: met through a bridge, or held on any
        of its days in several values of a state; under a cap with the largest of its factors in those groups."""
        small, merged = self.merging
        out = [(tuple(None if j in merged else v for j, v in enumerate(k)), r, v) for k, r, v in rows if k in small]
        bridged = self.bridged(i)
        any_day = self.m.measures[i.measure].on == "touching"
        if not any_day and not {self.by[j] for j in merged} & set(bridged):
            return out
        apart = [d for d in bridged if (i.per and d == i.per[2]) or d in PLACEHOLDER.findall(self.m.measures[i.measure].expr or "")]
        once: dict[tuple, tuple] = {}
        for k, r, v in out:
            own = tuple(sorted((d, x) for d, x in r["dims"].items() if d not in bridged))       # a state's row may be read in parts of its days
            days = () if any_day else (r.get("__day"), r.get("__w"), own)
            read = (r["__rid"], k, r["date"], days, r.get("event"), tuple(r["dims"].get(d) for d in apart))
            held = once.get(read)
            if held is None or (v is not None and abs(v) > abs(held[2])):
                once[read] = (k, r, v)
        return list(once.values())

    def bridged(self, i: Inst) -> list[str]:
        """The dimensions reached through a bridge that the instance reads (breakdown, filters, conditions, per)."""
        fact = self.m.facts[self.m.measures[i.measure].fact]
        return [d for d in dict.fromkeys(self.needed(i)) if d in self.m.dimensions and self.m.many(fact, self.m.dimensions[d])]

    def through(self, fact: str, expr: str, rows: list[dict]) -> list[Any]:
        """An SQL expression with {dimension} placeholders over the given rows of the fact, each with its own dimensions."""
        dims = list(dict.fromkeys(PLACEHOLDER.findall(expr)))
        names = [f"__p{j}" for j in range(len(dims))]
        text = PLACEHOLDER.sub(lambda mm: names[dims.index(mm[1])], expr)
        raw = {r["__rid"]: r for r in self.data.table(self.m.facts[fact].table)}
        raw.update({r["__rid"]: r["__cols"] for r in rows if "__cols" in r})      # the dormant rows: their own columns
        cols = own_columns(next(iter(raw.values()), {}))
        vals = calc(self.con, text, [*cols, *names], [(*(raw[r["__rid"]][c] for c in cols), *(r["dims"].get(d) for d in dims)) for r in rows])
        return [float(v) if isinstance(v, Decimal) else v for v in vals]

    @staticmethod
    def weights(rows: list[dict], x: Measure) -> list[Any]:
        """The days a row read on several days counts in its answer row (read: each_day, average); 1 otherwise."""
        return [r.get("__w", 1) if x.on in ("each_day", "average") else 1 for r in rows]

    def values_of(self, fact: str, expr: str) -> list[Any]:
        """An SQL expression with {dimension} placeholders over every row of the fact (as `where`, the values themselves)."""
        k = ("values", fact, expr, self.as_of, None if self.plain else self.periods())
        if k not in self.data.cache:
            rows = self.facts(fact)
            dims = list(dict.fromkeys(PLACEHOLDER.findall(expr)))
            names = [f"__p{j}" for j in range(len(dims))]
            text = PLACEHOLDER.sub(lambda mm: names[dims.index(mm[1])], expr)
            raw = {r["__rid"]: r for r in self.data.table(self.m.facts[fact].table)}
            cols = own_columns(raw[rows[0]["__rid"]]) if rows else []
            self.data.cache[k] = calc(self.con, text, [*cols, *names], [(*(raw[r["__rid"]][c] for c in cols), *(r["dims"].get(d) for d in dims)) for r in rows])
        return self.data.cache[k]
