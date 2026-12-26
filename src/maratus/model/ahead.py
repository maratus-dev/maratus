"""A fact dated ahead (`ahead: true`): a plan, a budget, bookings for later days, whose rows are known before their day,
so `as_of` does not cut them (SEMANTICS section 2); what such a fact takes and what it refuses."""
from __future__ import annotations

from typing import Any

from .objects import Model, ModelError

# keys of a fact that read its rows up to as_of, or the day a row ends: not built on a fact dated ahead
NOT_AHEAD = (("from", "a fact of intervals is read on the days its rows hold, up to as_of"),
             ("dates", "a measure that follows another date of a row is cut by as_of on that date"),
             ("watermark", "the last day of a plan's data is no day after which nothing is known"),
             ("previous", "the entity's previous row is read among its rows up to as_of"),
             ("next", "the entity's next row is read among its rows up to as_of"),
             ("row_number", "a row is numbered among the rows up to as_of"),
             ("pairs", "a row makes pairs with the rows known by as_of"),
             ("counters", "a plan has no readings"),
             ("loaded_at", "a row known before its day has no late rows"),
             ("freshness", "a row known before its day has no late rows"),
             ("changes", "a fact of changes is a fact of intervals"))


def ahead_of(name: str, v: dict[str, Any]) -> bool:
    """`ahead: true`: the fact's rows are known before their day (a plan, a budget, bookings for next month), so `as_of`
    does not cut them; `period` and the calendar keys still do. Refused with what reads its rows up to as_of."""
    value = v.get("ahead", False)
    if not isinstance(value, bool):
        raise ModelError(f"fact {name}: ahead is true (its rows are known before their day: a plan, a budget) or false")
    if not value:
        return False
    if v.get("date") is None and v.get("from") is None and v.get("changes") is None:
        raise ModelError(f"fact {name}: ahead: true says its rows are known before their day, and it has no `date`: give it one")
    for key, why in NOT_AHEAD:
        if v.get(key) not in (None, False):
            raise ModelError(f"fact {name}: ahead: true is not built with `{key}` ({why}); drop one of them")
    return True


def check_ahead(model: Model) -> None:
    """A rollup holds a fact's rows up to the day it was built: none of a fact dated ahead (its days after it would be
    missing), refused."""
    for r in model.rollups.values():
        if model.facts[r.fact].ahead:
            raise ModelError(f"rollup {r.name}: {r.fact} is dated ahead (`ahead: true`), and a rollup holds the rows up to the day it was "
                             f"built; read {r.fact} from its rows (drop the rollup)")
