"""Checks of a model once it is built: formulas and their modifiers, nested measures, dimensions from measures, conditions."""
from __future__ import annotations

import difflib
from dataclasses import replace
from typing import Any

from sqlglot import exp

from ..formula import (
    FormulaError,
    check_condition,
    dimensions_of,
    parse_formula,
    parse_reference,
)
from ..modifier_forms import right_form
from ..renamed import modifier_now, old_modifier
from .calendars import no_unit
from .objects import Dimension, Measure, Model, ModelError, Modifier, value_dims
from .peers import check_peers
from .quantile_bins import check_among
from .refs import (
    COHORT,
    ENTITY,
    EVERY,
    GRAINS,
    IDENT,
    NESTED_AGGS,
    SPLITS,
    UNIT_OF,
    anchor_of,
    bare_said,
    calendar_name,
    check_scope,
    cohort_grain,
    compare_args,
    compare_of,
    cut_words,
    each_of,
    inverse_said,
    is_share,
    known_agg,
    life_window,
    like_of,
    named_mods,
    period_shift,
    scope,
    share_arg,
    share_dims,
    time_shift,
    time_window,
    version_of,
)
from .rounding import places_of
from .undated import no_day


def _measure_dimension(model: Model, dim: Dimension) -> Dimension:
    """A dimension from a measure: a measure of any kind (base, derived, nested; with filters, a life window, a trim, a
    shift) counted per entity, of facts with the entity; per a value of a dimension: of facts that reach it, no life window.
    No window over dates (there is no calendar key to end it), and it reads no other dimension from a measure. Returns
    the dimension as checked: `counted` when its measure is a count, `zero` when a value of `per` without rows has 0."""
    what = f"dimension {dim.name}: measure"
    try:
        ref = parse_reference(str(dim.measure), frozenset(model.measures))
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    if ref is None:
        raise ModelError(f"{what}: {dim.measure!r} is not a reference to a measure")
    try:
        _check_mods(dim.name, ref, model.modifiers, model.dimensions, model.own_keys, _anchors(model), model.axes)
    except ModelError as e:
        raise ModelError(f"{what}: {str(e).removeprefix(f'measure {dim.name}: ')}") from e
    for mod in named_mods(tuple(ref.mods), model.modifiers):
        if scope(mod):
            raise ModelError(f"{what}: @{mod}: a dimension's measure is counted per {dim.per or 'entity'}, with no breakdown or filters to leave out")
    reached = refs_under(model, ref.name, tuple(ref.mods))
    used: list[str] = []
    for name, mods in reached:
        x = model.measures[name]
        for mod in named_mods(mods, model.modifiers):
            try:
                life = life_window(mod)
            except ValueError as e:
                raise ModelError(f"{what}: {e}") from e
            if time_window(mod):
                raise ModelError(f"{what}: @{mod}: a window over dates needs a row of the answer to end on; a dimension's measure has none")
            if (life or anchor_of(mod) or each_of(mod)) and dim.per:
                raise ModelError(f"{what}: @{mod}: a value of {dim.per} has no anchor, so no life window (only an entity has one)")
            if life and dim.period != "as_of":
                raise ModelError(f"{what}: @{mod}: a life window counts the days from each entity's anchor, not the days of a period; "
                                 f"a dimension with a period (request, its own dates) takes a measure without one")
            if life and x.base and not x.life:
                raise ModelError(f"{what}: {name} is counted by the date of the event and has no life window")
            if mod in model.modifiers and model.modifiers[mod].kind == "filter":
                used += model.modifiers[mod].dims
        if not x.base:
            continue
        fact = model.facts[str(x.fact)]
        if not fact.date and dim.period != "as_of":
            raise no_day(what, fact.name, "a dimension with a period counts the rows of the period's days")
        if dim.per and not model.reachable(fact, model.dimensions[dim.per]):
            raise ModelError(f"{what}: {name} counts {fact.name}, which has no link to {dim.per}")
        if not dim.per and not fact.entity:
            raise ModelError(f"{what}: {name} counts {fact.name}, which has no entity")
        used += [*dimensions_of(x.where), *value_dims(x.expr)]      # its condition and its value
    top = model.measures[ref.name]
    if top.base and top.agg in ("count", "count_distinct"):
        dim = replace(dim, counted=True)
    if dim.per and top.base and all(m in model.modifiers and model.modifiers[m].kind == "filter" for m in named_mods(tuple(ref.mods), model.modifiers)):
        dim = replace(dim, zero=top.agg in ("sum", "count", "count_distinct") and top.guard is None)
    facts = [model.facts[str(model.measures[n].fact)] for n, _ in reached if model.measures[n].base]
    for d in dict.fromkeys(used):
        if model.dimensions[d].measure:
            raise ModelError(f"{what}: reads {d}, another dimension from a measure (not built). Count what {d} counts in a table of groups of its fact "
                             "(tables: {days: {groups: {of: flights, per: day, columns: {late: {agg: count, where: ...}, n: {agg: count}}}}}), join the fact to "
                             "that table by its key, and read a dimension of it here instead (table: days, expr: late / n)")
        if any(not model.reachable(f, model.dimensions[d]) for f in facts):
            raise ModelError(f"{what}: {next(f.name for f in facts if not model.reachable(f, model.dimensions[d]))} has no link to {d}")
    if dim.peers is not None:           # a value put together of others': no count of the entity's own rows
        return replace(check_peers(model, dim, facts[0]), counted=False)
    return check_among(model, dim, facts[0])


