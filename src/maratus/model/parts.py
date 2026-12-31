"""The sections a model may add after its measures: saved requests, rollups, funnels, controls."""
from __future__ import annotations

import datetime as dt
import difflib
from typing import Any, Literal, cast, get_args

from ..formula import (
    FormulaError,
    check_query,
    dimensions_of,
    fill,
    fill_tables,
    placeholders,
)
from .calendars import no_unit
from .checks import _condition
from .entities import no_life
from .keys import MODEL_KEYS, WITHIN, WITHIN_OF, _ident, _mapping
from .objects import (
    DAY,
    ROLLUP_MEASURE_AGGS,
    SAVED_KINDS,
    AroundRequest,
    Control,
    ConvertTime,
    DateSteps,
    Dimension,
    Entity,
    Exclusion,
    Fact,
    Funnel,
    Measure,
    Model,
    ModelError,
    Rollup,
    Saved,
    value_dims,
)
from .over import with_as_of
from .refs import ENTITY, FUNNEL_ORDER_OF, FUNNEL_ORDERS, STATES, TIME_AGGS, TIME_UNIT_OF, TIME_UNITS, UNIT_OF, StepUnit, Within, known_agg
from .tables import _own_table
from .undated import no_day

MAX_SAVED_DATES = 120           # the dates of a saved feature request: one statement (features.MAX_DATES)


def _saved(raw: Any, model: Model) -> dict[str, Saved]:
    """Saved requests: name -> {request, as, description}; the name becomes a view, a table or a file, the request must compile."""
    from ..compiler import QueryError, compile_query  # the compiler needs a model: imported once one is built
    from ..request_periods import undated
    out = {}
    for name, v in _mapping(raw, "saved").items():
        v = _mapping(v, f"saved {name}", MODEL_KEYS["saved request"])
        _ident(name, "saved request (it becomes the name of a view, a table or a file)")
        if not isinstance(v.get("request"), dict):
            raise ModelError(f"saved {name}: request: expected a mapping, as a query ({{measures: [revenue], by: [month]}})")
        kind = v.get("as", "view")
        if kind not in SAVED_KINDS:
            raise ModelError(f"saved {name}: as must be one of {', '.join(SAVED_KINDS)}")
        dates = _saved_dates(v.get("dates"), f"saved {name}") if "dates" in v else None
        try:
            if dates is None:
                compile_query(model, undated(v["request"]))
            else:       # a feature request: checked as of its first date (a rolling list: as of today)
                from ..features import compile_features
                compile_features(model, v["request"], dates[:1] if isinstance(dates, tuple) else [model.default_as_of()])
        except QueryError as e:
            raise ModelError(f"saved {name}: request: {e}") from e
        out[str(name)] = Saved(str(name), dict(v["request"]), kind, str(v.get("description", "")), dates)
    return out


def _saved_dates(raw: Any, what: str) -> tuple[dt.date, ...] | DateSteps:
    """`dates` of a saved feature request: a list of dates, or {every: month, last: 12}, the last 12 month ends."""
    if isinstance(raw, dict):
        v = _mapping(raw, f"{what}: dates", ("every", "last"))
        every, last = v.get("every"), v.get("last")
        if every not in get_args(StepUnit):
            raise ModelError(f"{what}: dates: every must be one of {', '.join(get_args(StepUnit))} (the period whose last days the dates are)")
        if isinstance(last, bool) or not isinstance(last, int) or not 1 <= last <= MAX_SAVED_DATES:
            raise ModelError(f"{what}: dates: last must be a whole number from 1 to {MAX_SAVED_DATES} (how many period ends)")
        return DateSteps(cast(StepUnit, every), last)
    if isinstance(raw, (str, dt.date)) or not isinstance(raw, list) or not raw:
        raise ModelError(f"{what}: dates: expected a list of dates ([2026-01-31, 2026-02-28]) or {{every: month, last: 12}}")
    try:
        days = sorted({d if isinstance(d, dt.date) else dt.date.fromisoformat(str(d)) for d in raw})
    except ValueError as e:
        raise ModelError(f"{what}: dates: expected dates (2026-03-31), got {raw!r}") from e
    if len(days) > MAX_SAVED_DATES:
        raise ModelError(f"{what}: dates: at most {MAX_SAVED_DATES} (each is an answer of its own, stacked)")
    return tuple(d.date() if isinstance(d, dt.datetime) else d for d in days)


