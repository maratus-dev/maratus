"""Model + query -> one SQL statement.

How the statement is built:
  1. every requested measure is resolved down to base measures in a context (filters, life window, trim); the same base
     measure in the same context is computed once;
  2. each fact in use becomes one CTE: its rows joined to the entity and to the dimension tables (through as many tables as
     the model's joins go), cut by the query filters; a dimension behind a bridge (several rows per key) is joined only
     for the instances that read it, made distinct per row of the fact and value (bridged());
  3. base measures that share a fact and row conditions become one ungrouped projection; projections are stacked with
     UNION ALL and aggregated by ONE GROUP BY, so facts of different grain never multiply each other's rows;
  4. trimming is a CTE of outlier entities per group, excluded from the projections with NOT EXISTS;
  5. measures that do not make rows (@total, @ignore, a window) are parts joined on the keys they keep; a windowed part
     sums its rows up per day, then crosses them with the calendar keys of the answer and keeps the days of each window;
  6. derived measures are expressions over the aggregated columns in the last SELECT.

Where the code is (a module imports only the ones above it; the builder imports the statement where it builds an inner one):
  model/        the model: refs (the grammar of references and modifiers); the dataclasses by area (entities, facts,
                dimensions, measures, saved, stored, error; objects holds Model and re-exports them), keys (YAML sections,
                steps of life), tables (joins, routes, states, intervals), checks, parts (saved, rollups, funnels,
                controls), load (build() and load()) with load_tables, load_facts, load_dimensions, load_measures,
                load_modifiers (one section each)
  errors.py     the errors of a request, with stable codes, and the names an unknown word probably meant
  allowed.py    a filter of a request (filters, having, a dimension's where): its keys checked, Allowed, its SQL; _lit
  request.py    the request: keys checked and parsed into a Query (parse), and the parts of it, one module each:
                request_query.py (Query and the columns an answer adds), request_answer.py (Compiled, RollupUse), request_keys.py
                (Key of `by`), request_filters.py (parameters, axes, date parts, lifecycle), request_periods.py (`period`, `cohort`),
                request_intervals.py, request_model.py (the model as the request reads it), request_formulas.py (`formulas`, `having`)
  dates.py      calendar arithmetic in Python (periods, starts, dates moved by units)
  resolve.py    references resolved into base-measure instances (Inst) in a context (Resolver): resolve_inst.py (Inst, the context),
                and the Resolver's parts over resolve_state.py: resolve_modifiers.py (a modifier applied), resolve_compare.py
                (@share, @delta, @relative_change), resolve_base.py (a base measure in its context)
  builder/      _Builder, the SQL pieces of one statement: one mixin per topic over core.py (the attributes, what an
                instance keeps) and declared.py (the methods one topic calls on another):
                facts, conditions, cohorts, trims, states, windows, lookups (dimensions from measures), funnels,
                rollups, samples; sql.py the helpers
  sqltree.py    SQL built as a tree (docs/design/sql-tree.md); dialect_trees.py the pieces of SQL a dialect writes
  statement.py  _statement: the order the pieces of a statement are written in;
                statement_types.py Scan, Part, Lookup, Drill (the types its parts are made of), Drafted (a statement before finish)
                statement_head.py the period checks and the outlier trims with their notes, before any CTE
                statement_facts.py the CTEs of the facts' rows and of the outliers
                statement_parts.py the parts: projections scanned together, windows, nested measures, or lookups by key
                statement_rows.py the answer's rows (g), the keys filled, the lookups (h), the entities left out
                statement_tail.py the periods a fill adds, windows over the answer's rows, a part's value, the rows kept and ordered
                statement_notes.py the notes it adds (no link, a state read on one day or over every day, after as_of)
                statement_ctes.py the CTEs that stand apart (the entities left out, the readings of the interval facts)
                statement_inner.py its inner statements (the small groups of min_group, the groups of a nested measure)
  calcs.py      calculations over the answer's rows and dates read in formulas; calcs_windows.py the window functions (running,
                first, previous, next, rank, payback, average, forecast, ...), calcs_empty.py the rows emptied where nothing is known
  totals.py     the order of the totals and subtotal rows, groups sorted by their subtotals, limit with subtotals, when the
                total rows can come from one scan (GROUPING SETS), min_group
  per_value.py  the answer of each value of a parameter in `by`, stacked (request_over.py reads such a request)
  compiler.py   compile_query (totals and subtotals as statements stacked, or one scan by GROUPING SETS), values_sql, rollup_sql; the public names
  engine/       Engine, a model bound to its tables and a database, mixins by topic: core.py (state, one statement run), notes.py
                (an answer's notes), answers.py, differences.py (changes, difference, drivers, revision), tables.py (features, series,
                materialize), checks.py, about.py (catalog, schema, describe)
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from . import sqltree as t
from .allowed import Allowed
from .builder import _Builder, _is_calendar
from .builder.noise_kinds import Told
from .builder.sample_notes import sample_notes
from .builder.samples import _bases, sample_kind, single
from .builder.sketches import approximate_words, prepared_sketches, whole_counts
from .by_clocks import by_clocks_notes
from .calc_words import _calc
from .calcs import level_ranks
from .calcs_along import along as along_of
from .calcs_along import laid_out
from .calcs_forecast import Horizon, chosen_columns, extend, forecasts
from .candidates import prepared_candidates
from .caveats import caveat_notes, default_date_notes
from .chart_points import pointed
from .chosen_entity import entity_notes
from .compared import Walked, columns_told, compared, entity_values, walk
from .days_first import days_first
from .days_read import days_read, own_rows
from .define import note as define_note
from .define_dimensions import so_far
from .derived import standing
from .derived_groups import grouping
from .dialect import DialectLike, DuckDB
from .dialect import dialect as get_dialect
from .errors import (
    QUERY_ERRORS,
    BadFormula,
    Conflict,
    NeedsPeriod,
    QueryError,
    UnknownDimension,
    UnknownKey,
    UnknownMeasure,
    UnknownModifier,
    _dimension_words,
    _suggest,
    dated,
)
from .experiments import experiment_request
from .experiments import shown as experiment_shown
from .experiments_sql import wrapped as experiment_sql
from .filter_tree import FilterTree
from .filter_values import near_notes
from .formula import columns_in, qualify
from .gaps_beside import read_beside
from .groups_read import with_read_columns
from .hierarchy import nodes
from .idle_shifts import shifts_read
from .kept import Built, comment, kept, read_once, relied
from .key_labels import label_rules
from .known import facts_read, known_note, known_tables
from .limits import MAX_LIMIT, shallow
from .lives_end import lives_read
from .made_now import made_now
from .model import ADDITIVE, COHORT, ENTITY, Fact, Model, Rollup, over_time, step_labels
from .model.neighbours import reading
from .model.refs import each_of
from .notes import Note
from .orphans import Hoisted, counted_joins, counted_through, filtered_joins, left_by_filters, lifted, not_counted_notes, rollup_missing_joins, uncounted
from .others import keeping
from .per_value import stacked
from .probe import listed, probe_of
from .projected_totals import LEVEL, Summed, placeholders_t, refused, stacked_t, summed
from .recorded import recording, recording_apart
from .repeated import assumed, read_keyed
from .request import (
    ESTIMATE,
    FORECAST,
    OTHER,
    REQUEST_KEYS,
    SUBTOTAL,
    TOTAL,
    WHOLE,
    Compiled,
    Query,
    RollupUse,
    interval_columns,
    key_of,
    parse,
    relative_span,
    request_paths,
    subtotal_flags,
    subtotal_sets,
    subtotaled,
    with_anchor,
    with_formulas,
)
from .request_formulas import unused_names, unused_note
from .request_over import one_value
from .resolve import Resolver
from .rollup_days import month_bounds
from .rounding import unrounded
from .row_checks import row_checks
from .row_order import linked, valued_t
from .sampling import prepared_sample, stored_sample_sql, stored_table
from .savings import saves
from .shown import SHOWN, refuse_shown, shown_note
from .sketches import own_notes
from .statement import _statement
from .statement_ctes import _key_type
from .statement_empty import unmoved
from .statement_types import Drafted
from .survival import projects
from .totals import NotOneScan, _answer, _merges, _ranked_levels
from .undeclared import own_dated
from .union_reads import parts_read
from .written_once import written_once

__all__ = ["MAX_LIMIT", "QUERY_ERRORS", "REQUEST_KEYS", "Allowed", "BadFormula", "Compiled", "Conflict", "NeedsPeriod", "Query", "QueryError",
           "RollupUse", "UnknownDimension", "UnknownKey", "UnknownMeasure", "UnknownModifier", "compile_query", "parse", "relative_span",
           "rollup_comment_sql", "rollup_sql", "values_sql"]


def compile_query(model: Model, query: Query | dict[str, Any], tables: dict[str, str] | None = None, dialect: DialectLike = None,
                  rollups: dict[str, dt.date | None] | None = None, known: Mapping[str, tuple[str, ...]] | None = None,
                  key_checks: Mapping[str, int] | None = None) -> Compiled:
    """One SQL statement for the query. `tables` maps model tables to what stands in FROM (a table name, read_parquet(...), a subquery).
    `rollups`: the model's rollups that may be read, each with the day it was built as of (None: not built); without
    it, every measure is read from the rows. `known`: the values of dimensions that have few, from the engine's data
    profile: a filter value is looked up there instead of in the data (FILTER_MATCHED_NOTHING). `key_checks`: keyed
    table -> rows repeating its key from the data profile (None when the keys were not checked): a rollup grouped by
    a table's key is read through it only when the table's count is 0. A refusal remembers the request, for its
    `alternatives` (nearest.py)."""
    shallow(query)              # before the rest: a request nested too deep has no nearest one either
    try:
        with recording() as read, grouping() as groups, counted_joins() as joins, filtered_joins() as cut, rollup_missing_joins() as rolled_missing:          # recorded where the builder writes them
            if isinstance(query, dict) and query.get("experiment") is not None:     # an A/B test: a request of the model built for it
                on, body, plan, said = experiment_request(unrounded(model), query)
                answer = _draft(on, body, tables, dialect, None, known, key_checks)
                if plan.needs_sql():        # CUPED, always-valid intervals: the answer rewritten around, one statement (experiments_sql.py)
                    units = _draft(on, plan.cuped.request(), tables, dialect, None) if plan.cuped else None
                    answer = experiment_sql(answer, plan.experiment, plan.level, plan.cuped, units)
                c = experiment_shown(with_read_columns(answer, groups).finished(get_dialect(dialect)), plan, said)
                asked = unused_names(on, query)      # of the request as written, not of the one built for it
                c = replace(c, notes=(*(n for n in c.notes if getattr(n, "code", None) != "UNUSED_NAME"), *([unused_note(asked)] if asked else ())))
                if c.known_as_of is not None:
                    facts = [f for f in facts_read(on, (f for f, _ in c.reads), read) if not f.startswith("__x_")]
                    note = known_note(on, c.known_as_of, facts, (plan.experiment.name, plan.experiment.loaded_at is not None))
                    c = replace(c, notes=(note, *c.notes))
            else:
                on, c = model, with_read_columns(_draft(model, query, tables, dialect, rollups, known, key_checks), groups).finished(get_dialect(dialect))
                if c.known_as_of is not None:      # first of its notes: which facts it read as known then, and which whole
                    c = replace(c, notes=(known_note(model, c.known_as_of, facts_read(model, (f for f, _ in c.reads), read)), *c.notes))
    except QueryError as e:
        e.ask(model, query, tables, dialect)
        raise
    d = get_dialect(dialect)
    missing = set(rolled_missing)                             # joins a rollup answers but cannot count: one note, not the profile's count
    joins_kept = [j for j in joins if j not in missing]
    notes = (*c.notes, *not_counted_notes(on, joins_kept, d.name, d.counts_orphans, rolled_missing))     # ORPHANS_NOT_COUNTED: no count on this database, or a rollup cannot count
    counted = {(x.fact, x.hop) for x in c.probe.orphans} if c.probe is not None else set()
    if made := made_now(on, read, c.as_of):
        notes = (*notes, made)
    unique = assumed(model, read, lambda t: standing(model, t, tables, d))
    return replace(c, joins=read_keyed(model, read), assumes=unique, notes=notes, uncounted=uncounted(on, joins_kept, counted), filtered=left_by_filters(on, cut))


def _prepared(model: Model, query: Query | dict[str, Any], dialect: DialectLike) -> tuple[Model, Query, Horizon | None, list[Note], DuckDB]:
    """The request parsed, its model (its formulas, paths and anchor, as of its as_of), its forecasts' periods, and the
    dialect."""
    q = query if isinstance(query, Query) else parse(model, query)
    model = with_anchor(with_formulas(request_paths(model, q), q.formulas), q.anchor)
    if q.as_of is None:                 # the last complete day: today is not complete, and data may come later still
        q = replace(q, as_of=model.default_as_of())
    assert q.as_of is not None
    model = model.at(q.as_of)           # {as_of} in the model's conditions: this request's day
    q, ahead, extended = extend(model, q)     # forecasts: the rows fill adds reach the periods they fill
    assert q.as_of is not None
    d = get_dialect(dialect)
    if q.snapshot is not None and not d.time_travel:
        raise Conflict(f"snapshot: {d.name} cannot read a table as of a snapshot; time travel is built for DuckDB (DuckLake's "
                       f"AT (VERSION => n)): leave out `snapshot` here")
    return model, q, ahead, list(extended), d


@dataclass(frozen=True, slots=True)
class Influence:
    """A request's influence statement (a difference's intervals, difference_noise.py): per row of the answer (its keys __k0 ...,
    its total flags __f0 ...) and unit (`__unit` an entity, or `__row` a row without one), the unit's influence `__if` on
    the first measure. `sql` None: the measure has no noise (`why` None: exact) or no interval (`why`)."""
    sql: str | None
    why: str | None = None


@dated
def compile_influence(model: Model, query: Query, tables: dict[str, str] | None = None, dialect: DialectLike = None) -> Influence:
    """The influence statement of the request's first measure, with its total rows (the request's `intervals` level is
    not read: an influence is the same at every level)."""
    model, q, _, _, d = _prepared(model, replace(query, influence=True, intervals=query.intervals or 0.95), dialect)
    model, q = prepared_sample(model, q, tables or {}, d)
    flags = (*subtotal_flags(q.by, q.subtotals, q.sets), *([TOTAL] if q.totals else []))
    levels = [(q.by, ""), *((s, "the subtotal rows") for s in subtotal_sets(q)), *([((), "the totals row")] if q.totals else [])]
    parts = []
    for n, (by, where) in enumerate(levels):
        told: list[Told] = []
        body = q if n == 0 else replace(q, by=by, sort=None, limit=None, totals=False, subtotals=(), sets=(), having=(), like_by=q.by)
        sql, _, nothing = _statement(model, body, tables or {}, d, whole=where, built={}, used=[], told=told)
        if told[0].kind == "none":
            return Influence(None, told[0].why)
        if told[0].kind == "exact" or nothing:
            continue
        rolled = [k for k in q.by if k not in by]
        cols = [*_level_keys(q, by), *(t.alias(t.col(c, "t", quoted=False), c) for c in ("__unit", "__row", "__if")),
                *(t.alias(x, f"__f{j}") for j, x in enumerate(_level_flags(flags, by, rolled)))]
        parts.append(t.select(cols, t.subquery(sql, "t")))
    return Influence(d.finish(t.union_all(parts)) if parts else None)


@dataclass(frozen=True, slots=True)
class Replicates:
    """A request's replicates statement (a difference's intervals by the Poisson bootstrap, difference_boot.py): per row of the
    answer (its keys __k0 ..., its total flags __f0 ...) and replicate `__r`, each measure's value in the replicate
    (`__x0` ..., empty for one exact or without an interval). `told`: per measure, what it has (a measure without an
    interval in one level of rows has none). `sql` None: no measure has an interval."""
    sql: str | None
    told: tuple[Told, ...]


@dated
def compile_replicates(model: Model, query: Query, tables: dict[str, str] | None = None, dialect: DialectLike = None) -> Replicates:
    """The replicates statement of the request's measures (`intervals` with `bootstrap`), with its total rows: the same
    replicates, unit weights and values as the request's bootstrap, before the order statistics."""
    assert query.bootstrap is not None
    model, q, _, _, d = _prepared(model, replace(query, influence=True), dialect)
    flags = (*subtotal_flags(q.by, q.subtotals, q.sets), *([TOTAL] if q.totals else []))
    levels = [(q.by, ""), *((s, "the subtotal rows") for s in subtotal_sets(q)), *([((), "the totals row")] if q.totals else [])]
    parts = []
    told: list[Told] = [Told("exact")] * len(q.measures)
    for n, (by, where) in enumerate(levels):
        found: list[Told] = []
        body = q if n == 0 else replace(q, by=by, sort=None, limit=None, totals=False, subtotals=(), sets=(), having=(), like_by=q.by)
        sql, _, nothing = _statement(model, body, tables or {}, d, whole=where, built={}, used=[], told=found)
        if len(found) == len(told):        # a measure without an interval in a level has none; one with an interval in any has one
            told = [x if x.kind == "none" else f if f.kind == "none" or x.kind == "exact" else x for x, f in zip(told, found)]
        if nothing or all(f.kind != "ranged" for f in found):
            continue
        rolled = [k for k in q.by if k not in by]
        cols = [*_level_keys(q, by), *(t.alias(t.col(c, "t"), c) for c in ["__r", *(f"__x{j}" for j in range(len(q.measures)))]),
                *(t.alias(x, f"__f{j}") for j, x in enumerate(_level_flags(flags, by, rolled)))]
        parts.append(t.select(cols, t.subquery(sql, "t")))
    ranged = any(x.kind == "ranged" for x in told)
    return Replicates(d.finish(t.union_all(parts)) if parts and ranged else None, tuple(told))


