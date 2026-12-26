"""A request of an experiment (`"experiment": name`, docs/design/experiments.md): rewritten into a request of the model
built for it (model/experiments.py), one statement as every request, and its answer read back.

The request asked becomes:
- `by` the variant first (the experiment's name), then the request's keys; a filter to the variants of `split` (a unit in
  two variants, or none, has no variant);
- per measure m asked: the formula `__xv<k>`, m per unit (m over the units it is counted over) when m adds up over
  units, m itself when it is a ratio; and the lift `__xl<k>` = `__xv<k> / __xv<k>@control@total(variant) - 1`, whose
  interval is the engine's (the delta method over the entities, or the bootstrap);
- a measure without a life window counts from the exposure (`@DAY0+`): no row before it;
- the units (`<name>.units`), and, read by `engine.run` and then left out, the units assigned to each variant, those in two
  variants, those the entity table does not hold: the sample ratio check (Pearson's chi-square, p < 0.001) and its notes.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from .errors import BadFormula, Conflict, QueryError, UnknownKey, _suggest
from .experiments_sql import KEPT_LIFT, Cuped, cuped_plan
from .formula import REF, parse_formula, parse_reference
from .known import parse_known
from .model import Experiment, Model, compare_of, is_share, life_name, life_window, lived
from .model.durations import COVERED, per_entity
from .model.experiments import names, variant_measure
from .model.refs import Life, anchor_of, cut_words, each_of, like_of, period_shift, scope, share_arg, share_dims, time_shift, time_window
from .notes import Note
from .request import Compiled, no_parameter, with_formulas
from .request_filters import filter_names
from .resolve import Resolver

SRM_P = 0.001            # the sample ratio check fails below this p-value (GrowthBook's and Eppo's default; Harness too)
REFUSED = {              # keys of a request an experiment's request does not take, and why
    "period": "an experiment reads each unit from its exposure on; `cohort` picks the units by the day of their exposure",
    "entity": "an experiment's units are the model's `entity`",
    "anchor": "the experiment's exposure is the anchor of every measure in it",
    "totals": "a row adding up the variants is no variant",
    "subtotals": "a row adding up the variants is no variant",
    "having": "the rows are the experiment's variants",
    "sort": "the rows are the experiment's variants, in their order",
    "limit": "the rows are the experiment's variants",
    "others": "the rows are the experiment's variants",
    "candidates": "the rows are the experiment's variants",
    "chart": "the rows are the experiment's variants",
    "sample": "the experiment reads every unit",
    "min_group": "the rows are the experiment's variants",
    "timezone": "the experiment's days are the model's",
    "snapshot": "not built for an experiment",
    "define": "not built for an experiment: put the measure in the model, or write it in `formulas`",
}
Degree = int | None      # how a measure grows with the units: 1 adds up over them, 0 a ratio; None: neither (mixed, a function)


@dataclass(frozen=True, slots=True)
class Plan:
    """How an experiment's answer is read back: its columns' names as shown, the columns `run` reads and leaves out,
    the interval's level."""
    experiment: Experiment
    shown: tuple[tuple[str, str], ...]        # a column of the statement -> its name in the answer
    hidden: tuple[str, ...]                    # the statement's columns read by `run`: units per variant, in two variants, unknown
    level: float
    lifts: tuple[str, ...]                     # the lift columns as shown, for the note on the noise
    cuped: Cuped | None = None                 # the measures adjusted by their pre-exposure values, and how

    def needs_sql(self) -> bool:
        """Whether the answer's statement is joined or rewritten around (CUPED, always-valid intervals: experiments_sql.py)."""
        return self.cuped is not None or self.experiment.sequential is not None

    def name(self, column: str) -> str:
        return dict(self.shown).get(column, column)


