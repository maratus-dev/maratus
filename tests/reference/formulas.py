"""The values of a resolved measure in the rows of the answer (SEMANTICS sections 3, 5 and 7)."""
from __future__ import annotations

import re
from typing import Any

from .calculator import calc, divided
from .forecast_math import ANOMALY_CALL, BACKTEST_CALL, FORECAST_CALL, words_after
from .nodes import deep, windowed_nest
from .rounding import places, rounded
from .vocabulary import FIXED, GRAINS, Refused


class Formulas:
    def evaluate(self, node, keys: list[tuple]) -> list[Any]:
        """The values of a node in the rows: scaled back in a sampled answer; an instance (a nested measure, one of another
        anchor) is empty in a row of a cell not lived (projected(x) estimates those from the cells lived)."""
        out = self._evaluate(node, keys)
        if node[0] in ("inst", "nest"):
            out = self.in_gaps(node, keys, self.scaled(node, out))
            planned = any(self.m.facts[self.m.measures[i.measure].fact].ahead for i in deep(node))       # known before its day
            out = self.lived_cells(node, keys, out if planned else self.past_known(node, keys, out))
        if self.estimates and (node[0] in ("inst", "nest") or self.anchored(node) is not None):
            out = [None if k in self.estimates else v for k, v in zip(keys, out)]
        return out

    def past_plan(self, keys: list[tuple], ignored) -> set[tuple]:
        """The rows a forecast adds past `period`: no days a plan is counted on (one that ignores `period` is)."""
        if self.period is None or self.filled() == self.period or "period" in ignored:
            return set()
        dated = [j for j, d in enumerate(self.names()) if d in GRAINS]
        return {k for k, told in zip(keys, self.with_told(keys)) if any(told[j] is not None and told[j] > self.period[1] for j in dated)}

    def _evaluate(self, node, keys: list[tuple]) -> list[Any]:
        if self.only is not None and self.merging is not None and node[0] == "inst":
            self.level_over_time(node[1])
        if self.beside_merge(node):         # by keys `others` leaves alone: the value the rows beside the merged one have
            held, memo, self.merging, self.memo = self.merging, self.memo, None, {}
            try:
                return self._evaluate(node, keys)
            finally:
                self.merging, self.memo = held, memo
        if self.merging is not None and ((node[0] == "nest" and not self.merges_inside(node)) or (node[0] == "inst" and node[1].window)
                                         or self.anchored(node) is not None):
            return [None] * len(keys)     # a window, another anchor, a nested measure by fewer keys: empty in the row of the merged small groups
        if (under := self.anchored(node)) is not None:    # counted in an inner answer of the kept keys under its anchor
            sub, inner, js = under
            # the rows after as_of as the answer knows them now: the inner answer may have been made before they were
            # (while the answer's keys were looked for), and a sum or a count without rows there is empty; with rows
            # there (`@ignore(period)` in the rows a forecast adds past `period`) it has their value, as a measure of the
            # anchor in use has (until 14 Dec 2026 every such row was emptied: 88.6 in the engine, empty here)
            whole = len(js) == len(self.by)
            sub.after, sub.late = (self.after, self.late) if whole else (set(), set())
            return sub.evaluate(inner, [tuple(k[j] for j in js) for k in keys])
        if node[0] == "nest":
            (_, agg, _), ctx = node[1], node[2]
            vals, kept = self.nest_values(node, keys), self.nest_kept(ctx)
            zero = 0 if agg in ("sum", "count") else None
            late = self.past_plan(keys, ctx.ignore) if self.nest_ahead(node) else self.late | self.after          # groups of a plan are there after as_of too
            if windowed_nest(node):        # as a windowed measure: its value in any row, empty where nothing is known
                out = self.nest_unknown(node, keys, [vals.get(tuple(k[j] for j in kept), zero) for k in keys])
            else:
                out = [vals.get(tuple(k[j] for j in kept), None if k in late and len(kept) == len(self.by) else zero) for k in keys]
            if ctx.shift and ctx.shift[1] not in FIXED and not windowed_nest(node):    # no day before (30 March, a month back): empty
                days = [*(j for j in kept if self.by[j] in ("day", "cohort_day")), *self.told_days(kept)]
                out = [None if self.no_day(k, days, tuple(ctx.shift)) else v for k, v in zip(self.with_told(keys), out)]
            return self.nest_too_young(node, keys, out)
        if node[0] == "inst" and node[1].window:
            if self.is_empty(node[1]):
                return [None] * len(keys)
            return self.unknown(node[1], keys, self.windowed(node[1], keys))
        if node[0] == "inst":
            i = node[1]
            empty, groups = self.values(i)
            if empty:
                return [None] * len(keys)
            zero = 0 if (i.per[1] if i.per else self.m.measures[i.measure].agg) in ("sum", "count", "count_distinct", "covered time") else None
            whole = len(self.kept(i)) == len(self.by)
            after = self.past_plan(keys, i.ignore) if self.m.facts[self.m.measures[i.measure].fact].ahead else self.late | (self.after if not self.state(i) else set())
            out = [groups.get(self.project(i, k), None if whole and k in after else zero) for k in keys]   # rows there: their value
            out = self.too_young(i, keys, self.unknown(i, keys, self.no_day_before(i, keys, out)))
            if self.blank:                                   # a dimension from a measure: an entity the base measure leaves out
                drop = self.left_out(i)
                out = [None if k[0] in drop else v for k, v in zip(keys, out)]
            return out
        if node[0] == "compare":         # now minus then; the change over then (empty where then is 0)
            now, then = self.evaluate(node[2], keys), self.evaluate(node[3], keys)
            if node[1] == "delta":
                return [None if a is None or b is None else a - b for a, b in zip(now, then)]
            return [None if a is None or b is None or b == 0 else (a - b) / b for a, b in zip(now, then)]
        if node[0] == "share":
            part, whole = self.evaluate(node[1], keys), self.evaluate(node[2], keys)
            return [None if p is None or w is None or w == 0 else p / w for p, w in zip(part, whole)]
        if node[0] == "guard":           # the value where the condition is true; false or unknown: empty
            scaling, self.scaling = self.scaling, False      # a sample's guard reads the sample as it is (SEMANTICS 12)
            try:
                ok = self.evaluate(node[1], keys)
            finally:
                self.scaling = scaling
            value = self.evaluate(node[2], keys)
            return [v if c is True else None for c, v in zip(ok, value)]
        text, parts = node[1], node[2]
        names = [f"__m{j}" for j in range(len(parts))]
        expr, last = "", 0
        for (s, e, _), name in zip(parts, names):
            expr, last = expr + text[last:s] + name, e
        expr += text[last:]
        cols, runs = [self.evaluate(p, keys) for _, _, p in parts], self.streak_reads(expr, parts)
        for m in re.finditer(r"(?<![\w.])(running|first|rank|previous|next)\((-?)\s*(__m\d+)((?:\s*,\s*\w+)*)\s*\)", expr, re.IGNORECASE):   # over the rows of the answer
            kind, args = m[1].lower(), [w.strip() for w in m[4].split(",")[1:]] if m[4] else []
            steps = int(args.pop(0)) if kind in ("previous", "next") and args and args[0].isdigit() else 1
            levels = kind == "rank" and bool(args) and args[-1] == "all_levels"
            within = tuple(args[:-1] if levels else args) or None
            if kind == "rank" and within == ("all",):       # over every row of the answer
                within = ()
            values = cols[names.index(m[3])]
            if kind == "rank" and names.index(m[3]) < len(parts):        # among the values an answer shows
                start, end, _ = parts[names.index(m[3])]
                values = [rounded(v, places(self.m.measures, re.sub(r"\s", "", text[start:end]))) for v in values]
            if m[2]:                     # rank(-x): the smallest first
                values = [None if v is None else -v for v in values]
            names.append(f"__w{len(names)}")
            cols.append([None] * len(keys) if self.merging is not None and self.only is None       # over the rows of the answer: not in the row is_other
                        else values if levels and self.stacked else self.along_rows(kind, values, keys, within, steps))
            expr = expr.replace(m[0], names[-1], 1)
        for m in re.finditer(r"(?<![\w.])payback\((__m\d+),\s*(__m\d+|\d+(?:\.\d+)?)\)", expr, re.IGNORECASE):
            names.append(f"__w{len(names)}")
            target = cols[names.index(m[2])] if m[2] in names else [float(m[2])] * len(keys)          # a number: the same in every row
            cols.append([None] * len(keys) if self.merging is not None else self.payback(cols[names.index(m[1])], target, keys))
            expr = expr.replace(m[0], names[-1], 1)
        for m in re.finditer(r"(?<![\w.])shrunk\((__m\d+),\s*(__m\d+)((?:\s*,\s*\w+)*)\s*\)", expr, re.IGNORECASE):
            names.append(f"__w{len(names)}")
            within = tuple(w.strip() for w in m[3].split(",")[1:]) or None
            if within is not None and "all" in within:        # every row of the answer
                if len(within) > 1:
                    raise Refused("shrunk over every row and within a key")
                within = ()
            cols.append([None] * len(keys) if self.merging is not None else self.shrunk(cols[names.index(m[1])], cols[names.index(m[2])], keys, within))
            expr = expr.replace(m[0], names[-1], 1)
        for m in FORECAST_CALL.finditer(expr):
            names.append(f"__w{len(names)}")
            params = words_after(m[5])
            cols.append(self.forecast(m[1] or "", cols[names.index(m[2])], keys, int(m[3]), m[4].lower(), params, parts[int(m[2][3:])][2]))
            expr = expr.replace(m[0], names[-1], 1)
        for m in BACKTEST_CALL.finditer(expr):
            names.append(f"__w{len(names)}")
            params, k = words_after(m[5]), 1
            if len(params) > 1 and params[-2] == "folds":
                params, k = params[:-2], int(params[-1])
            values = cols[names.index(m[2])]
            errors = [self.backtest(m[1].lower(), values, keys, int(m[3]), m[4].lower(), params, parts[int(m[2][3:])][2], i, k) for i in range(k)]
            cols.append([None if None in e else sum(e) / k for e in zip(*errors, strict=True)])
            expr = expr.replace(m[0], names[-1], 1)
        for m in ANOMALY_CALL.finditer(expr):
            names.append(f"__w{len(names)}")
            words = re.findall(r"\w+", m[5].lower())
            side = "above" if "above" in words else "below" if "below" in words else ""
            cols.append(self.anomaly(cols[names.index(m[2])], keys, int(m[3]), float(m[4]) if m[4] else None, "mad" in words, parts[int(m[2][3:])][2],
                                     m[1].lower(), side))
            expr = expr.replace(m[0], names[-1], 1)
        lives = lambda name: self.reads(parts[int(name[3:])][2])          # the instances and nested measures a measure __m<n> reads
        for m in re.finditer(r"(?<![\w.])complete\((__m\d+)\)", expr, re.IGNORECASE):
            names.append(f"__w{len(names)}")
            cols.append([None] * len(keys) if self.merging is not None else self.complete(lives(m[1]), keys))
            expr = expr.replace(m[0], names[-1], 1)
        for m in re.finditer(r"(?<![\w.])average\((__m\d+)(?:, (__m\d+))?\)", expr, re.IGNORECASE):
            names.append(f"__w{len(names)}")
            weights = cols[names.index(m[2])] if m[2] else None
            cols.append([None] * len(keys) if self.merging is not None else self.average(cols[names.index(m[1])], weights, self.complete(lives(m[1]), keys), keys))
            expr = expr.replace(m[0], names[-1], 1)
        expr = self.streaks(expr, runs, names, cols, keys)
        if self.estimates:               # a calculation is empty in a row of a cell not lived (but survival and projected)
            cols = [c if j < len(parts) else [None if k in self.estimates else v for k, v in zip(keys, c)] for j, c in enumerate(cols)]
        for m in re.finditer(r"(?<![\w.])survival(_low|_high)?\((__m\d+)(?:, (__m\d+))?(?:, ([\d.]+))?\)", expr, re.IGNORECASE):
            names.append(f"__w{len(names)}")
            starts = cols[names.index(m[3])] if m[3] else None
            band = (m[1] or "")[1:] or None
            if (m[4] is not None and band is None) or (m[4] is not None and float(m[4]) not in (0.8, 0.9, 0.95, 0.99)):
                raise Refused("a band's level")
            cols.append(self.chain("survival", cols[names.index(m[2])], starts, self.complete(lives(m[2]), keys), keys, band, float(m[4] or 0.95)))
            expr = expr.replace(m[0], names[-1], 1)
        for m in re.finditer(r"(?<![\w.])projected(_low|_high)?\((__m\d+)(?:,\s*tail,\s*(\d+))?(?:,\s*([\d.]+))?\)", expr, re.IGNORECASE):
            names.append(f"__w{len(names)}")
            band = (m[1] or "")[1:] or None
            if (m[4] is not None and band is None) or (m[4] is not None and float(m[4]) not in (0.8, 0.9, 0.95, 0.99)):
                raise Refused("a band's level")
            if m[3] is not None and not 1 <= int(m[3]) <= 100:
                raise Refused("a tail of 1 to 100 steps")
            cols.append(self.chain("projected", cols[names.index(m[2])], None, self.complete(lives(m[2]), keys), keys, band, float(m[4] or 0.95),
                                   tail=m[3] is not None))
            expr = expr.replace(m[0], names[-1], 1)
        if re.search(r"(?<![\w.])(running|first|rank|previous|next|payback|complete|average|forecast\w*|backtest\w*|zscore|anomaly|survival\w*|projected\w*|shrunk)\(",
                     expr, re.IGNORECASE):
            raise Refused("a calculation over the answer of something other than one measure")
        return calc(self.con, divided(expr), names, list(zip(*cols)) if cols else [()] * len(keys))