def _anchors(model: Model) -> tuple[str, ...]:
    return tuple(model.entity.anchors) if model.entity else ()


def refs_under(model: Model, name: str, mods: tuple[str, ...] = ()) -> list[tuple[str, tuple[str, ...]]]:
    """(measure, modifiers) of a reference and of every reference under it: in formulas, guards, a nested measure's `of`,
    and the ranking measures of trims and caps; each once."""
    names, out, todo = frozenset(model.measures), [], [(name, mods)]
    while todo:
        n, ms = todo.pop(0)
        if (n, ms) in out:
            continue
        out.append((n, ms))
        x = model.measures[n]
        texts = [*([x.guard] if x.guard else []), *([x.expr] if not x.base and not x.nested else [])]
        refs = [r for t in texts for r in parse_formula(str(t), names).refs]
        if x.nested and (r := parse_reference(str(x.of), names)):
            refs.append(r)
        todo += [(r.name, tuple(r.mods)) for r in refs]
        todo += [(str(model.modifiers[m].measure), ()) for m in named_mods(ms, model.modifiers) if m in model.modifiers and model.modifiers[m].kind in ("trim", "cap")]
    return out


def _nested(name: str, v: dict[str, Any], dimensions: dict[str, Dimension]) -> Measure:
    """A measure over the values of another per entity or per dimension value: {agg: median, of: revenue, per: session}."""
    agg, of, per = v.get("agg"), v.get("of"), v.get("per")
    if known_agg(agg, NESTED_AGGS) is None:
        raise ModelError(f"measure {name}: a nested measure's agg must be one of {', '.join(NESTED_AGGS)} (q from 0 to 1)")
    agg = known_agg(agg, NESTED_AGGS)
    if not isinstance(of, str) or not of.strip():
        raise ModelError(f"measure {name}: `of` must name a measure, with modifiers if any (revenue@D30, aov@D30)")
    pers: list[str] = [p for p in (per if isinstance(per, list) else [per]) if isinstance(p, str) and IDENT.fullmatch(p)]
    if not pers or len(pers) != (len(per) if isinstance(per, list) else 1):
        raise ModelError(f"measure {name}: `per` must be {ENTITY}, a dimension or a calendar grain, or a list of them (a group is a combination of values)")
    if len(set(pers)) != len(pers):
        raise ModelError(f"measure {name}: per: {next(p for p in pers if pers.count(p) > 1)} is named twice")
    split = SPLITS.get(str(agg))
    return Measure(name, str(v.get("description", "")), agg="sum" if split else str(agg), of=of.strip(), per=pers[0], also=tuple(pers[1:]), split=split, guard=_guard(name, v),
                   volume=_volume(name, v), drill=_drill(name, v.get("drill"), dimensions),
                   caveat=str(v.get("caveat") or ""), places=places_of(name, v, agg))


