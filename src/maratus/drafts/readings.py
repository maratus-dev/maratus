"""Other readings of one query (docs/design/drafts.md, "Other readings of one query"): where a query read into the draft
admits another definition the query and its table show, the draft computes it next to the reading and reports both
numbers, for the person to pick. Two kinds only: each rule of a measure left out (the gross of a net), and the fact
dated by each other date column of its table (created, paid, shipped). Never a control, never in the model: a variant
is not verified by anything.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any

from ..model import Model, ModelError, build
from .tables import Tables

KEEP = ("period", "as_of", "filters", "cohort", "anchor")      # what a control's request keeps for its one number
MAX_ASKED = 60                                                    # requests asked for variants, at most, over the whole draft
REF = re.compile(r"^\s*([a-z_][a-z0-9_]*)((?:@[a-z_][a-z0-9_]*)+)\s*$")


@dataclass(frozen=True, slots=True)
class Reading:
    control: str
    measure: str                                 # the draft's measure, as the control asks it
    value: Any                                   # its number over the control's period, as read
    others: tuple[tuple[str, Any], ...]          # (what the variant changes, its number or "refused: why")


def readings(raw: dict[str, Any], built: Model, con: Any, db: Tables) -> list[Reading]:
    """The other readings of every control of the draft whose measures have a rule or whose fact's table has another date."""
    from .. import Engine, QueryError
    engine, out, asked = Engine(built, con=con, check_keys=False), [], 0     # its rows only: no profile to read
    dated: dict[tuple[str, str], Engine | str] = {}
    measures, facts = raw.get("measures") or {}, raw.get("facts") or {}
    for name, control in (raw.get("controls") or {}).items():
        request = control["request"]
        base = {k: request[k] for k in KEEP if k in request}
        for m in request.get("measures") or []:
            if m not in measures or asked >= MAX_ASKED:
                continue
            fact = _fact(m, measures) or ""
            variants = [(f"without the rule `{mod}`", rest) for mod, rest in _rules(measures[m], raw.get("modifiers") or {})]
            dates = db.dates(facts[fact]["table"]) if fact in facts and "period" in request else []    # without a period a date cuts nothing
            others = [c for c in dates if c != facts[fact]["date"].lower()]
            if not variants and not others:
                continue
            try:
                value = _one(engine, {**base, "measures": [m]})
            except QueryError:
                continue
            got: list[tuple[str, Any]] = []
            for words, ref in variants:
                got.append((words, _asked(engine, {**base, "measures": [ref]})))
            for column in others:
                if (fact, column) not in dated:
                    dated[fact, column] = _dated(raw, fact, column, con)
                e = dated[fact, column]
                got.append((f"dated by `{column}`", e if isinstance(e, str) else _asked(e, {**base, "measures": [m]})))
            asked += 1 + len(got)
            out.append(Reading(name, m, value, tuple(got)))
    return out


def _fact(m: str, measures: dict[str, Any]) -> str | None:
    """The fact of a base measure, or of the one base measure a derived measure of one reference names."""
    entry = measures[m]
    if "fact" in entry:
        return str(entry["fact"])
    hit = REF.match(str(entry.get("expr", "")))
    if hit and hit.group(1) in measures and "fact" in measures[hit.group(1)]:
        return str(measures[hit.group(1)]["fact"])
    return None


def _rules(entry: dict[str, Any], modifiers: dict[str, Any]) -> list[tuple[str, str]]:
    """Each rule of a measure written as one reference with modifiers (`sum_amount@status_not_refunded`): the rule, and
    the reference without it."""
    hit = REF.match(str(entry.get("expr", "")))
    if not hit:
        return []
    name, mods = hit.group(1), hit.group(2).lstrip("@").split("@")
    return [(mod, "@".join([name, *mods[:i], *mods[i + 1:]])) for i, mod in enumerate(mods) if mod in modifiers]


def _dated(raw: dict[str, Any], fact: str, column: str, con: Any) -> Any:
    """An engine over the draft with the fact dated by another column, or why there is none."""
    from .. import Engine
    other = copy.deepcopy(raw)
    other["facts"][fact]["date"] = column
    other.pop("controls", None)
    try:
        return Engine(build(other), con=con, check_keys=False)
    except ModelError as e:
        return f"refused: {e}"


def _asked(engine: Any, request: dict[str, Any]) -> Any:
    from .. import QueryError
    try:
        return _one(engine, request)
    except QueryError as e:
        return f"refused: {e}"


def _one(engine: Any, request: dict[str, Any]) -> Any:
    rows = engine.run(request).rows
    return rows[0][0] if rows else None
