"""What a nested measure needs around its inner answer: kept keys, the frame of its windows, empty rows (SEMANTICS sections 4 and 5)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Any

from .nodes import instances, nests, over_dates, windowed_nest
from .vocabulary import GRAINS, Ctx, Inst, day_reached


class Nested:
    # a nested measure over a formula (or per a calendar grain): an inner answer broken down by `per` too
    def nest_kept(self, ctx: Ctx) -> list[int]:
        return [j for j, d in enumerate(self.by) if not ctx.every and (ctx.whole is None or d not in ctx.whole) and (ctx.keep is None or d in ctx.keep)]

    def nest_makes_rows(self, node) -> bool:
        """... one with a window over dates makes none where the model's small groups are merged (as a windowed measure); among the
        groups of another (frame) one that lifts only `period` makes them too."""
        ctx = node[2]
        dated = self.frame is not None or not ((over_dates(node) and (self.merges or self.windowless)) or ("period" in ctx.ignore and self.period is not None and not self.lifted))
        return (len(self.nest_kept(ctx)) == len(self.by) and not any(d in self.filters for d in ctx.ignore) and self.own_trees(ctx.ignore) == self.request_trees
                and dated)

    # --- a nested measure with a window over dates (docs/design/nested-contexts.md): the groups of each row's window
    def frame_for(self, kept: list[int], keys: Iterable[tuple] | None = None) -> tuple[frozenset[tuple], list[int]] | None:
        """The frame of an inner answer by the keys at `kept`: the calendar keys of the answer's rows the windows under it
        end on, and their positions among `kept`. Read from `keys`, the rows of this answer, or from this answer's own
        frame (None without one: no window ends on a row)."""
        if keys is None and self.frame is None:
            return None
        have = [j for j in kept if (self.by[j] in GRAINS if self.frame is None else j in self.frame[1])]
        rows = keys if self.frame is None else ({j: v for j, v in zip(self.frame[1], e)} for e in self.frame[0])
        return frozenset(tuple(k[j] for j in have) for k in rows or ()), [kept.index(j) for j in have]

    def window_groups(self, i: Inst, frame: tuple[Iterable[tuple], list[int]] | None = None) -> list[tuple]:
        """The keys a windowed measure may have rows for: each calendar key of `frame` (among the groups of a nested measure with a window
        over dates, those of the answer's rows) with every other key of the measure's rows (those in the window stay)."""
        ends, at = frame or self.frame
        others = {tuple(v for j, v in enumerate(key) if j not in at) for key, _, _ in self.rows(i)}
        out = []
        for e in ends:
            for o in others:
                end, rest = iter(e), iter(o)
                out.append(tuple(next(end) if j in at else next(rest) for j in range(len(self.by))))
        return out

    def nest_unknown(self, node, keys: list[tuple], values: list[Any]) -> list[Any]:
        """A nested measure with a window over dates is empty, not 0, in a row that starts after the last day its windows
        read (the end of `period`, as_of, its facts' last day of data; over a life window the last cohort day old enough),
        as a windowed measure is (in_window)."""
        ctx = node[2]
        span = None if "period" in ctx.ignore else self.period
        back = day_reached(ctx.life) if ctx.life else 0
        cap = min(span[1], self.as_of) if span else self.as_of
        cap = self.known_under(node, min(cap, self.as_of - dt.timedelta(days=back)), back)
        if self.later(node):
            cap = self.last_old(node, ctx.life, span)[1]
        if span and span[0] > cap:
            return [None] * len(values)
        dated = [j for j in self.nest_kept(ctx) if self.by[j] in GRAINS]
        return [None if any(k[j] is not None and k[j] > cap for j in dated) else v for k, v in zip(keys, values)]

    # --- a nested measure in the row of the merged small groups (docs/design/nested-contexts.md)
    def other_anchor(self, node) -> bool:
        """Whether a nested measure, or a measure under it, counts its lives from another anchor than the one in use."""
        return bool(self.moved_anchor(node[2].anchor) or any(self.moved_anchor(i.anchor) for i in instances(node[3]))
                    or any(self.other_anchor(n) for n in nests(node[3])))

    def merges_inside(self, node) -> bool:
        """Whether a nested measure has a value in the row of the merged small groups: it makes rows of the answer (every
        key kept, the request's filters) and nothing under it is of another anchor. Its groups there are the values of
        `per` over all the small groups of the row, each counted again as the row's measures are."""
        return self.nest_makes_rows(node) and not self.other_anchor(node)

    def nest_too_young(self, node, keys: list[tuple], values: list[Any]) -> list[Any]:
        """too_young() of a nested measure with a life window: empty, not 0 (nor the nested aggregate over no groups), in a
        row whose cohorts are all too young for it."""
        ctx = node[2]
        if not ctx.life or windowed_nest(node):
            return values
        span = None if "period" in ctx.ignore else self.period
        cap = min(span[1], self.as_of) if span else self.as_of
        back = day_reached(ctx.life)
        own = cap = self.known_under(node, min(cap, self.as_of - dt.timedelta(days=back)), back)     # by its facts' last days of data too
        if self.later(node):
            own, cap = self.old_cohorts(node, ctx.life, span)
        if (span and self.period[0] > cap) or (self.cohort and self.cohort[0] > own):
            return [None] * len(values)
        dated = [(j, own if self.by[j].startswith("cohort_") else cap) for j in self.nest_kept(ctx) if self.by[j] in GRAINS or self.by[j].startswith("cohort_")]
        return [None if any(k[j] is not None and k[j] > c for j, c in dated) else v for k, v in zip(keys, values)]
