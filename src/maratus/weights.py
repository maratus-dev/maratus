"""Weighted bridges (`bridge: {column: product_id, weight: share}`, docs/design/joins.md, decision 3): the rules a
request over one keeps, its notes (`ALLOCATED`, `WHOLE_ROWS`), and what is refused with the reason."""
from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from .errors import Conflict
from .formula import dimensions_of
from .model import ENTITY, Fact, quantile_of
from .notes import Note
from .resolve import Inst, _show

if TYPE_CHECKING:
    from .builder import _Builder
    from .request import Query

Mode = Literal["weighted", "whole", "refused"]
ALLOCATED_AGGS = ("sum", "count")     # the aggregates a weight has a meaning for: the members add up to the total
WHOLE_AGGS = ("count_distinct", "median", "min", "max")     # ... answered whole when the weighted dimension is only filtered
REFUSED_AGGS = ("avg", "stddev")      # ... refused with the formula of a sum and a count to write instead
LIKE = "count_distinct, median, min, max, avg, stddev, quantile"       # ... the others, refused
ADVICE = "write it as a formula of a sum and a count, which are both weighted"


def _parts(b: _Builder, i: Inst) -> tuple[list[Fact], list[str], list[str]]:
    """(facts, key dimensions, all dimensions read) of the instance for the weighted bridge rules: of a nested measure
    over a formula, the facts of its bases and the request's keys and conditions (its own fact is None)."""
    x = b.m.measures[i.measure]
    if x.fact is not None:
        values = b.bridged_values(i)        # the values a distinct count counts: no share of a row changes which there are
        read = {d for d, _ in b.filters(i)} | {d for _, c in b.filter_trees(i) for d in c.dims()} | {*dimensions_of(x.where), *b.bridged_keys(i)}
        read |= {d for name in i.filters for d in b.m.modifiers[name].dims}
        return [b.fact(i)], list(b.bridged_keys(i)), [d for d in b.dims(i) if d not in values or d in read]
    facts = list(b.facts_of(i))
    keys = [b.by[j].name for j in b.kept(i) if b.by[j].kind == "dimension"]
    if i.per and i.per[2] != ENTITY:
        keys.append(i.per[2])
    reads = [d for d, _ in b.filters(i)] + [d for _, w in b.filter_trees(i) for d in w.dims()]
    reads += [d for name in i.filters for d in b.m.modifiers[name].dims]
    if x.where:
        reads.extend(dimensions_of(x.where))
    dims = list(dict.fromkeys([*keys, *reads]))
    return facts, list(dict.fromkeys(keys)), dims