def experiment_request(model: Model, body: dict[str, Any]) -> tuple[Model, dict[str, Any], Plan, list[Note]]:
    """The model and the plain request an experiment's request is compiled as, how to read its answer, and its notes."""
    name = body.get("experiment")
    if not isinstance(name, str) or name not in model.experiments:
        known = ", ".join(model.experiments) or "none"
        raise UnknownKey(f"experiment: unknown experiment {name!r} (the model's: {known})", _suggest(str(name), {n: n for n in model.experiments}))
    for key, why in REFUSED.items():
        if body.get(key) not in (None, False, [], {}):
            raise Conflict(f"{key}: not in a request of an experiment: {why}")
    x = model.experiments[name]
    n = names(name)
    parsed_known = parse_known(model, body, model.timezone)
    given = body.get("as_of")
    as_of = parsed_known[1] if parsed_known is not None and given is None else _as_of(given, model)
    notes: list[Note] = []
    if x.ends is not None and as_of > x.ends:
        notes.append(Note("EXPERIMENT_ENDED", f"{name}: read up to its planned last day {x.ends} (ends), not {as_of}: the days after the "
                                              f"test are not the test"))
        as_of = x.ends
    level, intervals = _level(body.get("intervals"))
    if x.sequential is not None and isinstance(intervals, dict) and intervals.get("bootstrap") is not None:
        raise Conflict(f"intervals: {name} is read with always-valid intervals (sequential), which are built on the normal interval of "
                       f"the delta method, not on the bootstrap's replicates")
    if isinstance(intervals, dict) and intervals.get("scale") == "log":
        raise Conflict("intervals: `scale: log` is not built for an experiment: its lift, a difference, has the normal interval; give a level")
    formulas = body.get("formulas") or {}
    if not isinstance(formulas, dict):
        raise BadFormula("formulas: expected a mapping of name -> formula over measures")
    plain = replace(model.trials[name], trial=replace(x, upto=as_of))
    trial = with_formulas(plain, tuple(formulas.items()))     # to read them; the request built below holds them itself
    for d in filter_names(body.get("filters")):
        if d == name:
            raise Conflict(f"filters: {name} is the experiment's variant: every variant is a row of the answer, compared with {x.control}")
    measures = body.get("measures") or []
    if not isinstance(measures, list) or not measures or not all(isinstance(m, str) for m in measures):
        raise QueryError("measures: expected a non-empty list of names")
    by = body.get("by") or []
    if not isinstance(by, list):
        raise QueryError("by: expected a list of distinct dimensions")
    for d in by:
        no_parameter(model, d, "by, experiment")
    made: dict[str, str] = {}
    shown: list[tuple[str, str]] = [(n["units"], f"{name}.units")]
    per_unit: list[str] = []
    as_is: list[str] = []
    values: list[Value] = []
    for k, m in enumerate(measures):
        v = _value(trial, x, m)
        values.append(v)
        made[f"__xv{k}"] = v.formula
        made[f"__xl{k}"] = f"__xv{k} / nullif(__xv{k}@{n['control']}@total({name}), 0) - 1"
        shown += [(f"__xv{k}", m), (f"__xl{k}", f"{m}__lift")]
        (per_unit if v.unit else as_is).append(m)
        if x.sequential is not None:            # the units of the measure: the always-valid interval's sample size
            made[f"__xu{k}"] = v.units
    hidden = (*(variant_measure(name, j) for j in range(len(x.split))), n["mixed"], n["unknown"],
              *(f"__xu{k}" for k in range(len(measures)) if x.sequential is not None))
    order = [n["units"], *(f"__xv{k}" for k in range(len(measures))), *(f"__xl{k}" for k in range(len(measures))), *hidden]
    out = {k: v for k, v in body.items() if k != "experiment"}
    out |= {"measures": order, "formulas": {**formulas, **made}, "by": [name, *(d for d in by if d != name)], "as_of": as_of.isoformat(),
            "filters": {**(body.get("filters") or {}), name: list(x.variants)}, "intervals": intervals}
    cols = [*shown]
    for c, s in [*shown]:
        lo, hi = ("__lift_low", "__lift_high") if s.endswith("__lift") and c.startswith("__xl") else ("__low", "__high")
        base = s.removesuffix("__lift") if c.startswith("__xl") else s
        cols += [(f"{c}__low", f"{base}{lo}"), (f"{c}__high", f"{base}{hi}")]
    said = [(f"{name}: one row per variant, each unit (the entity) counted from its first exposure (the anchor: life windows count "
            f"from it, a measure without one from the exposure day to {as_of}), a unit exposed to two variants in none"),
            *([(f"per unit (over the units each counts: those that lived its life window, kept by its trim and its filters on the "
               f"entity's own dimensions): {', '.join(per_unit)}")] if per_unit else []),
            *([f"as they are (ratios): {', '.join(as_is)}"] if as_is else []),
            (f"<measure>__lift: against {x.control}, (variant - {x.control}) / {x.control}, 0 in {x.control}'s own row; "
            f"intervals at {level * 100:g} %")]
    notes.append(Note("EXPERIMENT", "; ".join(said)))
    read = dict.fromkeys(f for v in values for f in _facts(trial, v.name) if not f.startswith("__x_"))
    plain = replace(plain, trial=replace(x, upto=as_of, reads=tuple(read)))
    if days := [f for f in read if trial.facts[f].time is None]:
        notes.append(Note("EXPOSURE_DAY", f"{name}: {', '.join(days)} {'has' if len(days) == 1 else 'have'} dates, not moments: the rows of a unit's "
                                          f"exposure day are counted whole, those before the exposure too (as if the variant had made them); "
                                          f"give the fact `time` to read it from the exposure's moment"))
    if any(_trimmed(trial, m) for m in measures):
        notes.append(Note("TRIM_POOLED", f"{name}: a trim's or a cap's threshold is read over the units of every variant together "
                                         f"(in each group of the other keys of `by`), so that every variant is cut at one value"))
    lifts = tuple(s for c, s in shown if c.startswith("__xl"))
    cuped = None
    if x.cuped is not None:
        cuped, also, said_cuped = cuped_plan(x, list(zip(measures, values)), out, level)
        cols += also
        lifts += tuple(s for c, s in also if c.startswith(KEPT_LIFT) and not c.endswith(("__low", "__high")))
        notes.append(Note("CUPED", said_cuped))
    notes.append(_peeking(x, as_of, level, lifts))
    return plain, out, Plan(x, tuple(cols), hidden, level, lifts, cuped), notes


