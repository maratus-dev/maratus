"""Funnels: the step each start reaches within its window (SEMANTICS section 4)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .calendars import utc_of
from .request_words import aggregate
from .row_zones import own_zone
from .vocabulary import Inst


class Funnels:
    def funnel(self, i: Inst, rows: list[tuple[tuple, dict, Any]]) -> dict[tuple, Any]:
        """Keys that reached the instance's step, by the answer key of their start: for every start (a row of the first
        step in the period whose window ends by as_of) the earliest row of each next step at or after the previous one
        (in any order: at or after the start), within the window, with no excluded row strictly between the steps an
        exclusion stands between (in a strict order, no row at all between a step and the next); per key the start that
        got furthest, the earliest of those, then by its answer key. With `hold`, the next steps and the excluded rows
        are rows with the start's value of the held dimension; a row without one is no step. A key through a bridge has
        several values on one start: the starts that tie as the best by the other keys count the key once in each of
        their values. A time to convert: the aggregate over those keys of the time between the two steps on the path
        of their start (the shortest among the starts that tie)."""
        fn = self.m.funnels[self.m.measures[i.measure].funnel[0]]
        step, period = self.m.measures[i.measure].funnel[1], self.span(i)      # @ignore(period): every start up to as_of
        fact = self.m.facts[fn.fact]
        raw = {r["__rid"]: r for r in self.data.table(fact.table)}
        conds = [c for _, c in fn.steps] + [x.where for x in fn.exclude]
        hits = {c: dict(zip((r["__rid"] for r in self.facts(fact.name)), self.where(fact.name, c))) for c in conds}
        n, unit = fn.within
        within = dt.timedelta(minutes=n * {"minute": 1, "hour": 60, "day": 1440}[unit])
        end = dt.datetime.combine(self.known(i) + dt.timedelta(days=1), dt.time())
        when = lambda v: v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time())
        elapsed = self.data.is_instant(fact.table, fact.clock)        # an instant: elapsed time, in UTC (SEMANTICS section 15)
        if elapsed:
            over = {rid: utc_of(end, own_zone(self.data, fact, rid, by_clock=True) or "UTC") for rid in raw}
        strict = fn.order == "strict"
        per_key: dict[Any, list] = {}
        for k, r, _ in rows:
            key = r["entity"] if fn.per == "entity" else r["dims"].get(fn.per)
            t = self.data.instant_of(self.m.source(fact.table), r["__rid"], fact.clock) if elapsed else raw[r["__rid"]][fact.clock]
            held = r["dims"].get(fn.hold) if fn.hold else 0
            if key is None or t is None or r["date"] is None or r["date"] > self.known(i) or held is None:
                continue
            steps = [hits[c][r["__rid"]] for _, c in fn.steps]
            out_of = [hits[x.where][r["__rid"]] for x in fn.exclude] + [True] * strict     # strict: every row is between
            if any(steps) or any(out_of):
                per_key.setdefault(key, []).append((when(t), steps, k, r["date"], held, out_of, over[r["__rid"]] if elapsed else end))
        gaps = [(*x.between, e) for e, x in enumerate(fn.exclude)]
        if strict:
            gaps += [(j - 1, j, len(fn.exclude)) for j in range(2, len(fn.steps) + 1)]
        if fn.order == "any":
            gaps = [(1, j, e) for e in range(len(fn.exclude)) for j in range(2, len(fn.steps) + 1)]
        time = fn.time(i.measure)
        many = {p for p, j in enumerate(self.kept(i)) if self.by[j] in self.bridged(i)}
        counts: dict[tuple, int] = {}
        spans: dict[tuple, list] = {}
        for every in per_key.values():
            best = None
            for t1, steps, k, d, h, _, last in every:
                events = [e for e in every if e[4] == h]
                if not steps[0] or t1 + within > last or (period and not period[0] <= d <= period[1]):
                    continue
                level, path = self.funnel_path(fn.order, t1, events, within, gaps)
                took = None
                if time and level >= time.end:
                    later = max(path[1:time.end]) if fn.order == "any" else path[time.end - 1]
                    took = (later - path[time.start - 1]).total_seconds() / {"second": 1, "minute": 60, "hour": 3600, "day": 86400}[time.unit]
                rank = (-level, t1, tuple((v is None, v) for p, v in enumerate(k) if p not in many))
                if best is None or rank < best[0]:
                    best = (rank, level, {k}, [took])
                elif rank == best[0]:
                    best[2].add(k)
                    best[3].append(took)
            placed = best[2] if best is not None else set()
            if self.merging is not None:     # the row of the merged small groups: a key whose start is in several of them counts once
                small, merged = self.merging
                placed = {tuple(None if j in merged else x for j, x in enumerate(k)) for k in placed if k in small}
            for k in placed:
                counts[k] = counts.get(k, 0) + (1 if best[1] >= step else 0)
                spans.setdefault(k, []).append(min((v for v in best[3] if v is not None), default=None))
        if time:
            return {k: aggregate(self.m.measures[i.measure].agg, vs) for k, vs in spans.items()}
        return counts

    @staticmethod
    def funnel_path(order: str, t1: dt.datetime, events: list, within: dt.timedelta, gaps: list[tuple[int, int, int]]) -> tuple[int, list]:
        """(level, times of the steps) of a start at t1 over a key's rows (time, step flags, key, date, held, excluded
        flags): each step's earliest row at or after the previous step's (in any order, the start's); a step counts when
        it and the ones before it are reached within the window and no gap up to it has an excluded row strictly inside."""
        path, t = [t1], t1
        for j in range(1, len(events[0][1])):
            later = [u for u, s, *_ in events if s[j] and u >= (t1 if order == "any" else t)]
            if not later:
                break
            t = min(later)
            path.append(t)
        level = 1
        for j in range(2, len(path) + 1):
            inside = lambda a, b, e: any(x[e] and path[a - 1] < u < path[b - 1] for u, _, _, _, _, x, *_ in events)
            if path[j - 1] > t1 + within or any(b == j and inside(a, b, e) for a, b, e in gaps):
                break
            level = j
        return level, path