def _rollup_of_states(what: str, fact: Fact, model: Model, names: list[str], dims: list[str], grain: str, cohort: bool) -> None:
    """A rollup of a fact of intervals is a daily snapshot of the value held: sums and counts read `closing`, `opening`, `average`
    or `each_day`. What it cannot answer is refused with the reason (docs/design/rollups.md, "Rollups of states")."""
    for m in names:
        x = model.measures[m]
        if x.on not in STATES or x.on in ("touching", "duration") or x.agg not in ("sum", "count"):
            why = {"touching": "a holder of rows on two days counts once, and the days' counts do not add up to that",
                   "duration": "the time a row holds is read from its own moments, which a snapshot by day does not keep",
                   "started": "rows are counted on the day they start, as events, not held on days",
                   "ended": "rows are counted on the day they end, as events, not held on days"}.get(str(x.on), "only sums and counts add up across rows")
            raise ModelError(f"{what}: measures: {m} is read `{x.on}` as a {x.agg} of {fact.name}, a fact of intervals: {why}; "
                             f"a rollup of states holds sum and count measures read closing, opening, average or each_day")
        if DAY in dimensions_of(x.expr) or DAY in dimensions_of(x.where):
            raise ModelError(f"{what}: measures: {m} reads {{day}}, the day it is read on: a snapshot holds sums, not each row's value of a day")
    if grain != "day":
        raise ModelError(f"{what}: {fact.name} is a fact of intervals: its rollup holds what is held on each day; grain must be day")
    if cohort:
        raise ModelError(f"{what}: cohort: a rollup of states holds days, not cohorts")
    for d in dims:
        if model.dimensions[d].state:
            raise ModelError(f"{what}: dimensions: {d} is a dimension of a state (its value changes while a row holds); not built in a rollup")
    if fact.latest_end and (moving := [d for d in dimensions_of(fact.latest_end) if with_as_of(model.dimensions, d)]):
        raise ModelError(f"{what}: {fact.name}: latest_end reads {', '.join(moving)}, which changes with as_of: the days of a snapshot would not hold")


def _no_groups(what: str, model: Model, fact: Fact, dims: list[str], cohort: bool) -> None:
    """A rollup holds nothing read from a table of groups: its rows are made as of the request's day (not built)."""
    read = [fact.table, *(h.to for d in dims if (x := model.dimensions.get(d)) is not None for h in model.route(fact, x.table) or ()),
            *([model.entity.table] if cohort and model.entity is not None else [])]
    if (t := next((x for t in read for x in model.behind(t) if model.grouped(x) is not None), None)) is not None:
        raise ModelError(f"{what}: reads {t}, a table of groups made as of the request's day; a rollup holds the values of the day it is "
                         "built (not built): read it from the rows")