def _peeking(x: Experiment, as_of: dt.date, level: float, lifts: tuple[str, ...]) -> Note:
    """SEQUENTIAL: the lifts' intervals are always valid; PEEKING: they hold for one reading at the planned end only."""
    if x.sequential is not None:
        return Note("SEQUENTIAL", f"{x.name}: the intervals of {', '.join(lifts)} are always valid (a mixture sequential probability ratio "
                                  f"test, Johari et al. 2017, its normal mixture tightest at {x.sequential} units as GrowthBook's): they hold at "
                                  f"{level * 100:g} % however often the test is read and whenever it is stopped, and are wider for it; the "
                                  f"intervals of the values are for one reading")
    when = (f"read on {as_of}, before its planned end {x.ends}" if x.ends is not None and as_of < x.ends else "without a planned end (ends)"
            if x.ends is None else "")
    if not when:
        return Note("PEEKING", f"{x.name}: read at its planned end {x.ends}: its intervals hold at {level * 100:g} % for this one reading")
    return Note("PEEKING", f"{x.name}: {when}: its intervals hold at {level * 100:g} % for one reading at a size fixed in advance; read "
                           f"every day and stopped when one first leaves 0, a lift of 0 is called a win or a loss far more often "
                           f"(Johari et al. 2017). Read it at its end, or give the experiment `sequential` for intervals that hold at "
                           f"any reading")


def _as_of(value: Any, model: Model) -> dt.date:
    if value is None:
        return model.default_as_of()
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise QueryError(f"as_of: expected a date (2026-03-20), got {value!r}" + (": read from the data by an Engine with a connection" if value == "data" else "")) from None


