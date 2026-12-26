"""The CTEs of the facts' rows a statement's parts read: what each fact's CTE holds, gathered over the instances that read it (and over
the statements that share it, SharedRows), its copies under a shift and through a bridge, the outliers of the trims. Everything here is
written as trees (sqltree.py)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from sqlglot import exp

from .builder import _Builder
from .dates import _hull
from .model import Model
from .request import Query
from .resolve import Inst
from .savings import saves
from .statement_ctes import FactRows, SharedRows, _anchored_data_starts, _intervals
from .statement_types import Drill, Trims


def rows_read(model: Model, q: Query, b: _Builder, every: list[Inst], drill: Drill | None) -> dict[str, FactRows]:
    """What the CTE of each fact the instances read holds. A filter that one of a fact's instances ignores is left to the instances
    (`applied`, `applied_trees`, read where the fact's CTE is built)."""
    for i in every:
        f = b.fact(i)
        b.applied.setdefault(f.name, {d for d, _ in q.filters}).difference_update(i.ignore)
        # a filter on a dimension behind a bridge is applied to the rows met through it, by every instance that reads it
        b.applied[f.name].difference_update(d for d, _ in q.filters if model.many(f, model.dimensions[d]))
        if b.state(i) or b.on(i) == "ended":                 # a dimension of a state is read on the days read, as in a breakdown; at an end
            b.applied[f.name].difference_update(d for d, _ in q.filters if model.dimensions[d].state)
        b.applied_trees.setdefault(f.name, set(range(len(q.filter_trees)))).difference_update(b.trees_left(i))
        if b.on(i) == "ended" and (f.until or f.latest_end) and any(model.dimensions[d].state for d in b.dims(i)):     # ... at the moment the row ends
            b.ended.add(f.name)
    if not saves("filters_early"):         # each instance asks them of the rows it reads
        b.applied, b.applied_trees = {name: set() for name in b.applied}, {name: set() for name in b.applied_trees}
    reads: dict[str, FactRows] = {}
    for i in every:
        r = reads.setdefault(b.fact(i).name, FactRows([], [], [], [], [], [], [False]))
        r.dims.extend(d for d in b.dims(i) if d not in r.dims)
        r.cols.extend(c for c in b.used_columns(i) if c not in r.cols)
        r.ranks |= {c: b.version_ranks[c] for c in r.cols if c in b.version_ranks}
        r.anchor.append(b.uses_anchor(i))
        r.dates.append(b.dates(i))
        r.times.append(b.times(i))
        r.starts.append(b.starts(i))
        r.held.append(b.held_from(i))         # the day the instance's rows must hold on or after
        r.states.append(b.state(i))
        r.undated[0] = r.undated[0] or b.undated(i)     # rows without a date some instance counts
    if drill is not None and drill.fact in reads:          # the dimensions the rows behind a cell show, in their fact's rows
        reads[drill.fact].dims.extend(d for d in drill.columns if d not in reads[drill.fact].dims)
    return reads


def shared_rows(shared: SharedRows, reads: dict[str, FactRows]) -> tuple[dict[str, FactRows], SharedRows]:
    """The rows of the facts read here and by the other statements of the answer, written alike (SharedRows), and what this statement's
    inner statements share with it."""
    if shared.answer:      # for each fact any of them reads
        reads = {**{f: fr.copy().add(reads[f]) if f in reads else fr.copy() for f, fr in shared.given.items()},
                 **{f: fr for f, fr in reads.items() if f not in shared.given}}
        inner = replace(shared, answer=False)
    else:
        reads = {f: given.copy().add(fr) if (given := shared.given.get(f)) else fr for f, fr in reads.items()}
        inner = shared
    for name, fr in reads.items():
        shared.seen[name] = shared.seen[name].add(fr) if name in shared.seen else fr.copy()
    return reads, inner


def fact_ctes(model: Model, b: _Builder, insts: dict[Inst, str], live: list[Inst], every: list[Inst], reads: dict[str, FactRows],
              orphan_reads: Mapping[str, Sequence[str]] | None = None) -> list[exp.CTE]:
    """The CTEs of the facts' rows: each fact's, its readings as intervals, the states read from rollups, the first days of its data, a copy per shift, the rows met
    through bridges."""
    ctes = [*b.dormant_ctes(reads)]
    for fr in reads.values():          # ranks another statement of the answer reads in the rows written here
        b.version_ranks |= fr.ranks
    ctes += [b.fact_cte(model.facts[n], fr.dims, fr.cols, any(fr.anchor), _hull(fr.dates), _hull([(x, None) for x in fr.held])[0], any(fr.states),
                        any(fr.undated), orphan_reads=(orphan_reads or {}).get(n, ()), times=_hull(fr.times), starts=fr.started(), pieces=fr.dates) for n, fr in reads.items()]
    ctes += _intervals(b, every, reads)
    ctes += b.rolled_states_t(live, ctes)
    ctes += _anchored_data_starts(b, insts, ctes)
    shifted: dict[str, Inst] = {}                          # one copy of a fact per shift, its dates moved
    for i in every:
        if i.shift and not b.state(i):          # a state reads the days a shift reads itself
            shifted.setdefault(b.origin(i), i)
    own_cohort = {b.origin(i) for i in every if b.moves_cohort(i)}       # the rows' own cohorts: a shift moves their dates only
    ctes += [b.shifted_cte(i, reads[b.fact(i).name].dims, reads[b.fact(i).name].cols, b.origin(i) in own_cohort) for i in shifted.values()]
    for i in every:
        b.source(i)
    return [*ctes, *b.bridged_t()]


def outlier_ctes(b: _Builder, trims: Trims) -> list[exp.CTE]:
    """The scores and the outliers of each trim, but a windowed ranking's: it reads the answer's rows, and its outliers come after them. A
    threshold pooled with the other side's scores comes after both sides' scores."""
    ctes: list[exp.CTE] = []
    scored: set[str] = set()
    waiting: list[tuple[str | None, list[exp.CTE]]] = []      # outliers whose threshold pools the other side's scores, not written yet
    for trim, name in trims.names.items():
        if trim[1].window:
            continue
        other = trims.partner(trim)
        scores, *out = b.outliers_t(name, trim[0], trims.ranks[trim], other)
        ctes.append(scores)
        scored.add(name)
        if trim not in trims.scored:
            waiting.append((other, out))
        ctes += [c for o, cs in waiting if o is None or o in scored for c in cs]
        waiting = [(o, cs) for o, cs in waiting if not (o is None or o in scored)]
    return ctes + [c for _, cs in waiting for c in cs]