def _rollups(raw: Any, model: Model) -> dict[str, Rollup]:
    """Rollups: name -> {measures, dimensions, grain, cohort, table, description, partition}. A rollup holds base measures of one
    fact whose parts add up (of events: sum, count, min, max; an average as a sum and a count; of intervals: the sum and
    count of the rows held on each day), and dimensions of tables that fact reaches (a dimension from a measure as of the
    day it is built)."""
    out: dict[str, Rollup] = {}
    taken = {model.source(t) for t in model.tables} | {f.table for f in model.facts.values()}
    for name, v in _mapping(raw, "rollups").items():
        what = f"rollup {name}"
        v = _mapping(v, what, MODEL_KEYS["rollup"])
        _ident(name, "rollup (the name of its table when `table` is absent)")
        names = v.get("measures")
        if not isinstance(names, list) or not names or not all(isinstance(m, str) for m in names) or len(set(names)) != len(names):
            raise ModelError(f"{what}: measures: expected a list of distinct base measures of one fact ([revenue, orders])")
        facts = set()
        for m in names:
            x = model.measures.get(m)
            if x is None or not x.base or x.funnel:
                raise ModelError(f"{what}: measures: {m} is not a base measure of a fact (a derived measure is answered from its measures)")
            if x.agg not in ROLLUP_MEASURE_AGGS:
                raise ModelError(f"{what}: measures: {m} is a {x.agg}, whose parts do not add up again; a rollup holds "
                                 f"{', '.join(ROLLUP_MEASURE_AGGS)} (an average as a sum and a count, a standard deviation as its "
                                 f"count, mean and sum of squares of deviations; distinct counts, medians and quantiles are read from the rows)")
            for d in dict.fromkeys([*dimensions_of(x.where), *value_dims(x.expr)]):      # its condition and its value
                if with_as_of(model.dimensions, d):
                    kind = "measure's value" if (y := model.dimensions[d]).measure else "first or last value" if y.take else "dimension over dimensions"
                    raise ModelError(f"{what}: measures: {m} reads {{{d}}}, a {kind} that changes with as_of")
                if not model.reachable(model.facts[str(x.fact)], model.dimensions[d]):
                    raise ModelError(f"{what}: measures: {m} reads {{{d}}}, which {x.fact} has no link to")
                if model.many(model.facts[str(x.fact)], model.dimensions[d]):
                    raise ModelError(f"{what}: measures: {m} reads {{{d}}}, which has several values per row of {x.fact} (through a bridge); "
                                     "such a measure is read from the rows")
            facts.add(str(x.fact))
        if len(facts) > 1:
            named = [f"{of} by the join of {', '.join(r for _, r in via.tables)}" if (of := model.facts[f].of) and (via := model.facts[f].via) else
                     f"{of} by its date {f.removeprefix(of + '__')}" if of else f for f in sorted(facts)]
            raise ModelError(f"{what}: measures of {', '.join(named)}: a rollup holds the measures of one fact, on one date")
        fact = model.facts[facts.pop()]
        if not fact.date:
            raise no_day(what, fact.name, "a rollup holds the rows of each day")
        _no_groups(what, model, fact, [*(d for m in names for x in [model.measures[m]] for d in (*dimensions_of(x.where), *value_dims(x.expr))),
                                       *(d for d in v.get("dimensions") or () if isinstance(d, str))], v.get("cohort") is True)
        dims = v.get("dimensions") or []
        if not isinstance(dims, list) or not all(isinstance(d, str) for d in dims) or len(set(dims)) != len(dims):
            raise ModelError(f"{what}: dimensions: expected a list of distinct dimensions")
        for d in dims:
            dim = model.dimensions.get(d)
            if dim is None:
                close = difflib.get_close_matches(d, list(model.dimensions), n=1)
                raise ModelError(f"{what}: dimensions: unknown dimension {d}" + (f", did you mean {close[0]}?" if close else ""))
            if dim.over:
                raise ModelError(f"{what}: dimensions: {d} is a dimension over dimensions; a rollup holds the dimensions it reads "
                                 f"({', '.join(dim.over)}), a request by {d} reads the rows (not built)")
            if not model.reachable(fact, dim):
                raise ModelError(f"{what}: dimensions: {fact.name} has no link to {d}")
            if dim.period == "request" or isinstance(dim.period, AroundRequest):
                raise ModelError(f"{what}: dimensions: {d} {'counts its measure' if dim.measure else 'reads its value'} in (or around) the request's period, which each request chooses; "
                                 "a rollup holds the values of the day it is built")
            if model.many(fact, dim):         # a row counted once per value: the rollup's rows would add up to more than its fact
                raise ModelError(f"{what}: dimensions: {d} has several values per row of {fact.name} (through a bridge); a breakdown by it is read from the rows")
        grain = v.get("grain", "day")
        unit = model.calendar.unit(grain)
        if unit is None:
            known = UNIT_OF.get(grain) if isinstance(grain, str) else None
            raise ModelError(f"{what}: grain: {no_unit(known)}" if known else f"{what}: grain must be one of {', '.join(model.calendar.units)}")
        cohort = v.get("cohort", False)
        if not isinstance(cohort, bool):
            raise ModelError(f"{what}: cohort is true or false")
        if cohort and not fact.entity:
            raise ModelError(f"{what}: cohort: {fact.name} has no entity, so no anchor day (its life windows are read by its own date)")
        if cohort and model.entity is not None and model.entity.anchor is None:
            raise ModelError(f"{what}: {no_life('cohort: the anchor day', model.entity)}")
        if cohort and grain != "day":
            raise ModelError(f"{what}: cohort: the day of life is counted from days; grain must be day")
        if fact.interval:
            _rollup_of_states(what, fact, model, names, dims, grain, cohort)
        partition = v.get("partition", "")
        if partition not in ("", "month"):
            raise ModelError(f"{what}: partition must be month (rebuilt a month at a time)")
        if partition:
            if grain not in ("day", "month"):
                raise ModelError(f"{what}: partition: a month is not made of whole {grain}s; grain must be day or month")
            if moving := [d for d in dims if with_as_of(model.dimensions, d)]:
                raise ModelError(f"{what}: partition: {', '.join(moving)} changes with as_of, and each month would hold the values of another day")
        columns = [grain, *(["cohort_day"] if cohort else []), *dims, *names]
        if len(set(columns)) != len(columns):
            raise ModelError(f"{what}: a measure and a dimension share a name; each is a column of the rollup")
        table = _ident(v.get("table", name), f"{what}: table")
        if table in taken:
            raise ModelError(f"{what}: table {table} is a table of the model; a rollup is stored in a table of its own")
        taken.add(table)
        # the anchor its cohort day and its dimensions from measures (a life window's days) are counted from
        counted = cohort or any(model.dimensions[d].measure for d in dims)
        out[str(name)] = Rollup(str(name), fact.name, tuple(names), tuple(dims), unit, cohort, table, str(v.get("description", "")),
                                (model.entity.anchor or "") if counted and model.entity else "", cast(Literal["", "month"], partition))
    return out