def _level(value: Any) -> tuple[float, Any]:
    """The interval's level and the request's `intervals`: every experiment's answer has its intervals."""
    if value is None or value is True:
        return 0.95, True
    if value is False:
        raise Conflict("intervals: an experiment's lift is read with its interval; give a level (0.9) or leave it out (95 %)")
    if isinstance(value, dict):
        level = value.get("level", 0.95)
        return (float(level) if isinstance(level, (int, float)) and not isinstance(level, bool) else 0.95), value
    if isinstance(value, (int, float)):
        return float(value), value
    return 0.95, value          # refused by the request's own check, with its reason



@dataclass(frozen=True, slots=True)
class Value:
    """A measure of an experiment's request in a variant's row: its formula; per unit, the measure (with its window) and
    the units it is divided by; the reference's parts (its measure and modifiers), for CUPED's covariate."""
    formula: str
    ref: str
    unit: str | None              # None: a ratio, read as it is
    name: str
    mods: tuple[str, ...]         # its modifiers but its life window
    trimmed: bool                 # a trim or a cap among them
    units: str = ""               # the units it is counted over (for a ratio too: the size of the always-valid interval's sample)


def _value(trial: Model, x: Experiment, text: str) -> Value:
    """The measure `text` in a variant's row (see Value)."""
    names_ = frozenset(trial.measures)
    r = parse_reference(text, names_)
    if r is None:
        Resolver(trial).ref(text)          # the engine's own error, with the measure it probably meant
        raise QueryError(f"unknown measure {text!r}")
    life: Life | None = None
    for mod in r.mods:
        _allowed_mod(trial, x, text, mod)
        if (w := life_window(mod)) is not None:
            life = w
    if (fact := _no_unit(trial, r.name)) is not None:
        raise Conflict(f"{text}: {fact} has no entity: none of its rows belongs to a unit of the experiment {x.name}")
    degree = _degree_ref(trial, r.name, r.mods, text)
    ref = text if life is not None else "@".join([r.name, "DAY0+", *r.mods])
    rest = tuple(m for m in r.mods if life_window(m) is None)
    trimmed = any(trial.modifiers[m].kind in ("trim", "cap") for m in rest if m in trial.modifiers)
    # the units it is counted over: those that lived its window, kept by its trim (ranked as the measure ranks them: the
    # same window and filters) and by its filters on the entity's own dimensions
    first_day = life is None or (life.first <= 0 and (life.last is None or life.last >= 0))
    window = "DAY0+" if life is None else life_name(life) if first_day else f"D{lived(life)}"
    unit = "@".join([names(x.name)["units"], window, *(m for m in r.mods if _counts_units(trial, x, m))])
    if degree == 0:
        return Value(ref, ref, None, r.name, rest, trimmed, unit)
    trims = [m for m in r.mods if m in trial.modifiers and trial.modifiers[m].kind == "trim" and trial.modifiers[m].per is None]
    if trims and not first_day:
        raise Conflict(f"{text}: a trim of a life window without the exposure day is not built for an experiment: the units are ranked by "
                       f"the measure in their own window from the exposure; trim a window from day 0 (D14, DAY0+)")
    if trims and (other := [m for m in r.mods if m in trial.modifiers and trial.modifiers[m].kind == "filter" and not _counts_units(trial, x, m)]):
        raise Conflict(f"{text}: {trims[0]} ranks the units by the measure under {', '.join(other)}, a filter the units have no link to: "
                       f"the units left out of the value and of its count per unit would differ; not built for an experiment")
    return Value(f"({ref}) / nullif({unit}, 0)", ref, unit, r.name, rest, trimmed, unit)


