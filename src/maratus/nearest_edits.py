"""The candidates of the nearest answerable requests (nearest.py): edits of a refused request, each with what it costs
(how much of the question it changes) and the sentence that says the change. Nothing here compiles: nearest.py compiles
each candidate, cheapest first, and offers the ones the engine answers. Here: which refusals get which edits, the
conflicts and the periods; nearest_names.py has the unknown names, nearest_blocks.py the measures that are empty in every
row, nearest_rewrite.py the candidate itself and the rewrites of a request.

docs/design/nearest.md has the rules: which refusals get which edits, and the ranking."""
from __future__ import annotations

import copy
import datetime as dt
from typing import Any

from .errors import Conflict, NeedsPeriod, QueryError, UnknownDimension, UnknownKey, UnknownMeasure, UnknownModifier
from .model import Model
from .nearest_blocks import for_blocks
from .nearest_names import names
from .nearest_rewrite import Block, Candidate, Kind, _named, _refs, _with_measure, bracketed

__all__ = ["Block", "Candidate", "Kind", "for_blocks", "for_error"]

FIXED_KEYS = ("measures", "by", "as_of", "formulas", "timezone", "define", "entity")     # never dropped: the question itself, and its day


def for_error(model: Model, body: dict[str, Any], e: QueryError) -> list[Candidate]:
    """The candidates for a request refused with this error (docs/design/nearest.md, "Which refusals get alternatives")."""
    if _head(e).startswith("define"):           # the request's own definition, as a formula: its message says what to fix
        return []
    if isinstance(e, (UnknownKey, UnknownMeasure, UnknownDimension, UnknownModifier)) or str(e).startswith("anchor: expected one of"):
        return names(model, body)
    if written := bracketed(model, body):
        return written
    if isinstance(e, NeedsPeriod):
        return [*periods(model, body), *drops(model, body, _head(e), _reason(e))]
    if isinstance(e, Conflict) or (type(e) is QueryError and _measure_named(model, body, _head(e))):
        return drops(model, body, _head(e), _reason(e))
    return []


def _head(e: QueryError) -> str:
    """What an error names before its first colon: a key (`totals`, `having.x`), a measure as written (`revenue@D7`)."""
    return str(e).split(": ")[0].strip()


def _reason(e: QueryError) -> str:
    """What an error says after what it names."""
    return str(e).split(": ", 1)[-1].strip()


def _measure_named(model: Model, body: dict[str, Any], head: str) -> bool:
    return any(_named(r, head) for _, r in _refs(model, body))


def drops(model: Model, body: dict[str, Any], head: str, reason: str) -> list[Candidate]:
    """The request without a key the error names, or with one modifier fewer on the measure it names (every measure's,
    at a higher cost, when it names none)."""
    out = []
    for k in body:
        if k not in FIXED_KEYS and (head == k or head.startswith((f"{k}.", f"{k} "))):
            out.append(Candidate(1, {x: v for x, v in copy.deepcopy(body).items() if x != k}, f"without {k}: {reason}", "without_key"))
    if head == "min_group" and model.min_group and body.get("min_group") is not False:
        out.append(Candidate(1, {**copy.deepcopy(body), "min_group": False}, "with min_group false: the small groups of the breakdown as they are, "
                             "not merged into is_other", "without_key"))
    refs = list(_refs(model, body))
    named = [(n, r) for n, r in refs if _named(r, head)]
    for n, r in named or refs:
        for j, mod in enumerate(r.mods):
            text = "@".join([r.name, *(x for k, x in enumerate(r.mods) if k != j)])
            out.append(Candidate(1 + j / 10 if named else 3, _with_measure(body, n, text),
                                 f"{text} instead of {body['measures'][n]}: without @{mod}" + (f"; {reason}" if named else ""), "without_modifier"))
    return out


def periods(model: Model, body: dict[str, Any]) -> list[Candidate]:
    """For a fact read only for a period: the request with the last days the model allows, or its period cut to them."""
    lengths = [f.max_period for f in model.facts.values() if f.needs_period and f.max_period]
    days = min(lengths) if lengths else 7          # the message's own example without a length
    if not body.get("period"):
        return [Candidate(1, {**copy.deepcopy(body), "period": f"last {days} days"}, f"with period last {days} days: a fact of the request is read only "
                          f"for a period" + (f" of at most {days} days" if lengths else ""), "period")]
    span = _span(model, body)
    if span is None or (span[1] - span[0]).days < days:
        return []
    start = span[1] - dt.timedelta(days=days - 1)
    return [Candidate(1, {**copy.deepcopy(body), "period": [start.isoformat(), span[1].isoformat()]},
                      f"period {start} to {span[1]} instead of {span[0]} to {span[1]}: a fact of the request is read for at most {days} days", "period")]


def _span(model: Model, body: dict[str, Any]) -> tuple[dt.date, dt.date] | None:
    from .request import parse
    try:
        return parse(model, body).period
    except QueryError:
        return None
