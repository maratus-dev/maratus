"""A request's rows with totals and subtotals, and the one pass that computes them (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
import math
import re
import statistics
from typing import Any

from .calculator import calc, divided
from .calendars import period_spec, relative
from .forecast_math import FORECAST_CALL, words_after
from .nodes import formula_texts, projected_parts, projects
from .request_words import (
    JOINS,
    _day_of,
    _iso_day,
    along,
    is_flag,
    level_rank,
    passes,
    subsets,
    subtotals,
    tree_conjuncts,
    tree_dims,
    tree_leaves,
    used,
    whole_call,
)
from .resolver import Resolver
from .rounding import as_shown, places, rounded
from .vocabulary import CLOCKS, GRAINS, LIFECYCLE, ON_DATE, PARTS, STAGE, Inst, Refused


def words(m, name: str) -> bool:
    """Is the measure a formula whose value is text (SEMANTICS section 3): a CASE with a text among its branches, or another
    such formula named whole?"""
    text = str(m.measures[name].expr or "").strip() if name in m.measures and m.measures[name].agg is None else ""
    if text in m.measures and text != name:
        return words(m, text)
    return text.upper().startswith("CASE") and "'" in text


class Totals:
    def answer_rows(self, req: dict) -> list[tuple]:
        formulas = req.get("formulas") or {}
        # the factors a forecast chooses (auto), in columns of their own after the intervals: how many each shown measure has
        self.factored: dict[str, int] = {}
        for n in req.get("measures") or []:
            calls = [m for f in used(formulas, [n]) for m in FORECAST_CALL.finditer(formulas[f]) if "auto" in (m[5] or "").lower() or m[4].lower() == "auto"]
            if len(calls) > 1:
                raise Refused("two forecasts whose factors are chosen in one measure")
            if calls and "season" in words_after(calls[0][5]):         # the season found: a column after the factors chosen, -10 - their number
                self.factored[n] = -10 - (3 if words_after(calls[0][5])[0] == "auto" else 0)
            elif calls:       # the method chosen (forecast(x, n, auto)): one column of text, -1; with the smoothing methods, its factors after it, -5
                self.factored[n] = -5 if "smoothing" in words_after(calls[0][5]) else {"smooth": 1, "holt": 2, "theta": 1, "croston": 2, "croston_sba": 2,
                                                                                       "auto": -1}.get(calls[0][4].lower(), 3)
        self.merges = self.others_asked(req) or self.merge_applies(req)
        shown_alone = self.shown_asked(req)
        having = {n: spec if isinstance(spec, dict) else {"in": spec} for n, spec in (req.get("having") or {}).items()}
        dated = not any(d in self.steps or d in self.m.axes for d in req.get("by") or []) and any(
            d in GRAINS or (d.startswith("cohort_") and d[7:] in GRAINS) for d in req.get("by") or [])
        self.dated_payback = dated
        shown = list(req["measures"])
        if any(req.get(k) for k in ("intervals", "sample", "approximate")) and any(words(self.m, n.split("@")[0]) for n in shown):
            raise Refused("intervals, a sample or approximate counts of a measure that is text")
        hidden = [n for n in having if n not in shown]          # `having` on a measure the answer does not show: computed, then dropped
        for name, spec in having.items():
            text = self.m.measures[name.split("@")[0]].expr if name.split("@")[0] in self.m.measures else None
            told = [v for k in ("in", "not") for v in (spec.get(k) if isinstance(spec.get(k), list) else [spec.get(k)])]
            if words(self.m, name.split("@")[0]) and (set(spec) - {"in", "not", "empty"} or any(v is not None and not isinstance(v, str) for v in told)):
                raise Refused(f"having on {name}: text is compared with words")
            if any(isinstance(v, bool) for v in told) and not is_flag(self.m, name.split("@")[0]):
                raise Refused(f"having on {name}: a number, not true or false (a flag is a formula that compares)")
            given = [v for k in ("in", "not", "between", "gt", "gte", "lt", "lte") if k in spec
                     for v in (spec[k] if isinstance(spec[k], list) else [spec[k]]) if v is not None]
            days = [v for v in given if isinstance(v, str)]
            if text and whole_call("payback", text):
                if days and not all(re.fullmatch(r"\d{4}-\d\d-\d\d", v) and _iso_day(v) for v in days):
                    raise Refused(f"having on {name}: not a date")
                if dated and len(days) < len(given):
                    raise Refused(f"having on {name}: payback gives a date, not a number")
                if not dated and days:
                    raise Refused(f"having on {name}: payback gives a step, not a date")
                having[name] = {k: ([_day_of(x) for x in v] if isinstance(v, list) else _day_of(v)) for k, v in spec.items()}
            elif days and not words(self.m, name.split("@")[0]):
                raise Refused(f"having on {name}: a measure's value is compared with numbers")
        width = len(req.get("by") or [])
        every = [*shown, *hidden]
        by = list(req.get("by") or [])
        sets = subsets(req.get("subtotals", False), by)
        subs = [] if sets is not None else subtotals(along(req.get("subtotals", False), by), by, req.get("limit"))
        if sets and req.get("sort_groups"):
            raise Refused("sort_groups with subtotals over subsets of `by`")
        self.stacked = bool(req.get("totals") or subs or sets)
        levels = {n: keys for n in every if (keys := level_rank(formulas.get(n.split("@")[0], ""))) is not None} if self.stacked else {}
        if shown_alone and levels:
            raise Refused("totals of the rows shown beside a rank over every level")
        if any(n in levels for n in hidden):
            raise Refused("having on a rank over every level not shown")
        # after all the measures the intervals of each (a sample), of the shown ones kept; then is_few_sampled (of the
        # shown ones) and the flag is_estimate
        ends, ranged = (2 * len(every), 2 * len(shown)) if self.sample is not None else (0, 0)
        self.shown = len(shown)
        self.other_at = width + len(shown) + ranged + (self.sample is not None) if self.merges else None
        kept = lambda rows: [(*r[:width + len(shown)], *r[width + len(every):width + len(every) + ranged], *r[width + len(every) + ends:]) for r in rows
                             if all(passes(spec, r[width + every.index(n)]) for n, spec in having.items() if n not in levels)]
        wide = {**req, "measures": every}
        if not self.stacked:
            return kept(self._answer(wide))
        if req.get("totals") and not by:
            raise Refused("totals without by")
        # the dimensions some subtotal row adds up: a flag each
        rolled = by[by.index(subs[0]) + 1:] if subs else [d for j, d in enumerate(by) if any(j not in k for k in sets)] if sets else []
        self.calls = {}
        body = self._answer(wide)
        summing = self.summed_measures(req, shown, hidden, levels) if self.projecting else {}
        if summing and sets:
            raise Refused("projected in the total rows of subsets of `by`")
        cells, self.bd_estimates = [r[:width] for r in body], set(self.estimates)
        rows = [(*r, *(False for _ in rolled), *([False] if req.get("totals") else [])) for r in kept(body)]
        depth = [frozenset(range(width))] * len(rows)     # the keys of `by` each row keeps: the others are added up in it
        # total rows count every row, also the ones `having` leaves out, computed again: along `by` the request with `by`
        # cut after each subtotal's dimension, over subsets the request by each subset's keys
        if shown_alone:
            cut = self.ordered(req, rows, *self.sort_and_limit(req)) if rows else []
            return [*rows, (*self.total_shown(req, cut), True)]
        cuts = [tuple(range(by.index(d) + 1)) for d in subs] if not sets else sets
        for k in [*cuts, *([()] if req.get("totals") else [])]:
            s = len(k)
            self.total, self.level = s == 0, s > 0
            level_rows = self._answer({**req, "by": [by[j] for j in k]})
            if summing:          # projected(x): the sum of the cells under the row; a group with no row of the level's gets one
                level_rows = self.summed_rows(level_rows, s, len(body[0]) - width - 1 if body else len(shown), shown, summing, cells)
            for r in level_rows:
                keys = [r[k.index(j)] if j in k else None for j in range(width)]
                rows.append((*keys, *r[s:], *(by.index(d) not in k for d in rolled), *([s == 0] if req.get("totals") else [])))
                depth.append(frozenset(k))
        self.total = self.level = self.stacked = False
        for n, keys in levels.items():            # ranked among the rows of every level: within the keys' values, a key added up apart from an empty one
            j = width + shown.index(n)
            at = [by.index(k) for k in keys]
            ranked = [None if r[j] is None else 1 + sum(1 for o, od in zip(rows, depth) if o[j] is not None and o[j] > r[j]
                                                        and all(o[a] == r[a] and (a in od) == (a in rd) for a in at)) for r, rd in zip(rows, depth)]
            rows = [(*r[:j], v, *r[j + 1:]) for r, v in zip(rows, ranked)]
        return [r for r in rows if all(passes(having[n], r[width + shown.index(n)]) for n in levels if n in having)]

    def summed_measures(self, req: dict, shown: list[str], hidden: list[str], levels: dict) -> dict[int, tuple[str, int]]:
        """The shown measures whose total rows sum projected cells: position -> (the formula with each call as __c<k>, the
        number of calls); refused as the engine refuses them (a rank among every level, `having` on a measure not shown,
        a formula that reads more than projected calls and numbers)."""
        if levels:
            raise Refused("a rank among every level with projected in total rows")
        if hidden:
            raise Refused("having on a measure not shown with projected in total rows")
        out = {}
        r = Resolver(self.m, self.period, self.as_of, self.guards)
        for j, name in enumerate(shown):
            node = r.ref(name)
            if not projects(node):
                continue
            if node[0] in ("inst", "nest", "compare", "share", "guard"):
                raise Refused("projected under a modifier in total rows")
            text, parts = node[1], node[2]
            calls, n, k = [], 0, 0
            for mt in re.finditer(r"(?<![\w.])projected(?:_low|_high)?\(", text, re.IGNORECASE):
                if mt.start() < n:
                    continue
                depth, e = 1, mt.end()
                while depth:
                    depth += {"(": 1, ")": -1}.get(text[e], 0)
                    e += 1
                calls.append((mt.start(), e))
                n = e
            outside = [(s0, e0) for s0, e0, _ in parts if not any(a <= s0 and e0 <= b for a, b in calls)]
            out_text, last = "", 0
            for a, b in calls:
                out_text, last = out_text + text[last:a] + f"__c{k}", b
                k += 1
            out_text += text[last:]
            words = {w.lower() for w in re.findall(r"[A-Za-z_]\w*", out_text)} - {f"__c{c}" for c in range(k)}
            if outside or words - {"nullif", "coalesce", "greatest", "least", "abs", "round", "case", "when", "then", "else", "end", "and", "or",
                                   "not", "null", "between", "is", "true", "false"}:
                raise Refused("projected next to other measures in a total row")
            out[j] = (out_text, k)
        return out

    def summed_rows(self, rows: list[tuple], s: int, blank: int, shown: list[str], summing: dict, cells: list[tuple]) -> list[tuple]:
        """The rows of a level keeping s keys: each summed measure its formula over the sums of its calls over the cells of
        the breakdown under the row, is_estimate true when one of them is an estimate; a group of cells without a row of the
        level gets one (its other measures empty). `blank`: the columns of a row after its keys, but is_estimate."""
        groups = {k[:s] for k in cells}
        have = {r[:s] for r in rows}
        rows = [(*r, False) for r in rows]                        # is_estimate, after the other flags of the row
        rows += [(*g, *([None] * blank), False) for g in sorted(groups - have, key=lambda g: tuple((v is None, v) for v in g))]
        out = []
        for r in rows:
            g = r[:s]
            under = [k for k in cells if k[:s] == g]
            vals = list(r)
            for j, (text, ncalls) in summing.items():
                got = [self.summed_call(self.calls[shown[j]][c], under, s) for c in range(ncalls)]
                vals[s + j] = calc(self.con, divided(text), [f"__c{c}" for c in range(ncalls)], [tuple(got)])[0] if ncalls else None
                vals[s + j] = rounded(vals[s + j], places(self.m.measures, shown[j]))
            vals[-1] = any(k in self.bd_estimates for k in under)
            out.append(tuple(vals))
        return out

    def summed_call(self, call: dict, under: list[tuple], s: int) -> Any:
        """A projected call in a total row over the cells `under` it: the sum of its values (empty when an estimate's is);
        of a bound, that sum -+ z times the square root of Mack's squared error of a total (the cells' own errors and the
        covariance of each two cells of a curve: v_i v_j times the parameter terms of the steps after the later of their
        cohorts' last lived steps up to the earlier cell's, and for two cells of one cohort the process error they share
        too: v_i v_j times the relative squared error of the earlier one)."""
        at = {k: n for n, k in enumerate(call["keys"])}
        rows = [at[k] for k in under if k in at]
        v = call["v"]
        if any(call["keys"][n] in self.bd_estimates and v[n] is None for n in rows):
            return None
        vals = [v[n] for n in rows if v[n] is not None]
        total = float(sum(vals)) if vals else None
        if call["band"] is None:
            return total
        step, cohort, others = call["step"], call["cohort"], call["others"]
        if total is None:
            return None
        e, a, shared = call["e"], call["a"], call["D"]
        if any(call["keys"][n] in self.bd_estimates and e[n] is None for n in rows):
            return None
        mse = sum(e[n] for n in rows if e[n] is not None)
        for x in rows:
            for y in rows:
                kx, ky = call["keys"][x], call["keys"][y]
                if x == y or others(kx) != others(ky) or v[x] is None or v[y] is None or a[x] is None or a[y] is None:
                    continue
                after, first = max(a[x], a[y]), x if kx[step] <= ky[step] else y
                if kx[cohort] == ky[cohort]:
                    mse += v[x] * v[y] * e[first] / v[first] ** 2 if e[first] else 0.0
                    continue
                mse += v[x] * v[y] * sum(d for (o, t), d in shared.items() if o == others(kx) and after < t <= call["keys"][first][step] and d is not None)
        z = statistics.NormalDist().inv_cdf(1 - (1 - call["level"]) / 2)
        return total - z * math.sqrt(mse) if call["band"] == "low" else total + z * math.sqrt(mse)

    def _answer(self, req: dict) -> list[tuple]:
        m = self.m
        self.by = list(req.get("by") or [])
        for d in self.by:
            if (d not in m.dimensions and d not in GRAINS and not (d.startswith("cohort_") and d[7:] in GRAINS) and d not in self.steps and d not in STAGE
                    and d not in LIFECYCLE and d not in m.axes and d not in PARTS and d not in CLOCKS):
                raise Refused(f"unknown dimension {d}")
        asked = req.get("filters") or {}
        self.filters = {d: (spec if isinstance(spec, dict) else {"in": spec}) for d, spec in asked.items() if d not in JOINS}
        self.request_trees = tree_conjuncts({k: parts for k, parts in asked.items() if k in JOINS})
        if odd := [d for w in self.request_trees for d, _ in tree_leaves(w) if d not in m.dimensions]:      # a part of a date, a month: beside `or` and `and` only
            raise Refused(f"under `or` or `and`: {odd[0]} is no dimension")
        for d, spec in [*self.filters.items(), *(leaf for w in self.request_trees for leaf in tree_leaves(w))]:
            if d not in m.dimensions and not (d in self.filters and (d in m.axes or d in ON_DATE or d in LIFECYCLE)):   # a key of an axis: whole units
                raise Refused(f"unknown dimension {d}")
            if spec.get("between") == [None, None]:
                raise Refused("between open on both sides")
            if d in LIFECYCLE and set(spec) - {"in", "not", "empty"}:
                raise Refused("a lifecycle key is one of new, returning, resurrecting, dormant: in, not or empty")
            if d in LIFECYCLE and any(not isinstance(v, str) or v not in ("new", "returning", "resurrecting", "dormant")
                                      for k in ("in", "not") for v in (spec.get(k) if isinstance(spec.get(k), list) else [spec.get(k)] if k in spec else [])):
                raise Refused("a lifecycle key is one of new, returning, resurrecting, dormant")
        self.dormant_check()              # a filter that lets `dormant` through needs its period key and lifecycle key in by
        self.as_of = dt.date.fromisoformat(req["as_of"])
        for d in [d for d in self.filters if d in GRAINS and d not in m.dimensions]:     # read as the first day of the period
            if d not in m.calendar.units:
                raise Refused(f"the model's calendar has no {d}")
            self.filters[d] = period_spec(d, self.filters[d], self.as_of)
        span = lambda s: None if s is None else relative(s, self.as_of) if isinstance(s, str) else tuple(dt.date.fromisoformat(str(v)) for v in s)
        self.period, self.cohort = span(req.get("period")), span(req.get("cohort"))
        self.refuse_ahead()
        r = Resolver(m, self.period, self.as_of, self.guards, (self.by, [*self.filters, *(d for w in self.request_trees for d in tree_dims(w))]))
        nodes = [r.ref(t) for t in req["measures"]]

        self.memo: dict[Inst, tuple[bool, dict]] = {}
        self.instants = self.at_instants(nodes)
        keys = self.keys_of(nodes)
        self.late, self.estimates, self.zones, self.zoned = set(), set(), set(), None
        small, merged = self.small_groups(req, nodes, keys) if self.merges else (set(), [])
        others = {tuple(None if j in merged else v for j, v in enumerate(k)) for k in keys if k in small}
        if self.only is not None:                       # the totals row of the rows shown: there with no row shown, and no other
            others, keys = {(None,) * len(self.by)}, set()
        keys = {k for k in keys if k not in small}                    # the rows of small groups go to the row is_other of their other keys
        project = any(projects(n) for n in nodes) and not (self.total or self.level)   # a total row's projection: the cells' sum
        self.lived_by = self.cells_lived_by(nodes)
        self.tail = 0
        if project:
            if self.chain_axes() is None:
                raise Refused("projected without a step of life and a cohort key in by")
            if not req.get("fill", True):
                raise Refused("projected without fill")
            tails = {int(t) for t in re.findall(r",\s*tail\s*,\s*(\d+)", " ".join(formula_texts(n) for n in nodes), re.IGNORECASE)}
            if len(tails) > 1:
                raise Refused("two tails in one request")
            if tails and isinstance(self.steps[self.by[self.chain_axes()[0]]], tuple):
                raise Refused("a tail along brackets")
            self.tail = max(tails, default=0)
        if not self.by:
            keys = {()}
        elif req.get("fill", True) and not self.merges:
            self.declared = self.declared_values(req.get("fill"))
            found = self.with_declared(keys)
            added = (self.spine(found, project) | found) - keys
            keys |= added
            # an estimate's cell: one of the facts projected(...) reads has not lived it (by its own last day of data)
            est_by = min([self.as_of, *(w for n in nodes for part in projected_parts(n) for w in self.marks(part))])
            self.estimates = {k for k in keys if not self.cell_lived(k, day=est_by)} if project else set()
            self.late = self.rows_after(added)       # nothing known yet: empty
        if self.by:          # ... and so is a sum or a count without rows in a row other measures make there, fill or not
            self.after = self.rows_after(keys | others)
        keys_sorted = sorted(keys, key=lambda k: tuple((v is None, v) for v in k))
        columns, factors = [], []
        self.projecting = project
        for name, n in zip(req["measures"], nodes):
            self.chosen: dict[tuple, tuple] = {}
            self.measure = name
            self.methods: dict[tuple, str] = {}
            self.wide: dict[tuple, tuple] = {}
            self.lengths: dict[tuple, int] = {}
            columns.append(self.evaluate(n, keys_sorted))
            if (k := getattr(self, "factored", {}).get(name)) in (-1, -5):
                factors.append([self.methods.get(key) for key in keys_sorted])
                if k == -5:         # alpha, beta, gamma, phi of the method chosen
                    factors += [[self.wide.get(key, (None,) * 4)[j] for key in keys_sorted] for j in range(4)]
            elif k is not None and k <= -10:
                factors += [[self.chosen.get(key, (None,) * 3)[j] for key in keys_sorted] for j in range(-10 - k)]
                factors.append([self.lengths.get(key) for key in keys_sorted])
            elif k is not None:
                factors += [[self.chosen.get(key, (None,) * 3)[j] for key in keys_sorted] for j in range(k)]
        self.measure = None
        cells = other_cells = None
        if self.sample is not None:               # each measure's 95 % interval, low and high, then is_few_sampled
            columns += [c for n, est in zip(nodes, columns[:len(nodes)]) for c in self.interval(n, est, keys_sorted)]
            cells = self.judged_totals(nodes[:self.shown], keys_sorted)
            columns.append([None] * len(keys_sorted))      # is_few_sampled: below, once every row's cells are known
        columns = as_shown(m.measures, req["measures"], columns, self.sample is not None)
        columns += factors                        # the factors chosen (auto), after the intervals and is_few_sampled
        if self.zoned is not None and self.filled() != self.period:      # of the rows added past `period`, only those a forecast fills
            keep = [n for n, (k, told) in enumerate(zip(keys_sorted, self.with_told(keys_sorted))) if told[self.zoned] is None or told[self.zoned] <= self.period[1] or k in self.zones]
            keys_sorted, columns = [keys_sorted[n] for n in keep], [[c[n] for n in keep] for c in columns]
            cells = None if cells is None else [cells[n] for n in keep]
        kept_keys = keys_sorted
        flags = lambda k: [*([k in self.zones] if self.horizon is not None else []), *([False] if self.merges else []), *([k in self.estimates] if project else [])]
        rows = [(*k, *(c[j] for c in columns), *flags(k)) for j, k in enumerate(keys_sorted)]
        if others:                                # each the measures over the rows of its small groups, counted again
            memo, self.memo, self.merging = self.memo, {}, (small, merged)
            try:
                keys_sorted = sorted(others, key=lambda k: tuple((v is None, v) for v in k))
                columns = [self.evaluate(n, keys_sorted) for n in nodes]
                if self.sample is not None:
                    columns += [c for n, est in zip(nodes, columns[:len(nodes)]) for c in self.interval(n, est, keys_sorted)]
                    other_cells = self.judged_totals(nodes[:self.shown], keys_sorted)
                    columns.append([None] * len(keys_sorted))
                columns = as_shown(m.measures, req["measures"], columns, self.sample is not None)
            finally:
                self.memo, self.merging = memo, None
            blank = [*[None] * len(factors), *([False] if self.horizon is not None else [])]       # the totals of the rows shown: no factors, no forecast
            rows += [(*k, *(c[j] for c in columns), *blank, True) for j, k in enumerate(keys_sorted)]
        if self.sample is not None and cells is not None:     # is_few_sampled: the skewness pooled over every row of the answer
            at = len(self.by) + 3 * len(nodes)
            every = cells[:len(kept_keys)] + (other_cells or [])
            rows = [(*r[:at], f, *r[at + 1:]) for r, f in zip(rows, self.few_sampled(every), strict=True)]
        return rows