def _level_keys(q: Query, by: tuple[str, ...]) -> list[exp.Alias]:
    """The answer's keys `__k0` ... in the rows of a level of total rows (`by`: the keys it keeps), empty where it adds one up."""
    return [t.alias(t.col(f"k{by.index(k)}", "t", quoted=False) if k in by else t.lit(None), f"__k{j}") for j, k in enumerate(q.by)]


def _level_flags(flags: tuple[str, ...], by: tuple[str, ...], rolled: list[str]) -> list[exp.Expr]:
    """The flags of the total rows in the rows of a level (`rolled`: the keys it adds up)."""
    return [t.lit((f == TOTAL and not by) or f[len(SUBTOTAL):] in rolled) for f in flags]


@dated
def _draft(model: Model, query: Query | dict[str, Any], tables: dict[str, str] | None, dialect: DialectLike,
           rollups: dict[str, dt.date | None] | None, known: Mapping[str, tuple[str, ...]] | None = None,
           key_checks: Mapping[str, int] | None = None, one_of_many: bool = False) -> Drafted:
    """`one_of_many`: the answer for one value of a parameter: the answer they are stacked into has the probe, for all of them."""
    query = query if isinstance(query, Query) else parse(model, query, stacks=True)
    if query.over:                      # a row per value of a parameter: the answer of each value, stacked
        query = query if query.as_of is not None else replace(query, as_of=model.default_as_of())
        d = get_dialect(dialect)
        each = one_value(query)
        drafts = [(values, _draft(model, q, tables, dialect, rollups, known, key_checks, one_of_many=True)) for values, q in each]
        return stacked([_prepared(model, q, dialect)[:2] for _, q in each], query, drafts, tables or {}, d, known or {})
    model, q, ahead, extended, d = _prepared(model, query, dialect)
    assert q.as_of is not None
    as_of: dt.date = q.as_of
    moment = q.known_as_of
    if q.known_as_of is not None:       # the facts' tables read as their rows loaded by then (known.py): no rollup, built later
        tables = known_tables(model, q.known_as_of, tables or {}, d, q.snapshot)
        q, rollups = replace(q, known_as_of=None), {}
    built = {k: None if v is None else v.date() if isinstance(v, dt.datetime) else v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v))
             for k, v in (rollups or {}).items()}
    samples = {n for x in model.samples.values() for n in x.tables}
    stored = {k: v for k, v in built.items() if k in samples}        # the tables of the model's stored samples
    built = {k: v for k, v in built.items() if k not in samples}     # a rollup's day, and a day per month of a partitioned one (name@2026-04)
    built = rollups.of(built) if isinstance(rollups, Built) else built
    if q.snapshot is not None or q.sample is not None or q.intervals is not None:   # a rollup holds the rows as they were when it was
        built = {}             # built, not as of the snapshot; every entity, not the sample; no entity's own totals (an interval)
    q, chosen_groups = prepared_candidates(model, q, tables or {}, d, stored)
    asked, plain = model, q            # the model as given: the parts of an average a sample adds are its own
    model, q = prepared_sketches(*prepared_sample(model, q, tables or {}, d, stored, aimed=True), d)
    q = keeping(model, q)
    used: list[RollupUse] = []
    flags = (*subtotal_flags(q.by, q.subtotals, q.sets), *([TOTAL] if q.totals else []))
    ranks = level_ranks(model, [*q.measures, *(m for m, _ in q.having)]) if flags else {}     # ranked once every level is stacked
    if hidden := [m for m, _ in q.having if m in ranks and m not in q.measures]:
        raise Conflict(f"having.{hidden[0]}: a rank among the rows of every level is ranked once they are stacked: ask for it in `measures` too")
    # projected(x) in the total rows: the sum of the breakdown's cells, once the levels are stacked (projected_totals.py);
    # the breakdown is cut by `limit` and `having` after that
    sums: dict[int, Summed] = {}
    if flags and any(projects(Resolver(model, q.guards, q.period).ref(n)) for n in dict.fromkeys([*q.measures, *(m for m, _ in q.having)])):
        refused(q, bool(ranks))
        sums = summed(model, q)
    # with subtotals, `limit` counts the rows of the breakdown in the order of the answer with its subtotals: cut there;
    # a rank among the rows of every level is ranked before the cut (and sorted by, where `sort` names it): cut there too
    body = replace(q, limit=None if subtotaled(q) or ranks or sums else q.limit, having=() if sums else tuple(h for h in q.having if h[0] not in ranks))
    # without total rows the statement's CTEs are kept apart too: the one `run` sends reads its parts' orphan counts beside it
    hoisted = Hoisted() if not flags else None
    tally = Hoisted() if flags and d.one_scan and not sums and not q.shown else None     # with them: what its averages skip (EMPTY_SKIPPED)
    statement, notes, empty = _statement(model, body, tables or {}, d, built=built, used=used, hoisted=hoisted, key_checks=key_checks, tally=tally)
    notes = [*extended, *own_notes(notes)]
    merge = _merges(model, q)
    r = Resolver(model, q.guards, q.period)
    asked_for = [r.ref(n) for n in dict.fromkeys([*q.measures, *(m for m, _ in q.having)])]       # all of them: r holds their instances
    project = any(projects(e) for e in asked_for)   # rows of cells not lived, marked
    # after the measures their intervals (a sample), then the flags: is_forecast, is_other, is_estimate, then the total flags (forecast and projected refuse
    # min_group's merge: is_forecast and is_estimate are the two that may stand together)
    chosen = tuple(col for _, col, _ in chosen_columns(model, q))       # the factors a forecast chose (`auto`)
    columns = (*q.by, *q.measures, *interval_columns(q), *chosen, *([FORECAST] if ahead else []), *([OTHER] if merge else []), *([ESTIMATE] if project else []), *([WHOLE] if q.whole else []))
    body_rows = statement
    if flags:               # a total is the same request with a shorter `by`, computed, not added up: distinct counts, ratios, trims
        said = {n.code for n in notes} & {"STATE_DAY", "STATE_DAYS", "STATE_AXIS", "NOISE"}    # the body is read on the same days already: the total rows too;
        # the intervals' note says what the rows' are (a total row has its own where the rows' measure is broken down by fewer keys)
        levels = [(s, "the subtotal rows") for s in subtotal_sets(q)] + ([((), "the totals row")] if q.totals else [])
        keys = [key_of(model, n) for n in q.by]           # payback is a key's value: the total rows' empty one has its type
        laid = laid_out(keys, model.calendar)
        along = along_of(laid, model.calendar)
        pay = _key_type(model, laid[along]) if along is not None and laid[along].kind != "clock" else "DOUBLE"
        once = Hoisted()
        one = None if empty or not d.one_scan or not saves("total_beside") or sums or q.shown else _one_scan(model, q, tables or {}, d, built, key_checks, once)
        if one is not None:
            tally = once
        level: list[exp.Alias] = [t.alias(t.lit(len(q.by)), LEVEL, quoted=False)] if sums else [t.alias(t.lit(False), f) for f in flags]
        if q.shown:
            refuse_shown(model, q, bool(ranks))
        whole = t.select([t.star("m"), *level], t.table(SHOWN, "m") if q.shown else t.subquery(statement, "m"))
        parts = [] if empty or one is not None else [whole]
        told = bool(forecasts(model, replace(q, having=())))     # a forecast read by `having` only is not computed in a total row
        for by, where in levels:
            part, more, nothing = _statement(model, replace(q, by=q.by if q.shown else by, sort=None, limit=None, totals=False, subtotals=(), sets=(), having=(), like_by=q.by,
                                                            of_shown=q.shown, fill=q.fill and not q.shown), tables or {}, d,
                                             whole=where, built=built, used=used if one is None else [], pay=pay, key_checks=key_checks,   # one scan: no rollup read
                                             tally=None if tally is None else Hoisted(aside=True))     # counted in the breakdown: no word of rows not counted here
            notes += [n for n in own_notes(more) if n not in notes and n.code not in said]
            rolled = [k for k in q.by if k not in by]
            if len(sums) < len(q.measures) and (any(k.startswith("life_") for k in rolled)
                                                or (any(k.startswith("cohort_") for k in rolled) and not any(k.startswith("cohort_") for k in by))):
                notes.append(Note("TOTALS_WIDER", f"the row {TOTAL} is the request without `by`: it also counts rows without a cohort date (before the "
                                                  f"entity's anchor) and steps of life not lived through yet, which no row of the breakdown shows"
                                  if not by else f"the subtotal rows by {', '.join(by) if q.sets else by[-1]} are the request by {', '.join(by)}: without a breakdown by "
                                  f"{', '.join(k for k in rolled if k.startswith(('cohort_', 'life_')))} they also count rows without a cohort "
                                  f"date or steps of life not lived through yet, which no row below them shows"))
            def kept(n: str, there: bool = True, otherwise: bool | None = None) -> exp.Alias:
                """The level's column n, or a constant where the level has none."""
                return t.alias(t.col(n, "t") if there else t.lit(otherwise), n)
            cols = [*(kept(n, n in by) for n in q.by), *(kept(m) for m in (*q.measures, *interval_columns(q), *chosen)),
                    *([kept(FORECAST, told, False)] if ahead else []),
                    *([kept(OTHER, bool(by) and _merges(model, replace(q, by=by)), False)] if merge else []),
                    *([t.alias(t.lit(False), ESTIMATE), *placeholders_t(sums, len(by), d)] if sums else
                      (t.alias(x, f) for f, x in zip(flags, _level_flags(flags, by, rolled))))]
            if not nothing and one is None:   # a part known to have no rows is left out: its empty keys have no type (a number as text)
                parts.append(t.select(cols, t.subquery(part, "t")))
        parts = parts or [whole]
        if q.shown:
            notes.append(shown_note(q))
        elif any(m not in ranks for m, _ in q.having):
            notes.append(Note("HAVING_NOT_IN_TOTALS", f"the total rows ({', '.join(flags)}) count every row of the breakdown, also the ones `having` leaves out"
                              if subtotaled(q) else f"the row {TOTAL} counts every row of the breakdown, also the ones `having` leaves out"))
        rows = t.union_all(parts) if one is None else one
        if sums:           # projected(x) in the total rows: the sums of the breakdown's cells under each
            rows = stacked_t(model, q, rows, list(columns), sums, d)
        statement = _answer(q, merge, _ranked_levels(q, merge, rows, ranks, d, bool(ahead), chosen) if ranks else rows, bool(ahead), uncut=bool(ranks or sums),
                      chosen=chosen, estimate=project)
        if q.shown:          # the rows shown, read for themselves and for their keys
            statement = t.with_(statement, t.cte(SHOWN, body_rows, materialized=d.computed_once_t))
        columns = (*columns, *flags)
        if d.writes_once:
            counted_through(days_first(statement), tally, written_once)
        hoisted = lifted(statement, tally) if tally is not None else None
    elif d.writes_once:
        own = hoisted.withs[0].parent if hoisted is not None and hoisted.withs else None       # the WITH the statement `run` sends reads beside the answer
        written_once(days_first(statement if own is None or own.parent is None else own.parent))
        if hoisted is not None and own is not None:
            hoisted.withs = list(own.expressions)
    if q.chart is not None:      # the rows a line chart of that width needs, of the answer with its total rows
        statement, columns, said_so = pointed(model, q, d, statement, hoisted, columns, merge, flags)
        notes.append(said_so)
    if q.define:
        notes += [define_note(model, q.define), *([late] if (late := so_far(model, q.define, q.period, as_of)) is not None else [])]
    if q.unused:
        notes.append(unused_note(q.unused, [f"define.{d.name}" for d in q.define if d.period is not None]))
    if q.approximate and (told_so := approximate_words(model, q, tables or {}, d)):
        notes.append(told_so)
    if chosen_groups is not None:
        notes.append(chosen_groups)
    if q.sample is not None:
        notes += _sample_notes(model if q.approximate else asked, q, d)
    if d.pads_text and (padded := _padded(q)):
        notes.append(Note("PADDED", f"{d.name} compares text with its trailing spaces cut: the filter values "
                          + ", ".join(f"{n} {v!r}" for n, v in padded) + " are the same values there as without those spaces"))
    notes += near_notes(model, _filter_pairs(q))
    notes += listed(model, q, known or {})        # a filter value not in a dimension's values the data profile holds
    labels: dict[str, tuple[tuple[float, str], ...]] = {k: lab for k in q.by if k in model.steps and (lab := step_labels(model.steps[k]))}
    labels |= {k: named for k in q.by if k in model.dimensions and (named := model.dimensions[k].bin_labels)}
    rules = label_rules(model, q.by)
    probe = None if one_of_many else probe_of(model, q, tables or {}, d, statement, columns, merge, flags, known or {}, hoisted if hoisted is not None and hoisted.main else None)
    looked, sent = probe if probe is not None else (None, None)
    walked = walk(model, q)
    uses, lookups = compared(model, q, walked)
    reads, added = _reads(model, q, walked)
    in_lives = _in_lives(model, q, walked)
    own_days, apart = days_read(model, q, walked, as_of)
    notes += entity_notes(model, q, walked, reads)
    notes += caveat_notes(asked, plain, walked if asked is model else None)
    notes += default_date_notes(model, q, walked)
    if q.timezone is not None and (idle := unmoved(model, [f for f, _ in reads], any(each for _, each in reads))) is not None:
        notes.append(idle)
    notes += by_clocks_notes(model, q, walked)
    return Drafted(statement, sent, Compiled("", columns, tuple(notes), q.by, as_of, q.period, q.cohort, q.snapshot, q.anchor, q.entity, flags, labels,
                                              tuple(dict.fromkeys(used)), looked, (), reads, added, moment, in_lives=in_lives, from_anchor=_from_anchor(model, q, walked), own_dated=own_dated(model, q, walked), compared=uses, lookups=lookups, entity_values=entity_values(model, q, walked, lambda m: [own_rows(model, x) for x in _bases(model, m) if x.fact]), parts=parts_read(model, q, walked), windows=own_days, lived=lives_read(model, q, walked, as_of), shifted=shifts_read(model, q, r, as_of), apart=apart, ends=_ends_read(model, walked), beside=read_beside(model, q, walked, as_of), checks=row_checks(model, q, r, {n.code for n in notes}), told=columns_told(model, q, walked), label_rules=rules), hoisted if one_of_many else None)