def _allowed_mod(trial: Model, x: Experiment, text: str, mod: str) -> None:
    """A modifier an experiment's measure may take: a filter, a trim or a cap of the model, a life window, @share(X) of one of them."""
    if mod in trial.modifiers and not mod.startswith("__x_"):
        return
    if (life := life_window(mod)) is not None and life.hours is not None:
        raise Conflict(f"{text}: @{mod}: not in a request of an experiment: its units are counted by whole days from their exposure; "
                       f"take a window in days")
    dims = share_dims(arg, trial.modifiers) if (arg := share_arg(mod)) is not None else None
    if life is not None or (is_share(mod) and dims is None):
        return
    if time_shift(mod) is not None or period_shift(mod) is not None or time_window(mod) is not None or cut_words(mod) is not None:
        why = "reads other days than each unit's own from its exposure"
    elif anchor_of(mod) is not None or each_of(mod) is not None:
        why = "the experiment's exposure is the anchor"
    elif scope(mod) is not None or dims is not None:
        why = f"the variant ({x.name}) is the comparison; @total, @by and @ignore, and a share of a dimension, are not built for an experiment"
    elif compare_of(mod) is not None:
        why = "the experiment compares each variant with its control already (<measure>__lift)"
    elif like_of(mod) is not None:
        why = ("an experiment reads each unit from its exposure on, with no answer periods or date-key cells to compare entities across "
               "(like-for-like is not built for an experiment)")
    else:
        Resolver(trial).ref(text)          # an unknown modifier: the engine's own error
        why = "not built for an experiment"
    raise Conflict(f"{text}: @{mod}: not in a request of an experiment: {why}")


def _counts_units(trial: Model, x: Experiment, mod: str) -> bool:
    """Whether a modifier of a measure read per unit cuts the units it is divided by: a trim of the entity (the units it
    leaves out), a filter on the entity's own dimensions (the German units); not a cap (it keeps every unit), a filter on
    another fact's dimension (paid revenue per unit) nor a life window (the units' own one is given)."""
    m = trial.modifiers.get(mod)
    if m is None:
        return False
    if m.kind == "trim":
        return m.per is None
    if m.kind == "cap":
        return False
    units = trial.facts[names(x.name)["units"]]
    return all(trial.reachable(units, trial.dimensions[d]) for d in m.dims)


def _trimmed(trial: Model, text: str) -> bool:
    r = parse_reference(text, frozenset(trial.measures))
    return r is not None and any(trial.modifiers[m].kind in ("trim", "cap") for m in r.mods if m in trial.modifiers)


def _facts(trial: Model, name: str, stack: tuple[str, ...] = ()) -> list[str]:
    """The facts a measure reads."""
    x = trial.measures[name]
    if x.fact is not None:
        return [str(x.fact)]
    names_ = frozenset(trial.measures)
    texts = [str(x.of)] if x.nested else [] if x.funnel or not x.expr else [str(x.expr)]
    return [f for t in texts for r in parse_formula(t, names_).refs if r.name not in stack for f in _facts(trial, r.name, (*stack, name))]


def _no_unit(trial: Model, name: str, stack: tuple[str, ...] = ()) -> str | None:
    """A fact without the entity that the measure reads, else None."""
    x = trial.measures[name]
    if x.base and x.fact is not None:
        return None if trial.facts[str(x.fact)].entity else str(x.fact)
    names_ = frozenset(trial.measures)
    texts = [str(x.of)] if x.nested else [] if x.funnel or not x.expr else [str(x.expr)]
    for t in texts:
        for r in parse_formula(t, names_).refs:
            if r.name not in stack and (f := _no_unit(trial, r.name, (*stack, name))) is not None:
                return f
    return None


def _degree_ref(trial: Model, name: str, mods: Sequence[str], text: str) -> int:
    """1 when the measure adds up over units, 0 when it is a ratio; refused otherwise, with the reason."""
    if any(is_share(m) for m in mods):
        return 0
    d, why = _degree(trial, name, ())
    if d is None or d not in (0, 1):
        raise Conflict(f"{text}: " + (why or f"grows as the units to the power {d}") + "; an experiment reads a measure per unit (one that adds "
                       "up over units: a sum, a count) or as a ratio of two such (an average order): write it as one")
    return d


