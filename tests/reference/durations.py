"""The time the rows of a fact of intervals hold inside the days of an answer row (SEMANTICS section 10, `read: duration`): of
each row, for each day read, from its start or the day's midnight, the later, to its end or the next midnight, the earlier.
Added up; or, with `merge_overlaps`, the stretches of one key put together first."""
from __future__ import annotations

import datetime as dt
from typing import Any

from maratus.model import Fact, Measure

from .calendars import instant, utc_of

UNIT = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
Stretch = tuple[dt.datetime, dt.datetime]


class Held(float):
    """What one row holds: a number, its time, where rows are added up; its stretches and its key (its own number without `merge_overlaps`) else."""
    stretches: list[Stretch]
    key: Any
    unit: int


def merged(stretches: list[Stretch]) -> list[Stretch]:
    """The stretches with those that overlap or touch made one."""
    out: list[Stretch] = []
    for a, b in sorted(stretches):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def seconds(s: Stretch) -> int:
    """Whole seconds between the two, each read to its second."""
    return int((s[1].replace(microsecond=0) - s[0].replace(microsecond=0)).total_seconds())


def union(agg: str, values: list[Held]) -> float | None:
    """The time each key's stretches cover together, summed over the keys; or the longest of the stretches they make."""
    keys: dict[Any, list[Stretch]] = {}
    for v in values:
        keys.setdefault(v.key, []).extend(v.stretches)
    lengths = [seconds(s) for ss in keys.values() for s in merged(ss)]
    if agg == "covered time":
        return sum(lengths) / (values[0].unit if values else 1)
    return max(lengths) / values[0].unit if lengths else None


class Durations:
    def held_time(self, x: Measure, fact: Fact, r: dict, span: tuple, days: list[dt.date]) -> Held:
        """What the row holds on these days."""
        start, end, cap = span
        zone, by_instants = self.m.timezone or "UTC", self.by_instants(fact)
        # elapsed time: every moment on UTC's clock, an instant as it is, a clock on the wall read in the zone
        clock = (lambda w: None if w is None else utc_of(w, zone)) if by_instants else (lambda w: w)
        a, b = span.moments if by_instants else (start, end)
        if cap is not None:
            over = clock(instant(cap + dt.timedelta(days=1)))
            b = over if b is None else min(b, over)
        midnight = lambda d: clock(instant(d))
        stretches = []
        for d in days:
            lo, hi = midnight(d), midnight(d + dt.timedelta(days=1))
            stretches.append((max(a, lo), hi if b is None else min(b, hi)))
        unit = UNIT[str(x.unit).removesuffix("s")]
        out = Held(sum(seconds(s) for s in stretches) / unit)
        out.stretches, out.unit = stretches, unit
        return out