def _reads(model: Model, q: Query, walked: list[Walked]) -> tuple[tuple[tuple[str, bool], ...], tuple[tuple[str, str], ...]]:
    """(fact, whether it is counted per entity) of every fact the statement counts (`walked`: through formulas, nested
    measures, trim rankings and the measures dimensions are made of): counted per entity with a life window, a trim, a
    nested measure per entity, another anchor, a cohort or a key of the entity's life; and (fact, measure) of the sums
    and counts of flows of facts of events with an entity that a row of several days adds up (no `day` key, step or axis
    key of a day, nor a `period` of one day; or a window over dates): SNAPSHOT_SUMMED."""
    lives = q.cohort is not None or any(k in model.steps or k.startswith(COHORT) for k in q.by)
    one_day = (any(model.calendar.unit(k) == "day" or ((k in model.steps or k in model.axes) and not over_time(model, k)) for k in q.by)
               or (q.period is not None and q.period[0] == q.period[1]))
    out: dict[str, bool] = {}
    summed: list[tuple[str, str]] = []
    for w in walked:
        i = w.inst
        each = lives or w.ranking or bool(i.life or i.trim or i.anchor or (i.per and i.per[2] == ENTITY))
        for m in _bases(model, i.measure):
            if m.fact:
                f, name = model.facts[m.fact], own_rows(model, m)
                out[name] = out.get(name, False) or each
                if (m.agg in ADDITIVE and m.kind == "flow" and m.on is None and f.date and f.entity and not f.interval and not m.funnel
                        and (i.window or not one_day)) or (f.interval and m.agg in ("sum", "avg")):      # intervals held at once add up
                    summed.append((f.of or f.name, m.name))
    return tuple(out.items()), tuple(dict.fromkeys(summed))


