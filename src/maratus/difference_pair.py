"""A filter modifier on one side of a difference and the same condition as a filter of the request on the other
(docs/design/difference.md, "A modifier and a filter of the same condition"): one difference, or none where the two provably
count the same rows.

`order_revenue@electronics` against `order_revenue` with the filter `category: electronics` were two parts that cancel
(the modifier added, the filter removed: ±108 M in the store case). The two are the same condition when the modifier is
a filter modifier without `where` and its filters, read as a request's conditions, are exactly the conditions that moved
the other way (compared as structures: the dimension and what it allows, never as SQL). They then are one difference,
both moved together. They count the same rows (SEMANTICS section 4: a request's filter and a filter modifier cut the
rows of an instance's fact alike) unless something reads the request's filters and not the measure's modifiers; where
none of those is in either request, the pair is no difference at all and the steps keep the start's form.
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from .filter_tree import FilterTree
from .formula import parse_formula, parse_reference
from .model import Model
from .notes import Note

if TYPE_CHECKING:
    from .difference import Plan

MAX_DEPTH = 8                            # formulas of formulas, as far as a measure's kind is looked for

Kind = Literal["measure", "modifier", "condition", "pair", "key"]


@dataclass(frozen=True, slots=True)
class Condition:
    """A condition that must hold: a filter of one dimension, or a part of the `or` and `and` of `filters` (of their top AND)."""
    key: str                                  # canonical, to compare the two requests' conditions
    text: str                                 # in words
    dims: tuple[str, ...]
    leaf: bool                                # a condition on one dimension's values
    filter: tuple[str, Any] | None = None     # (dimension, values as the request wrote them): a filter of one dimension
    joined: Any = None                        # a part of `or` and `and`, as a request writes it


@dataclass(frozen=True, slots=True)
class Difference:
    """One difference of the two requests: what the start has and what the end has (None, _ABSENT: nothing); a pair's
    side is (its conditions, its modifier or None)."""
    kind: Kind
    label: str
    start: Any
    end: Any
    name: str = ""                            # a key's name (`period`, `filters.currency` for a parameter)


def condition(w: FilterTree, given: tuple[str, Any] | None) -> Condition:
    """A condition of a request: `given`, the filter of one dimension as the request wrote it, or None for a part of `or` and `and`."""
    spec = w.spec()
    return Condition(json.dumps(spec, sort_keys=True, default=str), w.text(), w.dims(), w.match is not None, given, None if given else spec)


def paired(model: Model, plan: Plan, notes: list[Note], by: Sequence[str]) -> Plan:
    """The plan with each filter modifier on one side whose conditions moved the other way taken as one difference, or
    dropped (its form on the start's side kept in every step) where both count the same rows."""
    differences = list(plan.differences)
    conditions, mods = list(plan.conditions), list(plan.mods)
    for d in [x for x in plan.differences if x.kind == "modifier" and (x.start is None) != (x.end is None)]:
        name = str(d.end if d.start is None else d.start)
        moved = _moved(model, name, [x for x in differences if x.kind == "condition"], added=d.start is None)
        if moved is None:
            continue
        conds = tuple(c.start if d.start is None else c.end for c in moved)
        text = " and ".join(c.text for c in conds)
        first = differences.index(min((d, *moved), key=differences.index))
        for x in (d, *moved):
            differences.remove(x)
        why = _not_same(model, plan, name, by)
        if why is None:
            conditions += conds if d.start is None else []
            mods += [] if d.start is None else [name]
            notes.append(Note("DIFFERENCE_PAIRED", f"difference: the filter {text} on one side and the modifier @{name} on the other count the same "
                                               f"rows: no part (the steps take the start's form)"))
            continue
        start, end = ((conds, None), ((), name)) if d.start is None else (((), name), (conds, None))
        label = f"filters: {text} -> @{name}" if d.start is None else f"@{name} -> filters: {text}"
        differences.insert(first, Difference("pair", label, start, end))
        notes.append(Note("DIFFERENCE_PAIRED", f"difference: the filter {text} on one side and the modifier @{name} on the other are the same "
                                           f"condition, one part ({label}): not shown to count the same rows, as {why}"))
    return replace(plan, conditions=tuple(conditions), mods=tuple(mods), differences=tuple(differences))


def _moved(model: Model, name: str, conds: list[Difference], added: bool) -> list[Difference] | None:
    """The differences of conditions that are the modifier's filters and moved the other way: removed where it is added,
    added where it is removed; None unless there is exactly one for each of its filters."""
    x = model.modifiers.get(name)
    if x is None or x.kind != "filter" or x.where or not x.filters:
        return None
    keys = {condition(FilterTree(match=(dim, allowed)), None).key for dim, allowed in x.filters}
    found: dict[str, Difference] = {}
    for c in conds:
        cond: Condition | None = c.start if added else c.end
        other = c.end if added else c.start
        if cond is not None and other is None and cond.leaf and cond.key in keys and cond.key not in found:
            found[cond.key] = c
    return list(found.values()) if set(found) == keys else None


def _not_same(model: Model, plan: Plan, name: str, by: Sequence[str]) -> str | None:
    """None when the filter and the modifier count the same rows in every step; else what may read one and not the other."""
    x = model.modifiers[name]
    dims = [d for d, _ in x.filters]
    if hit := [d for d in dims if d in by]:
        return f"{hit[0]} is in `by`"
    if hit := [d for d in dims if d not in model.dimensions or model.dimensions[d].state]:
        return f"{hit[0]} is a state or not a dimension of the model"
    if plan.tail:
        return f"the measure ends with @{'@'.join(plan.tail)}"
    others = [*plan.mods, *(str(s) for d in plan.differences if d.kind == "modifier" for s in (d.start, d.end) if s is not None)]
    if why := _mods(model, others):
        return why
    names = [plan.name] if plan.name else [str(s) for d in plan.differences if d.kind == "measure" for s in (d.start, d.end)]
    for n in names:
        if why := _plain(model, n, 0):
            return why
    return None


def _mods(model: Model, mods: Sequence[str]) -> str:
    """Why the modifiers may read a filter of the request and not a filter modifier ("" when none does)."""
    for m in mods:
        x = model.modifiers.get(m)
        if x is None or x.kind != "filter":
            return f"@{m} is not a filter modifier"
    return ""


def _plain(model: Model, reference: str, depth: int) -> str:
    """Why a measure may read a filter of the request and not a filter modifier ("" when it reads both alike): a nested
    measure, a funnel's step, a guard, or a reference of its formula with another kind of modifier."""
    names = frozenset(model.measures)
    r = parse_reference(reference, names)
    if r is None:
        return f"{reference} is not a measure of the model"
    if why := _mods(model, r.mods):
        return why
    x = model.measures[r.name]
    if x.funnel:
        return f"{r.name} is a funnel's step"
    if x.nested:
        return f"{r.name} is computed per {', '.join(x.pers)}"
    if x.base:
        return ""
    if x.guard:
        return f"{r.name} has a guard"
    if depth >= MAX_DEPTH or not x.expr:
        return f"{r.name} is not a formula of measures"
    for ref in parse_formula(str(x.expr), names).refs:
        if why := _plain(model, "@".join([ref.name, *ref.mods]), depth + 1):
            return why
    return ""
