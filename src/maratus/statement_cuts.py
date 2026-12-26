"""The trims and the caps written in the formula of a nested measure (`{agg: avg, of: aov@no_whales, per: entity}`): what its
interval holds of their thresholds' own noise (docs/design/noise.md, step 26)."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .builder.noise_kinds import other_values
from .builder.trims import other_side
from .model import ENTITY, Model
from .request import Query
from .resolve import Inst, Resolver


@dataclass(frozen=True, slots=True)
class Inside:
    """`trim`: the one trim every instance of an entity's value is under, so that it leaves out whole entities as the same
    trim on the measure would, and its threshold's pull is read the same way; `counted`: whether the interval holds the noise of
    every threshold in the formula; `cuts`: every trim and cap in it, at any depth."""
    trim: tuple[str, Inst] | None
    counted: bool
    cuts: frozenset[tuple[str, Inst]] = frozenset()


def values_given(model: Model, i: Inst) -> bool:
    """A trimmed distinct count of other values in each group of a nested measure: its units are those alone with a value, the
    threshold as given (builder/distinct.py)."""
    return i.trim is not None and i.per is not None and i.per[2] != ENTITY and other_values(model, replace(i, per=None))


def trims_inside(model: Model, q: Query, i: Inst) -> Inside | None:
    """What an instance's formula holds of trims and caps; None for none, and for an instance under one itself."""
    x = model.measures[i.measure]
    if not x.nested or i.trim is not None:
        return None
    under = Resolver(model, q.guards, q.period).inner(i)[1].insts
    deeper = [found for j in under if (found := trims_inside(model, q, j)) is not None]
    cuts = {j.trim for j in under}
    if cuts == {None} and not deeper:
        return None
    held = frozenset([c for c in cuts if c is not None]).union(*(d.cuts for d in deeper))
    if ENTITY not in x.pers:             # the groups' inner statement counts its own thresholds, but which groups have a value is not moved by them
        return Inside(None, str(x.agg) != "count" and all(d.counted for d in deeper) and not any(j.trim is not None and other_values(model, j) for j in under), held)
    one = next(iter(cuts)) if len(cuts) == 1 else None
    if one is None or deeper or str(x.agg) not in ("sum", "avg", "count"):
        return Inside(None, False, held)
    mod = model.modifiers[one[0]]
    return Inside(one, True, held) if mod.kind != "cap" and mod.per is None else Inside(None, False, held)


def by_count(model: Model, i: Inst, found: Inside | None) -> bool:
    """Whether an instance, or the formula of a nested one (`found`: trims_inside), is cut at a quantile of a count of rows, whose scores tie, on
    one side alone (a comparison cuts both at one threshold, which holds: builder/noise_tied.py)."""
    cuts = {*([i.trim] if i.trim is not None else []), *(found.cuts if found is not None else ())}
    return any((mod := model.modifiers[c[0]]).per is None and mod.drop_largest is None and model.measures[str(mod.measure)].agg == "count" and other_side(c) is None for c in cuts)

