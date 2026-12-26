"""The request as the engine holds it (Query), with the names of the columns an answer adds (the totals, the intervals) and what is read
from a Query alone."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from .allowed import Allowed
from .model import Grain
from .request_sort import SortKeys
from .sample_spec import ALIKE, Sampling
from .sketches import Approximate

if TYPE_CHECKING:
    from .candidates import Candidates
    from .define import Defined
    from .filter_tree import FilterTree

PER_ENTITY = "__entity"    # a key of an inner statement: the entity, for a measure per entity (nested, or a dimension from it)
PER_GRAIN = "__per_"       # + a calendar period: a key of an inner statement, the period of a row's own date that a nested measure with
                           # a window groups by, where the answer has the same period for a key (the day its windows end on)
PER_OWN = "__own_"         # + a calendar period: ... the period of a row's date before a shift moved it, that a nested measure with the shift groups
                           # by (28 to 31 January are four days, though all of them move to 28 February)
TOTAL = "is_total"         # the column that marks the totals row
SUBTOTAL = "is_total_"     # + a dimension of `by`: the column that is true where that dimension is rolled up (a subtotal row)
OTHER = "is_other"         # the column that marks the row of the groups merged by the model's min_group, or by the request's `others`
FORECAST = "is_forecast"   # the column that marks the rows whose forecasts are estimates (calcs_forecast.py)
WHOLE = "__whole"          # a series' own column (features.py): whether every measure of the row is whole, read and left out of its rows
ESTIMATE = "is_estimate"   # the column that marks a row of a cell of the triangle its cohort has not lived: projected(x) estimates it
CHART_ROWS = "chart_rows"   # the column of an answer thinned to the points of a chart: how many rows it had before
LOW, HIGH = "__low", "__high"   # + after a measure's name: the columns of its interval (`intervals`; 95 % in a sampled answer, `sample`)
FRACTION = "sample_fraction"   # ... and, with an error target (`sample.error`), the fraction of the entities the statement chose
FEW = "is_few_sampled"     # a sampled answer's column after the intervals: a measure's cell holds too few sampled entities for its interval
ADDED = "__sp"             # a spine's own column (features_spine.py): 1 in a row its keys added, no measure having rows of the key


@dataclass(frozen=True, slots=True)
class SpineKeys:
    """The keys of a feature table's spine on one day (features_spine.py): each is a row of that day's answer, whatever
    rows the measures have, so every measure has its own value for it (a window over dates the days it reads, a sum
    without rows 0), as `fill` adds the periods of `period`. `query`: a SELECT of one column, k0, written by the engine
    (literals, or the spine's table). Keys that are the entity's are also its `entity_rows`."""
    query: exp.Select


@dataclass(frozen=True, slots=True)
class Query:
    measures: tuple[str, ...]
    by: tuple[str, ...] = ()
    period: tuple[dt.date, dt.date] | None = None     # dates of the facts
    cohort: tuple[dt.date, dt.date] | None = None     # anchor dates of the entities (for facts without an entity: their own date)
    filters: tuple[tuple[str, Allowed], ...] = ()
    sort: SortKeys | None = None                      # request_sort.py; never empty
    limit: int | None = None
    as_of: dt.date | None = None      # last complete day: no row dated after it is read; today - model.as_of_lag when None
    totals: bool = False                              # one more row: the same request without `by`, marked in TOTAL
    guards: bool = True                               # false: the model's guards against small samples are off, with a note
    min_group: bool = True                            # false: no merging of small groups, even if the model has min_group
    fill: bool = True                                 # rows for the periods of `period` and the lived cells of a triangle without rows
    having: tuple[tuple[str, Allowed], ...] = ()      # conditions on the values of requested measures in the rows of the answer
    formulas: tuple[tuple[str, str], ...] = ()        # measures of this request only: name -> a formula over the model's measures
    snapshot: int | None = None                       # read every table as of this snapshot of a DuckLake catalog (time travel)
    anchor: str | None = None                         # a name of the model's entity.anchors: the day every life starts; the default when None
    subtotals: tuple[str, ...] = ()                   # dimensions of `by` with a subtotal row for each of their values, in `by` order
    filter_trees: tuple[FilterTree, ...] = ()              # the `or` and `and` of `filters`: conditions over several dimensions, all of which must hold
    params: tuple[tuple[str, Any], ...] = ()          # the values the request chose for the model's parameters (in `filters`)
    on_axes: tuple[tuple[str, Allowed], ...] = ()      # filters on keys of the entity's axes (`course_week`, in `filters`): whole numbers
    on_parts: tuple[tuple[str, Allowed], ...] = ()     # filters read on a row's date, in `filters`: parts of it (`day_of_week`) and calendar keys (`month`)
    on_lifecycles: tuple[tuple[Grain, Allowed], ...] = ()   # filters on lifecycle keys (`lifecycle_month`, in `filters`): new, returning,
                                                      # resurrecting, dormant (dormant asks for the dormant rows of the period)
    sort_groups: bool = False                         # the groups of each subtotal ordered by their subtotal's value of `sort` (Power BI's matrix)
    fill_values: tuple[str, ...] = ()                 # dimensions of `by` whose declared values are rows too, found or not (`fill` as a list)
    approximate: tuple[Approximate, ...] = ()          # what is read from a sketch: distinct counts, quantiles (sketches.py)
    sample: float | None = None                       # read a sample of this fraction of the entities, chosen by their key's hash; sums and counts scaled back
    sampling: Sampling = ALIKE                        # ... its design: the entities kept whole (sample_spec.py)
    timezone: str | None = None                       # the zone of the days and hours (an IANA name), over the model's: None, the model's
    intervals: float | None = None                    # the level of each measure's interval from the entities' own totals (noise.py); None: none
    bootstrap: int | None = None                     # ... by the Poisson bootstrap with this many replicates (bootstrap.py); None: the delta method
    define: tuple[Defined, ...] = ()                  # measures of this request only, from the model's parts (define.py): in no model
    unused: tuple[str, ...] = ()                      # formulas.x and define.y that nothing names: not in the answer (UNUSED_NAME)
    sets: tuple[tuple[str, ...], ...] = ()            # subtotals over subsets of `by` (a cube, cube.py): the keys each level keeps; then subtotals is ()
    known_as_of: dt.datetime | None = None            # the rows of each fact loaded by this moment (UTC), by its `loaded_at` (known.py)
    candidates: Candidates | None = None              # the groups counted: the largest of a sample (candidates.py)
    chart: int | None = None                          # the answer as the points of a line chart, its plot this many pixels wide (chart.py)
    entity: str | None = None                         # a name of the model's entities: whose lives, cohorts, trims and values are counted; `entity`'s when None
    over: tuple[tuple[str, tuple[Any, ...]], ...] = ()   # the parameters among the keys of `by`, each with its values: an answer per value, stacked (per_value.py)
    others: bool = False                              # one more row over everything `limit` leaves out, marked in OTHER (others.py)
    shown: bool = False                               # the totals row counts the rows `having` and `limit` keep, not every row (`totals: shown`, shown.py)
    # set by the engine for its own inner statements, never by a request:
    of_shown: bool = False                            # the statement of that totals row, by every key: the rows of the keys in the CTE `shown`, merged into one
    kept: Query | None = None                         # `others`: the request whose first `limit` rows are the groups the answer keeps
    merging: str | None = None                        # ... of that request itself: its rows' name (a level's, as `whole`) without the answer's
                                                      # keys of time, "" with every key; no row of a window alone, as where groups are merged
    ranges: bool = True                               # false: the values alone, without the columns of their errors (an operator's statement, `candidates`)
    exact: bool = False                               # true: every value as computed, no measure's `round` (an operator's statement reads them on)
    fill_to: dt.date | None = None                    # the rows `fill` adds for a date key reach this day, past `period` (the periods a
                                                      # forecast fills): rows only, every measure still reads `period`
    per: tuple[str, ...] = ()                         # keys of `by` that a nested measure groups by: a trim does not rank within them
    left_out: bool = False                            # a dimension from a measure by entity: a base measure that leaves an entity out
                                                      # (a trim, a filter on the entity's own dimensions) is empty for it, not 0
    whole: bool = False                               # a series: the column WHOLE, true in a row where every measure is whole
    frame: tuple[str, tuple[int, ...]] | None = None  # the groups of a nested measure with a window over dates: the CTE (of a statement
                                                      # around this one) with the calendar keys of the answer's rows, and the positions
                                                      # of `by` it has (none: no CTE): a window ends on them and makes rows
    other: tuple[int, tuple[int, ...], bool] | None = None  # the groups of a nested measure where the answer merges its small groups:
                                                      # the first n keys of `by` are the answer's, joined to its CTE `small`, the
                                                      # positions it empties, and the answer's `fill` (the rows `small` is told on);
                                                      # the rows of the small groups come merged, `__ko` 1
    spine_keys: SpineKeys | None = None               # a feature spine's keys of the day: rows of the answer (the request's one key)
    entity_rows: str | None = None                    # a feature table by the entity's key (features.py): that key of `by`; a trim (not
                                                      # one per a dimension) ranks every entity together, not each in its own row, and
                                                      # a base measure that leaves an entity out (a trim, a condition on its own
                                                      # dimensions) is empty for it in every row, not 0 (SEMANTICS section 13)
    cells: tuple[str, ...] = ()                       # cohort keys of the answer that a measure counted here leaves out (@total): a row
                                                      # by a step of life is judged in the cell of its own cohort by them too
    log_scale: bool = False                           # `intervals: {scale: log}`: the delta method on the logarithm (noise_log.py)
    influence: bool = False                           # with `intervals`: the statement gives each unit's influence on the first
                                                      # measure per row, not the answer (a difference's intervals, difference_noise.py)
    marked: bool = False                              # ... and whether a value of the unit's rows goes into it (noise_small.py)
    mature: tuple[str, ...] = ()                      # cohort keys of `by` that are the groups of a nested measure (per: cohort_month):
                                                      # a cohort counts in a life window once the whole of it has lived the window
    like_by: tuple[str, ...] = ()                     # a total or subtotal row: the `by` of the whole answer, whose date-key cells
                                                      # @same_entities(all) reads (the same set of entities in every row)

    rank_guards: bool | None = None                   # whether trims rank by the values the guards show, where a statement reads the rows or the entities'
                                                      # values of a measure without its guard (`guards` false) for a request that has them; None: as `guards`

    @property
    def ranks_guarded(self) -> bool:
        """Whether an entity that the guard of a trim's measure hides has no score."""
        return self.guards if self.rank_guards is None else self.rank_guards

    def reads(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The dimensions of the breakdown and those the filters read: what a fact with `unlinked: whole`
        takes whole when it cannot reach them (the resolver's `request`)."""
        return self.by, (*(d for d, _ in self.filters), *(d for w in self.filter_trees for d in w.dims()))


def interval_names(measures: Any) -> tuple[str, ...]:
    """The columns of the 95 % intervals of the measures, low then high after each measure, in their order."""
    return tuple(f"{m}{end}" for m in measures for end in (LOW, HIGH))


def values_only(q: Query, exact: bool = True) -> Query:
    """The request as an operator over its values reads it (a split, a difference, a feature table): the values of its
    `approximate` measures, without the columns of the sketches' errors; `exact`: not rounded by the measures' `round`
    (a feature table and a series show them, so there they are)."""
    q = replace(q, exact=exact)
    return replace(q, ranges=False) if q.approximate and q.sample is None and q.intervals is None else q


def interval_columns(q: Query) -> tuple[str, ...]:
    """The columns of the intervals an answer has after its measures (with `sample`, `intervals` or `approximate`; none without), and in
    a sampled answer the flag of the cells with few sampled entities after them (is_few_sampled), then with an error
    target the fraction read (sample_fraction)."""
    return (*(interval_names(q.measures) if q.sample is not None or q.intervals is not None or (q.approximate and q.ranges) else ()), *((FEW,) if q.sample is not None else ()),
            *((FRACTION,) if q.sampling.error is not None else ()))


def subtotal_flags(by: Any, subtotals: tuple[str, ...], sets: tuple[tuple[str, ...], ...] = ()) -> tuple[str, ...]:
    """The columns of the dimensions some subtotal row rolls up, in `by` order: those after the first subtotal's dimension;
    of subsets (a cube), those some subset leaves out."""
    if sets:
        return tuple(SUBTOTAL + d for d in by if any(d not in s for s in sets))
    return tuple(SUBTOTAL + d for d in by[list(by).index(subtotals[0]) + 1:]) if subtotals else ()


def subtotal_sets(q: Query) -> tuple[tuple[str, ...], ...]:
    """The keys of `by` each level of subtotal rows keeps (the totals row aside): `by` cut after each subtotal's
    dimension, or the subsets of a cube."""
    return q.sets or tuple(q.by[:q.by.index(s) + 1] for s in q.subtotals)


def subtotaled(q: Query) -> bool:
    """Does the request have subtotal rows (along `by`, or over subsets of it)?"""
    return bool(q.subtotals or q.sets)