def _ends_read(model: Model, walked: Sequence[Walked]) -> tuple[str, ...]:
    """The facts of intervals whose rows' ends a measure reads: held on a day, ended, how long; not started."""
    return tuple(dict.fromkeys(m.fact for w in walked for m in _bases(model, w.inst.measure) if m.fact and model.facts[m.fact].interval and m.on not in (None, "started")))


def _in_lives(model: Model, q: Query, walked: Sequence[Walked]) -> tuple[str, ...]:
    """The facts the statement counts by the cohort or the day of life of their rows: under a life window, `cohort`, a step of life, or by a cohort key where
    the cohort is the entity's (of a fact without one it is the row's own date, and the rows without a date are the row without a cohort)."""
    steps, cohorts = q.cohort is not None or any(k in model.steps for k in q.by), any(k.startswith(COHORT) for k in q.by)
    return tuple(dict.fromkeys(own_rows(model, m) for w in walked for m in _bases(model, w.inst.measure)
                               if m.fact and (w.inst.life or w.asked and (steps or cohorts and model.facts[m.fact].entity))))


def _from_anchor(model: Model, q: Query, walked: Sequence[Walked]) -> tuple[tuple[str, str], ...]:
    """(fact, the anchor's column) of the facts whose rows dated before their entity's anchor the statement leaves out: in a life window that starts on day 0
    or later, by `cohort`, a cohort key or a step of life. Not in a window of days before the anchor, nor of rows of
    intervals but where their ends are counted, nor of lives that start on events."""
    ent, out = model.entity, dict[tuple[str, str], None]()
    lives = q.cohort is not None or any(k in model.steps or k.startswith(COHORT) for k in q.by)
    for w in walked:
        i = w.inst
        if ent is None or (ent.each if i.anchor is None else each_of(i.anchor)) or not (i.life.first >= 0 if i.life else w.asked and lives):
            continue
        anchor = ent.anchor if i.anchor is None else ent.anchors.get(i.anchor)
        out |= {(own_rows(model, m), anchor): None for m in _bases(model, i.measure) if m.fact and anchor and (f := model.facts[m.fact]).entity and f.date and (not f.interval or m.on == "ended")}
    return tuple(out)


