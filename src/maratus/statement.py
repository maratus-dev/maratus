"""The statement of a request assembled from the builder's pieces: parts, the answer's rows, totals, calculations."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .builder import ADDITIVE_EMPTY, _Builder
from .builder.grains import nest_missing
from .builder.noise_kinds import Told
from .builder.refitted import RowsAgain
from .builder.sketches import whole_counts
from .calc_words import _calc
from .calcs import _lived, _no_day_before, _numbers, _payback_having, _projected_facts, _reach, mixed, whole_rows
from .calcs_forecast import chosen_sql_t, flag_sql_t
from .calcs_shrunk import Shrunk
from .calcs_smooth import Run, recursive
from .calcs_streak import mark_reads
from .dialect import DuckDB
from .errors import Conflict
from .filter_dates import twice_cut_notes
from .filter_disjoint import disjoint_notes
from .filtered_totals import filtered_total_notes, own_total_notes
from .formula import parse_reference
from .hierarchy_checks import counted_under
from .known import known_tables
from .model import COHORT, PERIOD, Model
from .noise_small import Small
from .notes import Note
from .orphans import LIFTED, Hoisted, fact_orphan_hops, filters_read
from .others import kept_groups, merged_groups, others_note, tied_at_cut
from .projected_totals import columns_t as summed_columns
from .request import ESTIMATE, FEW, FORECAST, OTHER, WHOLE, Query, RollupUse, is_flag
from .resolve import Inst, Resolver, _Ctx, _plain, _show, cohorts_inside
from .rounding import as_shown
from .shown import one_row, refuse_levels, shown_keys
from .statement_ctes import SharedRows
from .statement_empty import nothing_by, unbounded
from .statement_facts import fact_ctes, outlier_ctes, rows_read, shared_rows
from .statement_head import check_periods, rank_refused, trims_of
from .statement_inner import _small, counts_instants
from .statement_noise import noise_columns
from .statement_notes import _after_as_of_notes, _no_link, _size_notes, _state_notes, _young_cohorts, partly_like_notes
from .statement_parts import Parts, scans
from .statement_rows import Rows, row_keys
from .statement_tail import rows_again, shaped, windows_over_rows
from .statement_total_rows import stored_total_notes
from .statement_types import Drill
from .statement_versions import version_notes
from .statement_warned import count_warnings, limit_tied
from .survival import Chains, blank_estimates, projection
from .totals import NotOneScan, _marks, _merges, _one_scan, _order, mark_t
from .weights import allocated_notes, check_allocated, whole_notes
from .young_notes import left_out


def lifts_period(b: _Builder, insts: Collection[Inst], ctx: _Ctx | None = None) -> bool:
    """Whether the rows are those of the request without `period`: every measure of the answer lifts `period` (@ignore(period)),
    and no key of `by` is told from a date, whose values `period` chooses (SEMANTICS section 5). Of an inner answer (`ctx`) also
    where the nested measure itself lifts it, whatever the keys: its groups are those of the whole history, months too."""
    return b.q.period is not None and bool(insts) and all(PERIOD in i.ignore for i in insts) and (
        ctx is not None and PERIOD in ctx.ignore or all(k.kind in ("dimension", "entity") for k in b.by))


def _statement(model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, whole: str = "", ctx: _Ctx | None = None,
               info: dict[str, Any] | None = None, built: dict[str, dt.date | None] | None = None,
               used: list[RollupUse] | None = None, pay: str = "DOUBLE", one_scan: bool = False, drill: Drill | None = None,
               scaled: bool = False, keyed: bool = False, told: list[Told] | None = None,
               shared: SharedRows | None = None, hoisted: Hoisted | None = None,
               key_checks: Mapping[str, int] | None = None, tally: Hoisted | None = None) -> tuple[exp.Expr, list[Note], bool]:
    """The statement (a tree of DuckDB's SQL), its notes, and whether it is known to have no rows; `whole` names the total rows
    it is for (no rows to go along; `pay`: the type payback has in the rows of the breakdown); `built`: the rollups that may be read, with the day each was built as of (`used`
    gets which were read for which measure, and why the others were not). An inner
    statement (`info` given, a dict to fill: "empty", each measure's value over no rows) resolves its measures in
    `ctx`, has no ORDER BY and reads no rollup. `one_scan`: the total rows of the request (its subtotals and totals) come
    from the same scan, GROUP BY GROUPING SETS, with their flags; NotOneScan when they cannot. `drill`: the rows behind a
    cell instead of the answer (drill.py). `scaled`: an inner statement whose values a sample scales as an answer's
    (samples.scaled_inside). `keyed`: an inner statement read by the keys of the answer's rows (of another anchor): when no
    measure makes rows, a key a value by every key has is a row too (statement_ctes._every_key). `told`: with
    `q.influence`, what the influence statement of the first measure found (statement_noise.py). `shared`: the inner
    statement of min_group, the fact rows it shares with the answer's statement (statement_ctes.SharedRows). `hoisted`:
    filled with the statement's CTEs and the rest apart, and the parts' counts of rows whose key finds no row of a joined
    table (orphans.py). `tally`: gets the rows its averages have a value in, where total rows are written beside it (`lifted` takes its CTEs)."""
    if q.known_as_of is not None:      # a statement compiled on its own (rows behind a cell, an influence): its facts' rows known then
        tables, q, built = known_tables(model, q.known_as_of, tables, dialect, q.snapshot), replace(q, known_as_of=None), {}
    r = Resolver(model, q.guards, q.period, q.reads())
    hidden_having = [m for m, _ in q.having if m not in q.measures]      # `having` on a measure the answer does not show
    exprs = [(name, r.ref(name, ctx)) for name in [*q.measures, *hidden_having]]
    b = _Builder(model, q, tables, dialect, None if info is not None else built, key_checks)
    b.drilling = drill is not None
    b.first = q.sampling.ctes if info is None else ()
    scaling = info is None or scaled       # a sample's values scaled back (or emptied): in the answer's own statement
    if scaling:                            # a guard reads the sample as it is
        exprs = [(n, b.guards_on_sample(e, r.insts, r.alias)) for n, e in exprs]
        exprs = b.strata(exprs, r.insts) if drill is None else exprs
        whole_counts(model, r.insts)
    _payback_having(q, dict(exprs), b)
    nothing: dict[str, exp.Expr] = {}
    if info is not None:               # a sum or a count over no rows is 0, anything else empty: the formula over those
        nothing = {a: t.lit(0) if (i.per[1] if i.per else model.measures[i.measure].agg) in ADDITIVE_EMPTY else t.cast(t.lit(None), "DOUBLE")
                   for i, a in r.insts.items()}
        info["dated"] = not any(b.nest(i) or b.undated(i) for i in r.insts)       # no row without a date is counted: a key by month has a value
        info["empty"] = {n: e.transform(lambda node: nothing[node.name].copy() if isinstance(node, exp.Column) and node.name in nothing else node) for n, e in exprs}
    b.notes.extend(r.notes)
    merge = q.other is not None or _merges(model, q)
    b.merged = merge or q.merging is not None
    b.lifted = (info is not None or not b.merged) and lifts_period(b, r.insts, ctx)     # an inner answer's groups: merged ones too
    if shared is None and merge and q.other is None and drill is None and dialect.shared_rows:
        # the answer's statement and its inner statements read one CTE of each fact's rows (SharedRows): compiled once to
        # gather what they all read, then again with it
        probe = SharedRows(answer=True)
        _statement(model, q, tables, dialect, whole, ctx, None if info is None else {}, built, [], pay, one_scan, drill, scaled, keyed, None, probe, key_checks=key_checks)
        return _statement(model, q, tables, dialect, whole, ctx, info, built, used, pay, one_scan, drill, scaled, keyed, told, SharedRows(given=probe.seen, answer=True),
                          hoisted, key_checks=key_checks, tally=tally)
    small = merged_groups(model, q) if merge else None
    b.emptied = frozenset(q.by[j] for j in small.emptied) if small else frozenset()
    if small and q.other is None and q.kept is not None:
        b.notes.append(others_note(q, q.kept, any(_calc(n) for _, e in exprs for n in e.walk())))
    elif small and q.other is None and not q.of_shown:
        kept = [q.by[j] for j in range(len(q.by)) if j not in small.emptied]
        b.notes.append(Note("MIN_GROUP_MERGED", f"rows where {model.min_group} does not hold are merged into one row, {OTHER}"
                            + (f", one per value of {', '.join(kept)}" if kept else "") + """ (the model's minimum group; "min_group": false shows them)"""))

    life = [d for d in q.by if d in model.steps]
    # (not of a nested measure per a cohort key: its steps count the cohorts that have lived them, as a cohort key's rows)
    if (life and not whole and not q.period and not q.cohort and not any(d.startswith(COHORT) for d in q.by) and not q.cells
            and not (r.insts and all(cohorts_inside(model, i.measure) for i in r.insts))):
        b.notes.append(unbounded(life[0], b.as_of))
    unstepped = [i for i in r.insts if life and not b.nest(i) and i.life and i.life.hours is not None and b.life_keys(i) and b.off_the_day(i)
                 and b.role(i) == "entity" and not model.is_anchor_fact(b.fact(i))]
    if unstepped:
        b.notes.append(Note("DATED_BEFORE_ANCHOR", f"{', '.join(dict.fromkeys(i.measure for i in unstepped))}: the window is one of hours, by the time of a row, and "
                            f"{life[0]} a step of dates: there may be rows dated before their {model.entity.key if model.entity else 'entity'}'s anchor, which lie in "
                            f"no step and are left out, so the steps may add up to less than the same window without {life[0]}"))

    check_periods(b, q, r)
    noisy = q.intervals is not None and (info is None or told is not None)     # intervals from the entities' own totals (builder/noise.py), the
    b.counting = q.marked or (hoisted is not None and q.intervals is not None and q.bootstrap is None and q.sample is None)
    b.guests = b.named_guests(list(r.insts)) if noisy else frozenset()
    b.gaps_told = hoisted is not None and b.d.counts_orphans and q.sample is None and model.trial is None and not q.influence
    b.scaling, b.grouped = scaling, info is not None                          # sample's in them; an inner statement's: asked for its units
    squares = b.squares(exprs, r.insts) if info is None and not noisy else {}    # a sampled answer: the measures with an interval
    moments = b.moments(squares)                           # ... and the moments of each cell's entities (is_few_sampled)
    for sq in [*squares.values(), *(i for ms in moments.values() for i in ms)]:
        r.alias(sq)
    sketched = b.sketch_ranges(exprs, r.insts) if info is None and drill is None else {}    # `approximate`: what may move each measure
    for end in b.ends(sketched):
        r.alias(end)
    insts = dict(r.insts)                                  # instance -> output column
    # without a link to a dimension it reads: empty, with a note; a base measure of another anchor too (its inner
    # statement would have no rows, and a count read 0 there)
    off = {i: miss for i in insts if (not b.nest(i) or (i.anchor is not None and not model.measures[i.measure].nested)) and (miss := b.missing(i))[1]}
    off |= {i: miss for i in insts if i not in off and b.nest(i) and (miss := nest_missing(b, i))[1]}      # by the days of facts of whole months
    # a sample cannot estimate it: empty (the note: compiler); an inner statement's values are the sample's, as they are
    unknowable = [i for i in insts if i not in off and scaling and b.unknowable(i)]
    off.update({i: ("", []) for i in unknowable})                  # no NO_LINK note for them: the fact is not named
    for i in unknowable:       # its rows on the sample are rows of the answer, its value empty there: a raw copy makes them
        if b.makes_rows(i) and (s := replace(i, raw=True)) not in insts:
            insts[s] = r.alias(s)
    nests = [i for i in insts if b.nest(i) and i not in off]    # nested over a formula, of another anchor: each an inner statement
    live = [i for i in insts if i not in off and not b.nest(i)]
    for i, (fact, dims) in off.items():
        if why := b.lifeless(i):
            raise Conflict(f"{_show(i)}: {why}")
        if i not in unknowable:
            b.notes.append(_no_link(b, i, fact, dims))
        # its rows as without the sample: refused as there (a nested measure without a fact of its own: by its inner statement)
        elif model.measures[i.measure].fact is not None and (why := b.life_refused(i) or b.lifecycle_refused(i) or b.keys_refused(i) or b.parallel_refused(i) or rank_refused(b, i)):
            raise Conflict(f"{_show(i)}: {why}")
    for i in nests:            # of another anchor: its inner statement has the keys it keeps alone, and `parallel` reads those of the request
        if model.measures[i.measure].fact is not None and (why := b.parallel_refused(i)):
            raise Conflict(f"{_show(i)}: {why}")
    makers = [*live, *nests, *(replace(i, raw=True) for i in unknowable)]
    if q.by and not makers and info is None and not whole and (none := nothing_by(model, q.by, list(off))) is not None:
        b.notes.append(none)
    stand_in = bool(q.by and makers and not any(b.makes_rows(i) for i in makers))
    asked = set(insts)
    if stand_in:
        # every measure is counted outside the breakdown or the filters: the rows are those of the same measures without that
        # (without a window by a step of life or of the clock too: by those it is not counted, keys_refused)
        windows = not b.merged and not any(k.kind in ("life", "clock") for k in b.by)
        plain: dict[Inst, Inst] = {}           # the instance whose rows they are -> the first of those asked it stands for
        for i in makers:
            plain.setdefault(_plain(i, windows, lifted=b.lifted), i)
        for s, i in plain.items():
            if s not in insts:
                if why := b.rows_refused(s, i):
                    raise Conflict(f"{_show(i)}: {why}")
                insts[s] = f"r{len(insts)}"
                if b.nest(s):
                    nests.append(s)
                elif not b.missing(s)[1]:
                    live.append(s)
        if not any(b.makes_rows(i) for i in [*live, *nests]):
            life = [k.name for k in b.by if k.kind == "life"]
            b.notes.append(Note("NO_ROWS", f"no rows: the steps of life ({', '.join(life)}) come from measures of other facts than the entity's own"
                                       if life and all(model.is_anchor_fact(b.fact(i)) for i in live) else
                                       f"no rows: the measures without @total and @ignore have no link to {', '.join(q.by)}"))

    for i in live:
        if why := b.lifeless(i) or b.life_refused(i) or b.lifecycle_refused(i) or b.parallel_refused(i):
            raise Conflict(f"{_show(i)}: {why}")
        b.young(i)
        b.left_out_note(i)
        b.ranked_note(i)
        b.peers_note(i)
        b.read_through(i)
        f = b.fact(i)
        for x in b.bridged_keys(i):
            if x not in (i.per[2] if i.per else ()) and x in q.by and not model.weighted_bridges(f, [x]):
                gate = model.gate(f, model.dimensions[x].table)
                if gate is not None and gate.to in model.hierarchies:
                    b.notes.extend(counted_under(b, i, gate.to))
                    continue
                b.notes.append(Note("MANY_VALUES", f"{x}: reached through the bridge {gate.to if gate else '?'}, a row with several values of it is counted in "
                                    f"each of their rows, once: the rows add up to more than the total, which counts it once"))
    # a filter that lets `dormant` through needs the period key and the lifecycle key in by (dormant.py)
    problem = b.dormant_check(whole, [b.fact(i) for i in live if b.fact(i).entity]) if info is None else None
    if problem:
        raise Conflict(problem)
    if info is None and not whole:
        b.dormant_open(live)
    trims = trims_of(b, model, live)
    b.unranked(live)
    if b.built:            # additive measures from rollups; a ranking instance reads the rows its outliers are found in
        b.route([i for i in live if i not in trims.ranks.values()], tuple(i for i in dict.fromkeys(trims.ranks.values()) if i in live))
    every = [i for i in [*live, *trims.ranks.values()] if i not in b.rolled]
    reads, inner_shared = rows_read(model, q, b, every, drill), None
    check_allocated(b, q, [*live, *nests], drill is not None)      # after `applied` (rows_read): the check, the notes and the parts read the same filters
    b.notes.extend(allocated_notes(b, live))
    b.notes.extend(whole_notes(b, live))
    if shared is not None:     # the rows of a fact read here and by the other statements of the answer, written alike
        reads, inner_shared = shared_rows(shared, reads)
    orphan_reads: dict[str, list[str]] = {}
    for i in [*live, *dict.fromkeys(trims.ranks.values())]:
        fname = b.fact(i).name
        dims = orphan_reads.setdefault(fname, [])
        dims.extend(d for d in b.dims(i) if d not in dims)
    b.fact_orphans = {fname: fact_orphan_hops(model, model.facts[fname], dims) for fname, dims in orphan_reads.items()}
    for rollup in dict.fromkeys(b.rolled.values()):      # the rows after a stale rollup's day keep the keys its orphan joins join on
        if rollup.name in b.tails:
            b.tails[rollup.name] = b.tails[rollup.name] | b.orphan_plan(rollup)[0]
    ctes = [*fact_ctes(model, b, insts, live, every, reads, orphan_reads), *outlier_ctes(b, trims)]
    if shared is not None and shared.answer:
        shared.written.update(ctes)
    if small and q.of_shown and (q.other is None or not dialect.outer_small):
        ctes.append(shown_keys(q, small.told_by))
    elif small and q.of_shown:
        pass                                               # an inner statement reads the answer's
    elif small and q.kept is not None and (q.other is None or not dialect.outer_small):
        ctes += kept_groups(model, q.kept, small.told, tables, dialect, built, used if q.other is None else None, inner_shared if q.other is None else None)
    elif merge and q.other is None:
        ctes.append(_small(model, q, tables, dialect, built, used, inner_shared))
    elif small and not dialect.outer_small:      # an inner statement reads the answer's, or writes it again: the answer's request, keys and fill
        ctes.append(_small(model, replace(q, by=q.by[:small.told_by], per=(), other=None, fill=q.other is not None and q.other[2]), tables, dialect))

    groups, windowed = scans(b, q, model, live, whole, squares)
    if drill is not None:                                  # the rows behind one cell, before any part aggregates them
        return drill.rows(b, groups, trims, ctes), list(dict.fromkeys(b.notes)), False
    if one_scan and (len(groups) != 1 or windowed or nests or off or merge or q.having or q.limit or squares or noisy or any(_calc(n) for _, e in exprs for n in e.walk())
                     or not all(x.trim is None and x.rows_of_answer and x.per is None and x.funnel is None for x in groups)
                     or not _one_scan(b, [i for members in groups.values() for i in members])):
        raise NotOneScan
    if small and q.of_shown:
        refuse_levels(b, [i for i in live if i in asked], small.emptied)
    _state_notes(b, live, whole)
    _size_notes(b, live)
    version_notes(b, live, bool(merge), whole)
    stored_total_notes(b, live, whole)
    disjoint_notes(b, [*live, *nests])
    filters_read(b, live)
    twice_cut_notes(b, live)
    if ctx is None or ctx.split is None:         # the whole of a split is cut by the filters as its parts are, on purpose
        filtered_total_notes(b, exprs, r.insts)
    if not whole and info is None:
        own_total_notes(b, r.shares)
    said = _after_as_of_notes(b, live, nests, asked)
    b.known_notes(live)
    if any(k.kind == "clock" for k in b.by):
        b.instants = [i for i in insts if counts_instants(model, q, tables, dialect, b, i)]
    if not whole and info is None:
        b.clock_notes([*live, *nests])
        partly_like_notes(b, [*live, *nests])
    if q.mature:
        _young_cohorts(b, live)
    if not whole and info is None:     # the rows of the breakdown say it: not the total rows, which add them up, nor an inner statement
        partly = b.partly_lived([*live, *nests])
    mixes = {}
    for name, e in exprs:              # a measure over instances with different life windows (a formula, a share): its sides count different cohorts
        mixes[name] = mixed(b, name, [i for i in insts if any(c.name == insts[i] for c in e.find_all(exp.Column))])
    if not whole and info is None:
        left_out(b, exprs, {i: a for i, a in insts.items() if i in asked}, partly, said, mixes)
    parts = Parts(model, q, tables, dialect, b, insts, ctes, trims, small, noisy, one_scan, inner_shared, hoisted, hoisted if hoisted is not None else tally)
    for scan, members in groups.items():
        parts.scan(scan, members)
    if q.frame is not None:    # the groups of a nested measure: a windowed measure makes rows, those of each answer row's window
        parts.windows(windowed)
        windowed = []
    elif q.by:                 # one that makes rows is written before them, for each period its windows can end in
        parts.windows([m for m in windowed if b.makes_rows(m[0])], ending=True)
        windowed = [m for m in windowed if not b.makes_rows(m[0])]
    framed = parts.nested(r, live, nests)
    if q.of_shown and q.other is None:
        one_row(parts)
    count_warnings(parts)
    tied_at_cut(parts)
    rows = Rows(parts, list(off), set(nests), scaling, row_keys(parts))
    rows.build()
    project = projection(b, q, [e for _, e in exprs], merge, whole)   # rows for the cells of the triangle not lived, projected(x) estimates
    rows.fill(project)
    rows.look_up(windowed, framed, keyed and stand_in)
    rows.leave_gaps()
    rows.leave_out(nothing, info is not None)
    final, by_keys = rows.final, [f"k{j}" for j in range(len(q.by))]

    def flag_kept(node: exp.Expr) -> exp.Expr | None:
        """complete(x) as it is: it reads which instances x names (the life windows), not their values, which the steps
        below may make empty (a cohort too young: its value is NULL, and complete(NULL) would name none: TRUE)."""
        return node.copy() if (c := _calc(node)) is not None and c.kind == "complete" else None   # a new node: its arguments are not visited
    mark_reads(exprs, insts)
    exprs = [(n, e.transform(lambda node: flag_kept(node) or _numbers(node))) for n, e in exprs]
    # after: their dates are not numbers. In place: the trees are this statement's own by now
    exprs = [(n, e.transform(lambda node: flag_kept(node) or _no_day_before(node, b, insts), copy=False)) for n, e in exprs]
    exprs = [(n, e.transform(lambda node: flag_kept(node) or _reach(node, b, insts), copy=False)) for n, e in exprs]
    exprs = [(n, e.transform(lambda node: flag_kept(node) or _lived(node, b, insts), copy=False)) for n, e in exprs]
    est = b.estimate_row_t(facts=_projected_facts(b, [e for _, e in exprs], insts)) if project else None
    if est is not None:                # a cell not lived has no value of any measure: only projected(x) estimates it
        exprs = [(n, blank_estimates(e, est, set(insts.values()))) for n, e in exprs]
    whole_row = whole_rows(b, [e for n, e in exprs if n in q.measures], insts) if q.whole and info is None else None   # a series' rows
    calcs = any(_calc(node) for _, e in exprs for node in e.walk())
    ahead = [c.forecast.ahead for _, e in exprs for node in e.walk() if (c := _calc(node)) is not None and c.forecast is not None]
    zones: list[exp.Expr] = []  # where each forecast is an estimate: the column is_forecast
    shrunks: list[Shrunk] = []         # shrunk(x, n) of the formulas: one that is a measure has a credible interval (`intervals`)
    hidden: list[exp.Expr] = []             # payback's running sums and targets over the rows (the bootstrap computes them per replicate)
    chains = Chains(est, b.d)          # survival, projected: CTEs over the answer's rows (the bootstrap computes survival per replicate)
    owner: dict[str, Run | exp.Expr] = {}   # a measure's forecast whose factors or method are chosen (`auto`): them in columns of their own
    refit: RowsAgain | None = None     # ... and what it needs to compute the others again
    if calcs:              # running, first, rank, previous, next, payback: windows over the rows of the answer
        if noisy:
            refit = rows_again(b, exprs, by_keys, merge, whole, pay, rows.have(), insts, est)
        exprs, final = windows_over_rows(b, exprs, by_keys, merge, whole, pay, ctes, final, rows.have(), insts, chains, zones, shrunks, hidden, owner)
    # is_few_sampled judges the measures with an interval that have values (one with no link is empty in every row)
    few = b.few_t({n: sq for n, sq in squares.items() if sq not in off}, {n: ms for n, ms in moments.items() if ms[0] not in off}, insts) if info is None else None
    over_rows = calcs or bool(few and few[1]) or (noisy and q.sample is not None)   # windows over the answer's rows (is_few_sampled): `having` after them
    shown = [(n, e) for n, e in exprs if n in q.measures or (q.having and over_rows)]   # a measure only `having` reads is left out
    def as_sql(n: str, e: exp.Expr) -> exp.Expr:         # a flag is a boolean everywhere (ClickHouse's comparison is a number, 0 or 1)
        ref = parse_reference(n, frozenset(model.measures))
        return t.cast(e, "BOOLEAN") if ref and is_flag(model, ref.name) else e
    ranges = (b.sketch_columns_t(dict(exprs), sketched, insts, as_sql) if sketched else
              b.intervals_t(dict(exprs), squares, insts, as_sql) if info is None and not noisy else [])
    marks: list[tuple[Small, exp.Expr]] = []       # `intervals`: the rows of few entities, for the statement `run` sends
    marked: tuple[exp.Join, ...] = ()              # ...: what those marks read beside the rest
    joins: list[exp.Join] = []                     # ...: the moments (the replicates) joined to the answer's rows by their keys
    if noisy:
        noise = noise_columns(b, model, q, dict(exprs), insts, parts.read, parts.rowed, merge, final, as_sql, told, shrunks, hidden, chains, refit, hoisted is not None)
        ranges, joins, marks, marked = [*noise.columns], noise.joins, noise.small, noise.beside
        ctes += noise.ctes
        if noise.few is not None:        # a sampled answer's flag, judged by the delta method's units
            few = (noise.few, True)
        if noise.select is not None:     # an influence statement (difference_noise.py): its rows in place of the answer's
            return t.with_(noise.select, *b.mark_ctes_t(), *b.lookup_ctes_t(), *ctes), list(dict.fromkeys(b.notes)), bool(q.by) and not rows.has_rows
    if info is None and not q.exact:       # a measure's `round`: the value shown, sorted, cut and asked in `having`, and its interval's ends
        exprs, shown, ranges = as_shown(model, exprs, shown, ranges)
    flags: list[exp.Expr] = []             # the flags of a row, after the measures and their intervals
    if few:      # is_few_sampled judges the measures with an interval that have values (one with no link is empty in every row)
        flags += [t.alias(few[0], FEW), *b.fraction_columns_t()]
    if info is None:
        flags += chosen_sql_t(model, q, owner, b.d)
        if ahead:
            flags.append(t.alias(flag_sql_t(zones), FORECAST))
    if merge:
        ko = t.column("ko")
        flags.append(t.alias(ko, "__ko") if q.other is not None else t.alias(t.cast(t.compare(ko, "=", t.lit(1)), "BOOLEAN"), OTHER))
    if est is not None:
        flags.append(t.alias(t.cast(est, "BOOLEAN"), ESTIMATE))
    if whole_row is not None:
        flags.append(t.alias(t.cast(t.paren(whole_row), "BOOLEAN"), WHOLE))
    out = [*(t.alias(t.column(k), n) for k, n in zip(by_keys, q.by)), *(t.alias(as_sql(n, e), n) for n, e in shown), *ranges, *flags,
           *(t.alias(t.column(c), c) for c in rows.added),
           *(t.alias(mark_t(js), f) for f, js in (_marks(q) if one_scan else [])),
           *(summed_columns(q, chains, est) if est is not None and calcs and (q.totals or q.subtotals or q.sets) and info is None else [])]   # the total rows sum them
    order = [] if info is not None else _order(q, merge)
    withs = [*b.mark_ctes_t(), *b.lookup_ctes_t(), *ctes]
    if shared is not None and not shared.answer:     # its first CTEs, if the answer's statement wrote them alike, are read there (a CTE reads only those before it)
        withs = withs[next((n for n, c in enumerate(withs) if c not in shared.written), len(withs)):]
    folded = recursive(withs) and not b.d.folds      # a smoothing run as a recursive CTE (calcs_smooth.py)
    main = t.select(out, t.table(final), joins=joins)

    def shape(tree: exp.Select, beside: Sequence[str] = ()) -> exp.Select:
        return shaped(model, b, q, tree, info, exprs, by_keys, zones, over_rows, hidden_having, ahead, merge, est is not None, whole_row is not None, order, beside)
    if hoisted is not None and hoisted.unknown:
        missing = set(hoisted.unknown)
        hoisted.counts[:] = [c for c in hoisted.counts if (c.fact, c.hop) not in missing]
    if hoisted is not None and (hoisted.counts or hoisted.empties or hoisted.warned or marks):   # the CTEs apart from the rest, for the statement `run` sends (orphans.py)
        beside = main.copy()
        beside.set("expressions", [*beside.expressions, *(t.alias(x, s.column) for s, x in marks)])
        beside.set("joins", [*(beside.args.get("joins") or []), *marked])
        hoisted.withs, hoisted.recursive, hoisted.main, hoisted.small = withs, folded, shape(beside, [s.column for s, _ in marks]), [s for s, _ in marks]
    if tally is not None and hoisted is None and q.limit and order:
        uncut = shape(main.copy())
        limit_tied(parts, uncut, order, bool(merge))
    if withs:
        t.with_(main, *withs, recursive=folded)
        if tally is not None and not tally.aside:
            main.args["with_"].meta[LIFTED] = True
    if used is not None:
        used.extend(replace(u, rows=whole) for u in b.used)
    return shape(main), list(dict.fromkeys(b.notes)), bool(q.by) and not rows.has_rows