def _degree(trial: Model, name: str, stack: tuple[str, ...]) -> tuple[Degree, str]:
    x = trial.measures[name]
    if x.funnel:
        return 1, ""
    if x.nested:
        return (1, "") if str(x.agg) in ("sum", "count") else (0, "")
    if x.base:
        agg = str(x.agg)
        if agg in ("sum", "count"):
            return 1, ""
        if agg == "count_distinct":
            fact = trial.facts[str(x.fact)]
            if x.one_entity_per_value or (fact.entity is not None and re.fullmatch(rf"\s*(?:\w+\.)?{re.escape(fact.entity)}\s*", str(x.expr or ""))):
                return 1, ""
            return None, f"{name} counts distinct values that do not add up over units"
        if agg == COVERED:
            return (1, "") if per_entity(trial, x) else (None, f"{name} counts the time of the rows of one {x.merge_overlaps} once, which does not add up over units")
        return 0, ""
    if name in stack:
        return None, f"{name} refers to itself"
    f = parse_formula(str(x.expr), frozenset(trial.measures))
    refs: list[Degree] = []
    for r in f.refs:
        if any(is_share(m) or compare_of(m) == "relative_change" for m in r.mods):
            refs.append(0)
            continue
        d, why = _degree(trial, r.name, (*stack, name))
        if d is None:
            return None, why
        refs.append(d)
    out = _tree_degree(f.tree, refs)
    return (None, f"{name} mixes measures that add up over units with ratios ({x.expr})") if out is None else (out, "")


ANY = 99      # a literal 0: any degree (coalesce(x, 0), x + 0)


def _tree_degree(node: exp.Expr, refs: list[Degree]) -> Degree:
    match node:
        case exp.Paren() | exp.Neg():
            return _tree_degree(node.this, refs)
        case exp.Column() if node.name.startswith(REF):
            return refs[int(node.name[len(REF):])]
        case exp.Literal():
            return ANY if node.is_number and float(node.this) == 0 else 0
        case exp.Null():
            return ANY
        case exp.Add() | exp.Sub():
            a, b = _tree_degree(node.this, refs), _tree_degree(node.expression, refs)
            return None if a is None or b is None else b if a == ANY else a if b == ANY else a if a == b else None
        case exp.Mul():
            a, b = _tree_degree(node.this, refs), _tree_degree(node.expression, refs)
            return None if a is None or b is None else ANY if ANY in (a, b) else a + b
        case exp.Div():
            a, b = _tree_degree(node.this, refs), _tree_degree(node.expression, refs)
            return None if a is None or b is None or b == ANY else ANY if a == ANY else a - b
        case exp.Nullif():
            return _tree_degree(node.this, refs)
        case exp.Coalesce():
            ds = [_tree_degree(a, refs) for a in [node.this, *node.expressions]]
            known = {d for d in ds if d != ANY}
            return None if None in ds or len(known) > 1 else next(iter(known), ANY)
    return None


def shown(c: Compiled, plan: Plan, notes: list[Note]) -> Compiled:
    """The compiled request with its columns named as the answer shows them and its notes in those names."""
    rename = sorted(plan.shown, key=lambda p: -len(p[0]))
    def said(text: str) -> str:
        for a, b in rename:
            text = re.sub(rf"(?<![\w@]){re.escape(a)}(?![\w])", b, text)
        return text
    hidden = "|".join(re.escape(h) for h in plan.hidden)
    def kept(text: str) -> str:            # the counts `run` reads are not in the answer: not in its notes either
        return re.sub(rf"; (?:(?:{hidden})(?:, )?)+: [^;]*", "", text) if hidden else text
    out = tuple(Note(n.code, said(kept(str(n)))) if isinstance(n, Note) else said(kept(str(n))) for n in c.notes)
    return replace(c, columns=tuple(plan.name(col) for col in c.columns), notes=(*notes, *out), experiment=plan)