def _funnels(raw: Any, facts: dict[str, Fact], dimensions: dict[str, Dimension], measures: dict[str, Measure],
             entity: Entity | None, routes: dict[str, Any]) -> dict[str, Funnel]:
    """Funnels; each step becomes the measure `funnel.step` (a count of the keys that reached it)."""
    out = {}
    for name, v in _mapping(raw, "funnels").items():
        v = _mapping(v, f"funnel {name}", MODEL_KEYS["funnel"])
        _ident(name, "funnel")
        what = f"funnel {name}"
        fact = facts.get(v.get("fact", ""))
        if fact is None:
            raise ModelError(f"{what}: unknown fact {v.get('fact')!r}")
        if not fact.date:
            raise no_day(what, fact.name, "a funnel's steps follow each other in time")
        per = v.get("per", ENTITY)
        if per == ENTITY:
            if not fact.entity or entity is None:
                raise ModelError(f"{what}: {fact.name} has no entity; give `per`, a dimension the steps are counted per (a session)")
        elif per not in dimensions or dimensions[per].measure or dimensions[per].take or dimensions[per].over:
            raise ModelError(f"{what}: per must be entity or a dimension of a table, got {per!r}")
        hold = v.get("hold")
        if hold is not None and (hold not in dimensions or dimensions[hold].measure or dimensions[hold].take or dimensions[hold].over or hold == per):
            raise ModelError(f"{what}: hold must be a dimension of a table, other than per: the value every step shares (a product), got {hold!r}")
        if hold is not None and not (dimensions[hold].table == fact.table or dimensions[hold].table in routes.get(fact.name, {})
                                     and not any(h.to == (entity.table if entity else None) for h in routes[fact.name][dimensions[hold].table])):
            raise ModelError(f"{what}: hold: {fact.name} has no link to {hold} (a dimension of {dimensions[hold].table})")
        m = WITHIN.fullmatch(str(v.get("within", "")).strip().lower())
        if m is None:
            raise ModelError(f"{what}: within is required: the time from the first step to the last, as '30 minutes', '2 hours' or '7 days'")
        steps = _mapping(v.get("steps"), f"{what}: steps")
        if len(steps) < 2:
            raise ModelError(f"{what}: steps: two or more, in order, each a condition on a row of {fact.name} (viewed: \"event_type = 'view'\")")
        for step, cond in steps.items():
            _ident(step, f"{what}: step")
            _row_condition(cond, fact, dimensions, f"{what}: step {step}")
            if f"{name}.{step}" in measures:
                raise ModelError(f"{what}: the measure {name}.{step} exists already")
        order = FUNNEL_ORDER_OF.get(str(v.get("order", "ordered")))
        if order is None:
            raise ModelError(f"{what}: order must be one of {', '.join(FUNNEL_ORDERS)}: other rows between the steps allowed (ordered, "
                             f"the default), none (strict), or the steps after the first in any order (any)")
        names = list(steps)
        within = (int(m.group(1)), WITHIN_OF[m.group(2)])
        f = Funnel(name, fact.name, per, within, tuple((s, str(c)) for s, c in steps.items()), str(v.get("description", "")), hold, order,
                   _exclusions(v.get("exclude"), names, order, fact, dimensions, what), _times(v.get("times"), names, order, within[1], what))
        for d in f.dims:
            if d in dimensions and (dimensions[d].measure or dimensions[d].take or dimensions[d].over) and d != per:
                kind = 'dimension from a measure' if dimensions[d].measure else 'first or last value' if dimensions[d].take else 'dimension over dimensions'
                raise ModelError(f"{what}: reads {d}, a {kind}")
        life = per == ENTITY
        for j, (step, _) in enumerate(f.steps, start=1):
            measures[f"{name}.{step}"] = Measure(f"{name}.{step}", f"{f.description or name}: {'started' if j == 1 else 'reached ' + step}",
                                                 fact.name, "count", life=life, funnel=(name, j))
        for t in f.times:
            if f"{name}.{t.name}" in measures:
                raise ModelError(f"{what}: times: the measure {name}.{t.name} exists already (a step's, or another measure's)")
            span = f"{names[t.start - 1]} to {names[t.end - 1]}" if order != "any" else f"the start to all of {', '.join(names[1:t.end])}"
            measures[f"{name}.{t.name}"] = Measure(f"{name}.{t.name}", f"{f.description or name}: {t.agg} time from {span}, in {t.unit}s",
                                                   fact.name, t.agg, life=life, funnel=(name, t.end), unit=f"{t.unit}s")
        out[name] = f
    return out