def _filter_pairs(q: Query) -> list[tuple[str, Allowed]]:
    """(dimension, filter) of the request's filters, those under `or` and `and` too."""
    def leaves(w: FilterTree) -> list[tuple[str, Allowed]]:
        return [w.match] if w.match is not None else [m for p in w.parts for m in leaves(p)]
    return [*q.filters, *(m for w in q.filter_trees for m in leaves(w))]


def _padded(q: Query) -> list[tuple[str, str]]:
    """The text values of the request's filters that end with a space, each with its dimension, each once."""
    def values(a: Allowed) -> list[Any]:
        return [*(a.one_of or ()), *(a.none_of or ()), *(a.between or ()), a.above, a.below,
                *(w for m in a.texts if m.word in ("in", "not") for w in m.texts)]
    return list(dict.fromkeys((n, v) for n, a in _filter_pairs(q) for v in values(a) if isinstance(v, str) and v.endswith(" ")))


def _sample_notes(model: Model, q: Query, d: DuckDB) -> list[Note]:
    """The notes of a sampled request: which of its measures are scaled back, read as they are, read in full, or empty."""
    assert q.sample is not None and model.entity is not None
    named = []
    own = next((f.sample_by for f in model.facts.values() if f.sample_by), None) if d.samples_by_key else None
    for name in q.measures:
        r = Resolver(model, q.guards, q.period)
        e = r.ref(name)
        whole_counts(model, r.insts)
        named.append((name, list(r.insts), single(e, r.insts) is not None, any(_calc(n) is not None for n in e.walk())))
    unread = []            # a measure of `having` the answer does not show: empty in every row, its condition decides all alike
    for name in dict.fromkeys(m for m, _ in q.having if m not in q.measures):
        r = Resolver(model, q.guards, q.period)
        r.ref(name)
        whole_counts(model, r.insts)
        if any(sample_kind(model, i, q.sampling.whole is not None) == "none" for i in r.insts):
            unread.append(name)
    more = [Note("NOT_ESTIMATED", f"having: {', '.join(unread)}: empty in every row, a sample of entities cannot estimate it, so that its condition "
                                  "chooses no rows by its values: ask without `sample`")] if unread else []
    return [*sample_notes(model, q.sample, named, model.entity.table, q.intervals is not None, q.bootstrap is not None, q.sampling, own), *more]


