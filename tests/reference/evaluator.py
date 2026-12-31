"""The evaluator of a request: its state, and the answers read inside an answer (a measure per entity or per value of a dimension,
another anchor, a window around each event, the small groups, a nested measure), each made by another Evaluator
(SEMANTICS sections 1, 2 and 5). The rest of its methods are the mixins, one per topic."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from maratus.model import Measure, Model

from .answer_keys import AnswerKeys
from .answers import Answers
from .calculations import Calculations
from .calendars import as_date, last_day, moved, moved_end, moved_start, trunc, use_calendar
from .chart import Points
from .coverage import Coverage
from .data import Data
from .data_ends import DataEnds
from .dimension_values import DimensionValues
from .durations import Durations
from .forecast_math import BACKTEST_CALL, FORECAST_CALL, SIMPLE
from .forecasts import Forecasts
from .formulas import Formulas
from .funnels import Funnels
from .instance_rows import InstanceRows
from .instants import as_written
from .known_days import KnownDays
from .lifecycle import Lifecycle
from .nested import Nested
from .nodes import SmallGroups, cohort_key, formula_texts, frozen, instances, lives_by, nests, own_days, simple, split_by, steps_of, windowed_nest
from .others import CutGroups, Others
from .quantile_groups import QuantileGroups
from .request_words import aggregate, used
from .resolver import Resolver
from .sampling import Sampling
from .spine import Spine
from .splits import added_up
from .states import States
from .stored_totals import KindRows
from .streaks import Streaks
from .survival import Survival
from .totals import Totals
from .trims import Trims
from .versions import VersionRows
from .vocabulary import CLOCKS, EACH, GRAINS, PER_GRAIN, PER_OWN, Refused, day_reached
from .windows import Windows


class Evaluator(Coverage, DataEnds, DimensionValues, QuantileGroups, Answers, Points, Totals, AnswerKeys, Nested, InstanceRows, VersionRows, KindRows, Lifecycle, KnownDays, Sampling, Windows, States, Durations, Trims, Funnels, Others,
                Spine, Formulas, Calculations, Forecasts, Survival, Streaks):
    def __init__(self, model: Model, con, data: Data | None = None):
        model = as_written(model)
        self.m, self.con = model, con
        use_calendar(model)
        self.data = data or Data(model, con)
        self.plain = False             # True: rows without the dimensions from measures (computing one of them)
        self.steps = steps_of(model)   # steps of life: built in, and the entity's own
        self.each: str | None = None   # "each(measure)": the inner answer of a window around each event (`around`)
        self.events: dict | None = None         # ... its events by entity, once
        self.pers: list[str] = []      # an inner answer: the keys of `per`
        self.told_so: dict[tuple[str, ...], list[tuple[str, int, int]]] = {}       # names(): the periods two keys of such a `by` tell together
        self.numbered: dict[tuple[str, str], bool] = {}         # numbers(): whether a part tells one period inside each of a key's
        self.says: dict[tuple[str, str], bool] = {}         # told(): which key of `by` tells which
        self.total = False             # True: computing the totals row: no calculations along rows
        self.level = False             # True: computing subtotal rows: calculations among the rows of their level
        self.dated_payback = False     # payback in the rows of the breakdown is a date (along a date or a cohort), not a step
        self.stacked = False           # True: a request with total rows: rank(x, ..., all_levels) is ranked once they are stacked
        self.per_keys: frozenset[str] = frozenset()   # keys of `by` a nested measure groups by: a trim does not rank within them
        self.blank = False             # the inner answer of a dimension from a measure by entity: a left-out entity is empty
        self.entity_rows: str | None = None   # a feature table by the entity's key: a trim of entities ranks them all together
        self.late: set[tuple] = set()  # the rows fill adds after as_of: empty, not 0, for a value by every key of the answer with no rows there
        self.after: set[tuple] = set()  # every row after as_of, with `period` or without: the same for a sum or a count
        self.fill_to: dt.date | None = None   # the rows fill adds for a date key reach this day past `period` (a forecast's periods): rows only
        self.estimates: set[tuple] = set()   # the rows of cells the cohorts have not lived (projected(x)): only projections have values
        self.declared: dict[int, list] = {}    # positions of `by` whose declared values `fill` names -> those the request lets through
        self.tail = 0                          # projected(x, tail, n): the steps of life fill adds past the largest one found
        self.measure: str | None = None        # the measure of the answer being evaluated
        self.calls: dict[str, list[dict]] = {}   # measure -> each projected call's values per key (and of a band, Mack's pieces)
        self.lifted = False                    # the rows are those of the request without `period` (SEMANTICS section 5): every measure lifts it
        self.free = False                      # an inner answer whose nested measure lifts `period` (@ignore(period) on it)
        self.fallback: list = []               # the measures without @total and @ignore, when the rows come from those
        self.inside = False                    # the inner answer of an instance of another anchor (`under`)
        self.cells: list[str] = []             # an inner answer: the cohort keys of the answers around it that it leaves out
        self.mature: list[str] = []            # an inner answer: its cohort keys that are the groups of a nested measure (per: cohort_month)
        self.lived_by: dt.date | None = None   # the day the cells of the triangle are lived by (as_of, or a last day of data before it)
        self.zones: set[tuple] = set()         # the rows a forecast of the request fills: is_forecast
        self.horizon: tuple | None = None      # a request with forecasts: the date key they go along, the periods `fill` reaches
        self.zoned: int | None = None          # the key of `by` the forecasts computed go along
        self.request_trees: list = []          # the `or` and `and` of the request's filters: the conditions that must all hold
        self.sample: float | None = None       # `sample`: only the rows of the sampled entities are read (nested and anchored inner answers too)
        self.guards = True                     # false: the model's guards off (the request's `guards`)
        self.only = None                       # computing the totals row of the rows shown: their keys (others.ShownGroups)
        self.merges = False                    # the model's min_group merges the request's small groups (a column is_other)
        self.windowless = False                # the request that chooses the groups `others` keeps: no row of a window alone, as where groups are merged
        self.merging: tuple[set[tuple], list[int]] | None = None   # computing the rows of the merged small groups: (their keys, positions emptied)
        # the groups of a nested measure with a window over dates: (the calendar keys of the answer's rows, their positions
        # in `by`); a window ends on them, and a windowed measure makes rows, those of each such row's window
        self.frame: tuple[frozenset[tuple], list[int]] | None = None
        self.other_at: int | None = None       # the column is_other (the model's min_group merged small groups), in the rows answer() returns
        self.uncut: list[tuple] = []           # the rows in their order before `limit`, and their near ties (ordered())
        self.ties: list[int] = []
        self.scaling = False                   # the answer's own evaluator: sums and counts of the sample scaled back
        self.shown: int | None = None          # how many of the measures the answer shows (the others `having` reads): is_few_sampled judges those
        self.scaled_around = False             # the inner answer of another anchor in such an answer: a nested measure

    def per_values(self, d: str) -> dict:
        """A value of the dimension's `per` -> the measure over the rows with it up to as_of, in the measure's own context."""
        x = self.m.dimensions[d]
        if not simple(self.m, str(x.measure)):     # any measure: an inner answer by `per`, over every value of it the rows have
            sub = self.inner([x.per])
            sub.period = self.counted(d)
            keys = {r["dims"][x.per] for f in self.m.facts.values() if self.m.reachable(f, self.m.dimensions[x.per])
                    for r in self.data.facts(f.name) if r["dims"].get(x.per) is not None}
            keys = sorted(keys)
            return dict(zip(keys, sub.evaluate(Resolver(self.m, as_of=self.as_of).ref(str(x.measure)), [(v,) for v in keys])))
        sub = Evaluator(self.m, self.con, self.data)
        sub.plain, sub.by, sub.filters, sub.period, sub.cohort, sub.as_of, sub.memo = True, [], {}, self.counted(d), None, self.as_of, {}
        (i,) = instances(Resolver(self.m, as_of=self.as_of).ref(str(x.measure)))
        groups: dict = {}
        for _, r, v in sub.rows(i):
            if r["dims"].get(x.per) is not None and (r["date"] is None or r["date"] <= self.as_of):   # undated rows count
                groups.setdefault(r["dims"][x.per], []).append(v)
        return {key: aggregate(self.m.measures[i.measure].agg, vs) for key, vs in groups.items()}

    def entity_values(self, d: str) -> dict:
        """Entity -> the value of the dimension's measure: its rows up to as_of in its own context (no request filters,
        period or breakdown); empty for an entity that has not lived the life window by as_of."""
        ref = str(self.m.dimensions[d].measure)
        ent = self.m.entity
        if not simple(self.m, ref):          # any measure: an inner answer by entity, over every entity (none: the value over none)
            node = Resolver(self.m, as_of=self.as_of).ref(ref)
            sub = self.inner(["__entity"])
            sub.period = self.counted(d)
            # lived the longest life window from each anchor it counts from (an @anchor: an empty other anchor, no value)
            lived = {col: self.known_under(node, self.as_of - dt.timedelta(days=n), n) for col, n in lives_by(self.m, node).items()}
            erows = self.data.by_key(ent.table)
            keys = list(erows)
            vals = sub.evaluate(node, [(e,) for e in keys])
            old = lambda e: all((a := as_date(erows[e][col])) is not None and a <= day for col, day in lived.items())
            return {e: v if old(e) else None for e, v in zip(keys, vals)}
        sub = Evaluator(self.m, self.con, self.data)
        sub.plain, sub.by, sub.filters, sub.period, sub.cohort, sub.as_of, sub.memo = True, [], {}, self.counted(d), None, self.as_of, {}
        node = Resolver(self.m, as_of=self.as_of).ref(ref)
        (i,) = instances(node)
        per: dict = {}
        for _, r, v in sub.rows(i):        # a row without a date counts (none with a life window: it has no day of life)
            if r["entity"] is not None and (r["date"] is None or r["date"] <= self.as_of):
                per.setdefault(r["entity"], []).append(v)
        agg = self.m.measures[i.measure].agg
        lived = self.known(i) - dt.timedelta(days=day_reached(i.life) if i.life else 0)
        kept = sub.entity_kept(i)          # an entity its conditions on the entity leave out: empty
        out = {}
        for key, erow in self.data.by_key(ent.table).items():
            old = ent.anchor is None or ((a := as_date(erow[ent.anchor])) is not None and a <= lived)      # an entity without a life has a value on any day
            out[key] = aggregate(agg, per.get(key, [])) if old and (kept is None or key in kept) else None
        return out

    def with_rows(self, d: str) -> set:
        """The entities (values of `per`) with rows the dimension's measure counts, in its own context: those its quantiles rank."""
        x = self.m.dimensions[d]
        node = Resolver(self.m, as_of=self.as_of).ref(str(x.measure))
        if not simple(self.m, str(x.measure)):
            sub = self.inner([x.per or "__entity"])
            sub.period = self.counted(d)
            return {k for (k,) in sub.keys_of([node]) if k is not None}
        sub = Evaluator(self.m, self.con, self.data)
        sub.plain, sub.by, sub.filters, sub.period, sub.cohort, sub.as_of, sub.memo = True, [], {}, self.counted(d), None, self.as_of, {}
        (i,) = instances(node)
        rows = [r for _, r, _ in sub.rows(i) if r["date"] is None or r["date"] <= self.as_of]
        return {k for r in rows if (k := r["dims"].get(x.per) if x.per else r["entity"]) is not None}

    def moved_anchor(self, anchor: str | None) -> str | None:
        """The column an @anchor(name) counts lives from, when it is not the anchor in use (None when it is, or none)."""
        ent = self.m.entity
        if anchor is None or ent is None:
            return None
        if EACH.fullmatch(anchor):
            return None if anchor == self.each else anchor
        return None if self.each is None and ent.anchors[anchor] == ent.anchor else ent.anchors[anchor]

    def around(self, rows: list[dict]) -> list[dict]:
        """The rows as `each` reads them: once per event of their entity up to as_of, with its day (`anchor`) and its
        moment (`born`) for the start of a life; the events are the rows its measure counts, in no request's context."""
        if self.each is None:
            return rows
        if self.events is None:
            # without the dimensions counted around events themselves: labelling the events' rows with them would ask for these events again
            dims = {d: x for d, x in self.m.dimensions.items() if "each(" not in str(x.measure)}
            sub = Evaluator(replace(self.m, dimensions=dims), self.con, self.data)
            sub.plain, sub.by, sub.filters, sub.period, sub.cohort, sub.as_of, sub.memo = False, [], {}, None, None, self.as_of, {}
            node = Resolver(self.m, as_of=self.as_of).ref(EACH.fullmatch(self.each)[1])
            events: dict = {}
            for _, r, v in sub.rows(node[1]):
                if v is not None and r["date"] is not None:
                    events.setdefault(r["entity"], []).append(r)
            self.events = events
        def clock(r: dict, e: dict) -> dict | None:      # the hours between two instants, or an instant and a wall clock, are elapsed
            c, at = r.get("clock"), e.get("clock")
            return None if c is None or at is None else {**c, "born": at["time"], "lived": at["instant"] or c["whole"]}
        return [{**r, "anchor": e["date"], "born": e["time"], "event": n, "clock": clock(r, e)} for r in rows if r["entity"] is not None
                for n, e in enumerate(self.events.get(r["entity"], []))]

    def under(self, column: str, kept: list[int], ignore: frozenset[str]) -> Evaluator:
        """The inner answer of an instance of another anchor (SEMANTICS section 2): the request's kept keys, its filters
        but those on `ignore`, its period, cohort and as_of, under the anchor `column`."""
        k = ("under", column, tuple(kept), ignore, self.scaling or self.scaled_around)
        if k not in self.memo:
            ent = self.m.entity
            if EACH.fullmatch(column):          # each event: the entity's own anchor stays, for the dimensions from measures
                sub = Evaluator(self.m, self.con, self.data)
                sub.each = column
            else:
                sub = Evaluator(replace(self.m, entity=replace(ent, anchor=column)), self.con, self.data.with_anchor(column))
            sub.plain, sub.by, sub.memo, sub.inside = self.plain, [self.by[j] for j in kept], {}, True
            sub.cells = self.left_cohorts(kept)
            sub.mature = [d for d in self.mature if d in sub.by]
            sub.filters = {d: spec for d, spec in self.filters.items() if d not in ignore}
            sub.request_trees = self.own_trees(ignore)
            sub.period, sub.cohort, sub.as_of, sub.free = self.period, self.cohort, self.as_of, "period" in ignore
            sub.per_keys, sub.blank, sub.entity_rows = self.per_keys, self.blank, self.entity_rows
            sub.after = self.after if len(kept) == len(self.by) else set()
            sub.sample, sub.scaled_around, sub.guards = self.sample, k[-1], self.guards
            sub.frame = self.frame_for(kept)
            self.memo[k] = sub
        return self.memo[k]

    def anchored(self, node) -> tuple[Evaluator, Any, list[int]] | None:
        """(the inner answer, the node in it, the kept keys) of an instance or a nested measure over a formula of another
        anchor; None for one of the anchor in use."""
        if node[0] == "inst" and (col := self.moved_anchor(node[1].anchor)):
            js = self.kept(node[1])
            return self.under(col, js, node[1].ignore), ("inst", replace(node[1], anchor=None)), js
        if node[0] == "nest" and (col := self.moved_anchor(node[2].anchor)):
            js = self.nest_kept(node[2])
            return self.under(col, js, node[2].ignore), ("nest", node[1], replace(node[2], anchor=None), node[3]), js
        return None

    def inner(self, by: list[str]) -> Evaluator:
        """An evaluator of a measure per entity or per value of a dimension: on the rows up to as_of, in no request's context."""
        sub = Evaluator(self.m, self.con, self.data)
        sub.plain, sub.by, sub.filters, sub.period, sub.cohort, sub.as_of, sub.memo = True, by, {}, None, None, self.as_of, {}
        sub.per_keys, sub.blank = frozenset(by), by == ["__entity"]
        return sub

    def read_as(self, req: dict) -> None:
        """The model and the data under the request's entity and anchor and in its time zone."""
        if req.get("entity") is not None:         # whose lives are counted, for the whole request
            self.data = self.data.of_entity(req["entity"])
            self.m = self.data.m
            self.steps = steps_of(self.m)
            if gone := set(re.findall(r"[A-Za-z_]\w*", str({k: v for k, v in req.items() if k != "entity"}))) & set(self.m.lost):
                raise Refused(f"{sorted(gone)} not with the entity {req['entity']}")
        if "anchor" in req:                       # the day every life starts, for the whole request
            ent = self.m.entity
            if ent is None or req["anchor"] not in ent.anchors:
                raise Refused(f"unknown anchor {req['anchor']}")
            self.data = self.data.with_anchor(ent.anchors[req["anchor"]])
            self.m = replace(self.m, entity=replace(ent, anchor=ent.anchors[req["anchor"]]))
        if req.get("timezone") is not None and req["timezone"] != self.m.timezone:     # the request's zone: its days and hours
            self.data = self.data.with_zone(req["timezone"])
            self.m = replace(self.m, timezone=req["timezone"])

    def answer(self, req: dict) -> list[tuple]:
        """Rows of the request; with totals, each row gets a flag and one more row is the request without `by`."""
        self.read_as(req)
        if req["as_of"] == "data":                # the last complete day of what the request reads, then as with that date
            req = {**req, "as_of": self.last_complete_day(req).isoformat()}
        self.data = self.data.as_known(dt.date.fromisoformat(req["as_of"]))       # tables of groups are made as of the day
        if "sample" in req:                       # a sample of the entities: every row of each, sums and counts scaled back
            f = req["sample"]
            if isinstance(f, bool) or not isinstance(f, (int, float)) or not 0 < f <= 1 or self.m.entity is None:
                raise Refused("sample: a fraction above 0 and at most 1, of a model with an entity")
            self.sample, self.scaling = float(f), True
        formulas = req.get("formulas") or {}
        for name in formulas:                     # a formula of the request is a derived measure of that request
            if name in self.m.measures or name in self.m.dimensions or name in self.m.modifiers:
                raise Refused(f"formula {name}: a name of the model")
            if name.lower() in ("all", "all_levels", "moving", "smooth", "holt", "winters", "winters_mul", "linear", "auto", "mad", "above", "below", *SIMPLE):      # a word of the calculations
                raise Refused(f"formula {name}: a word of a calculation")
        self.m = replace(self.m, measures={**self.m.measures, **{n: Measure(n, expr=t) for n, t in formulas.items()}})
        self.horizon = None
        read = [formulas[n] for n in used(formulas, [*req.get("measures", []), *(req.get("having") or {})])]
        fine = [d for d in req.get("by") or [] if d in CLOCKS and d not in self.m.dimensions]
        if fine and any(call.search(t) for t in read for call in (FORECAST_CALL, BACKTEST_CALL)):
            raise Refused("a forecast by hour or minute")
        if any(FORECAST_CALL.search(t) for t in read):       # a formula the request does not read forecasts nothing
            req = self.forecast_request(req, [(int(m[3]), m[2]) for t in read for m in FORECAST_CALL.finditer(t)])
        elif any(BACKTEST_CALL.search(t) for t in read):     # a backtest adds no rows, but reads the periods of `period` as a forecast
            by = list(req.get("by") or [])
            self.dated_along(by)
            if req.get("period") is None or req.get("fill", True) is False:
                raise Refused("backtest without a period or without fill")
        sort, limit = self.sort_and_limit(req)
        if not isinstance(req.get("guards", True), bool):
            raise Refused("guards: true or false")
        self.guards = req.get("guards", True)
        rows = self.answer_rows(req)      # with forecasts, is_forecast after the measures (and their intervals): _answer
        if req.get("chart") is not None:
            rows = self.points(req, rows)
        return self.ordered(req, rows, sort, None if self.others_asked(req) else limit)      # there `limit` chose the groups, and cuts no row

    def small_groups(self, req: dict, nodes: list, keys: set[tuple]) -> tuple[set[tuple], list[int]]:
        """(the keys of the small groups, the positions of `by` they empty): the rows of the request of the condition's
        measures by the same keys where the condition is not true, read on a sample as it is (as a guard reads it)."""
        if self.only is not None:
            return self.only, self.only.merged
        merged = self.merged_keys(self.by)
        if not merged:
            return set(), []
        rows_of = [n for x in nodes for n in nests(x) if self.nest_makes_rows(n)]
        if rows_of and not any(self.merges_inside(n) for n in rows_of) and not any(self.makes_rows(i) and not self.is_empty(i) for x in nodes for i in instances(x)):
            raise Refused("min_group with a nested measure of another anchor alone making the rows")
        if req.get("others"):
            return self.cut_groups(Evaluator(self.m, self.con, self.data), req, nodes)
        sub = Evaluator(replace(self.m, measures={**self.m.measures, "__small": Measure("__small", expr=self.m.min_group)}), self.con, self.data)
        sub.sample, sub.scaling, sub.guards, sub.fill_to = self.sample, False, self.guards, self.fill_to
        rows = sub._answer({k: v for k, v in req.items() if k not in ("totals", "subtotals", "having", "sort", "limit")} | {"measures": ["__small"]})
        w = len(self.by)
        return {r[:w] for r in rows if r[w] is not True}, merged

    def inner_answer(self, node, kept: list[int], frame: tuple[frozenset[tuple], list[int]] | None) -> tuple[Evaluator, list[str]]:
        """The inner answer of a nested measure of the anchor in use, by the kept keys and its `per`; the keys of `per`."""
        ctx, outer = node[2], [self.by[j] for j in kept]
        ends = [outer[p] for p in frame[1]] if frame else []
        own = lambda p: p in GRAINS and ctx.shift and split_by(p, ctx.shift)      # the periods of the rows' dates before the shift
        pers = ["__entity" if p == "entity" else PER_OWN + p if own(p) else PER_GRAIN + p if p in ends else p for p in node[1][2].split(", ")]
        added = [p for p in pers if p not in outer]
        sub = Evaluator(self.m, self.con, self.data)
        sub.frame, sub.each = frame, self.each
        sub.plain, sub.by, sub.memo = self.plain, [*outer, *added], {}
        sub.cells = self.left_cohorts(kept)
        sub.mature = list(dict.fromkeys([*(d for d in self.mature if d in outer), *(p for p in pers if cohort_key(p))]))
        sub.filters = {d: s for d, s in self.filters.items() if d not in ctx.ignore}
        sub.request_trees = self.own_trees(ctx.ignore)
        sub.period, sub.cohort, sub.as_of, sub.free = self.period, self.cohort, self.as_of, "period" in ctx.ignore
        sub.pers, sub.says, sub.told_so, sub.numbered = pers, self.says, self.told_so, self.numbered
        sub.per_keys, sub.entity_rows = self.per_keys | set(added), self.entity_rows
        sub.sample, sub.guards = self.sample, self.guards           # its trims rank as the request's do
        return sub, pers

    def days_before(self, node, kept: list[int]) -> dict[tuple, Any]:
        """nest_values() of a nested measure per day whose shift merges days, over a state or a window of each day (SEMANTICS section 5): the inner
        answer by day without the shift, each of its days in the row of the answer the shift shows it in."""
        (_, agg, _), ctx, inner = node[1], node[2], node[3]
        n, unit = ctx.shift
        dated = [j for j in kept if self.by[j] in GRAINS]
        if self.merging is not None or (self.merges and self.nest_makes_rows(node)):       # by fewer keys it is not merged: the value beside the rows
            raise Refused("days moved by a shift, with merged groups")
        if any(d not in self.m.dimensions and d != "__entity" and d not in GRAINS and not d.startswith("cohort_") and d not in self.m.axes for d in (self.by[j] for j in kept)):
            raise Refused("days moved by a shift, by a part of a date or a step of life")
        if any(d not in ctx.ignore and d in self.on_date() for d in self.filters):
            raise Refused("days moved by a shift, under a filter on a part of the date")
        shown = lambda day: trunc(unit, moved(day, -n, unit)) if ctx.parallel else moved(day, -n, unit)
        first = lambda day: trunc(unit, moved(day, n, unit)) if ctx.parallel else moved_start(day, n, unit)
        last = lambda day: last_day(unit, trunc(unit, moved(day, n, unit))) if ctx.parallel else moved_end(day, n, unit)
        rest = [j for j in kept if j not in dated]
        sub, pers = self.inner_answer(("nest", node[1], replace(ctx, shift=None, parallel=False), inner), rest, None)
        if self.period:
            sub.period = first(self.period[0]), last(max(self.period[0], min(self.period[1], self.as_of)))
            if sub.period[0] > sub.period[1]:
                return {}
        at, pos = sub.by.index("day"), [sub.by.index(p) for p in pers]
        rows = sorted((k for k in sub.keys_of([inner]) if k[at] is not None and shown(k[at]) <= self.as_of), key=lambda k: tuple((v is None, v) for v in k))
        sub.after = sub.rows_after(rows)
        groups: dict[tuple, list] = {}
        for g, v in zip(rows, sub.evaluate(inner, rows)):
            if any(g[j] is None for j in pos):
                continue
            groups.setdefault(tuple(trunc(self.by[j], shown(g[at])) if j in dated else g[rest.index(j)] for j in kept), []).append(v)
        return {g: aggregate(agg, vs) for g, vs in groups.items()}

    def nest_values(self, node, keys: Iterable[tuple] | None = None) -> dict[tuple, Any]:
        """Key (of the kept dimensions) -> agg over the groups of that key: each group a value of `per` with rows, its value
        the formula of `of` over the base measures counted in the group (as in a row of an answer broken down by `per` too).
        With a window over dates (on it, in its formula): the groups of each row's window, the rows `keys` of the answer
        (inside another such measure: the rows of its frame); a period of `per` that is a key of those rows too is a key
        of its own inside (PER_GRAIN), the days of the window that ends on the row's day."""
        (_, agg, _), ctx, inner = node[1], node[2], node[3]
        inside = self.scaled_inside(node)
        kept = self.nest_kept(ctx)
        frame = self.frame_for(kept, keys) if windowed_nest(node) else None
        k = ("nest", node[1], ctx, inside, frozen(inner), frame and frame[0])      # what it reads: a side of a comparison, or the same measure without its windows
        if k in self.memo:
            return self.memo[k]
        if (under := self.anchored(node)) is not None:
            self.memo[k] = under[0].nest_values(under[1])      # (with this answer's frame: under())
            return self.memo[k]
        if own_days(self.m, node):
            if "current_streak(" in formula_texts(node[3]).lower():
                raise Refused("the current run over days moved by a shift")
            self.memo[k] = self.days_before(node, kept)
            return self.memo[k]
        outer = [self.by[j] for j in kept]
        sub, pers = self.inner_answer(node, kept, frame)
        sub.scaling = inside
        pos = [sub.by.index(p) for p in pers]
        sub.only = self.only              # before the groups are found: one whose rows the trim of the whole request leaves out is none
        found = sub.keys_of([inner])
        if self.merging is not None:      # the row is_other: the inner answer's rows of the small groups merged, counted again
            inside, merged = SmallGroups(self.merging[0], len(outer)), [j for j in self.merging[1] if j not in pos]    # a key of `per` keeps its values
            found = {tuple(None if j in merged else v for j, v in enumerate(k)) for k in found if k in inside}
            if isinstance(self.merging[0], CutGroups):
                inside = type(self.merging[0])(self.merging[0].kept, self.merging[0].merged)      # told by the answer's keys, which come first
            sub.memo, sub.merging = {}, (inside, merged)
        if frame:                         # the groups of the answer's rows: no other row is read
            found = {k for k in found if tuple(k[p] for p in frame[1]) in frame[0]}
        split = self.m.measures[node[1][0]].split          # the parts of a change: the rows without a value of `per` are a group too
        rows = sorted(found, key=lambda k: tuple((v is None, v) for v in k))        # those without a value of `per` too: a rank in `of` ranks them
        sub.after = sub.rows_after(rows)      # an entity's sum or count without rows in a row after as_of is empty there too
        sizes = sub.evaluate(Resolver(self.m, self.period, self.as_of, self.guards).size_node(node[1][0], ctx), rows) if split else [None] * len(rows)
        groups: dict[tuple, list] = {}
        emptied = self.merging[1] if self.merging is not None else ()
        for g, v, size in zip(rows, sub.evaluate(inner, rows), sizes, strict=True):
            if not split and any(g[j] is None for j in pos):          # no group
                continue
            groups.setdefault(tuple(None if j in emptied else x for j, x in enumerate(g[:len(outer)])), []).append((v, size) if split else v)
        self.memo[k] = {g: added_up(*map(list, zip(*vs, strict=True))) if split else aggregate(agg, vs) for g, vs in groups.items()}
        return self.memo[k]