def _min_group(text: Any, measures: dict[str, Measure], modifiers: dict[str, Modifier], dimensions: Any, steps: Any = ()) -> str | None:
    """The model's minimum group: a condition over measures ("buyers >= 30"), checked as a guard is."""
    if text is None:
        return None
    if not isinstance(text, str) or not text.strip():
        raise ModelError('min_group: expected an SQL condition over measures, e.g. "buyers >= 30"')
    try:
        f = parse_formula(text, frozenset(measures))
    except FormulaError as e:
        raise ModelError(f"min_group: {e}") from e
    if f.columns or not f.refs:
        raise ModelError(f"min_group: {text!r} must name measures only, e.g. \"buyers >= 30\"")
    for ref in f.refs:
        _check_mods("min_group", ref, modifiers, dimensions, steps)
    return text.strip()


def _drill(name: str, v: Any, dimensions: dict[str, Dimension]) -> tuple[str, ...]:
    """`drill: [columns]`: a measure's default dimensions shown by `rows` (Looker's drill_fields, Cube's drill_members)."""
    if v is None:
        return ()
    if not isinstance(v, list) or not all(isinstance(d, str) and d.strip() for d in v):
        raise ModelError(f"measure {name}: drill: expected a list of dimension names, e.g. [status, channel]")
    out = tuple(d.strip() for d in v)
    if len(set(out)) != len(out):
        d = next(x for x in out if out.count(x) > 1)
        raise ModelError(f"measure {name}: drill: {d} is listed twice")
    for d in out:
        if d not in dimensions:
            raise ModelError(f"measure {name}: drill: unknown dimension {d!r}; it names dimensions of `dimensions` (not a calendar key or a step of life)")
    return out


def _check_drill(model: Model) -> None:
    """The columns a measure's drill shows are on its fact, one value per row."""
    for name, x in model.measures.items():
        if not x.drill:
            continue
        if x.nested:
            raise ModelError(f"measure {name}: drill: the rows of a nested measure are its inner groups, which take no columns: leave `drill` out")
        if x.base:
            facts = [model.facts[str(x.fact)]]
        else:
            found = {model.measures[n].fact: model.facts[str(model.measures[n].fact)] for n, _ in refs_under(model, name) if model.measures[n].base}
            facts = list(found.values())
            if len(facts) > 1:
                raise ModelError(f"measure {name}: drill: its formula reads measures of different facts ({', '.join(sorted(str(f.name) for f in facts))}); "
                                 f"the rows behind a cell are those of one fact")
        for d in x.drill:
            dim = model.dimensions[d]
            for f in facts:
                if not model.reachable(f, dim):
                    raise ModelError(f"measure {name}: drill: {f.name} has no link to {d}")
                if model.many(f, dim):
                    raise ModelError(f"measure {name}: drill: {d} has several values per row of {f.name} (through a bridge); a row of the drill shows one value")