def _row_condition(cond: Any, fact: Fact, dimensions: dict[str, Dimension], what: str) -> str:
    """A condition on a row of a funnel's fact (a step, an exclusion), checked."""
    if not isinstance(cond, str):
        raise ModelError(f"{what}: expected an SQL condition on a row of {fact.name}")
    _condition(cond, dimensions, what)
    if "every(" in cond.replace(" ", "").lower():
        raise ModelError(f"{what}: every is for the conditions of measures and filter modifiers; a funnel's condition reads one row")
    _own_table(fill(cond, lambda d: f'"__d_{d}"'), fact.table, what, "read another table through a {dimension}")
    return cond


def _exclusions(raw: Any, steps: list[str], order: str, fact: Fact, dimensions: dict[str, Dimension], what: str) -> tuple[Exclusion, ...]:
    """`exclude`: name -> a condition on a row (between the first step and the last), or {where, between: [step, later step]}."""
    out = []
    for name, v in _mapping(raw, f"{what}: exclude").items():
        _ident(name, f"{what}: exclude")
        where = f"{what}: exclude: {name}"
        spec = _mapping(v, where, MODEL_KEYS["funnel exclusion"]) if isinstance(v, dict) else {"where": v}
        between = spec.get("between")
        if between is None:
            a, b = 1, len(steps)
        elif order == "any":
            raise ModelError(f"{where}: between: the steps of a funnel in any order have no order to be between; "
                             f"an exclusion there is between the first step and each later one")
        elif (not isinstance(between, list) or len(between) != 2 or any(s not in steps for s in between)
              or steps.index(between[0]) >= steps.index(between[1])):
            raise ModelError(f"{where}: between: two steps of the funnel, the earlier first ([{steps[0]}, {steps[-1]}]), got {between!r}")
        else:
            a, b = steps.index(between[0]) + 1, steps.index(between[1]) + 1
        out.append(Exclusion(str(name), _row_condition(spec.get("where"), fact, dimensions, where), (a, b)))
    return tuple(out)


