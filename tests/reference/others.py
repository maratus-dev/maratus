"""The row of everything `limit` leaves out (`others`, SEMANTICS section 5): the groups kept, and the values the row takes from the rows beside it."""
from __future__ import annotations

import re
from typing import Any

from .nodes import formula_texts
from .request_words import _Desc
from .vocabulary import LIFECYCLE, STAGE, Refused

# what is calculated over the rows of the answer (complete(x) is not: it reads the life windows of x)
OVER_ROWS = re.compile(r"(?<![\w.])(running|first|rank|previous|next|payback|average|forecast\w*|backtest\w*|zscore|anomaly|survival\w*|expected\w*|projected\w*|shrunk|streak|current_streak)\(",
                       re.IGNORECASE)


class CutGroups:
    """Every group but the ones kept, told by the merged keys of a row."""

    def __init__(self, kept: set[tuple], merged: list[int]) -> None:
        self.kept, self.merged = kept, merged

    def __contains__(self, key: tuple) -> bool:
        return tuple(key[j] for j in self.merged) not in self.kept


class ShownGroups(CutGroups):
    """The rows shown, told by every key of the answer: those the totals row of `totals: shown` counts."""

    def __contains__(self, key: tuple) -> bool:
        return tuple(key[j] for j in self.merged) in self.kept


class Others:
    def shown_asked(self, req: dict) -> bool:
        """Whether the totals row counts the rows shown alone (`totals: shown`, where `having` or `limit` may cut rows and `others` shows no rest)."""
        spec = req.get("totals", False)
        if not isinstance(spec, bool) and spec != "shown":
            raise Refused("totals: true, false or shown")
        if spec != "shown" or not (req.get("limit") is not None or req.get("having")) or req.get("others"):
            return False
        by = req.get("by") or []
        if req.get("subtotals"):
            raise Refused("totals of the rows shown with subtotals")
        if any(d.startswith("cohort_") or d in self.steps or d in self.m.axes for d in by):
            raise Refused("totals of the rows shown by a cohort or a step of life")
        if self.merge_applies(req):
            raise Refused("totals of the rows shown where the model merges small groups")
        return True

    def total_shown(self, req: dict, rows: list[tuple]) -> tuple:
        """The totals row over the rows shown (`rows`): the measures over the facts' rows of their keys, merged into one row."""
        width = len(req["by"])
        held, self.merges = self.merges, True
        self.only, self.total = ShownGroups({r[:width] for r in rows}, list(range(width))), True
        try:
            return self._answer({**req, "fill": False})[-1][:-1]
        finally:
            self.merges, self.only, self.total = held, None, False

    def level_over_time(self, i) -> None:
        """Refuses a level read on a day of each period in a row over several periods of the rows shown."""
        timed = [j for j in self.kept(i) if self.by[j] not in self.m.dimensions and self.by[j] not in STAGE and self.by[j] not in LIFECYCLE]
        level = self.state(i) or self.m.measures[i.measure].kind == "stock"
        if level and not self.is_empty(i) and set(timed) & set(self.merging[1]):
            raise Refused("a level added up over the periods shown")

    def others_asked(self, req: dict) -> bool:
        """Whether the request has the row of the others; refused as the request is."""
        spec = req.get("others", False)
        if not isinstance(spec, bool):
            raise Refused("others: true or false")
        if not spec:
            return False
        if req.get("limit") is None:
            raise Refused("others without limit")
        if any(req.get(k) for k in ("having", "subtotals", "candidates")):
            raise Refused("others with having, subtotals or candidates")
        if isinstance(req.get("fill"), list):
            raise Refused("others with declared values as rows")
        if not self.merged_keys(req.get("by") or []):
            raise Refused("others without a dimension in by")
        if self.merge_applies(req):
            raise Refused("others where the model merges small groups")
        return True

    def merged_keys(self, by: list[str]) -> list[int]:
        """The positions of the keys a merge empties: dimensions and stages."""
        return [j for j, d in enumerate(by) if d in self.m.dimensions or d in STAGE or d in LIFECYCLE]

    def cut_groups(self, sub, req: dict, nodes: list) -> tuple[CutGroups, list[int]]:
        """The groups that are not among the first `limit` rows of the request by the merged keys alone (without the keys of time as a subtotal
        row is), in the order of `sort` and then of the keys. `sub`: an evaluator for that request."""
        merged = self.merged_keys(self.by)
        if not merged:                       # the totals row
            return CutGroups(set(), []), []
        by, measures = [self.by[j] for j in merged], list(req["measures"])
        sort, limit = self.sort_and_limit(req)
        sort = [(c, desc) for c, desc in sort if c in by or c in measures]
        timed = len(by) < len(self.by)
        if timed and any(OVER_ROWS.search(formula_texts(nodes[measures.index(c)])) for c, _ in sort if c in measures):
            raise Refused("others chosen by a calculation over the rows of the answer")
        sub.sample, sub.scaling, sub.guards, sub.fill_to = self.sample, self.scaling, self.guards, self.fill_to
        sub.windowless, sub.level, sub.shown = True, timed, len(measures)
        rows = sub._answer({k: v for k, v in req.items() if k not in ("totals", "sort", "limit", "others")} | {"by": by, "fill": False})

        def place(r: tuple) -> tuple:
            def of(v: Any, desc: bool = False) -> tuple:
                v = round(v, 6) if isinstance(v, float) else v
                return (v is None, _Desc(v) if desc and v is not None else v)
            named = [of(r[by.index(c)] if c in by else r[len(by) + measures.index(c)], desc) for c, desc in sort]
            return (*named, *(of(r[j]) for j, d in enumerate(by) if d not in [c for c, _ in sort]))
        return CutGroups({r[:len(by)] for r in sorted(rows, key=place)[:limit]}, merged), merged

    def beside_merge(self, node) -> bool:
        """Whether an instance or a nested measure is broken down by keys the merge leaves alone (a share's `revenue@total`): the row of the others
        has its value as the rows beside it have."""
        if self.merging is None or not isinstance(self.merging[0], CutGroups) or node[0] not in ("inst", "nest"):
            return False
        kept = self.kept(node[1]) if node[0] == "inst" else self.nest_kept(node[2])
        return not set(kept) & set(self.merging[1])