def _words(raw: dict[str, Any], measures: dict[str, Measure], dimensions: dict[str, Dimension]) -> None:
    """Synonyms, example values and questions: words for an assistant, not for the SQL. A synonym names one thing only:
    not another measure or dimension, not a synonym of another one (case aside)."""
    def texts(v: Any, what: str, scalars: bool = False) -> tuple[Any, ...]:
        if v is None:
            return ()
        ok = (str, int, float) if scalars else (str,)
        if not isinstance(v, list) or not all(isinstance(x, ok) and not isinstance(x, bool) and str(x).strip() for x in v):
            raise ModelError(f"{what}: expected a list of " + ("values as written in the data" if scalars else "texts"))
        return tuple(x.strip() if isinstance(x, str) else x for x in v)

    owner = {n.lower(): f"{kind} {n}" for kind, names in (("measure", measures), ("dimension", dimensions)) for n in names}
    for kind, items in (("dimension", raw.get("dimensions") or {}), ("measure", raw.get("measures") or {})):
        for name, v in items.items():
            what = f"{kind} {name}"
            examples = texts(v.get("examples"), f"{what}: examples", True) if kind == "dimension" else ()
            values = texts(v.get("values"), f"{what}: values", True) if kind == "dimension" else ()
            questions = texts(v.get("questions"), f"{what}: questions") if kind == "measure" else ()
            synonyms = texts(v.get("synonyms"), f"{what}: synonyms")
            for s in synonyms:
                if owner.setdefault(s.lower(), what) != what:
                    raise ModelError(f"{what}: the synonym {s!r} already names {owner[s.lower()]}; an assistant could not tell them apart")
            if kind == "dimension":
                if values and dimensions[name].value_type == "date":
                    raise ModelError(f"{what}: values: its values are dates; filter it with between, gt and lt")
                if values and (out := [e for e in examples if e not in values]):
                    raise ModelError(f"{what}: the examples {out} are not among its values {list(values)}")
                dimensions[name] = replace(dimensions[name], synonyms=synonyms, examples=examples, values=values)
            else:
                measures[name] = replace(measures[name], synonyms=synonyms, questions=questions)


def _guard(name: str, v: dict[str, Any]) -> str | None:
    g = v.get("guard")
    if g is not None and (not isinstance(g, str) or not g.strip()):
        raise ModelError(f"measure {name}: guard must be an SQL condition over measures, e.g. \"new_customers >= 30\"")
    return None if g is None else g.strip()


def _volume(name: str, v: dict[str, Any]) -> str | None:
    vol = v.get("volume")
    if vol is not None and (not isinstance(vol, str) or not vol.strip()):
        raise ModelError(f"measure {name}: volume must name the measure the sum is a rate of, with modifiers if any (revenue's volume: items)")
    return None if vol is None else vol.strip()


SUMS = ("sum", "count", "count_distinct")       # what adds up over the groups of a dimension (a distinct count where no row is in two)


def _check_volume(model: Model, x: Measure) -> None:
    """A sum's volume (`volume: items`): the measure is a sum, and the volume a reference to another sum, untrimmed, with
    known modifiers and no share or comparison at its end (docs/design/change.md, a sum's volume named in the model)."""
    if x.volume is None:
        return
    what = f"measure {x.name}: volume {x.volume}"
    if (why := _not_a_sum(model, x.name, ())) is not None:
        fix = "; a ratio's volume is its denominator, so give it none" if why.startswith("a ratio") else ""
        raise ModelError(f"measure {x.name}: volume: {x.name} is {why}; only a sum (a sum, a count, a distinct count, a nested sum or count, or a "
                         f"sum or difference of them) is a volume times a rate, so has a volume{fix}")
    try:
        ref = parse_reference(x.volume, frozenset(model.measures))
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    if ref is None:
        raise ModelError(f"{what}: not a reference to a measure of the model (items, orders@paid)")
    _check_mods(x.name, ref, model.modifiers, model.dimensions, model.own_keys, _anchors(model), model.axes)
    if ref.name == x.name:
        raise ModelError(f"{what}: the measure itself: every group's rate would be 1; name the quantity it is a rate of (revenue's: items)")
    if (why := _not_a_sum(model, ref.name, tuple(ref.mods))) is not None:
        raise ModelError(f"{what}: {ref.name} is {why}; a volume is a sum (a count of items, of visitors), so that the groups' volumes add up to the whole's")


