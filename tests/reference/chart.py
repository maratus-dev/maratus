"""The points of a chart (`chart`, SEMANTICS section 5): the rows of an answer that a line chart of a width needs."""
from __future__ import annotations

from typing import Any

from .request_words import along, subsets, subtotals
from .vocabulary import CLOCKS, GRAINS, Refused


class Points:
    """The rows of an answer thinned to the points of its lines."""

    def points(self, req: dict, rows: list[tuple]) -> list[tuple]:
        """The rows kept of an answer (its keys, its columns, then the flags of the total rows), each with chart_rows, the number of
        rows before, in front of those flags."""
        by, width = list(req.get("by") or []), req["chart"]
        if not isinstance(width, dict) or set(width) != {"width"} or type(width["width"]) is not int or not 1 <= width["width"] <= 10_000:
            raise Refused("chart: the width of the plot")
        width = width["width"]
        axis = [j for j, d in enumerate(by) if d not in self.m.dimensions and (d in GRAINS or d in CLOCKS)]
        if len(axis) != 1 or any(req.get(k) for k in ("limit", "candidates", "sort_groups")):
            raise Refused("chart: along one key of a date, without limit")
        sets = subsets(req.get("subtotals", False), by)
        subs = [] if sets is not None else subtotals(along(req.get("subtotals", False), by), by, None)
        at, flags = axis[0], len(self.total_flags(req, subs, sets))
        def step(v: Any) -> int:                       # days, hours or minutes from one day of the calendar
            day = (v.date() if by[at] in CLOCKS else v).toordinal()
            return day if by[at] not in CLOCKS else day * 24 + v.hour if by[at] == "hour" else (day * 24 + v.hour) * 60 + v.minute
        points = [r for r in rows if r[at] is not None]
        first, last = min((step(r[at]) for r in points), default=0), max((step(r[at]) for r in points), default=0)
        lines: dict[tuple, list[tuple]] = {}
        for r in points:                               # a line: the other keys, the merged row's flag, the total rows' flags
            lines.setdefault((*(v for j, v in enumerate(r[:len(by)]) if j != at), *([r[self.other_at]] if self.other_at is not None else []),
                              *r[len(r) - flags:]), []).append(r)
        shown = len(req["measures"]) * (3 if self.sample is not None else 1)       # the values, then the low and the high end of each interval
        kept: set[tuple] = {r for r in rows if r[at] is None}
        for line in lines.values():
            if len(line) <= 4 * width:
                kept |= {*line}
                continue
            columns: dict[int, list[tuple]] = {}
            for r in sorted(line, key=lambda r: r[at]):
                x = step(r[at])
                columns.setdefault(width - 1 if x == last else width * (x - first) // (last - first), []).append(r)
            for column in columns.values():
                kept |= {column[0], column[-1]}
                for j in range(len(by), len(by) + shown):
                    if known := [r for r in column if r[j] is not None]:       # min and max keep the first of equal ones
                        kept |= {min(known, key=lambda r: r[j]), max(known, key=lambda r: r[j])}
        return [(*r[:len(r) - flags], len(rows), *r[len(r) - flags:]) for r in rows if r in kept]
