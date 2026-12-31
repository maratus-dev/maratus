"""Calculations along the rows of an answer: running, first, rank, payback (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from .calendars import days, last_day, moved, part_value, trunc, whole_units
from .nodes import step_of
from .shrinking import shrunk
from .vocabulary import CLOCKS, GRAINS, PARTS, PER_OWN, Refused

NUMBERED = {"month_of_year": "month", "day_of_month": "day", "day_of_week": "day", "hour_of_day": "hour"}         # a part -> the periods it numbers


class Calculations:
    def names(self) -> list[str]:
        """The keys of `by`, then the periods two of them tell together: a calendar key and a part whose number no two of the finer periods inside one
        period of the key have in common (looked at day by day, 2010 to 2040), where no key tells that period already."""
        by = tuple(self.by)
        if by not in self.told_so:
            self.told_so[by] = []            # while they are looked for, `by` alone
            while (found := self.one_more()) is not None:
                self.told_so[by].append(found)
        return [*by, *(d for d, _, _ in self.told_so[by])]

    def one_more(self) -> tuple[str, int, int] | None:
        names = [*self.by, *(d for d, _, _ in self.told_so[tuple(self.by)])]
        for c, key in enumerate(names):
            for p, part in enumerate(names):
                fine = NUMBERED.get(part) if part not in self.m.dimensions else None
                if key not in GRAINS or fine is None or not self.numbers(key, part, fine):
                    continue
                if not any(d == fine or (d == "minute" and fine == "hour") or (d in CLOCKS and fine != "hour") or (d in GRAINS and fine in GRAINS and whole_units(d, fine)) for d in names):
                    return fine, c, p
        return None

    def numbers(self, key: str, part: str, fine: str) -> bool:
        if fine == "hour":
            return key == "day"
        if key == fine or not whole_units(fine, key):           # a week holds no month: a number of one is a key beside it
            return False
        if (key, part) in self.numbered:
            return self.numbered[key, part]
        seen: dict[tuple, set] = {}
        for day in days(dt.date(2010, 1, 1), dt.date(2040, 12, 31)):
            seen.setdefault((trunc(key, day), part_value(part, day, None)), set()).add(trunc(fine, day))
        self.numbered[key, part] = all(len(v) == 1 for v in seen.values())
        return self.numbered[key, part]

    def with_told(self, keys: list[tuple]) -> list[tuple]:
        """The keys of the rows with those periods after them: the one inside the row's longer period that has the row's number."""
        out = []
        self.names()
        for k in keys:
            k = k[:len(self.by)]
            for fine, c, p in self.told_so[tuple(self.by)]:
                start, number = k[c], k[p]
                if start is None or number is None:
                    k = (*k, None)
                elif fine == "hour":
                    k = (*k, dt.datetime.combine(start, dt.time(number)))
                else:
                    k = (*k, next(trunc(fine, d) for d in days(start, last_day(self.names()[c], start)) if part_value(self.names()[p], d, None) == number))
            out.append(k)
        return out

    def made_of(self, j: int) -> set[int]:
        """The keys of `by` that tell the key at `j` of names()."""
        if j < len(self.by):
            return {j}
        _, c, p = self.told_so[tuple(self.by)][j - len(self.by)]
        return self.made_of(c) | self.made_of(p)

    def timed(self) -> list[int]:
        """The keys of the clock among names()."""
        return [*self.clocks(), *(j for j, d in enumerate(self.names()) if j >= len(self.by) and d in CLOCKS)]

    def places(self) -> list[int]:
        """The keys of `by` a row's place in time is read from: the steps of life or the keys of the axis, whichever stands first, else those of the rows' date (and the clock) that no
        other of them tells, else of the date of a cohort. More than one: they cut each other."""
        life = [j for j, d in enumerate(self.by) if d in self.steps or d in self.m.axes]
        if life:                    # of the life, or of the axis, whose key stands first
            count = lambda j: None if self.by[j] in self.steps else self.m.axes[self.by[j]][0].name
            return self.untold([j for j in life if count(j) == count(life[0])])
        clocks = self.timed()
        rows = [j for j, d in enumerate(self.names()) if d in GRAINS or j in clocks]
        moved = [j for j, d in enumerate(self.by) if d.startswith(PER_OWN)]
        cohorts = [j for j, d in enumerate(self.by) if d.startswith("cohort_") and d[7:] in GRAINS]
        return self.untold(rows or moved or cohorts)

    def untold(self, found: list[int]) -> list[int]:
        """Those of these keys that no other of them tells; of two that tell each other the first."""
        return [j for j in found if not any(i != j and self.told(i, j) and (i < j or not self.told(j, i)) for i in found)]

    def along(self) -> int | None:
        """The key of `by` the calculations over the answer go along."""
        return next(iter(self.places()), None)

    def lines(self, along: int) -> list[int]:
        """The other keys, whose values are series of their own: not the labels of the key `along`."""
        return [i for i in range(len(self.by)) if i != along and not self.told(along, i)]

    def of_line(self, key: tuple, along: int) -> tuple:
        return tuple(key[i] for i in self.lines(along))

    def no_line(self, kind: str) -> bool:
        """Whether a subtotal level has no one key for the calculation (two that cut each other: empty there); refused in the rows of the breakdown,
        and where the groups of a nested measure are cut by a window, a shift or a step of life."""
        at = self.places()
        why = ("two periods that cut each other" if len(at) > 1 else "payback along the clock" if kind == "payback" and at and at[0] in self.timed() else
               "under a window over dates" if self.frame is not None else "periods cut by a shift" if any(d.startswith(PER_OWN) for d in self.by) else
               "the periods of `per` cut by a step of life" if any(d in GRAINS or d.startswith("cohort_") for d in self.pers)
               and any((d in self.steps or d in self.m.axes) and d not in self.pers for d in self.by) else None)
        if why and self.level and kind != "payback":
            return True
        if why:
            raise Refused(f"{kind}: {why}")
        return False

    def told(self, a: int, k: int) -> bool:
        """Whether a row's period at the key `a` of `by` says its value at the key `k`: both of the row's date (or of its cohort's), and every period of
        `a` from 2010 to 2040 has one value of `k` on its first and on its last day. An hour says its day, and all that a day says."""
        x, y = self.names()[a], self.names()[k]
        if x in self.steps and y in self.steps:
            asked = (x, y, *(d for d in self.by if d.startswith("cohort_")))
            if asked not in self.says:
                self.says[asked] = self.one_step(x, y)
            return self.says[asked]
        if x in self.m.axes and y in self.m.axes:
            (one, unit), (other, longer) = self.m.axes[x], self.m.axes[y]
            return x == y or (one.name == other.name and (unit, longer) == ("day", "week"))
        if (x, y) not in self.says:            # thirty years of days: once for each pair of keys
            self.says[x, y] = self.one_value(a, k)
        return self.says[x, y]

    def one_step(self, x: str, y: str) -> bool:
        """Whether every step x of a life lies in one step y. Counted in days: looked at day by day, thirty years. By the calendar: month by month over five
        years, for the lives that start in one period of a cohort key of `by`, whatever that period (any life without one); of the two kinds, none."""
        one, other = self.steps[x], self.steps[y]
        if isinstance(one, str) != isinstance(other, str):
            return False
        born = dt.date(2026, 1, 1)
        if not isinstance(one, str):
            pairs = {(step_of(one, born + dt.timedelta(days=n), born), step_of(other, born + dt.timedelta(days=n), born)) for n in range(11_000)}
            of = [a for a, b in pairs if a is not None and b is not None]
            return len(of) == len(set(of))

        def apart(starts: list[dt.date]) -> bool:
            of: dict[Any, set] = {}
            for start in starts:
                for n in range(60):
                    day = moved(trunc("month", start), n, "month")
                    of.setdefault(step_of(one, day, start), set()).add(step_of(other, day, start))
            return all(len(v) == 1 for v in of.values())
        year = days(born, dt.date(2026, 12, 31))
        grains = [d[7:] for d in self.by if d.startswith("cohort_") and d[7:] in GRAINS]
        return any(all(apart(list(period)) for period in {(trunc(g, day), last_day(g, trunc(g, day))) for day in year}) for g in grains) or apart([d for d in year if d.day == 1])

    def one_value(self, a: int, k: int) -> bool:
        x, y = self.names()[a], self.names()[k]
        clocks = self.timed()
        if k in clocks:
            return a in clocks and (x, y) == ("minute", "hour")
        if a in clocks:
            return y in GRAINS or y in PARTS
        if x.startswith("cohort_") and y.startswith("cohort_"):
            x, y = x[7:], y[7:]
        if x not in GRAINS or (y not in GRAINS and y not in PARTS) or y == "hour_of_day" or y in self.m.dimensions:
            return False
        day = trunc(x, dt.date(2010, 1, 1))
        while day.year < 2040:
            end = last_day(x, day)
            if part_value(y, day, None) != part_value(y, end, None):
                return False
            day = end + dt.timedelta(days=1)
        return True

    def along_rows(self, kind: str, values: list[Any], keys: list[tuple], within: tuple[str, ...] | None = None, steps: int = 1) -> list[Any]:
        """running: the sum of the values so far along the step of life of `by`, else its finest date or cohort, for each value of
        the other keys but its labels, or of the keys `within` names (then along it and the other keys in `by` order); empty while every
        value so far is; first: the value of the first row along it; previous, next: the value of the row `steps` before
        (after) it along it; rank: 1 + the number of rows with a larger value among the rows of the same value of that key
        (of all rows without one, or when it tells every other key), or of the same values of the keys `within` names (none: of all rows). The totals row (no `by`) ranks among
        itself (1) and has no other; subtotal rows are computed among the rows of their level, a rank without the level's
        own key."""
        if not self.by or self.total:
            return [None if v is None or kind != "rank" else 1 for v in values]
        along, keys = self.along(), self.with_told(keys)
        if along is None and kind != "rank":
            if self.level:
                return [None] * len(keys)
            raise Refused(f"{kind} without a date in by")
        if kind != "rank" and self.no_line(kind):
            return [None] * len(keys)
        if within is not None and not self.level and any(w not in self.by for w in within):
            raise Refused(f"{kind} within a key not in by")
        if within is not None and kind != "rank" and along is not None and self.names()[along] in within and along < len(self.by):
            raise Refused(f"{kind} restarting on the key it goes along")
        named = None if within is None else [self.by.index(w) for w in dict.fromkeys(within) if w in self.by]
        out: list[Any] = [None] * len(keys)
        for rows in self.beside(kind == "rank", along, named, keys):
            if kind == "rank":
                for j in rows:
                    if values[j] is not None:
                        out[j] = 1 + sum(1 for i in rows if values[i] is not None and values[i] > values[j])
                continue
            rest = [i for i in range(len(self.by)) if i != along and (named is None or i not in named)]
            rows = sorted(rows, key=lambda j: tuple((keys[j][i] is None, keys[j][i]) for i in [along, *rest]))
            total = None
            for n, j in enumerate(rows):
                if values[j] is not None:
                    total = (total or 0) + values[j]
                match kind:
                    case "running":
                        out[j] = total
                    case "first":
                        out[j] = values[rows[0]]
                    case "previous":
                        out[j] = values[rows[n - steps]] if n >= steps else None
                    case "next":
                        out[j] = values[rows[n + steps]] if n + steps < len(rows) else None
        return out

    def beside(self, ranked: bool, along: int | None, named: list[int] | None, keys: list[tuple]) -> list[list[int]]:
        """The rows, by position, in the groups a calculation goes within: those a rank does (`ranked`), or one that goes along a key."""
        if named is not None:
            at = named
        elif not ranked:
            at = self.lines(along)
        else:
            at = self.places() if self.frame is None or not self.frame[1] else list(self.frame[1])          # two that cut each other: within both
            if all(j in at or (self.frame is None and any(self.told(a, j) for a in at)) for j in range(len(self.by))):
                at = []
        if ranked and self.level:              # a subtotal row of a dimension ranks among its other values
            at = [i for i in at if len(self.by) - 1 not in self.made_of(i)]
        groups: dict[tuple, list[int]] = {}
        for j, k in enumerate(keys):
            groups.setdefault(tuple(k[i] for i in at), []).append(j)
        return list(groups.values())

    def shrunk(self, xs: list[Any], ns: list[Any], keys: list[tuple], within: tuple[str, ...] | None) -> list[Any]:
        """shrunk(x, n, K1, ...): each row's rate pulled towards that of the rows a rank compares it with, or of the same values of the keys named.
        The totals row, one row, has none."""
        if not self.by or self.total:
            return [None] * len(keys)
        if within is not None and not self.level and any(w not in self.by for w in within):
            raise Refused("shrunk within a key not in by")
        out: list[Any] = [None] * len(keys)
        named = None if within is None else [self.by.index(w) for w in dict.fromkeys(within) if w in self.by]
        for rows in self.beside(True, self.along(), named, self.with_told(keys)):
            for j, v in zip(rows, shrunk([xs[j] for j in rows], [ns[j] for j in rows]), strict=True):
                out[j] = v
        return out

    def payback(self, values: list[Any], targets: list[Any], keys: list[tuple]) -> list[Any]:
        """The first value of the key along (as running) whose row has running(values) >= its target, both known; the
        same in every row with the same other keys, empty when no row reaches it. Total rows have none."""
        if not self.by or self.total:
            return [None] * len(keys)
        along = self.along()
        if along is None:
            if self.level:
                return [None] * len(keys)
            raise Refused("payback without a date in by")
        self.no_line("payback")
        plain, keys = keys, self.with_told(keys)
        if self.level and self.dated_payback != (self.names()[along] not in self.steps and self.names()[along] not in self.m.axes):
            return [None] * len(keys)      # a subtotal level without the step or axis of `by`: a date where the rows have a step
        running = self.along_rows("running", values, plain)
        first: dict[tuple, Any] = {}
        for j in sorted(range(len(keys)), key=lambda j: (keys[j][along] is None, keys[j][along])):
            group = self.of_line(keys[j], along)
            if group not in first and running[j] is not None and targets[j] is not None and running[j] >= targets[j]:
                first[group] = keys[j][along]
        return [first.get(self.of_line(k, along)) for k in keys]
