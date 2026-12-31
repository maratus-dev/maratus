"""The rows of an answer in their order, cut by `limit`, and the request a forecast makes (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .calendars import relative, trunc
from .request_words import _close, _Desc, along, subsets, subtotals
from .resolver import Resolver
from .vocabulary import GRAINS, PARTS, Ctx, Refused, scan_refs


class Answers:
    # --- the order of the answer's rows, `sort` and `limit` (SEMANTICS section 5, docs/reference.md)
    def sort_and_limit(self, req: dict) -> tuple[list[tuple[str, bool]], int | None]:
        """The (column, descending) pairs of `sort` (a column alone: descending), and `limit`; refused as the request is."""
        sort, limit = req.get("sort"), req.get("limit")
        pairs: list[tuple[str, bool]] = []
        if sort is not None:
            if isinstance(sort, str):
                sort = [[sort, "desc"]]
            elif not (isinstance(sort, list) and sort and isinstance(sort[0], list)):
                sort = [sort]
            for pair in sort:
                if not isinstance(pair, list) or len(pair) != 2 or str(pair[1]).lower() not in ("asc", "desc"):
                    raise Refused("sort: [column, asc | desc]")
                if pair[0] not in req["measures"] and pair[0] not in (req.get("by") or []):
                    raise Refused("sort: not a requested measure or dimension")
                if pair[0] in [c for c, _ in pairs]:
                    raise Refused("sort: a column twice")
                pairs.append((pair[0], str(pair[1]).lower() == "desc"))
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= 100_000):
            raise Refused("limit: a whole number from 1")
        return pairs, limit

    def total_flags(self, req: dict, subs: list[str], sets: Any) -> list[str]:
        """The flags of the total rows, the last columns of a row: of each key some subtotal adds up, then of the totals row."""
        by = list(req.get("by") or [])
        rolled = by[by.index(subs[0]) + 1:] if subs else [d for j, d in enumerate(by) if any(j not in k for k in sets)] if sets else []
        return [*(f"sub:{d}" for d in rolled), *(["total"] if req.get("totals") else [])]

    def ordered(self, req: dict, rows: list[tuple], sort: list[tuple[str, bool]], limit: int | None) -> list[tuple]:
        """The rows in the answer's order, cut by `limit`. Without subtotals: the rows of the breakdown (the merged row of
        small groups after the others) by `sort` then by each key of `by`, every key ascending, empty last; the totals
        row after them; `limit` keeps the first rows of the breakdown, and the totals row. With subtotals, as a pivot
        table: for each key up to the deepest subtotal's, the rows its value adds up after it (a subtotal after the rows it
        adds up), that key's value (in the direction of `sort` when it is the sorted key), then `sort` within the deepest
        subtotal, then the other keys; `limit` counts the rows of the breakdown in that order, a subtotal row kept while
        a row of its group is (or, a group without rows of its own, where its next row would be), the totals row always.
        Sets `uncut` (the rows in order before `limit`) and `ties` (a number per row of `uncut`: rows next to each other
        whose sort values a sum's last bit could order either way share one)."""
        by = list(req.get("by") or [])
        width = len(by)
        sets = subsets(req.get("subtotals", False), by)
        subs = [] if sets is not None else subtotals(along(req.get("subtotals", False), by), by, limit)
        names = self.total_flags(req, subs, sets)
        flag = {n: len(rows[0]) - len(names) + k for k, n in enumerate(names)} if rows else {}
        other = self.other_at
        def value(r: tuple, c: str) -> Any:
            return r[by.index(c)] if c in by else r[width + req["measures"].index(c)]
        def asc(v: Any, desc: bool = False) -> tuple:
            return (v is None, _Desc(v) if desc and v is not None else v)
        turned = dict(sort)             # column -> descending
        def by_sort(r: tuple, placed: list[str]) -> tuple:
            return tuple(asc(value(r, c), d) for c, d in sort if c not in placed)
        def is_(r: tuple, n: str | None) -> bool:
            return n is not None and n in flag and bool(r[flag[n]])
        def rolled_of(j: int) -> str | None:
            return f"sub:{by[j]}" if f"sub:{by[j]}" in flag else "total" if "total" in flag else None
        if sets:            # a cube: key by key, the rows with a value, then those that add it up; `sort` within the last key
            def key(r: tuple) -> tuple:
                head = []
                for j in range(width - 1):
                    head += [is_(r, rolled_of(j)), *([bool(r[other])] if other is not None and j == 0 else []),
                             asc(r[j], turned.get(by[j], False))]
                head.append(is_(r, rolled_of(width - 1)))
                tail = (asc(r[width - 1]),) if by[-1] not in turned else ()
                return (tuple(head), by_sort(r, by[:width - 1]), tail)
        elif not subs:
            def key(r: tuple) -> tuple:
                return ((is_(r, "total"), bool(r[other]) if other is not None else False),
                        by_sort(r, []),
                        tuple(asc(r[j]) for j in range(width) if by[j] not in turned))
        else:
            last = by.index(subs[-1])
            def key(r: tuple) -> tuple:
                head = []
                for j in range(last + 1):
                    head += [is_(r, rolled_of(j)), *([bool(r[other])] if other is not None and j == 0 else []),
                             asc(r[j], turned.get(by[j], False))]
                head.append(is_(r, f"sub:{by[last + 1]}"))
                tail = tuple(asc(r[j]) for j in range(last + 1, width) if by[j] not in turned)
                return (tuple(head), by_sort(r, by[:last + 1]), tail)
        def tied(p: tuple, r: tuple) -> bool:          # equal up to the first key that a last bit could order either way
            for c, _ in sort:
                if _close(value(p, c), value(r, c)):
                    return True
                if value(p, c) != value(r, c):
                    return False
            return False
        out = sorted(rows, key=key)
        self.uncut, self.ties, tie = out, [], 0
        for n, r in enumerate(out):
            if n and not (sort and key(out[n - 1])[0] == key(r)[0] and tied(out[n - 1], r)):
                tie += 1
            self.ties.append(tie)
        if limit is None:
            return out
        body = ((lambda r: not any(is_(r, n) for n in names)) if sets else (lambda r: not is_(r, f"sub:{by[-1]}")) if subs
                else (lambda r: not is_(r, "total")))
        seen, counts = 0, []
        for r in out:                           # the rows of the breakdown up to here
            seen += body(r)
            counts.append(seen)
        if sets:            # a subtotal row of a subset is kept while a row of the breakdown it adds up is (its first one by here)
            def of(r: tuple, k: tuple[int, ...]) -> bool:
                return all(is_(r, f"sub:{by[j]}") == (j not in k) for j in range(width) if f"sub:{by[j]}" in flag) and not is_(r, "total")
            def group_of(r: tuple, k: tuple[int, ...]) -> tuple:
                return (*([bool(r[other])] if other is not None else []), *(r[j] for j in k))
            first: dict = {}
            for r, c in zip(out, counts):
                if body(r):
                    for k in sets:
                        first.setdefault((k, group_of(r, k)), c)
            kept = []
            for r, c in zip(out, counts):
                k = None if body(r) else next((k for k in sets if of(r, k)), None)
                if (c <= limit) if body(r) else (k is None or first.get((k, group_of(r, k)), c + 1) <= limit):
                    kept.append(r)
            return kept
        if not subs:
            return [r for r, c in zip(out, counts) if not body(r) or c <= limit]
        levels = [by.index(d) for d in subs]
        def group(r: tuple, j: int) -> tuple:
            return (*([bool(r[other])] if other is not None else []), *r[:j + 1])
        firsts = {}
        for r, c in zip(out, counts):
            if body(r):
                for j in levels:
                    firsts.setdefault((j, group(r, j)), c)
        def level(r: tuple, j: int) -> bool:          # a subtotal row of level j: the keys up to by[j] kept, the ones after added up
            stop = f"sub:{by[j]}" if f"sub:{by[j]}" in flag else "total" if "total" in flag else None
            return is_(r, f"sub:{by[j + 1]}") and not is_(r, stop)
        kept = []
        for r, c in zip(out, counts):
            if body(r):
                ok = c <= limit
            else:
                j = next((j for j in levels if level(r, j)), None)
                ok = j is None or firsts.get((j, group(r, j)), c + 1) <= limit
            if ok:
                kept.append(r)
        return kept

    def told_beside(self, by: list[str], along: int) -> tuple[set[str], str]:
        """The keys of `by` that the period at `along` of names() tells, and its name."""
        held, self.by = getattr(self, "by", []), by
        try:
            return {d for j, d in enumerate(by) if j == along or self.told(along, j)}, self.names()[along]
        finally:
            self.by = held

    def dated_along(self, by: list[str]) -> int:
        """The key of the rows' date a forecast or a backtest goes along: the finest; refused without it."""
        held, self.by = getattr(self, "by", []), by
        try:
            at, names = self.places(), self.names()
        finally:
            self.by = held
        if not at or names[at[0]] not in GRAINS or len(at) > 1:
            raise Refused("a forecast along no date of the rows, or along two that cut each other")
        return at[0]

    def plans_only(self, text: str) -> bool:
        """Whether every measure a formula reads is counted on facts dated ahead alone."""
        day = dt.date(2000, 1, 1)
        r = Resolver(self.m, (day, day), day, self.guards)
        found = {f for _, _, n, ms in scan_refs(text, self.m.measures) for f in self.facts_under(r.node(n, ms, Ctx(), ()))}
        return bool(found) and all(self.m.facts[f].ahead for f in found)

    def forecast_request(self, req: dict, calls: list[tuple[int, str]]) -> dict:
        """A request with forecasts: they go along its finest date key (not a cohort's, not a step of life's); the rows fill
        adds reach the end of the `ahead` periods (of each of `calls`, with what it forecasts) from the first one as_of, or `period` for a plan, does not complete (`fill_to`), while every
        measure still counts the days of `period` only: its value is the one it has without the forecast."""
        by = list(req.get("by") or [])
        along = self.dated_along(by)
        names, grain = self.told_beside(by, along)
        if any(d in PARTS and d not in self.m.dimensions and d not in names for d in by):
            raise Refused("a forecast beside a part of a date its period has several values of")
        if req.get("period") is None or req.get("fill", True) is False:
            raise Refused("forecast without a period or without fill")
        as_of = dt.date.fromisoformat(req["as_of"])
        p = req["period"]
        span = relative(p, as_of) if isinstance(p, str) else tuple(dt.date.fromisoformat(str(v)) for v in p)
        self.horizon, self.fill_to = (along,), span[1]
        for ahead, text in calls:
            d = trunc(grain, (span[1] if self.plans_only(text) else min(as_of, span[1])) + dt.timedelta(days=1))       # after the last day counted, at the latest
            for _ in range(ahead):                  # the first day of each next period, day by day
                start = d
                while trunc(grain, d) == start:
                    d += dt.timedelta(days=1)
            self.fill_to = max(self.fill_to, d - dt.timedelta(days=1))
        return req
