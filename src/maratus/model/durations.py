"""Durations of a fact of intervals (SEMANTICS section 10, docs/design/durations.md): a measure read `duration` adds up the
time its rows hold inside the days of each answer row, in the unit it names; `agg: max` is the longest stretch of it, and
`merge_overlaps` counts the time several rows of one key hold at once a single time."""
from __future__ import annotations

from typing import Any, Literal

from ..formula import is_name
from .measures import Measure
from .objects import Model, ModelError
from .refs import ENTITY, TIME_UNITS, Read

# the aggregates of a measure with `merge_overlaps`, as the loader stores them: neither adds up over the groups of a dimension
COVERED: Literal["covered time"] = "covered time"             # the length of the union of a key's rows, summed over the keys
LONGEST: Literal["longest stretch"] = "longest stretch"       # the longest piece of such a union
COVERING = (COVERED, LONGEST)
WRITTEN = {COVERED: "sum", LONGEST: "max"}                     # ... and as the model writes them
SECONDS: dict[str, int] = {word: n for u, n in TIME_UNITS.items() for word in (u, f"{u}s")}       # hour, hours: 3600


def written_agg(x: Measure) -> str | None:
    """The aggregate of a measure as its entry writes it."""
    return WRITTEN.get(str(x.agg), x.agg)


def duration_words(x: Measure) -> str:
    """What a duration counts, for whoever reads the model."""
    return (f"{'longest stretch of time' if written_agg(x) == 'max' else 'time'} (in {x.unit}) rows hold inside the days of each row of the answer"
            + (f" (what several rows of one {x.merge_overlaps} hold at once counted a single time)" if x.merge_overlaps else ""))


def seconds_in(x: Measure) -> int:
    """The seconds of the unit a duration is in."""
    return SECONDS[str(x.unit)]


def per_entity(model: Model, x: Measure) -> bool:
    """Whether a union's key is the entity of its fact, by that name or as a dimension of the column that holds it: the time
    covered then adds up over the entities, and no two of them cover the same."""
    if x.merge_overlaps is None or x.merge_overlaps == ENTITY:
        return x.merge_overlaps == ENTITY
    fact, dim, ent = model.facts[str(x.fact)], model.dimensions[x.merge_overlaps], model.entity
    return fact.entity is not None and ((dim.table, dim.expr) == (fact.table, fact.entity) or (ent is not None and (dim.table, dim.expr) == (ent.table, ent.key)))


def duration_agg(name: str, v: dict[str, Any], agg: str | None, on: Read | None) -> str | None:
    """The aggregate of a measure read `duration`, its entry checked; any other measure's as it is."""
    if on != "duration":
        if v.get("merge_overlaps") is not None:
            raise ModelError(f"measure {name}: merge_overlaps counts the time several rows hold at once a single time: it takes a measure of a fact of "
                             "intervals read as time (read: duration, unit: hours)")
        return agg
    if agg not in ("sum", "max"):
        raise ModelError(f"measure {name}: read: duration takes agg sum (the time the rows hold inside the row's days) or max (the longest "
                         f"stretch of it), not {agg}; an average length of whole rows is an avg of their length read where they end (read: ended)")
    if v.get("expr") is not None:
        raise ModelError(f"measure {name}: read: duration measures the time the rows hold themselves: leave expr out")
    if v.get("unit") not in SECONDS:
        raise ModelError(f"measure {name}: read: duration needs the unit of its values: unit: {', '.join(f'{u}s' for u in TIME_UNITS)} (a day is 24 hours)")
    key = v.get("merge_overlaps")
    if key is None:
        return agg
    if not isinstance(key, str) or not is_name(key):
        raise ModelError(f"measure {name}: merge_overlaps is {ENTITY} or a dimension: the time several rows of one of its values hold at once counts a single time")
    return COVERED if agg == "sum" else LONGEST


def check_union(model: Model, x: Measure) -> None:
    """The key of `merge_overlaps` is the fact's entity or a dimension with one value on each of its rows."""
    if x.merge_overlaps is None:
        return
    fact, what = model.facts[str(x.fact)], f"measure {x.name}: merge_overlaps: {x.merge_overlaps}"
    if x.merge_overlaps == ENTITY:
        if fact.entity is None:
            raise ModelError(f"{what}: {fact.name} has no entity; name a dimension its rows have (merge_overlaps: machine)")
        return
    dim = model.dimensions.get(x.merge_overlaps)
    if dim is None:
        raise ModelError(f"{what}: unknown dimension; merge_overlaps is {ENTITY} or a dimension of the model")
    if dim.measure or dim.state or dim.take:
        raise ModelError(f"{what}: a dimension computed from a measure, a state or the entity's rows is not built as a key of merge_overlaps; name a column's dimension")
    if not model.reachable(fact, dim):
        raise ModelError(f"{what}: {fact.name} has no link to it")
    if model.many(fact, dim):
        raise ModelError(f"{what}: it has several values per row of {fact.name} (through a bridge); merge_overlaps takes a key with one")
