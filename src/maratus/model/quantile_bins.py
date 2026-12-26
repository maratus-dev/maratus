"""Bins whose edges come from the data (`bins: {quantiles: 4}`, docs/design/quantile-groups.md): the groups of a dimension from a measure by
its quantiles, numbered 1, 2, ... from the lowest value (quarters of schools by need, deciles of customers by revenue, the top 5 %)."""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from .error import ModelError
from .facts import Fact

if TYPE_CHECKING:
    from ..allowed import Allowed
    from .dimensions import Dimension
    from .objects import Model

MAX_GROUPS = 100                    # percentiles; finer groups are ranks
SHAPE = "{quantiles: 4} (4 groups of as many each), {quantiles: [0.8, 0.95]} (up to the 0.8-quantile, up to the 0.95-quantile, above it)"


@dataclass(frozen=True, slots=True)
class QuantileBins:
    """The groups between the quantiles of the measure's values over the entities that have one: group 1 the lowest. `among`: conditions on the
    entity's own dimensions as a filter's; only the entities that pass are ranked, and only they are in a group."""
    quantiles: int | tuple[float, ...]
    among: tuple[tuple[str, Allowed], ...] = ()

    @property
    def cuts(self) -> tuple[Fraction, ...]:
        """The quantiles between the groups, exact as written (0.95 is 95/100, 1 of 3 groups 1/3)."""
        if isinstance(self.quantiles, int):
            return tuple(Fraction(k, self.quantiles) for k in range(1, self.quantiles))
        return tuple(Fraction(repr(q)) for q in self.quantiles)

    @property
    def groups(self) -> int:
        return len(self.cuts) + 1


def load_quantiles(value: dict[str, Any], what: str) -> QuantileBins:
    """`bins` given as `{quantiles, among}`, its shape checked (the names in `among`: check_among)."""
    if set(value) - {"quantiles", "among"}:
        raise ModelError(f"{what}: bins by quantiles take `quantiles` and maybe `among` (filters: the entities ranked): {SHAPE}")
    q, among = value["quantiles"], value.get("among")
    if isinstance(q, list) and q and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and 0 < x < 1 for x in q):
        if any(a >= b for a, b in itertools.pairwise(q)) or len(q) >= MAX_GROUPS:
            raise ModelError(f"{what}: quantiles in ascending order, fewer than {MAX_GROUPS}: [0.8, 0.95]")
        cuts: int | tuple[float, ...] = tuple(q)
    elif isinstance(q, int) and not isinstance(q, bool) and 2 <= q <= MAX_GROUPS:
        cuts = q
    else:
        raise ModelError(f"{what}: quantiles is a number of groups from 2 to {MAX_GROUPS}, or quantiles between 0 and 1: {SHAPE}")
    return QuantileBins(cuts, conditions_loaded(among, what))


def conditions_loaded(among: Any, what: str) -> tuple[tuple[str, Allowed], ...]:
    """`among`: the entities ranked (chosen as peers) as filters, each condition read (the names: conditions_checked)."""
    if among is not None and (not isinstance(among, dict) or not among):
        raise ModelError(f"{what}: among: the entities ranked, as filters: {{country: [DE], orders_total: {{gt: 0}}}}")
    from .keys import _allowed  # here: keys.py reads this module
    return tuple((str(d), _allowed(str(d), vs, f"{what}: among")) for d, vs in (among or {}).items())


def check_among(model: Model, dim: Dimension, fact: Fact) -> Dimension:
    """The dimension with the conditions of its `among` checked. `fact`: one its measure counts, whose way through the entity's table gives the
    entity's own dimensions."""
    bins = dim.bins
    if not isinstance(bins, QuantileBins) or not bins.among:
        return dim
    what = f"dimension {dim.name}: bins: among"
    if dim.per:
        raise ModelError(f"{what}: chooses entities, and {dim.name} is a value per {dim.per}: a condition on the rows goes on the measure ({dim.measure})")
    return replace(dim, bins=replace(bins, among=conditions_checked(model, bins.among, fact, what)))


def conditions_checked(model: Model, among: tuple[tuple[str, Allowed], ...], fact: Fact, what: str) -> tuple[tuple[str, Allowed], ...]:
    """Conditions on one value of an entity each, whatever its rows; a date of a date dimension read as one."""
    from ..allowed import _as_dates
    return tuple((name, _as_dates(f"{what}.{name}", a) if own_value(model, name, fact, what).value_type == "date" else a) for name, a in among)


def own_value(model: Model, name: str, fact: Fact, what: str) -> Dimension:
    """The dimension, checked to be one value of an entity, told without choosing among other entities itself (two could then wait for each other)."""
    x = model.dimensions.get(name)
    if x is None:
        raise ModelError(f"{what}: unknown dimension {name}")
    if x.peers is not None or isinstance(x.bins, QuantileBins) and x.bins.among:
        raise ModelError(f"{what}: {name} ranks among a part of the entities itself: put its conditions here instead")
    for d in x.over:
        own_value(model, d, fact, what)
    if not x.over and not entity_value(model, x, fact):
        raise ModelError(f"{what}: {name} is not a value of the entity (a dimension of its table or of one it joins, a dimension from a measure per "
                         "entity, a first or last value, one over such dimensions): a condition on the rows counted goes on the measure")
    return x


def entity_value(model: Model, x: Dimension, fact: Fact) -> bool:
    """Whether the dimension (not one over dimensions) has one value for an entity, whatever its rows."""
    if x.measure or x.take:
        return not x.per
    if x.state or x.of_facts or model.entity is None or model.many(fact, x):
        return False
    route = model.route(fact, x.table)
    return x.table == model.entity.table or route is not None and (fact.table == model.entity.table or any(h.to == model.entity.table for h in route))


def quantiles_spec(bins: QuantileBins) -> dict[str, Any]:
    """The bins as the model writes them (for the catalog and a draft)."""
    q = bins.quantiles if isinstance(bins.quantiles, int) else list(bins.quantiles)
    return {"quantiles": q, **({"among": {d: a.spec() for d, a in bins.among}} if bins.among else {})}


__all__ = ["MAX_GROUPS", "QuantileBins", "check_among", "conditions_checked", "conditions_loaded", "load_quantiles", "own_value", "quantiles_spec"]
