"""streak(c) and current_streak(c) in the rows of an answer (SEMANTICS section 5), counted period by period on a calendar: from the row's period
back, one period at a time, for as long as the condition is true there."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from .calculator import calc, divided
from .calendars import trunc
from .vocabulary import GRAINS, Refused

CALL = re.compile(r"(?<![\w.])(current_streak|streak)\(", re.IGNORECASE)


def calls(expr: str) -> list[tuple[int, int, str, str]]:
    """(start, end, word, the text between the parentheses) of each call, left to right."""
    out = []
    for m in CALL.finditer(expr):
        depth, at = 1, m.end()
        while depth:
            depth += (expr[at] == "(") - (expr[at] == ")")
            at += 1
        out.append((m.start(), at, m[1].lower(), expr[m.end():at - 1]))
    return out


class Streaks:
    def streak_reads(self, expr: str, parts: list) -> list[list]:
        """The instances and nested measures the condition of each call reads, those inside its own calculations too."""
        return [[r for name in dict.fromkeys(re.findall(r"__m\d+", text)) for r in self.reads(parts[int(name[3:])][2])] for _, _, _, text in calls(expr)]

    def streaks(self, expr: str, reads: list[list], names: list[str], cols: list[list[Any]], keys: list[tuple]) -> str:
        """The formula with each call replaced by a column of its values, added to `names` and `cols`."""
        for read in reads:
            start, end, word, text = calls(expr)[0]
            if self.merging is not None or not self.by or self.total:
                values = [None] * len(keys)
            else:
                held = calc(self.con, divided(text), names, list(zip(*cols)) if cols else [()] * len(keys))
                if any(v is not None and not isinstance(v, bool) for v in held):
                    raise Refused("a streak of a number")
                values = self.runs(held, keys, read, word == "current_streak")
            names.append(f"__w{len(names)}")
            cols.append(values)
            expr = expr[:start] + names[-1] + expr[end:]
        return expr

    def runs(self, held: list[Any], keys: list[tuple], read: list, current: bool) -> list[Any]:
        """The length of the run at each row, or (`current`) that of the last whole period of its series in every row."""
        along = self.along()
        if along is None or along in self.timed():
            if self.level:
                return [None] * len(keys)
            raise Refused("a streak without a date in by")
        if self.no_line("streak"):
            return [None] * len(keys)
        grain, keys = self.names()[along].removeprefix("cohort_"), self.with_told(keys)
        dated = grain in GRAINS and along not in [j for j, d in enumerate(self.by) if d in self.steps or d in self.m.axes]
        kept = self.lines(along)
        known: dict[tuple, Any] = {}
        for v, k in zip(held, keys, strict=True):
            if k[along] is not None and all(self.whole(r, k, along) for r in read):
                known[(*(k[i] for i in kept), k[along])] = v

        def before(at: Any) -> Any:
            if isinstance(spec := self.steps.get(self.names()[along]), tuple):        # the bracket that ends the day before this one starts
                return next((first for first, last in spec if last == at - 1), None)
            return trunc(grain, at - dt.timedelta(days=1)) if dated else at - 1

        def length(series: tuple, at: Any) -> int | None:
            if (now := known.get((*series, at))) is None:
                return None
            n = 0
            while now is True:
                n, at = n + 1, before(at)
                now = known.get((*series, at))
            return n

        if not current:
            return [None if k[along] is None else length(tuple(k[i] for i in kept), k[along]) for k in keys]
        if self.names()[along] not in GRAINS or any((s := self.traits(r)[5]) and s[0] > 0 for r in read):
            raise Refused("current_streak along what is no date, or shifted forward")
        day = min((self.whole_until(r) for r in read), default=self.as_of)
        day = (self.period[1] if self.period else self.as_of) if day == dt.date.max else day
        last = before(trunc(grain, day + dt.timedelta(days=1)))
        if any((s := self.traits(r)[1]) and last < s[0] for r in read):         # no period of `period` is over
            return [None] * len(keys)
        rows = {(tuple(k[i] for i in kept), k[along]) for k in keys}
        silent = {s for s, k in ((tuple(k[i] for i in kept), k) for k in keys) if (*s, k[along]) in known} - {tuple(k[:-1]) for k, v in known.items() if v is not None}
        return [length(series, last) if (series, last) in rows else None if series in silent else 0 for series in (tuple(k[i] for i in kept) for k in keys)]
