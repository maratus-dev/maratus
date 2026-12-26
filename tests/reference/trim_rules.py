"""What a trim or a cap ranks and which entities it leaves out or scales (SEMANTICS section 6)."""
from __future__ import annotations

from typing import Any

from maratus.model import Model

from .request_words import quantile


def trim_key(mod, r: dict) -> Any:
    """What a trim or a cap ranks on a row: its entity, or its value of the modifier's `per` (an order)."""
    return r["entity"] if mod.per is None else r["dims"].get(mod.per)


def ranks_rows(m: Model, fact, mod_name: str) -> bool:
    """Do the fact's rows have what the modifier ranks: an entity, or a single value of its `per`?"""
    per = m.modifiers[mod_name].per
    return bool(fact.entity) if per is None else m.reachable(fact, m.dimensions[per]) and not m.many(fact, m.dimensions[per])


def rounded(group: dict[Any, Any]) -> dict[Any, float]:
    """The scores of a group rounded to 6 places (SEMANTICS section 6), without the entities that have none."""
    return {e: round(s, 6) for e, s in group.items() if s is not None}


def threshold(scores: list[float], q: float) -> float | None:
    """The quantile of a group's sorted scores, rounded as they are: the entity on it is above it in no last bit."""
    at = quantile(scores, q)
    return None if at is None else round(at, 6)


def outlier_set(mod, group: dict[Any, Any], other: dict[Any, Any] | None = None) -> set:
    """The entities of one group (entity -> score; None: no score, never an outlier) that a trim leaves out; `other`: the
    scores of the other side of a comparison, which the quantiles are read over too."""
    scored = rounded(group)
    if mod.drop_largest is not None:
        return {e for e, _ in sorted(scored.items(), key=lambda es: (-es[1], es[0]))[:mod.drop_largest]}
    ss = sorted([*scored.values(), *rounded(other or {}).values()])
    hi = threshold(ss, mod.drop_above) if mod.drop_above is not None else None
    lo = threshold(ss, mod.drop_below) if mod.drop_below is not None else None
    return {e for e, s in scored.items() if (hi is not None and s > hi) or (lo is not None and s < lo)}


def cap_factors(mod, group: dict[Any, Any], other: dict[Any, Any] | None = None) -> dict[Any, float]:
    """Entity -> threshold / its score, for the entities of one group above a cap's threshold (`other`: as above)."""
    scored = rounded(group)
    if not scored:
        return {}
    hi = threshold(sorted([*scored.values(), *rounded(other or {}).values()]), mod.quantile)
    return {e: hi / s for e, s in scored.items() if s > hi and s != 0}