def _one_scan(model: Model, q: Query, tables: dict[str, str], d: DuckDB, built: dict[str, dt.date | None],
              key_checks: Mapping[str, int] | None = None, tally: Hoisted | None = None) -> exp.Expr | None:
    """The request with its total rows from one scan of its rows (GROUPING SETS: bench/totals.py), when its measures
    allow it; None when every level must be a statement of its own. The levels are still compiled for their notes."""
    try:
        sql, _, _ = _statement(model, replace(q, limit=None) if subtotaled(q) else q, tables, d, built=built, used=[], one_scan=True, key_checks=key_checks, tally=tally)
    except NotOneScan:
        return None
    return sql


def values_sql(model: Model, name: str, search: str | None = None, limit: int = 50, tables: dict[str, str] | None = None,
               dialect: DialectLike = None) -> str:
    """(value, rows): the values of a model dimension, the most frequent rows of its own table first, those containing
    `search` (case aside) when given. For an assistant that writes filters: the values as they are in the data."""
    dim = model.dimensions.get(name)
    if dim is None:
        raise UnknownDimension(f"values: unknown dimension {name!r}" + (" (a calendar dimension: its values are dates)" if _is_calendar(name) else ""),
                               None if _is_calendar(name) else _suggest(name, _dimension_words(model, calendar=False)))
    if dim.measure:
        raise QueryError(f"values: {name} is a measure's value per {dim.per or 'entity'}, a number: filter it with between")
    if dim.over:
        raise QueryError(f"values: {name} is computed from {', '.join(dim.over)}: its values are those its expression gives "
                         f"({dim.expr}); ask the values of {dim.over[0]}")
    if dim.held:
        raise QueryError(f"values: {name} counts the rows of {dim.state} in force at a row's time: its values are whole numbers from 0")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= 1000:
        raise QueryError("values: limit is a whole number from 1 to 1000")
    if search is not None and (not isinstance(search, str) or not search.strip()):
        raise QueryError("values: search is a non-empty text")
    d = get_dialect(dialect)

    def counted(x: exp.Expr, rel: exp.Expr, own: Sequence[exp.Expr] = ()) -> str:
        """The values x of the rows of `rel` that pass `own`, those that are not empty and hold `search`, the most frequent first."""
        found: list[exp.Expr] = [t.not_(t.is_null(x)), *own]
        if search:
            found.append(t.compare(t.func("strpos", t.func("lower", t.cast(x, "VARCHAR")), t.lit(search.strip().lower())), ">", t.lit(0)))
        return d.finish(t.select([t.alias(x, "value"), t.alias(t.agg("count"), "rows")], rel, where=t.and_(*found), group_by=[x],
                                 order_by=[t.ordered(t.agg("count"), desc=True), t.ordered(x)], limit=limit))
    if dim.of_facts:        # each fact's value over its own rows, added up
        def rows(f: Fact) -> exp.Select:
            return t.select([t.alias(t.piece(dim.sql_on(f)), "v", quoted=False)],
                            valued_t(model, reading(f, columns_in(dim.sql_on(f))), lambda as_: t.relation(f"{standing(model, f.table, tables, d)} AS {as_}"), f.table, linked(model, lambda x: standing(model, x, tables, d))))
        return counted(t.col("v", "u", quoted=False), t.subquery(t.union_all([rows(model.facts[n]) for n, _ in dim.of_facts]), "u"))
    rel = standing(model, dim.table, tables, d)
    x = qualify(dim.expr, dim.table) if dim.state or dim.take else dim.own_sql     # a state, a first or last value: the values of its rows
    rel, own = nodes(model, dim, rel, lambda t: (tables or {}).get(t, model.source(t)), d)
    return counted(t.piece(x), t.relation(f"{rel} AS {dim.table}"), own)