def _times(raw: Any, steps: list[str], order: str, within: Within, what: str) -> tuple[ConvertTime, ...]:
    """`times`: name -> {agg, from, to, unit}: the time to convert from one step to a later one, a measure `funnel.name`."""
    out = []
    for name, v in _mapping(raw, f"{what}: times").items():
        _ident(name, f"{what}: times")
        where = f"{what}: times: {name}"
        spec = _mapping(v if v is not None else {}, where, MODEL_KEYS["funnel time"])
        agg = known_agg(spec.get("agg", "median"), TIME_AGGS)
        if agg is None:
            raise ModelError(f"{where}: agg must be one of {', '.join(TIME_AGGS)} (quantile(0.9)), got {spec.get('agg')!r}")
        start, end = spec.get("from", steps[0]), spec.get("to", steps[-1])
        if start not in steps or end not in steps or steps.index(start) >= steps.index(end):
            raise ModelError(f"{where}: from and to: two steps of the funnel, the earlier first (from {steps[0]} to {steps[-1]} when absent), "
                             f"got {start!r} and {end!r}")
        if order == "any" and start != steps[0]:
            raise ModelError(f"{where}: from: in a funnel in any order the time is counted from the first step, {steps[0]}")
        unit = TIME_UNIT_OF.get(str(spec.get("unit", within)).lower().removesuffix("s"))
        if unit is None:
            raise ModelError(f"{where}: unit must be one of {', '.join(TIME_UNITS)}, got {spec.get('unit')!r}")
        out.append(ConvertTime(str(name), agg, steps.index(start) + 1, steps.index(end) + 1, unit))
    return tuple(out)


def _controls(raw: Any, model: Model) -> dict[str, Control]:
    """Controls: name -> {request, sql or expect, tolerance, source, description}; the request must compile, the query must be
    valid SQL, the expected rows a list of lists of plain values, or one number for a request that answers one."""
    from ..compiler import QueryError, compile_query  # the compiler needs a model: imported once one is built
    from ..request_periods import undated
    out = {}
    for name, v in _mapping(raw, "controls").items():
        v = _mapping(v, f"control {name}")
        if (set(v) - set(MODEL_KEYS["control"]) or not isinstance(v.get("request"), dict)
                or ("sql" in v) == ("expect" in v) or not isinstance(v.get("sql", ""), str)):
            raise ModelError(f"control {name}: expected request (a mapping, as a query), either sql (the same rows written by "
                             f"hand) or expect (the rows themselves) and, if needed, tolerance, source and description")
        if not all(isinstance(v.get(k, ""), str) for k in ("source", "description")):
            raise ModelError(f"control {name}: source and description are texts (where the expected rows come from; the question the control answers)")
        try:
            compile_query(model, undated(v["request"]))
        except QueryError as e:
            raise ModelError(f"control {name}: request: {e}") from e
        for _, _, t in placeholders(v.get("sql", "")):
            if t not in model.tables:
                raise ModelError(f"control {name}: sql: {{{t}}} is not a table of the model")
        try:
            if "sql" in v:
                check_query(fill_tables(v["sql"], lambda t: t))
        except FormulaError as e:
            raise ModelError(f"control {name}: sql: {e}") from e
        expect: Any = v.get("expect")
        if isinstance(expect, (int, float)) and not isinstance(expect, bool):     # a golden number: the one value of the request
            asked = v["request"]
            if len(asked.get("measures") or []) != 1 or any(asked.get(k) for k in ("by", "formulas", "totals", "subtotals")):
                raise ModelError(f"control {name}: expect is one number, so the request must answer one: one measure, no by, formulas, "
                                 f"totals or subtotals (else expect is a list of rows)")
            expect = [[expect]]
        plain = (str, int, float, bool, dt.date, type(None))
        if "expect" in v and (not isinstance(expect, list) or not all(isinstance(r, list) and all(isinstance(x, plain) for x in r) for r in expect)):
            raise ModelError(f"control {name}: expect must be a list of rows, each a list of values: the `by` columns, the "
                             f"measures in order, then the flags of the total rows if the request has subtotals or totals ([[2026-01-01, 120.5], ...])")
        tol = v.get("tolerance", 1e-9)
        if isinstance(tol, bool) or not isinstance(tol, (int, float)) or not 0 <= tol < 1:
            raise ModelError(f"control {name}: tolerance must be a number from 0 to 1 (a relative difference)")
        out[str(name)] = Control(str(name), dict(v["request"]), v.get("sql"), float(tol),
                                 tuple(tuple(r) for r in expect) if expect is not None else None, str(v.get("source", "")), str(v.get("description", "")))
    return out