def _not_a_sum(model: Model, name: str, mods: tuple[str, ...]) -> str | None:
    """Why a measure (with these modifiers) is not a sum, a count, a distinct count, a nested sum or count, or a sum or
    difference of them (times a number); None when it is."""
    for m in mods:
        if is_share(m) or compare_of(m):
            return f"@{m}, a share or a comparison"
        if m in model.modifiers and model.modifiers[m].kind in ("trim", "cap"):
            return f"trimmed (@{m}): its outliers are ranked within each group, so the groups do not add up to the whole"
    x = model.measures[name]
    if x.funnel:
        return None
    if x.base or x.nested:
        sums = SUMS if x.base else ("sum", "count")
        return None if x.agg in sums else f"{'a nested ' if x.nested else 'an ' if str(x.agg)[0] in 'aeiou' else 'a '}{x.agg}"
    f = parse_formula(str(x.expr), frozenset(model.measures))
    top = f.tree.unnest() if isinstance(f.tree, exp.Paren) else f.tree
    if isinstance(top, exp.Div) and not isinstance(top.expression.unnest(), exp.Literal):
        return f"a ratio ({x.expr})"
    if not all(_linear(n) for n in f.tree.walk()):
        return f"a formula that is not a sum or a difference of sums ({x.expr})"
    for r in f.refs:
        if (why := _not_a_sum(model, r.name, (*r.mods, *mods))) is not None:
            return f"made of {r.name}, {why}"
    return None


def _linear(node: exp.Expr) -> bool:
    """A node of a sum or a difference of measures, times or over a number."""
    if isinstance(node, (exp.Add, exp.Sub, exp.Neg, exp.Paren, exp.Column, exp.Identifier, exp.Literal)):
        return True
    if isinstance(node, exp.Mul):
        return any(isinstance(s.unnest(), exp.Literal) for s in (node.this, node.expression))
    return isinstance(node, exp.Div) and isinstance(node.expression.unnest(), exp.Literal)


def _check_nested(model: Model, x: Measure) -> None:
    """`of` is a base measure, a derived one or another nested measure (counted per group, then the formula or the inner
    aggregate: Cube's multi-stage measures); `per` is the entity, dimensions or calendar periods (day ... year, those of the model's calendar) every fact
    of `of` reaches, steps of life (life_week) of measures that have a day of life, or cohort keys (cohort_month: the
    average cohort) of facts that have the entity."""
    try:
        ref = parse_reference(str(x.of), frozenset(model.measures))
    except FormulaError as e:
        raise ModelError(f"measure {x.name}: of: {e}") from e
    if ref is None:
        raise ModelError(f"measure {x.name}: of: {x.of!r} is not a reference to a measure")
    _check_mods(x.name, ref, model.modifiers, model.dimensions, model.own_keys, _anchors(model), model.axes)
    if x.split is not None:
        from .splits import check_split  # it reads this module
        check_split(model, x)
    elif any(is_share(m) or compare_of(m) for m in ref.mods):
        made = next(m for m in ref.mods if is_share(m) or compare_of(m))
        raise ModelError(f"measure {x.name}: of: @{made} makes a ratio or a difference of two measures; name a measure whose formula it is")
    reached = refs_under(model, ref.name, tuple(ref.mods))
    facts = [model.facts[str(model.measures[n].fact)] for n, _ in reached if model.measures[n].base]
    for per in x.pers:
        if model.calendar.unit(per):
            continue
        if (unit := UNIT_OF.get(per.removeprefix(COHORT))) is not None and per not in model.dimensions and model.calendar.unit(unit) is None:
            raise ModelError(f"measure {x.name}: per {per}: {no_unit(unit)}")
        if cohort_grain(per):               # the average cohort: the period of the cohort date, as a request's cohort key
            if (lone := next((f for f in facts if not f.entity), None)) is not None:
                raise ModelError(f"measure {x.name}: per {per}: {lone.name} has no entity, so its rows belong to no cohort")
            continue
        if per in model.steps:
            _check_step(model, x, per, broken_down(model, ref.name, tuple(ref.mods), per))
            continue
        if per != ENTITY and per not in model.dimensions:
            raise ModelError(f"measure {x.name}: per {per}: not {ENTITY}, a dimension, a calendar period ({', '.join(model.calendar.units)}), a cohort key "
                             f"({COHORT}{GRAINS[0]} ... {COHORT}{GRAINS[-1]}) or a step of life ({', '.join(model.steps) or 'the model has no entity'})")
        for fact in facts:
            if per == ENTITY and not fact.entity:
                raise ModelError(f"measure {x.name}: per entity, but {fact.name} has no entity")
            if per != ENTITY and not model.reachable(fact, model.dimensions[per]):
                raise ModelError(f"measure {x.name}: per {per}: {fact.name} has no link to it")


