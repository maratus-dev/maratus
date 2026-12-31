"""What a model offers, and what a reference means.

`catalog(model)` lists measures, dimensions and modifiers as plain data (ready for JSON): for every measure the dimensions
it can be broken down by, for every dimension the facts that reach it. `explain(model, reference)` shows how a reference
breaks down into base measures and the context each of them is counted in. `markdown(model)` is the model in words, for a
system prompt. The JSON Schema of a request is request_schema.py's.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Mapping
from typing import Any

from .catalog_entities import calendar_keys, entities, entity_lines
from .dates import _start
from .formula import Ref, dimensions_of, parse_formula, parse_reference
from .key_labels import PeriodLabels
from .model import (
    ENTITY,
    EVERY,
    GRAINS,
    MONTHS,
    PLAIN,
    WEEKDAYS,
    Calendar,
    Dimension,
    EvenBins,
    Measure,
    Model,
    QuantileBins,
    cohort_grain,
    counting_spec,
    life_name,
    lived,
    named_mods,
    peers_spec,
    quantiles_spec,
    roles,
    scope_name,
    shift_name,
    start_name,
    step_labels,
    window_name,
)
from .model.durations import duration_words, written_agg
from .model.joined import as_written
from .model.lives import reads_lives
from .model.private import veiled
from .request_schema import request_schema
from .resolve import Inst, Resolver

__all__ = ["base_measures", "catalog", "explain", "markdown", "refs", "request_schema"]


def _binned(dim: Dimension) -> dict[str, Any]:
    """The bins of a dimension in bins (those of one width with how they read), and the labels of listed edges (the bin below the first one is minus infinity)."""
    if dim.peers is not None:
        return {"peers": peers_spec(dim.peers), "agg": dim.peers.agg}
    if not dim.bins:
        return {}
    if isinstance(dim.bins, QuantileBins):
        return {"bins": quantiles_spec(dim.bins)}
    bins = ({"width": dim.bins.width, "from": dim.bins.first, **({"labels": dim.labels} if dim.labels else {})} if isinstance(dim.bins, EvenBins)
            else list(dim.bins))
    labels = [{"value": k if math.isfinite(k) else "-Infinity", "label": t} for k, t in dim.bin_labels]
    return {"bins": bins, **({"labels": labels} if labels else {})}


def refs(model: Model, name: str) -> list[Ref]:
    """The measure references a derived measure's formula, or a nested measure's `of`, is made of."""
    x = model.measures[name]
    if x.nested:
        r = parse_reference(str(x.of), frozenset(model.measures))
        return [r] if r else []
    return list(parse_formula(str(x.expr), frozenset(model.measures)).refs)


def base_measures(model: Model, name: str, seen: tuple[str, ...] = ()) -> list[str]:
    """The base measures a measure is computed from (itself for a base measure), in order of first use."""
    x = model.measures[name]
    if x.base or name in seen:
        return [name]
    out: list[str] = []
    for r in refs(model, name):
        out += [b for b in base_measures(model, r.name, (*seen, name)) if b not in out]
        mods = [model.modifiers[m] for m in named_mods(r.mods, model.modifiers) if m in model.modifiers]
        out += [str(m.measure) for m in mods if m.kind in ("trim", "cap") and m.measure not in out]
    return out


def _needs(model: Model, name: str, dims: frozenset[str] = frozenset(), seen: tuple[str, ...] = ()) -> list[tuple[str, frozenset[str]]]:
    """(base measure, dimensions its rows must have whatever the breakdown): its `where` and the filters of its context."""
    x = model.measures[name]
    if x.base:
        steps = set(model.funnels[x.funnel[0]].dims) if x.funnel else set()
        return [(name, dims | set(dimensions_of(x.where or "")) | steps)]
    if name in seen:
        return []
    out = []
    if x.nested:                                          # per entity or a calendar grain: every fact has one (of a formula: checked at load)
        dims = dims | {p for p in x.pers if p in model.dimensions}
    for r in refs(model, name):
        mods = [model.modifiers[m] for m in named_mods(r.mods, model.modifiers) if m in model.modifiers]
        inner = dims | {d for m in mods for d in m.dims}
        out += _needs(model, r.name, frozenset(inner), (*seen, name))
        for m in mods:
            if m.kind in ("trim", "cap"):                 # the ranking measure, in the same filters
                out += _needs(model, str(m.measure), frozenset(inner), (*seen, name))
    return out


def catalog(model: Model, known: Mapping[str, tuple[str, ...]] | None = None) -> dict[str, Any]:
    """`known`: the values of dimensions that have few, as the data holds them (the engine's data profile): a dimension's
    `known` in the catalog, beside the model's `examples`."""
    facts = {name: [d for d, dim in model.dimensions.items() if model.reachable(f, dim)] for name, f in model.facts.items()}
    # a breakdown by a dimension a fact with `unlinked: whole` cannot reach takes it whole: never empty there
    shown = {name: list(model.dimensions) if f.unlinked == "whole" else facts[name] for name, f in model.facts.items()}

    def dims_of(name: str) -> list[str]:
        needs = _needs(model, name)
        if not all(set(ds) <= set(facts[str(model.measures[b].fact)]) for b, ds in needs):
            return []                                     # empty whatever the breakdown
        return [d for d in model.dimensions if all(d in shown[str(model.measures[b].fact)] for b, _ in needs)]

    measures = []
    for name, x in model.measures.items():
        item: dict[str, Any] = {"name": name, "description": x.description, "kind": "base" if x.base else "nested" if x.nested else "derived"}
        if x.funnel:
            fn = model.funnels[x.funnel[0]]
            item |= {"kind": "funnel step", "fact": x.fact, "funnel": fn.name, "step": x.funnel[1], "per": fn.per, "hold": fn.hold,
                     "within": f"{fn.within[0]} {fn.within[1]}{'s' if fn.within[0] > 1 else ''}",
                     "order": fn.order if fn.order != "ordered" else None, "exclude": {e.name: e.where for e in fn.exclude} or None}
            if t := fn.time(name):
                item |= {"kind": "funnel time", "agg": t.agg, "from": fn.steps[t.start - 1][0], "to": fn.steps[t.end - 1][0], "unit": t.unit}
        elif x.base:
            item |= {"fact": model.facts[str(x.fact)].of or x.fact, "date": x.date, "via": dict(x.via) or None, "agg": written_agg(x), "expr": x.expr and as_written(_seen(model, x, x.expr)), "where": x.where and _seen(model, x, x.where), "life": x.life,
                     "read": x.on, **({"unit": x.unit, "merge_overlaps": x.merge_overlaps} if x.on == "duration" else {})}
        elif x.nested:
            item |= {"agg": x.over, "of": x.of, "per": list(x.pers) if x.also else x.per, "base_measures": base_measures(model, name)}
        else:
            item |= {"formula": x.expr, "base_measures": base_measures(model, name)}
        item["dimensions"] = dims_of(name)
        item["guard"] = x.guard
        item["round"] = x.places
        item["caveat"] = x.caveat
        item["volume"] = x.volume
        item |= {"synonyms": list(x.synonyms) or None, "questions": list(x.questions) or None}
        measures.append({k: v for k, v in item.items() if v is not None and v != ""})
    dimensions = [{"name": d, "description": dim.description, "caveat": dim.caveat or None, "table": model.source(dim.table), "role": dim.table if dim.table in model.sources else None,
                   "type": "date" if dim.value_type == "date" else None, "measure": dim.measure,
                   "take": dim.take and {"value": dim.take, "fact": dim.take_fact, **({"where": dim.take_where} if dim.take_where is not None else {})},
                   "over": list(dim.over) or None, "per": dim.per, "period": counting_spec(dim.period) if dim.period != "as_of" else None, "synonyms": list(dim.synonyms) or None, "examples": list(dim.examples) or None, "values": list(dim.values) or None, "missing": [c.isoformat() if isinstance(c, dt.date) else c for c in dim.codes] or None,
                   "known": list((known or {}).get(d, ())) or None, "facts": [f for f, ds in facts.items() if d in ds and not model.facts[f].of], "through": roles(model, d) or None,
                   **_binned(dim)} for d, dim in model.dimensions.items()]
    modifiers = []
    for name, m in model.modifiers.items():
        item = {"name": name, "description": m.description, "kind": m.kind}
        if m.kind == "filter":
            item |= {"filters": {d: a.spec() for d, a in m.filters}, "where": m.where}
        else:
            item |= {"measure": m.measure, "drop_above": m.drop_above, "drop_below": m.drop_below, "drop_largest": m.drop_largest, "quantile": m.quantile, "per": m.per, "unranked": "drop" if m.unranked == "drop" else None}
        modifiers.append({k: v for k, v in item.items() if v not in (None, {}, "")})
    units = model.calendar.units
    own = f" (or {', '.join(units[len(GRAINS):])}: the model's calendar)" if len(units) > len(GRAINS) else ""
    calendar = calendar_keys(model)
    ent = model.entity
    anchors = [{"name": n, "column": c, "default": c == ent.anchor} for n, c in ent.anchors.items()] if ent else []
    # the steps of life and how to read their keys: n days or a unit of the calendar a step (numbered 0, 1, ...), or brackets keyed by their first day
    steps = [{"name": n, "days": s} if isinstance(s, int) else {"name": n, "calendar": s} if isinstance(s, str)
             else {"name": n, "brackets": [{"value": k, "label": t} for k, t in step_labels(s)]}
             for n, s in model.steps.items()] if reads_lives(model) else []
    parameters = [{k: v for k, v in {"name": p.name, "description": p.description, "of": p.of, "default": p.default, "values": list(p.values)}.items()
                   if v not in ("", None, [])} for p in model.parameters.values()]
    # second time axes: whole units since a date of the entity, negative before it
    axes = [{"name": a.name, "since": a.since, "keys": [a.key(u) for u in a.units]} for a in ent.axes.values()] if ent else []
    kept = [{"fact": f.name, "version": list(v.version), "per": list(v.per), "lines": list(v.lines) or None, "values": list(v.values) or None, "default": v.default} for f in model.facts.values()
            if f.of is None and (v := f.versions) is not None]
    kinds = [{k: v for k, v in {"fact": f.name, "stored_totals": [{"column": x.column, "values": list(x.values), "default": x.default} for x in f.stored_totals],
                                "needs_one": list(f.needs_one)}.items() if v} for f in model.facts.values() if f.of is None and (f.stored_totals or f.needs_one)]
    facted = [{"name": f.name, "caveat": f.caveat} for f in model.facts.values() if f.of is None and f.caveat]
    surveys = [{"fact": f.name, "weight": x.weight, "replicates": len(x.replicates), "method": x.words} for f in model.facts.values() if f.of is None for x in f.survey]
    return {"name": model.name, "measures": measures, "dimensions": [{k: v for k, v in d.items() if v not in (None, "")} for d in dimensions],
            **({"facts": facted} if facted else {}),
            **({"parameters": parameters} if parameters else {}),
            **({"surveys": surveys} if surveys else {}),
            **({"versions": [{k: x for k, x in v.items() if x is not None} for v in kept]} if kept else {}),
            **({"rows_of_kinds": kinds} if kinds else {}),
            **({"experiments": [{k: v for k, v in {"name": x.name, "description": x.description, "variants": list(x.variants), "control": x.control,
                                                   "split": dict(x.split), "ends": x.ends and x.ends.isoformat(), "cuped": x.cuped,
                                                   "sequential": x.sequential}.items()
                                if v not in ("", None)}
                                for x in model.experiments.values()]} if model.experiments else {}), "calendar": calendar, **({"steps": steps} if steps else {}), **({"axes": axes} if axes else {}), "modifiers": modifiers, **({"anchors": anchors} if anchors else {}), **({"entities": entities(model)} if model.entities else {}),
            "built_in_modifiers": {**({"D<n>": "the first n days of the entity's life: days 0..n-1, day 0 the anchor day", "DAY<n>": "exactly day n of life, n days after the anchor day (day 0)", "DAY<n>+": "day n and every later day up to as_of",
                                       "life(a, b)": "days a..b of the entity's life (life(7, 13): the second week; day -1 is the day before the anchor)"} if reads_lives(model) or not model.entity else {}),
                                   "total(d, ...)": "the total over these dimensions of this answer: the measure not broken down by them, under the request's filters as every measure "
                                                    "(ignore(d) lifts those); total: broken down by none",
                                   "by(d, ...)": "the measure broken down only by these dimensions of the breakdown, not by the others",
                                   "ignore(d, ...)": "the request's filters on these dimensions do not cut the measure; ignore(period): nor does `period`",
                                   "last(n, unit)": f"the n days, weeks, months, quarters or years{own} up to the last day of a row",
                                   "to_date(unit)": f"from the start of the week, month, quarter or year{own} up to the last day of a row; to_date: from the start",
                                   "shift(n, unit)": f"the measure n days, weeks, months, quarters or years{own} away (n < 0: earlier), in the row of the current period; "
                                                     "its moved days are read up to as_of",
                                   "shift(n, period)": "the measure n lengths of the request's period away (shift(-1, period): the previous period of the same length)",
                                   "parallel(n, unit)": f"the measure of the whole weeks, months, quarters or years{own} n units away from a row's days, "
                                                        "however as_of or `period` cuts the row (DAX's PARALLELPERIOD: last month's close in this month); "
                                                        "by a key made of whole units only",
                                   "before(date)": "only the rows of the days before that date (not including it), inside `period`; also before(this month), before(last 7 days): before the first day of that period, counted from as_of",
                                   "after(date)": "only the rows of that date and later, inside `period`; also after(last 3 months): from the first day of that period on",
                                   "share(X)": "X one modifier (a filter, a life window, a shift, a window, a trim, ...): the measure with X divided by the "
                                               "measure without it, whatever the order of the other modifiers: revenue@D7@share(paid) is revenue@D7@paid / revenue@D7",
                                   "share(d, ...)": "d dimensions: the part of the row in the total over them, revenue@share(country) is revenue / revenue@total(country), "
                                                    "under the request's filters",
                                   "same_entities(n, unit)": "only the entities that have rows of the measure's fact in the row's period and in the period n units away "
                                                             "(like-for-like: revenue@same_entities@relative_change(-1, month); the bare form takes the shift of the comparison)",
                                   "same_entities(all)": "one set of the entities present in every period of the answer, used for every row, so the levels "
                                                         "make one comparable series and their changes chain (revenue@same_entities(all))",
                                   "delta(n, unit)": "the measure minus itself shifted n units (delta(-1, month): the change from a month back), in any order among "
                                                     "the other modifiers; empty or 0 where the shift has no rows, as every measure",
                                   "relative_change(n, unit)": "(the measure - the measure shifted n units) / the measure shifted n units, a fraction (0.25: 25 % more); "
                                                      "empty where the shifted value is 0 or empty",
                                   **({"version(first)": "of a fact that holds several versions of a record (facts under `versions`), the first of each record; "
                                                         "version(previous): the one before the last (a record with one version has none), version(last): the latest; "
                                                         "one named: a filter on a dimension of the version"} if kept else {}),
                                   **({"anchor(name)": "every life of the measure starts on this anchor of the entity, whatever the request's anchor"}
                                      if anchors else {})}}


def calendar_text(cal: Calendar) -> str:
    """The model's calendar in words: the first day of its weeks, its fiscal year, its retail calendar."""
    words = [f"Weeks start on {WEEKDAYS[cal.week_start].capitalize()}."]
    if cal.fiscal_start is not None:
        first = dt.date(2026, cal.fiscal_start, 1)
        words.append(f"The fiscal year starts on 1 {MONTHS[cal.fiscal_start - 1].capitalize()} (fiscal_quarter, fiscal_year: its first day; "
                     f"the quarter from {first} is {PeriodLabels('fiscal_quarter', cal).label(first)}).")
    if r := cal.retail:
        end = MONTHS[r.year_end - 1].capitalize()
        ending = f"the last week that ends in {end}" if r.year_ends == "last" else f"the week that ends nearest the end of {end}"
        words.append(f"The retail calendar has years of whole weeks from {WEEKDAYS[r.week_start].capitalize()}, each ending with {ending}; "
                     f"quarters of 13 weeks in months of {'-'.join(map(str, r.weeks))} weeks, the 53rd week in the last month "
                     f"(retail_week ... retail_year: its first day; the week from {(week := _start('retail_week', dt.date(2026, 5, 13), cal))} is "
                     f"{PeriodLabels('retail_week', cal).label(week)}).")
    return " ".join(words)


def explain(model: Model, reference: str) -> str:
    """The reference as a formula over base measures in context, then what each of them counts."""
    r = Resolver(model)
    tree = r.ref(reference)
    formula = _formula(r, tree)
    lines = [f"{reference} = {formula}"] if formula != reference else [reference]
    lines += _lines(model, r, "  ")
    lines += [f"  note: {n}" for n in dict.fromkeys(r.notes)]
    return "\n".join(lines)


def _formula(r: Resolver, tree: Any) -> str:
    names = {alias: _name(i) for i, alias in r.insts.items()}
    return re.sub(r'"(c\d+)"', lambda m: names[m[1]], tree.sql(dialect="duckdb"))


def _lines(model: Model, r: Resolver, indent: str) -> list[str]:
    """What each instance counts; for a nested measure over a formula, the formula per group and what it counts, indented."""
    out = []
    for i in r.insts:
        if not model.measures[i.measure].nested:
            out.append(f"{indent}{_name(i)}: {_describe(model, i)}")
            continue
        _, agg, per = i.per or ("", "", "")
        tree, sub = r.inner(i)
        rows = ("entity" if per == ENTITY else per if model.calendar.unit(per) else f"combination of {per}" if ", " in per else
                f"step of life {per}" if per in model.steps else f"cohort ({per})" if cohort_grain(per) else f"value of {per}")
        # a window over dates on it, or in its formula: at each row's last day, or per a calendar grain at each group's own
        where = " in the window of each row" if i.windowed else ", each window ending at that period," if i.rolling and any(model.calendar.unit(p) for p in per.split(", ")) else ""
        out.append(f"{indent}{_name(i)}: {agg} over every {rows} with rows{where} of {_formula(sub, tree)}, counted per {rows}")
        out += _lines(model, sub, indent + "  ")
    return out


def _name(i: Inst) -> str:
    mods = [*i.filters, *([life_name(i.life)] if i.life else []), *([shift_name(i.shift)] if i.shift else []), *([i.trim[0]] if i.trim else []),
            *([scope_name("total", i.whole)] if i.whole else []), *([scope_name("by", i.keep)] if i.keep is not None else []),
            *([scope_name("ignore", i.ignore)] if i.ignore else []), *([window_name(i.window)] if i.window else []),
            *([start_name(i.anchor)] if i.anchor else [])]
    return "@".join([i.per[0] if i.per else i.measure, *mods])


def _seen(model: Model, x: Measure, sql: str) -> str:
    """SQL of a base measure as the catalog shows it: a private column it counts by no name."""
    return veiled(model, model.facts[str(x.fact)].table, sql)


def _describe(model: Model, i: Inst) -> str:
    if i.per:
        _, agg, per = i.per
        rows = "entity" if per == ENTITY else f"value of {per}"
        return f"{agg} over every {rows} of: " + _describe(model, Inst(i.measure, i.filters, i.life, i.trim, i.shift, i.whole, i.ignore, keep=i.keep))
    x = model.measures[i.measure]
    fact = model.facts[str(x.fact)]
    if x.funnel:
        fn = model.funnels[x.funnel[0]]
        steps = " -> ".join(f"{s} ({c})" for s, c in fn.steps[:x.funnel[1]])
        n, unit = fn.within
        who = "entities" if fn.per == ENTITY else f"values of {fn.per}"
        same = f", all with the same {fn.hold}" if fn.hold else ""
        order = {"ordered": "in this order", "strict": "in this order with no other row between", "any": "the first, then the others in any order"}[fn.order]
        names = [s for s, _ in fn.steps]
        clear = [f"no row where {x.where} between {names[x.between[0] - 1]} and {names[x.between[1] - 1]}" for x in fn.exclude]
        parts = [(f"{who} whose rows of {fact.name} go {steps} {order}{same} within {n} {unit}{'s' if n > 1 else ''} of the first"
                  + "".join(f", {c}" for c in clear) + ", counted in the row of their first step (in the period, its window over by as_of)")]
        if t := fn.time(i.measure):
            span = f"{names[t.start - 1]} to {names[t.end - 1]}" if fn.order != "any" else f"{names[0]} to the last of {', '.join(names[1:t.end])}"
            parts = [f"{t.agg} of the time from {span}, in {t.unit}s, of the " + parts[0] + f" and reached {names[t.end - 1]}"]
        parts += [f"{f}: " + " and ".join([a.text(d) for d, a in model.modifiers[f].filters]
                                         + ([str(model.modifiers[f].where)] if model.modifiers[f].where else [])) for f in i.filters]
        return "; ".join(parts)
    if x.agg == "count":
        what = f"count of rows where {_seen(model, x, x.expr)} is not empty" if x.expr else "count of rows"
    elif x.on == "duration":
        what = f"{duration_words(x)}, of the rows"
    elif x.agg == "count_distinct":
        what = f"count of distinct {as_written(_seen(model, x, str(x.expr)))}"
    else:
        what = f"{x.agg} of {x.expr}"
    parts = [f"{what} in {fact.of or fact.name}" + (f", dated by its {x.date} date ({as_written(fact.date)})" if x.date else "")
             + "".join(f", {t} read by the join of {r}" for t, r in x.via)]
    if x.on in READ_WORDS:
        parts.append(READ_WORDS[x.on])
    if x.where:
        parts.append(f"where {_seen(model, x, x.where)}")
    for f in i.filters:
        m = model.modifiers[f]
        cond = [a.text(d) for d, a in m.filters] + ([m.where] if m.where else [])
        parts.append(f"{f}: {' and '.join(cond)}")
    if i.life:
        first, last, hours = i.life
        if fact.entity and x.life and not model.is_anchor_fact(fact):
            days = f"hours {hours[0]}..{hours[1]}" if hours else f"day {first} or later (up to as_of)" if last is None else f"day {last}" if first == last else f"days {first}..{last}"
            parts.append(f"{days} of each entity's life{' (hour 0 starts at the anchor)' if hours else ''}, cohorts that lived {lived(i.life)} days by as_of")
        else:
            parts.append(f"{'cohorts' if fact.entity else 'days'} old enough for {lived(i.life)} days by as_of")
    if i.shift:
        when = f"{abs(i.shift.n)} {i.shift.unit}{'s' if abs(i.shift.n) > 1 else ''} {'earlier' if i.shift.n < 0 else 'later'}"
        parts.append(f"rows of the whole {i.shift.unit}s {when}, counted in the row of the current period, however as_of cuts it" if i.shift.whole
                     else f"rows {when}, counted in the row of the current period")
    if i.window:
        kind, w, along = i.window
        span = (f"the {w} {along}{'s' if w and w > 1 else ''}" if kind == "last" else f"from the start of the {along}" if along else "from the start")
        parts.append(f"cohort days: {span} up to the last day of each row (not after the period or the last cohort day old enough)" if i.life else
                     f"{span} up to the last day of each row (not after the period or as_of)")
    if i.whole:
        parts.append("one value for every row of the breakdown" if i.whole == (EVERY,) else f"not broken down by {', '.join(i.whole)}")
    if i.keep is not None:
        parts.append(f"broken down only by {', '.join(i.keep)} of the breakdown" if i.keep else "one value for every row of the breakdown")
    if i.ignore:
        parts.append(f"the request's filters on {', '.join(i.ignore)} do not apply")
    if i.trim and model.modifiers[i.trim[0]].kind == "cap":
        m = model.modifiers[i.trim[0]]
        parts.append(f"each {m.per or 'entity'}'s value capped at the {m.quantile:g} quantile of {_name(i.trim[1])} in each row of the breakdown"
                     + (" (in its window)" if i.window else ""))
    elif i.trim:
        m = model.modifiers[i.trim[0]]
        rule = (f"the top {m.drop_largest}" if m.drop_largest else
                " and ".join([*([f"above the {m.drop_above:g} quantile"] if m.drop_above is not None else []),
                              *([f"below the {m.drop_below:g} quantile"] if m.drop_below is not None else [])]))
        ranked = f"values of {m.per}" if m.per else "entities"
        parts.append(f"without the {ranked} {rule} of {_name(i.trim[1])} in each row of the breakdown" + (" (in its window)" if i.window else "")
                     + ("" if m.unranked == "keep" else f", and without the rows that have no {m.per or 'entity'}"))
    return "; ".join(parts)


READ_WORDS: Mapping[Any, str] = {           # which rows of a fact of intervals a measure counts in a row of the answer (`read`; a duration says its own)
    "closing": "those that hold at the end of the row's last day", "opening": "those that hold at the end of the day before the row's first",
    "touching": "those that hold on any of the row's days", "average": "those that hold, averaged over the row's days",
    "each_day": "those that hold on each of the row's days, added up", "started": "on the day each starts", "ended": "on the day each ends"}


def counted_as(model: Model, m: Mapping[str, Any]) -> str:
    """How a measure of the catalog is counted, in a few words: its aggregate over its fact, or its formula."""
    dated = (f" by its {m['date']} date" if m.get("date") else "") + "".join(f", {t} read by the join of {r}" for t, r in (m.get("via") or {}).items())
    of = duration_words(model.measures[m["name"]]) if m.get("read") == "duration" else f"{m.get('agg')} of {m.get('expr') or 'rows'}"
    held = f", {READ_WORDS[m['read']]}" if m.get("read") in READ_WORDS else ""
    kept = f" where {m['where']}" if m.get("where") else ""
    return str(m.get("formula") or (f"{of} in {m['fact']}{dated}{held}{kept}" if m.get("fact") and m.get("agg") else
                                    f"{m['agg']} over {m.get('per')} of {m.get('of')}" if m.get("of") else m["kind"]))


def markdown(model: Model, known: Mapping[str, tuple[str, ...]] | None = None) -> str:
    """The model as markdown, for the system prompt of an assistant that writes requests: what can be asked, in its words."""
    cat, req = catalog(model, known), request_schema(model)["properties"]
    def words(x: dict[str, Any]) -> str:
        return "".join([" Its values are dates, written YYYY-MM-DD." if x.get("type") == "date" else "",
                        f" Also called: {', '.join(x['synonyms'])}." if x.get("synonyms") else "",
                        f" Its values are the numbers of {len(q) + 1 if isinstance(q, list) else q} groups by quantiles, 1 the lowest." if isinstance(x.get("bins"), dict) and (q := x["bins"].get("quantiles")) else "",
                        " Its values are the lower edges of bins: " + ", ".join(f"{b['value']} = {b['label']}" for b in x["labels"]) + "." if x.get("labels") else "",
                        f" Its only values: {', '.join(map(str, x['values']))}." if x.get("values") else
                        f" Its values in the data: {', '.join(map(str, x['known']))}." if x.get("known") else
                        f" Values such as: {', '.join(map(str, x['examples']))}." if x.get("examples") else "",
                        f" {', '.join(map(str, x['missing']))} in the data mean no answer and are read as empty (`{{\"empty\": true}}` in a filter)." if x.get("missing") else "",
                        f" Through another role of its table: {', '.join(f'`{p}`' for p in x['through'])}." if x.get("through") else "",
                        f" Answers: {' '.join(x['questions'])}" if x.get("questions") else "",
                        f" The author's caveat: {x['caveat']}" if x.get("caveat") else ""])
    out = [f"# Measures of the model {model.name}", "",
           ("Answer with a request (JSON) to the engine; it writes the SQL. Read the notes of every answer. A request the model cannot answer "
            "comes back with the nearest requests it answers, each with what it changes: ask the user which one to run; never write SQL "
            "around the model."), "", "## Measures", ""]
    for m in cat["measures"]:
        how = counted_as(model, m)
        guard = f" Empty where {m['guard']} does not hold." if m.get("guard") else ""
        rounds = f" Rounded to {m['round']} decimal places in the answer." if m.get("round") is not None else ""
        volume = f" Its volume: `{m['volume']}` (a change splits into volume, mix and rate by `mix_rate`)." if m.get("volume") else ""
        out.append(f"- `{m['name']}`: {m.get('description') or how}" + (f" ({how})" if m.get("description") else "") + f".{guard}{rounds}{volume}{words(m)}")
    out += ["", "## Dimensions", ""]
    out += [f"- `{d['name']}`" + (f": {d['description']}." if d.get("description") else ".") + words(d) for d in cat["dimensions"]]
    if cat.get("facts"):
        out += ["", "## Caveats of the facts", "", "Every answer that reads one of these facts says its caveat.", ""]
        out += [f"- `{f['name']}`: {f['caveat']}" for f in cat["facts"]]
    out += ["", "## Calendar", "", ", ".join(f"`{c}`" for c in cat["calendar"])]
    if model.calendar != PLAIN:
        out += ["", calendar_text(model.calendar)]
    if cat.get("steps"):
        out += ["", "Steps of life (a key of `by`; the value in a row is the step's number, a bracket's is its first day of life):", ""]
        out += [f"- `{s['name']}`: " + (f"{s['days']} day{'s' if s['days'] > 1 else ''} a step, numbered 0, 1, 2..." if "days" in s else
                                       f"{s['calendar']}s of the calendar, 0 the one of the anchor's day, 1 the next..." if "calendar" in s else
                                       "brackets of days of life, " + ", ".join(f"{b['value']} = days {b['label']}" if b["label"] != str(b["value"])
                                                                                 else f"{b['value']} = day {b['label']}" for b in s["brackets"]))
                for s in cat["steps"]]
    if cat.get("axes"):
        out += ["", ("Time axes of the entity (a key of `by`; the value is whole hours, days or weeks since that date of the entity, "
                     "0 on it, negative before it):"), ""]
        out += [f"- `{a['name']}` since {a['since']}: " + ", ".join(f"`{k}`" for k in a["keys"]) for a in cat["axes"]]
    out += ["", "## Modifiers", "",
            "Written after a measure: `MEASURE@modifier@...` (`revenue@paid@D7`).", ""]
    out += [f"- `{m['name']}`: {m.get('description') or m['kind']}." for m in cat["modifiers"]]
    out += [f"- `{k}`: {v}." for k, v in cat["built_in_modifiers"].items()]
    if cat.get("versions"):
        out += ["", "## Versions", "", ("Facts that hold several publications of a record. A measure reads one of them, never their sum; by a dimension of the "
                                       "version each row is one of them."), ""]
        out += [f"- `{x['fact']}`: a record is {', '.join(f'`{c}`' for c in x['per'])}, its versions are told apart by {', '.join(f'`{c}`' for c in x['version'])}"
                + (f" ({' < '.join(map(str, x['values']))})" if x.get("values") else "") + f"; the {x['default']} is read when a request names none."
                for x in cat["versions"]]
    if cat.get("rows_of_kinds"):
        out += ["", "## Rows of several kinds", "", "Facts whose tables hold rows that are never added up together.", ""]
        out += [f"- `{x['fact']}`: the rows where `{s['column']}` is {', '.join(map(str, s['values']))} are totals of the others; a measure that names no `{s['column']}` reads "
                + ("the total" if s["default"] == "total" else "the others") + ", by it the others, and a filter on the value reads the total."
                for x in cat["rows_of_kinds"] for s in x.get("stored_totals", ())]
        out += [f"- `{x['fact']}`: a measure reads one value of `{c}`: filter by one, or break down by it (without `totals`)." for x in cat["rows_of_kinds"] for c in x.get("needs_one", ())]
    if cat.get("surveys"):
        out += ["", "## Survey weights", "", "Facts whose rows are a survey's respondents. A total, a share or an average of people is of weighted sums, never of rows counted.", ""]
        out += [f"- `{x['fact']}`: a row stands for `{x['weight']}` people or households; " + (f"`intervals` gives the survey's margin of error ({x['replicates']} replicate weights)."
                                                                                              if x["replicates"] else "no margin of error is published with it.") for x in cat["surveys"]]
    if cat.get("parameters"):
        out += ["", "## Parameters", "", ("A value the request chooses in `filters`, one value, for every measure in it. One that lists its values can be a key of `by`: "
                                         "a row per value (`filters` then takes a list of them), the rows of different values compared, never added up."), ""]
        out += [f"- `{x['name']}`: " + (f"one of {', '.join(f'`{v}`' for v in x['values'])}" if x.get("values") else
                                         f"a value of `{x['of']}`" if x.get("of") else "a value")
                + (f", {x['description']}" if x.get("description") else "") + f"; {x['default']} when absent." for x in cat["parameters"]]
    if cat.get("anchors"):
        out += ["", "## Anchors", "", "The day each entity's life starts; a request picks one with `anchor`, for every measure in it.", ""]
        out += [f"- `{a['name']}`: the column {a['column']}" + (" (the default)." if a["default"] else ".") for a in cat["anchors"]]
    if cat.get("entities"):
        out += entity_lines(cat["entities"])
    if cat.get("experiments"):
        out += ["", "## Experiments", "", ("A request with `experiment` answers a row per variant: each measure per unit from its exposure, its lift "
                                           "against the control (`<measure>__lift`) with an interval; read its notes (a sample ratio mismatch, units "
                                           "in two variants) before the numbers."), ""]
        out += [f"- `{x['name']}`" + (f": {x['description']}" if x.get("description") else "") + f"; variants {', '.join(f'`{v}`' for v in x['variants'])}, "
                f"control `{x['control']}`" + (f", ends {x['ends']}" if x.get("ends") else "") + "." for x in cat["experiments"]]
    out += ["", "## A request", ""]
    out += [f"- `{k}`: {v['description'].split('; modifiers:')[0]}" for k, v in req.items() if v.get("description")]   # measures are above
    return "\n".join(out) + "\n"