AS_OF_COMMENT = re.compile(r"__as_of\s*[=:]\s*(\d{4}-\d{2}-\d{2})")     # the day a rollup was built as of, in its table's comment


def _rollup(model: Model, name: str, as_of: dt.date | str | None) -> tuple[Rollup, dt.date]:
    """The model's rollup `name` and the day it is built as of (today minus the model's as_of_lag when not given)."""
    r = model.rollups.get(name)
    if r is None:
        names = [*model.rollups, *(n for s in model.samples.values() for n in s.tables)]
        raise QueryError(f"unknown rollup {name!r}" + ("" if names else ": the model has no `rollups`"), _suggest(name, {k: k for k in names}))
    return r, _day(model, as_of)


def _day(model: Model, as_of: dt.date | str | None) -> dt.date:
    try:
        return model.default_as_of() if as_of is None else as_of if isinstance(as_of, dt.date) else dt.date.fromisoformat(str(as_of))
    except ValueError as e:
        raise QueryError("as_of: expected a date") from e


def rollup_sql(model: Model, name: str, as_of: dt.date | str | None = None, tables: dict[str, str] | None = None, dialect: DialectLike = None,
               month: str | None = None) -> str:
    """The SELECT that fills a rollup: one row per day (the rollup's grain), anchor day with `cohort`, and value of its
    dimensions; a column per measure (an average: its sum, and `__n_<measure>` the count of its values), `__rows` (the
    fact's rows behind the row; `__rows_<measure>` for a measure with `where`, the rows it counts) and `__as_of`, the
    day it is built as of (today minus the model's as_of_lag when not given): a request that reads a later day reads
    its periods up to that day with the fact's rows after them added. The library does not run it: dbt, an
    orchestrator or a script does (CREATE TABLE ... AS, or a dbt model), on its own schedule. A rollup with `partition`
    is rebuilt a month at a time: `month` (`2026-03`) gives that month's rows only, to put in place of the month's rows
    of the table (DELETE, then INSERT); the rows without a date stay those of the last whole build.
    `name` may be a table of a stored sample (`samples`: tenth_orders): every row of the fact whose entity is in the
    sample, with `__as_of`."""
    d = get_dialect(dialect)
    return rollup_filled(kept(model, lambda t: standing(model, t, tables, d), d.name), name, as_of, tables, d, month)