def broken_down(model: Model, name: str, mods: tuple[str, ...], key: str) -> list[Measure]:
    """The base measures under a reference that are broken down by `key`: reached through no modifier that takes it out
    of the breakdown (`@total`, `@total(key)`, `@by(...)` without it). `cac@total(life_month)` under a measure per life_month is
    the cost of the row's cohorts, the same in each month of life (a payback's target), not a cost by month of life."""
    names, seen, out = frozenset(model.measures), set(), []
    todo = [(name, mods, False)]
    while todo:
        n, ms, out_of = todo.pop(0)
        for m in ms:               # not what a share names: `share(key)` reads the measure broken down by it over the total
            if (sc := scope(m)) is not None and (sc[0] == "total" and (sc[1] == (EVERY,) or key in sc[1]) or sc[0] == "by" and key not in sc[1]):
                out_of = True
        if (n, ms, out_of) in seen:
            continue
        seen.add((n, ms, out_of))
        x = model.measures[n]
        if x.base and not out_of and x not in out:
            out.append(x)
        texts = [*([x.guard] if x.guard else []), *([x.expr] if not x.base and not x.nested else [])]
        refs = [r for t in texts for r in parse_formula(str(t), names).refs]
        if x.nested and (r := parse_reference(str(x.of), names)):
            refs.append(r)
        todo += [(r.name, tuple(r.mods), out_of) for r in refs]
        todo += [(str(model.modifiers[m].measure), (), out_of) for m in named_mods(ms, model.modifiers) if m in model.modifiers and model.modifiers[m].kind in ("trim", "cap")]
    return out


def _check_step(model: Model, x: Measure, per: str, bases: list[Measure]) -> None:
    """`per` a step of life: every base measure under `of` broken down by it (broken_down) has a day of life (its fact
    has the entity, it is counted from the entity's anchor and is no funnel's step), else its groups would all be empty;
    and some base measure is, else there would be no group at all."""
    if not bases:
        raise ModelError(f"measure {x.name}: per {per}: every measure under {x.of} is read with {per} taken out of its breakdown (@total), "
                         f"so no row of it falls in a {per}: break at least one of them down by {per}, or leave out per")
    for b in bases:
        fact = model.facts[str(b.fact)]
        why = (f"{fact.name} has no entity" if not fact.entity else "a funnel's step" if b.funnel else
               "it is counted by the date of the event (life: false)" if not b.life else None)
        if why:
            raise ModelError(f"measure {x.name}: per {per}: {b.name} has no day of life ({why})")


def _condition(where: Any, dimensions: dict[str, Any], what: str) -> None:
    if where is None:
        return
    try:
        check_condition(str(where))
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    for d in dimensions_of(str(where)):
        if d not in dimensions:
            raise ModelError(f"{what}: unknown dimension {d}")


def _check_mods(name: str, ref: Any, modifiers: dict[str, Modifier], dimensions: Any, steps: Any = (), anchors: Any = None, axes: Any = ()) -> None:
    """Every modifier of a reference is known; `anchors`: the names @anchor may take (None: not checked here, but when
    the reference is resolved); `axes`: the keys of the entity's axes, which @ignore takes. share(X) checks X too."""
    if said := bare_said(ref.name, ref.mods):
        raise ModelError(f"measure {name}: {said}")
    for mod in ref.mods:
        _check_mod(name, ref, mod, modifiers, dimensions, steps, anchors, axes)


