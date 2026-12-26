"""`as_of: data`: the last complete day of the data a request reads (SEMANTICS section 2)."""
from __future__ import annotations

import copy
import datetime as dt
import re
from dataclasses import replace
from typing import Any
from zoneinfo import ZoneInfo

from maratus.model import Measure

from .calendars import as_date, last_day, trunc
from .nodes import deep, nests
from .request_words import tree_dims
from .resolver import Resolver
from .vocabulary import EACH, PLACEHOLDER, Inst, scan_refs


class DataEnds:
    def last_complete_day(self, req: dict) -> dt.date:
        """The earliest watermark of the facts the request reads that have one; none has: the earliest of the days of their
        latest rows. Never after the day of a request without as_of."""
        latest = self.latest_day()
        read = [f for f in self.facts_read(req) if self.m.facts[f].date and not self.m.facts[f].ahead]
        if marked := [f for f in read if self.m.facts[f].watermark is not None]:
            ends = [self.whole_end(f, self.data.mark(f), self.m.facts[f].latest) for f in marked]
        else:
            ends = [self.whole_end(f, max((as_date(r["date"]) for r in self.data.facts(f) if r["date"] is not None), default=None), True) for f in read]
        return min([latest, *(d for d in ends if d is not None)])

    def whole_end(self, fact: str, day: dt.date | None, row: bool) -> dt.date | None:
        """The day itself; of a fact whose row stands for a period, the end of the latest row's (`row`), or of the last one over by the day."""
        grain = self.m.facts[fact].grain
        if grain is None or day is None:
            return day
        return last_day(grain, trunc(grain, day)) if row else trunc(grain, day + dt.timedelta(days=1)) - dt.timedelta(days=1)

    def latest_day(self) -> dt.date:
        here = ZoneInfo(self.m.timezone) if self.m.timezone else None
        return dt.datetime.now(here).date() - dt.timedelta(days=self.m.as_of_lag)

    def facts_read(self, req: dict) -> set[str]:
        """The facts the measures count, down to the rankings of trims and the events of windows, and those the dimensions
        read are made of."""
        formulas = {n: Measure(n, expr=e) for n, e in (req.get("formulas") or {}).items()}
        model = replace(self.m, measures={**self.m.measures, **formulas})
        resolver = Resolver(model, (self.latest_day(), self.latest_day()), self.latest_day(), req.get("guards", True))
        asked = tree_dims(req.get("filters") or {})
        facts: set[str] = set()
        dims: list[str] = []
        done: set[str] = set()

        def named(sql: Any) -> list[str]:
            return PLACEHOLDER.findall(sql) if isinstance(sql, str) else []

        def instance(i: Inst, own: bool) -> None:
            x = model.measures[i.measure]
            f = model.facts[x.fact]
            facts.add(f.name)
            dims.extend(d for d in asked if own and d not in i.ignore)
            dims.extend([*named(x.where), *named(x.expr), *named(f.latest_end)])
            for n in i.filters:
                mod = model.modifiers[n]
                dims.extend([*(d for d, _ in mod.filters), *named(mod.where), *([mod.per] if mod.per else [])])
            if x.funnel:
                fn = model.funnels[x.funnel[0]]
                dims.extend([*(d for d in (fn.per, fn.hold) if d), *(d for _, c in fn.steps for d in named(c)), *(d for e in fn.exclude for d in named(e.where))])
            if i.per:
                dims.extend(re.split(r",\s*", i.per[2]))
            if i.trim:
                if per := model.modifiers[i.trim[0]].per:
                    dims.append(per)
                instance(i.trim[1], own)
            if i.anchor and (event := EACH.fullmatch(i.anchor)):
                measure(event[1], False)

        def nested(node: Any) -> None:
            for n in nests(node):
                dims.extend(re.split(r",\s*", n[1][2]))
                nested(n[3])

        def measure(ref: str, own: bool) -> None:
            node = resolver.ref(ref)
            nested(node)
            for i in deep(node):
                instance(i, own)
        for ref in [*req["measures"], *(req.get("having") or {})]:
            measure(ref, True)
        merging = copy.copy(self)
        merging.m, merging.guards = model, req.get("guards", True)
        if merging.merge_applies(req):          # the condition of min_group is computed as the request is, with its filters
            for _, _, n, mods in scan_refs(model.min_group, model.measures):
                measure("@".join([n, *mods]), True)
        dims.extend(req.get("by") or [])
        while dims:
            d = dims.pop()
            if d in done or (x := model.dimensions.get(d)) is None:
                continue
            done.add(d)
            dims.extend([*x.over, *([x.per] if x.per else []), *named(x.take_where)])
            facts.update(f for f in (x.state, x.take_fact) if f)
            if x.table and (made := model.grouped(x.table)) is not None:
                facts.add(made.of)
            if x.measure:
                measure(str(x.measure), False)
        return {self.source_of(f) for f in facts}

    def source_of(self, fact: str) -> str:
        """The fact whose data ends where this one's does: itself; with no watermark of its own, the one its rows are made of."""
        f = self.m.facts[self.m.facts[fact].of or fact]
        made = f.changes.of if f.changes is not None else g.of if (g := self.m.grouped(f.table)) is not None else None
        return f.name if f.watermark is not None or made is None else self.source_of(made)
