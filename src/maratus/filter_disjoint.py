"""FILTER_DISJOINT: a measure's own filter (a filter modifier such as `@de`) and a filter of the request on the same dimension, or
two filter modifiers of the measure, that no value passes together. Filters are ANDed (as in MetricFlow and Cube; DAX's CALCULATE
replaces the filter on a column instead: SEMANTICS section 3), so the measure is empty, which looks like a measure with no data. Only the
filters whose values are listed or bounded are compared (in, not, between, gt, lt); any other part (`empty`, `starts_with` and the other parts of a text, `every`)
leaves the pair unjudged, never a false note."""
from __future__ import annotations

from typing import Any

from .allowed import Allowed
from .builder import _Builder
from .notes import Note
from .resolve import Inst, _show


def _admits(a: Allowed, v: Any) -> bool:
    """Whether the value passes every listed or bounded part of the filter (a comparison that cannot be made passes)."""
    try:
        return ((a.one_of is None or v in a.one_of) and (a.none_of is None or v not in a.none_of)
                and (a.between is None or ((a.between[0] is None or v >= a.between[0]) and (a.between[1] is None or v <= a.between[1])))
                and (a.above is None or v > a.above) and (a.below is None or v < a.below))
    except TypeError:
        return True


def _judged(a: Allowed) -> bool:
    return a.empty is None and not a.texts and not a.every


def disjoint(a: Allowed, b: Allowed) -> bool:
    """Whether no value passes both: one lists values and the other admits none of them, or two bounded ranges do not meet."""
    if not (_judged(a) and _judged(b)):
        return False
    if a.one_of is not None or b.one_of is not None:
        listed, other = (a, b) if a.one_of is not None else (b, a)
        assert listed.one_of is not None
        return not any(_admits(other, v) for v in listed.one_of)
    if a.between is not None and b.between is not None:
        try:
            return bool((a.between[0] is not None and b.between[1] is not None and a.between[0] > b.between[1])
                        or (b.between[0] is not None and a.between[1] is not None and b.between[0] > a.between[1]))
        except TypeError:
            return False
    return False


def disjoint_notes(b: _Builder, insts: list[Inst]) -> None:
    """The notes of the instances whose filters leave nothing on a dimension: the measure's modifiers against the request's filters
    (not those its @ignore leaves out) and against one another."""
    model = b.m
    for i in dict.fromkeys(insts):
        pairs: list[tuple[str, str, Allowed]] = [(d, f"the request's filter on {d}", a) for d, a in b.filters(i)]
        for name in i.filters:
            pairs += [(d, f"@{name}", a) for d, a in model.modifiers[name].filters if isinstance(a, Allowed)]
        for k, (d, who, a) in enumerate(pairs):
            for d2, who2, a2 in pairs[k + 1:]:
                if d != d2 or not disjoint(a, a2) or who == who2:
                    continue
                text = f"{_show(i)}: {who} ({a.text(d)}) and {who2} ({a2.text(d)}) have no value in common, and filters are ANDed: nothing can be counted"
                if who.startswith("the request"):
                    text += f" (to replace the request's filter on {d} by the modifier's, write @ignore({d}) before the modifier)"
                b.notes.append(Note("FILTER_DISJOINT", text))