def _bridge_tables(b: _Builder, i: Inst) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(weighted bridges on the routes to the instance's keys, weighted bridges on the routes to any dimension it reads)."""
    facts, keys, dims = _parts(b, i)
    key_bridges = tuple(dict.fromkeys(t for f in facts if f is not None for t in b.m.weighted_bridges(f, keys)))
    all_bridges = tuple(dict.fromkeys(t for f in facts if f is not None for t in b.m.weighted_bridges(f, dims)))
    return key_bridges, all_bridges


def _agg_mode(agg: str, key: bool) -> Mode:
    """How one aggregate reads a weighted bridge: by its share (sum, count); whole when only filtered (count_distinct,
    median, quantile, min, max); refused (avg, stddev, or any aggregate when the weighted dimension is a key)."""
    if agg in ALLOCATED_AGGS:
        return "weighted"
    if key:
        return "refused"
    if agg in WHOLE_AGGS or quantile_of(agg) is not None:
        return "whole"
    return "refused"


def allocation(b: _Builder, i: Inst) -> Mode | None:
    """The one rule for a measure that reads a weighted bridge: `weighted`, `whole` or `refused`; None when it reads
    none. The check, the notes and the SQL all read this."""
    if not b.m.bridge_weights:
        return None
    x = b.m.measures[i.measure]
    key_bridges, all_bridges = _bridge_tables(b, i)
    if not all_bridges:
        return None
    if x.fact is None:             # a nested measure over a formula or another anchor: not built over a weighted bridge
        return "refused"
    key = bool(key_bridges)
    if i.per is not None:
        base = _agg_mode(str(x.agg), key)
        if base != "weighted":
            return base
        return "weighted" if i.per[1] in ALLOCATED_AGGS else "refused"
    return _agg_mode(str(x.agg), key)


def _weighted(b: _Builder, i: Inst) -> tuple[str, tuple[str, ...]]:
    facts, _, dims = _parts(b, i)
    bridges = tuple(dict.fromkeys(t for f in facts if f is not None for t in b.m.all_bridges(f, dims)))
    weighted = tuple(dict.fromkeys(t for f in facts if f is not None for t in b.m.weighted_bridges(f, dims)))
    return (weighted or bridges or ("?",))[0], bridges


def check_allocated(b: _Builder, q: Query, insts: list[Inst], drill: bool = False) -> None:
    """Refuse a measure over a weighted bridge that cannot be answered as weighted or whole, and the paths not built yet."""
    if not b.m.bridge_weights:
        return
    for i in insts:
        mode = allocation(b, i)
        if mode is None or mode == "whole":
            continue
        table, bridges = _weighted(b, i)
        x = b.m.measures[i.measure]
        if len(bridges) > 1:
            raise Conflict(f"{_show(i)}: reads the weighted bridge {table} together with another bridge ({', '.join(bridges)}): a "
                           f"request that splits rows by weight and by another bridge at once is not built yet; ask them in separate requests")
        if q.intervals is not None:
            raise Conflict(f"{_show(i)}: intervals over the weighted bridge {table} are not built yet: ask the measure without "
                           f"`intervals`, or the weights in a plain answer")
        if q.sample is not None:
            raise Conflict(f"{_show(i)}: a sample over the weighted bridge {table} is not built yet: ask the measure without `sample`")
        if drill:
            raise Conflict(f"{_show(i)}: the rows behind a cell over the weighted bridge {table} are not built yet: ask the answer, "
                           "or the request without the weighted dimension")
        if x.funnel:
            raise Conflict(f"{_show(i)}: a funnel over the weighted bridge {table} is refused: a step counts its key once, and a "
                           "weight has no meaning for a count of keys")
        if x.on is not None:
            raise Conflict(f"{_show(i)}: a measure of a fact of intervals over the weighted bridge {table} is not built yet: "
                           "weights are read on events, not on states")
        if b.nest(i):
            raise Conflict(f"{_show(i)}: a nested measure (or another anchor) over the weighted bridge {table} is not built yet")
        if i.window:
            raise Conflict(f"{_show(i)}: a window over dates over the weighted bridge {table} is not built yet")
        if i.trim:
            raise Conflict(f"{_show(i)}: a trim or a cap over the weighted bridge {table} is not built yet")
        if mode == "weighted":
            continue
        if i.per is not None and i.per[1] not in ALLOCATED_AGGS and str(x.agg) in ALLOCATED_AGGS:
            advice = f"; {ADVICE}" if i.per[1] in REFUSED_AGGS else ""
            raise Conflict(f"{_show(i)}: the nested aggregate {i.per[1]} over the weighted bridge {table} is refused: only "
                           f"{' and '.join(ALLOCATED_AGGS)} are allocated by a share, and a weight has no meaning for {i.per[1]}{advice}")
        agg = str(x.agg)
        if agg in REFUSED_AGGS:
            raise Conflict(f"{_show(i)}: {agg} over the weighted bridge {table} is refused: a weight has no meaning for {agg}; {ADVICE}")
        raise Conflict(f"{_show(i)}: {agg} over the weighted bridge {table} is refused: a weight has no meaning for {agg} "
                       f"(only {' and '.join(ALLOCATED_AGGS)} are multiplied by the share, so that the members add up to the total; "
                       f"{LIKE} and the like are refused)")


def allocated_notes(b: _Builder, insts: list[Inst]) -> list[Note]:
    """ALLOCATED, one per weighted bridge an answer uses for its weighted measures: what the weights did to their rows."""
    seen: dict[str, list[str]] = {}
    for i in insts:
        if allocation(b, i) != "weighted":
            continue
        f = b.fact(i)
        for d in _parts(b, i)[2]:
            for h in b.m.route(f, b.m.dimensions[d].table) or ():
                if h.to in b.m.bridge_weights:
                    ds = seen.setdefault(h.to, [])
                    if d not in ds:
                        ds.append(d)
    return [Note("ALLOCATED", f"{', '.join(ds)}: reached through the weighted bridge {table} (weight {b.m.bridge_weights[table]}), a row with "
                             f"several values of it is split among them by its share, not counted whole in each: the rows add up to the total, "
                             f"a total counts it once, a filter counts only the share of the values it keeps, and a row whose key has no row "
                             f"in {table} is counted whole (weight 1)")
            for table, ds in seen.items()]


def _filter_text(b: _Builder, i: Inst, table: str) -> str:
    """The conditions of the instance on the dimensions behind `table`, as a person reads them."""
    x, f = b.m.measures[i.measure], b.fact(i)

    def on(d: str) -> bool:
        return table in b.m.weighted_bridges(f, [d])

    out: list[str] = []
    for d, a in b.filters(i):
        if on(d):
            out.append(a.text(d))
    for _, w in b.filter_trees(i):
        if any(on(d) for d in w.dims()):
            out.append(f"where {w.text()}")
    for name in i.filters:
        mod = b.m.modifiers[name]
        parts = [a.text(d) for d, a in mod.filters if on(d)]
        if mod.where and any(on(d) for d in dimensions_of(mod.where)):
            parts.append(mod.where)
        if parts:
            out.append(f"@{name} ({' and '.join(parts)})")
    if x.where and any(on(d) for d in dimensions_of(x.where)):
        out.append(f"measure where {x.where}")
    return "; ".join(out) or f"on {', '.join(b.bridged_reads(i))}"


def whole_notes(b: _Builder, insts: list[Inst]) -> list[Note]:
    """WHOLE_ROWS, one per weighted bridge and filter: the measures that read each passing row once, with no weight."""
    seen: dict[tuple[str, str], list[str]] = {}
    for i in insts:
        if allocation(b, i) != "whole":
            continue
        _, all_bridges = _bridge_tables(b, i)
        for table in all_bridges:
            text = _filter_text(b, i, table)
            names = seen.setdefault((table, text), [])
            if (name := _show(i)) not in names:
                names.append(name)
    return [Note("WHOLE_ROWS", f"{', '.join(names)}: read whole under the weighted bridge {table} (weight {b.m.bridge_weights[table]}), "
                                f"because the filter {text} reads a dimension behind it and the measure is not broken down by it: each row with "
                                f"a member that passes is counted once, with no weight; the sums and counts over the same bridge still read "
                                f"its share, so a sum divided by such a count is a share over whole rows")
            for (table, text), names in seen.items()]