def _check_mod(name: str, ref: Any, mod: str, modifiers: dict[str, Modifier], dimensions: Any, steps: Any, anchors: Any, axes: Any) -> None:
    try:
        arg = share_arg(mod)
        compare_args(mod)
        window = life_window(mod)
        scoped = scope(mod)
        cut = cut_words(mod)
    except ValueError as e:
        raise ModelError(f"measure {name}: {e}") from e
    if arg is not None:
        if is_share(arg) or compare_of(arg):
            raise ModelError(f"measure {name}: @{mod}: share names an ordinary modifier, not another share or a comparison")
        if why := inverse_said(modifier_now(arg) or arg):
            raise ModelError(f"measure {name}: {ref.name}@{'@'.join(ref.mods)}: {why}{old_modifier(arg)}")
        if (dims := share_dims(arg, modifiers)) is not None:
            if why := check_scope("total", dims, dimensions, steps, axes):
                raise ModelError(f"measure {name}: @{mod}: {arg} is no modifier and no dimension ({why}){old_modifier(mod)}")
            return
        _check_mod(name, ref, arg, modifiers, dimensions, steps, anchors, axes)
        return
    if scoped and (why := check_scope(*scoped, dimensions, steps, axes)):
        raise ModelError(f"measure {name}: {why}")
    if (anchor := anchor_of(mod)) and anchors is not None and anchor not in anchors:
        raise ModelError(f"measure {name}: @{mod}: " + (f"expected one of the anchors {', '.join(anchors)}" if anchors else
                                                         "the model names no other anchor (entity.anchors)"))
    if not (window or scoped or anchor or each_of(mod) or cut or time_shift(mod) or period_shift(mod) is not None or time_window(mod) or is_share(mod)
            or compare_of(mod) or like_of(mod) is not None or version_of(mod) or mod in modifiers):
        raise ModelError(f"measure {name}: unknown modifier {mod} in {ref.name}@{'@'.join(ref.mods)}{old_modifier(mod) or right_form(mod)}")


def meant(word: str, own: str, measures: dict[str, Measure]) -> str:
    """The measure a formula's unknown name is probably a slip for, as near as a request's refusal takes it; never the measure itself."""
    words = {n.lower(): n for n in measures if n != own}
    close = difflib.get_close_matches(word.lower(), words, n=1, cutoff=0.75)
    return f", did you mean {words[close[0]]}?" if close else ""


def check_formulas(measures: dict[str, Measure], modifiers: dict[str, Modifier], dimensions: Any = (), steps: Any = (), anchors: Any = None,
                   axes: Any = ()) -> None:
    """Every formula is valid SQL over known measures and modifiers, and no measure refers to itself."""
    names, uses = frozenset(measures), {}
    for name, x in measures.items():
        if x.guard is not None:
            try:
                g = parse_formula(x.guard, names)
            except FormulaError as e:
                raise ModelError(f"measure {name}: guard: {e}") from e
            if g.columns:
                raise ModelError(f"measure {name}: guard: unknown measure {g.columns[0]}{meant(g.columns[0], name, measures)} (a guard refers only to measures)")
            if not g.refs:
                raise ModelError(f"measure {name}: guard: {x.guard!r} names no measure (a guard is a condition on measures)")
            for ref in g.refs:
                _check_mods(name, ref, modifiers, dimensions, steps, anchors, axes)
        if x.base:
            continue
        if x.nested:
            inner = parse_reference(str(x.of), names) if x.of else None
            uses[name] = [inner.name] if inner else []
            continue
        try:
            f = parse_formula(str(x.expr), names)
        except FormulaError as e:
            raise ModelError(f"measure {name}: {e}") from e
        if f.columns:
            raise ModelError(f"measure {name}: unknown measure {f.columns[0]}{meant(f.columns[0], name, measures)} (a formula refers only to measures)")
        for k in f.keys:            # rank(x, category), running(x, category): the keys of `by` it goes within
            if k not in dimensions and k not in steps and not calendar_name(k):
                raise ModelError(f"measure {name}: {k} is not a dimension of the model or of the calendar (rank, running, first, previous and "
                                 f"next go within keys of `by` named after their value: rank(x, category))")
        for ref in f.refs:
            _check_mods(name, ref, modifiers, dimensions, steps, anchors, axes)
        uses[name] = [r.name for r in f.refs]

    done: set[str] = set()          # measures whose formulas are known to end: each visited once (a request's f2 = f1 + f1 doubled the walk)

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in path:
            raise ModelError(f"measure {path[0]}: refers to itself ({' -> '.join([*path, name])})")
        if name in done:
            return
        for used in uses.get(name, ()):
            visit(used, (*path, name))
        done.add(name)
    for name in uses:
        visit(name, ())
