"""The keys of an answer's rows, the small groups a model merges and the day cells are lived by (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable

from .nodes import deep, instances, nests, own_days, plain, plain_nest, windowed_nest
from .resolver import Resolver
from .vocabulary import GRAINS, LIFECYCLE, STAGE, Ctx, Inst, Refused, scan_refs


class AnswerKeys:
    # --- the model's min_group: small groups merged into one row (SEMANTICS section 5)
    def merge_applies(self, req: dict) -> bool:
        """Whether the request's rows of small groups are merged: the model has a min_group, the request does not turn it
        off, `by` has a dimension or a stage, and the request reads a fact the condition's measures are on."""
        by = list(req.get("by") or [])
        if not self.m.min_group or req.get("min_group", True) is False or not [d for d in by if d in self.m.dimensions or d in STAGE or d in LIFECYCLE]:
            return False
        day = dt.date(2000, 1, 1)                 # the facts read do not depend on the dates
        r = Resolver(self.m, (day, day), day, self.guards)
        def texts(text: str) -> list[str]:
            """The text and those of the formulas, guards and `of` under it (a request's formulas are measures here)."""
            out, todo = [], [text]
            while todo:
                t = todo.pop()
                if t in out:
                    continue
                out.append(t)
                for x in (self.m.measures[n] for n in re.findall(r"[A-Za-z_]\w*", t) if n in self.m.measures):
                    todo += [str(s) for s in (x.guard, x.of if x.nested else None, x.expr if not x.base and not x.nested else None) if s]
            return out

        def facts(text: str) -> set[str]:
            # a trim or cap named counts with the fact of the measure it ranks by, even where it has nothing to trim
            # (Snowflake applies an aggregation policy to a query that names the table): avg_subscriptions@big_visits_out,
            # also when a formula names it: coalesce(open_at_7@agency_capped, 0) reads orders, the facts of revenue, and in share(big_visits_out)
            ranks = [self.m.modifiers[m].measure for t in texts(text) for m in re.findall(r"@(?:share\(\s*)?(\w+)", t, re.IGNORECASE)
                     if m in self.m.modifiers and self.m.modifiers[m].kind in ("trim", "cap")]
            try:
                return self.facts_under(r.ref(text)).union(*(facts(str(b)) for b in ranks))
            except Refused:                       # refused when the answer is computed
                return set()
        mine = {f for t in [*req["measures"], *(req.get("having") or {})] for f in facts(t)}
        return bool(mine & {f for _, _, n, ms in scan_refs(self.m.min_group, self.m.measures) for f in self.facts_under(r.node(n, ms, Ctx(), ()))})

    def facts_under(self, node) -> set[str]:
        """The facts of the base measures a node reads: inside nested measures too, and the ones its trims rank by."""
        out = {f for n in nests(node) for f in self.facts_under(n[3])}
        for i in instances(node):
            out |= {str(self.m.measures[j.measure].fact) for j in [i, *([i.trim[1]] if i.trim else [])] if self.m.measures[j.measure].fact}
        return out

    def at_instants(self, nodes: list) -> bool:
        """Whether a measure of the answer counts rows at instants (their time, else their date, a column that holds them):
        the clock of its rows is turned, and has no hour the zone skips. An empty measure (section 7) counts none, the
        measure a trim ranks by gives the answer no row. The measures of a nested one are empty or not in its inner answer."""
        base = self.m.unzoned or self.m
        facts = {str(self.m.measures[i.measure].fact) for n in nodes for i in instances(n) if not self.is_empty(i)}
        clocks = [(base.facts[f].table, base.facts[f].time or base.facts[f].date) for f in facts]
        return (any(self.data.is_instant(t, c) and c not in self.data.own_clocks(self.m.source(t)) for t, c in clocks)      # rows on clocks of their own turn at no one hour
                or any(self.nest_at_instants(x) for n in nodes for x in nests(n)))

    def nest_at_instants(self, node) -> bool:
        """... whether one of the measures of a nested measure does, in its inner answer."""
        if (under := self.anchored(node)) is not None:
            return under[0].at_instants([under[1]])
        return self.inner_answer(node, self.nest_kept(node[2]), None)[0].at_instants([node[3]])

    def rows_after(self, keys: Iterable[tuple]) -> set[tuple]:
        """The rows whose calendar key (of the row's date or of the cohort) starts after the last day a row may start on
        and still count days: as_of (the rows a forecast adds past `period` count none). With `period` or without (the decision of 11 Dec 2026: one rule; before, only when `period` or `cohort` reached past that day)."""
        cal = [j for j, d in enumerate(self.by) if d in GRAINS or (d.startswith("cohort_") and d[7:] in GRAINS)]
        past = self.filled() != self.period
        last = {j: min(self.as_of, self.period[1]) if past and self.by[j] in GRAINS else self.as_of for j in cal}
        fine = self.clocks()                # an hour is of its day: after as_of when the day is
        keys = list(keys)
        end = min(self.as_of, self.period[1]) if past else self.as_of
        two = [j for j, d in enumerate(self.names()) if j >= len(self.by) and d in GRAINS]          # the month a year and its number tell
        return {k for k, told in zip(keys, self.with_told(keys)) if any(told[j] is not None and told[j] > end for j in two)} | {k for k in keys if any(k[j] is not None and k[j] > last[j] for j in cal) or any(k[j] is not None and k[j].date() > self.as_of for j in fine)}

    def cells_lived_by(self, nodes: list) -> dt.date:
        """The day the cells of a triangle are lived by: as_of, or, when every fact that makes its cells (those of the
        measures that make the answer's rows: counted by a step of life, the nested ones and those of another anchor) has
        a watermark, the latest of their last days of data when that comes before as_of: a cell is there once one of them
        has lived it. A measure counted by an inner answer over several facts has lived a cell when all of them have:
        their earliest. A measure that only gives values to the rows (@total, @by: fewer keys; the cohort size of another
        anchor) makes no cell, as it makes no row: its later last day adds none (17 rows against 21, d13, 12 Dec 2026)."""
        read = [*(x for n in nodes for x in self.reads(n)), *self.fallback]    # ... or the measures the rows come from
        read = [x for x in read if (self.makes_rows(x[1]) if x[0] == "inst" else self.nest_makes_rows(x))]
        makers = [x for x in read if x[0] == "nest" or self.life_keys(x[1]) or self.moved_anchor(x[1].anchor) is not None]
        days = []         # of each maker: the earliest last day of the facts under it (one fact, unless counted by an inner answer)
        for x in makers:
            marks = [m for i in deep(x) if not self.is_empty(i) and (m := self.mark(self.m.measures[i.measure].fact)) is not None]
            if marks or not any(not self.is_empty(i) for i in deep(x)):
                days += [min(marks)] if marks else []
            else:
                days.append(self.as_of)           # no watermark under it: known up to as_of
        return min(self.as_of, max(days)) if days else self.as_of

    def lifeless(self, i: Inst) -> bool:
        """SEMANTICS 2, an entity without an anchor: whether the instance reads a life. A measure of a fact with the entity by a
        lifecycle or under a filter on one; one in the role entity, not around events, in a life window, under `cohort`, by a
        cohort key, a step of life or a stage; a trim whose ranking measure does."""
        ent = self.m.entity
        if ent is None or ent.anchor is not None:
            return False
        if self.m.facts[self.m.measures[i.measure].fact].entity:
            keys = [self.by[j] for j in self.kept(i) if self.by[j] not in self.m.dimensions]
            if any(k in LIFECYCLE for k in [*keys, *self.filters]):
                return True
            if self.role(i) == "entity" and self.each is None and i.anchor is None and (
                    i.life or self.cohort or any(k in self.steps or k in STAGE or k.startswith("cohort_") for k in keys)):
                return True
        return bool(i.trim and self.lifeless(i.trim[1]))

    def lifts_period(self, nodes: list) -> bool:
        """SEMANTICS 5: the rows are those of the request without `period` when every instance lifts it, by keys that no date
        tells, and no groups are merged; those of an inner answer also when its nested measure lifts it (`free`), months too."""
        lifted = [*("period" in i.ignore for n in nodes for i in instances(n)), *("period" in x[2].ignore for n in nodes for x in nests(n))]
        by_dates = any(d not in self.m.dimensions and d != "__entity" for d in self.by)
        return self.period is not None and not self.merges and not self.windowless and (self.free or not by_dates) and bool(lifted) and all(lifted)

    def keys_of(self, nodes: list) -> set[tuple]:
        """The rows of an answer: the keys its instances (and nested measures over a formula) have rows for."""
        insts = list(dict.fromkeys(i for n in nodes for i in instances(n)))
        nested = [x for n in nodes for x in nests(n)]
        self.fallback, self.lifted = [], self.lifts_period(nodes)
        for i in insts:
            self.kinds_refused(i)
        if any(self.lifeless(i) for i in insts):
            raise Refused("a life of an entity without an anchor")
        if any(i.window and self.life_keys(i) and not self.is_empty(i) for i in insts):
            raise Refused("a window with a breakdown by day of life")
        if any(self.life_refused(i) for i in insts):
            raise Refused("a state by a step of life with another step, a life window, a calendar key or a shift")
        if any(self.lifecycle_refused(i) for i in insts):
            raise Refused("a fact of intervals by a lifecycle")
        if any(i.trim and self.interval_or_funnel(i.trim[1]) and self.bridged(i.trim[1]) and not self.is_empty(i) for i in insts):
            raise Refused("a trim by a state ranked by a dimension through a bridge")
        if any(self.axis_refused(i) and not self.is_empty(i) for i in insts):
            raise Refused("a state by an axis, or under a filter on one, in a shape not built")
        if any(self.parts_refused(i) and not self.is_empty(i) for i in insts):
            raise Refused("a state by or with a filter on a part of a date, or the hour of a life window or of an end")
        if any(self.clock_refused(i) and not self.is_empty(i) for i in insts):
            raise Refused("by hour or minute: a measure read on days")
        makers = [i for i in insts if self.makes_rows(i)]
        nmakers = [x for x in nested if self.nest_makes_rows(x) and not self.nest_is_empty(x)]      # one empty in every row decides no rows, as an instance
        if self.by and not [i for i in makers if not self.is_empty(i)] and not nmakers:     # rows of the same measures without @total and @ignore; without `by` there is one row
            windows = not (self.merges or self.windowless or self.clocks() or any(k in self.steps for k in self.by))     # by those keys no window is counted
            if self.merges and any(own_days(self.m, x) for x in nested):      # they would be merged, with its days counted before the shift
                raise Refused("days moved by a shift, whose rows would be those of merged groups")
            makers, nmakers = [plain(i, windows, self.lifted) for i in insts], [plain_nest(x, windows, self.lifted) for x in nested]
            self.fallback = [*(("inst", i) for i in makers), *nmakers]
            if any(self.lifeless(i) for i in makers):
                raise Refused("the rows would come from a life of an entity without an anchor")
            if any(self.life_refused(i) for i in makers):
                raise Refused("the rows would come from a state by a step of life with another step, a life window, a calendar key or a shift")
            # a nested measure's own measures are judged by its inner answer, broken down by its `per` too, where one
            # may be empty (its trim's ranking fact has no link to `per`; SEMANTICS 7): read here by `by` alone, such a
            # measure was refused though empty, as the engine answers it (14 Dec 2026)
            if any(self.lifecycle_refused(i) for i in makers):
                raise Refused("the rows would come from a fact of intervals by a lifecycle")
            if any(self.axis_refused(i) and not self.is_empty(i) for i in makers):     # its @ignore lifted the filter, not for them
                raise Refused("the rows would come from a state by an axis, or under a filter on one, in a shape not built")
            if any(self.parts_refused(i) and not self.is_empty(i) for i in makers):
                raise Refused("the rows would come from a state by or with a filter on a part of a date")
            if any(self.clock_refused(i) and not self.is_empty(i) for i in makers):
                raise Refused("the rows would come from a measure read on days, by hour or minute")
            if any(i.trim and self.interval_or_funnel(i.trim[1]) and self.bridged(i.trim[1]) and not self.is_empty(i) for i in makers):
                raise Refused("the rows would come from a trim by a state ranked by a dimension through a bridge")
        keys: set[tuple] = set()
        for i in makers:
            if not self.makes_rows(i):                          # the entity's own measures by a step of life
                continue
            if i.window and self.frame is None:                 # the keys its windows hold rows for
                keys.update(self.windowed_keys(("inst", i)))
                continue
            empty, groups = self.values(i)
            if not empty:
                keys.update(groups)
        for x in nmakers:
            keys.update(self.windowed_keys(x) if windowed_nest(x) and self.frame is None else self.nest_values(x))
        return keys