def read(plan: Plan, columns: Sequence[str], rows: Sequence[tuple[Any, ...]]) -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...], list[Note]]:
    """`run`'s reading of an experiment's answer: the sample ratio check, the units in two variants or unknown, the lifts
    within the noise; the columns it reads left out of the answer."""
    x = plan.experiment
    at = {c: j for j, c in enumerate(columns)}
    units = f"{x.name}.units"            # a count of the design, not a draw: no interval
    drop = {j for j, c in enumerate(columns) if any(c == h or c.startswith(f"{h}__") for h in plan.hidden) or c in (f"{units}__low", f"{units}__high")}
    notes: list[Note] = []
    first = rows[0] if rows else None
    if first is not None:
        counts = [int(first[at[variant_measure(x.name, k)]] or 0) for k in range(len(x.split))]
        notes += _ratio(x, counts)
        n = names(x.name)
        if mixed := int(first[at[n["mixed"]]] or 0):
            notes.append(Note("VARIANTS_MIXED", f"{x.name}: {mixed} units were exposed to two variants or more up to as_of: they are counted "
                                                f"in none (as GrowthBook and Eppo leave them out); a share that grows says the assignment leaks"))
        if unknown := int(first[at[n["unknown"]]] or 0):
            notes.append(Note("UNITS_UNKNOWN", f"{x.name}: {unknown} units exposed are not rows of the entity table: no measure counts them, "
                                                f"not even as units; the entity table should hold every unit (the users, not the buyers)"))
    notes += _within(plan, columns, rows)
    keep = [j for j in range(len(columns)) if j not in drop]
    return tuple(columns[j] for j in keep), tuple(tuple(r[j] for j in keep) for r in rows), notes


def _within(plan: Plan, columns: Sequence[str], rows: Sequence[tuple[Any, ...]]) -> list[Note]:
    """WITHIN_NOISE of the lifts: the variants whose lift's interval holds 0."""
    at = {c: j for j, c in enumerate(columns)}
    key = at.get(plan.experiment.name)
    out = []
    for lift in plan.lifts:
        lo, hi = at.get(f"{lift}_low"), at.get(f"{lift}_high")
        if lo is None or hi is None or key is None:
            continue
        compared = [r for r in rows if r[key] != plan.experiment.control and r[lo] is not None and r[hi] is not None]
        held = [r for r in compared if r[lo] <= 0 <= r[hi]]
        if held:
            out.append(Note("WITHIN_NOISE", f"{lift}: its {plan.level * 100:g} % interval holds 0 in {len(held)} of {len(compared)} rows "
                                            f"compared with {plan.experiment.control}: there the difference is within the noise, not a win or a loss"))
    return out


def _ratio(x: Experiment, counts: list[int]) -> list[Note]:
    """The sample ratio check: Pearson's chi-square of the units assigned to each variant against the planned split."""
    total = sum(counts)
    if total == 0:
        return []
    expected = [total * share for _, share in x.split]
    stat = sum((o - e) ** 2 / e for o, e in zip(counts, expected))
    p = chi2_sf(stat, len(counts) - 1)
    seen = ", ".join(f"{v} {o} (planned {e:.1f})" for (v, _), o, e in zip(x.split, counts, expected))
    if p < SRM_P:
        return [Note("SAMPLE_RATIO_MISMATCH", f"{x.name}: the units assigned do not follow the planned split: {seen}; chi-square {stat:.2f}, "
                                              f"p = {p:.2g} < {SRM_P:g}. The comparison must not be read: the units that stayed in each variant "
                                              f"are not a random split (the assignment or its logging is broken); the numbers are shown as they are")]
    return [Note("SAMPLE_RATIO", f"{x.name}: the units assigned follow the planned split: {seen}; chi-square {stat:.2f}, p = {p:.2g} "
                                 f"(a mismatch below {SRM_P:g})")]


def chi2_sf(x: float, k: int) -> float:
    """P(X > x) for a chi-square of k degrees of freedom: the regularized upper incomplete gamma Q(k/2, x/2) (a series
    below a + 1, a continued fraction above, as Numerical Recipes' gammq)."""
    if x <= 0:
        return 1.0
    a, z = k / 2.0, x / 2.0
    ln = a * math.log(z) - z - math.lgamma(a)
    if z < a + 1:
        term = total = 1.0 / a
        n = a
        for _ in range(1000):
            n += 1
            term *= z / n
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return max(0.0, 1.0 - total * math.exp(ln))
    tiny = 1e-300
    b = z + 1 - a
    c, d = 1 / tiny, 1 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1 / d
        step = d * c
        h *= step
        if abs(step - 1) < 1e-15:
            break
    return min(1.0, math.exp(ln) * h)