def rollup_filled(model: Model, name: str, as_of: dt.date | str | None, tables: dict[str, str] | None, d: DuckDB, month: str | None = None,
                  enforced: Collection[str] = ()) -> str:
    """`rollup_sql` of a model whose keys are read as a statement kept for later has them (kept.py); the keys it joins as they stand are named before it, but for those of
    the tables whose key the database enforces."""
    if (found := stored_table(model, name)) is not None:
        if month is not None:
            raise QueryError(f"{name} is a table of a stored sample: it is built whole, not a month at a time")
        return stored_sample_sql(model, *found, _day(model, as_of), tables or {}, d)
    sql, read = rollup_built(model, name, as_of, tables, d, month)
    return relied([x for x in assumed(model, read, lambda t: standing(model, t, tables, d)) if x.rsplit(".", 1)[0] not in enforced]) + sql


def rollup_built(model: Model, name: str, as_of: dt.date | str | None, tables: dict[str, str] | None, d: DuckDB, month: str | None = None) -> tuple[str, frozenset[str]]:
    """The SELECT that fills a rollup, and what it reads (recorded.py)."""
    r, day = _rollup(model, name, as_of)
    dates: tuple[dt.date | None, dt.date | None] = (None, None)
    if month is not None:
        if not r.partition:
            raise QueryError(f"rollup {name} has no `partition`: it is built whole")
        try:
            dates = month_bounds(month)
        except ValueError as e:
            raise QueryError(str(e)) from e
    with recording_apart() as read:
        b = _Builder(model, Query(r.measures, as_of=day), tables or {}, d)
        rows = b.rollup_select_t(r, dates, day)
        sql = d.finish(t.with_(rows, *b.mark_ctes_t(), *b.rollup_heads_t(r), *b.lookup_ctes_t()))
    return sql, frozenset(read)


def rollup_comment_sql(model: Model, name: str, as_of: dt.date | str | None = None, tables: dict[str, str] | None = None,
                       dialect: DialectLike = None) -> str:
    """The statement that writes the day a rollup was built as of into its table's comment (`__as_of=2026-03-19`), run
    after the table is built (a dbt post-hook): the engine then reads the days of every rollup in one query of the
    catalog instead of a query per rollup. It names the keys the rollup's SELECT reads one row per value too (`__one_row_per=campaigns.id`): where one of them
    repeats in the data, only a rollup that says so is read (kept.py)."""
    d = get_dialect(dialect)
    return rollup_commented(kept(model, lambda t: standing(model, t, tables, d), d.name), name, as_of, tables, d)


def rollup_commented(model: Model, name: str, as_of: dt.date | str | None, tables: dict[str, str] | None, d: DuckDB) -> str:
    """`rollup_comment_sql` of a model as `rollup_filled` takes it."""
    if stored_table(model, name):
        return d.comment_on((tables or {}).get(name, name), comment(_day(model, as_of), ()))
    r, day = _rollup(model, name, as_of)
    once = read_once(model, rollup_built(model, name, day, tables, d)[1])
    return d.comment_on((tables or {}).get(r.table, r.table), comment(day, once))
