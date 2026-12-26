"""What a request that is nearly right meant: the words of its refusal, with the thing to write instead.

A real model sent the same few wrong requests again and again (a cohort chosen in `filters`, the word `formulas` among the
measures, a measure in `by`, `{from, to}` for a period), and the refusal named the unknown word but not what to write."""
from __future__ import annotations

import datetime as dt
import itertools
import json
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from .dates import _next_start
from .errors import QueryError
from .model import Model

ARITHMETIC = re.compile(r"[+*/]|\s-\s")            # outside brackets, in a measure's place
OPEN_WINDOW = re.compile(r"@\s*D(?:AY)?\d+\+\s*(?=@|$)", re.IGNORECASE)      # `@DAY29+`, a life window from a day on: its plus is no sum
MODIFIER_CALL = re.compile(r"\s*(shift|delta|relative_change|parallel|last|to_date|total|share|ignore|before|after|same_entities|life)\s*(\([^()]*\))", re.IGNORECASE)


def cohort_filter(model: Model, key: str, spec: Any, day: dt.date) -> str | None:
    """A filter on cohort_month and its like: which cohorts to count is a key of the request of its own. The days are written out where the filter names a span."""
    if not key.startswith("cohort_") or (unit := model.calendar.unit(key[7:])) is None:
        return None
    span = _span(model, key, unit, spec, day) or ("2026-01-01", "2026-03-31")
    return (f"filters.{key}: which cohorts to count is a key of the request beside `filters`: \"cohort\": {json.dumps(span)}, the first and the last day "
            "their life started on")


def _span(model: Model, key: str, unit: Any, spec: Any, day: dt.date) -> tuple[str, str] | None:
    from .request_calendar import on_period
    try:
        allowed = on_period(key, unit, spec, day, model.calendar)
    except QueryError:
        return None
    given = allowed.between or allowed.one_of or ()
    if not given or any(v is None for v in given) or allowed != type(allowed)(one_of=allowed.one_of, between=allowed.between):
        return None
    days = sorted(dt.date.fromisoformat(str(v)) for v in given)
    if allowed.between is None and any(_next_start(a, unit, model.calendar) != b for a, b in itertools.pairwise(dict.fromkeys(days))):
        return None               # periods apart: no one span
    return days[0].isoformat(), (_next_start(days[-1], unit, model.calendar) - dt.timedelta(days=1)).isoformat()


def measure_as_dimension(model: Model, name: Any, where: str) -> str:
    """After "unknown dimension 'orders'", when that is a measure: where a condition on it goes, and how it becomes a breakdown."""
    if name not in model.measures:
        return ""
    of = f"{{\"{name}_of_each\": {{\"measure\": \"{name}\", \"period\": \"request\"}}}}"
    grouped = f"; to group or filter the rows by its value for each {model.entity.key}, `define` that value: {of}" if model.entity else ""
    kept = f": a condition on a row of the answer goes in `having`: {{\"{name}\": {{\"gt\": 0}}}}" if where == "filters" else ": it goes in `measures`"
    return f", it is a measure{kept}{grouped}"


def no_measure(body: Mapping[str, Any], keys: Collection[str], measures: Mapping[str, Any]) -> tuple[str, str, list[str]] | None:
    """The first of the request's `measures` that is another part of a request: the word, what it is, and what to name instead: a key (`formulas`: the names of
    its formulas), a modifier without its measure (`delta(-1, month)`: that of the first measure)."""
    named = [m for m in body.get("measures", ()) if isinstance(m, str)] if isinstance(body.get("measures"), list) else []
    # a name the request gives itself is its own, a key's too: `"formulas": {"snapshot": ...}`, `"define": {"cohort": ...}`
    own = {n for k in ("formulas", "define") if isinstance(given := body.get(k), Mapping) for n in given}
    for m in named:
        if m in own:
            continue
        if m in keys and m not in measures:
            given = [n for n in body[m] if isinstance(n, str)] if isinstance(body.get(m), Mapping) else []
            return m, f"`{m}` is a key of the request" + (f"; name in `measures` what it gives: {', '.join(given)}" if given else ""), given
        if (call := MODIFIER_CALL.fullmatch(m)) is not None:
            of = next((x for x in named if x.split("@")[0] in measures), "")
            return m, f"{call[1].lower()} is a modifier, written after a measure: {of or 'revenue'}@{m.strip()}", [f"{of}@{m.strip()}"] if of else []
        if ARITHMETIC.search(OPEN_WINDOW.sub("", re.sub(r"\([^()]*\)", "", m))):
            return m, f"a formula has a name of its own, which `measures` names: \"formulas\": {json.dumps({'ratio': m})}, \"measures\": [\"ratio\"]", []
    return None


def two_dates(value: Any) -> str:
    """After "expected two dates", for a mapping such as {from, to}: the list to write."""
    if not isinstance(value, Mapping):
        return ", from and to"
    days = [str(v) for v in value.values() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(v))]
    return f" in a list, the first and the last day, both counted: {json.dumps(days if len(days) == 2 else ['2026-03-01', '2026-03-31'])}"


def modifier_in_formula(text: str) -> str:
    """After "'SHIFT(-1, MONTH)' is not allowed": that word is a modifier, and stands after a measure."""
    m = MODIFIER_CALL.fullmatch(text)
    return f": {m[1].lower()} is a modifier, written after a measure: revenue@{m[1].lower()}{m[2].lower()}" if m else ""


def dimension_as_modifier(model: Model, name: str) -> str:
    """After "unknown modifier 'q1_orders'", when that is a dimension (a value per entity the request defines, most often)."""
    if name not in model.dimensions:
        return ""
    condition = {"gt": 0} if model.dimensions[name].measure else "..."
    return f", it is a dimension: a condition on it goes in `filters`: {json.dumps({name: condition})}"


def rows_first(name: str, of: str | None, agg: str | None, per: Sequence[str]) -> str:
    """The two definitions to write for a nested measure given `filters` or `fact` of its own: the rows, then the measure per group over them."""
    groups = list(per) if len(per) > 1 else per[0]
    return (f'"define": {{"{name}_rows": {{"of": {json.dumps(of or "revenue")}, "filters": ...}}, '
            f'"{name}": {json.dumps({"of": f"{name}_rows", "agg": agg or "sum", "per": groups})}}}')
