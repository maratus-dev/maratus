"""`"fill": ["priority"]`: a row for every value a dimension of `by` declares (`values` in the model), found in the data or not
(SEMANTICS section 5, "Declared values"; docs/design/declared-values.md). Here: the word of the request, and the values it asks for."""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from .allowed import Allowed
from .errors import Conflict, QueryError
from .filter_tree import FilterTree
from .model import Dimension, Model, roles

MAX_LISTED = 10_000         # combinations of the declared values of the dimensions `fill` names, as many as periods of a calendar key


def parse_fill(model: Model, body: dict[str, Any], by: Sequence[str], filters: Sequence[tuple[str, Allowed]], trees: Sequence[FilterTree]) -> tuple[bool, tuple[str, ...]]:
    """`fill` of a request: whether the answer is filled, and the dimensions whose declared values are rows too."""
    given = body.get("fill", True)
    if isinstance(given, bool):
        return given, ()
    if not isinstance(given, list) or not given or not all(isinstance(d, str) for d in given) or len(set(given)) != len(given):
        raise QueryError("fill: expected true, false (only the rows some measure has) or a list of dimensions of `by`, each once, whose declared "
                         "`values` are rows too")
    for d in given:
        if d not in by:
            raise QueryError(f"fill: {d} is not in `by`: it names dimensions of the breakdown, whose declared values are rows")
        if d not in model.dimensions:
            raise QueryError(f"fill: {d} is no dimension of the model with declared `values`; the periods and steps of `by` are filled without being named")
        if not model.dimensions[d].values:
            raise QueryError(f"fill: {d} declares no `values`, so which rows are missing is not known: list them in the model (dimensions: {d}: values: [...])")
    if body.get("candidates") is not None:
        raise Conflict("fill, candidates: candidates counts only the groups a sample finds, so a declared value it did not find would show 0")
    if (n := math.prod(len(kept_values(model.dimensions[d], filters, trees)) for d in given)) > MAX_LISTED:
        raise QueryError(f"fill: {' x '.join(given)}: {n:,} combinations of declared values, more than {MAX_LISTED:,}: name fewer dimensions, or filter them")
    return True, tuple(given)


def kept_values(dim: Dimension, filters: Sequence[tuple[str, Allowed]], trees: Sequence[FilterTree]) -> tuple[Any, ...]:
    """The declared values, each once, that a row passing the request's conditions may have: a condition on another dimension
    is taken to hold (`or` and `and` are the only joins, so what then fails can hold for no row)."""
    def may(v: Any) -> bool:
        def passed(d: str, a: Allowed) -> bool:
            return d != dim.name or _passes(a, v)
        return all(passed(d, a) for d, a in filters) and all(w.holds(passed) for w in trees)
    return tuple(v for v in dict.fromkeys(dim.values) if may(v))


def _passes(a: Allowed, v: Any) -> bool:
    """Whether a declared value (a text or a number, never empty) is allowed. A comparison of a text with a number is the
    database's to read: the value stays."""
    if a.empty or (a.one_of is not None and v not in a.one_of) or (a.none_of is not None and v in a.none_of):
        return False
    if a.prefix is not None and not str(v).startswith(a.prefix):
        return False
    lo, hi = a.between or (None, None)
    alike = [x for x in (lo, hi, a.above, a.below) if x is not None and isinstance(x, str) == isinstance(v, str)]
    return not ((lo in alike and v < lo) or (hi in alike and v > hi) or (a.above in alike and v <= a.above) or (a.below in alike and v >= a.below))


def fill_schema(model: Model) -> dict[str, Any]:
    """`fill` in the JSON Schema of a request: true, false, or the dimensions with declared values that are rows too."""
    said = "false: only the rows with data, without the empty periods of `period` and the empty lived cells of a triangle"
    if not (listed := [n for d in model.dimensions.values() if d.values for n in (d.name, *roles(model, d.name))]):
        return {"type": "boolean", "description": said}
    return {"anyOf": [{"type": "boolean"}, {"type": "array", "items": {"enum": listed}, "minItems": 1, "uniqueItems": True}],
            "description": said + "; a list of dimensions of `by`: as true, and every value they declare is a row too, 0 for a sum or a count without data"}
