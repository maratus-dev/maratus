"""What compiling a request gives (Compiled), with the rollups it met (RollupUse) and the columns it compares (Use)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Literal, assert_never

from .filter_values import Probe
from .key_labels import LabelRule
from .model import Hop, Shift
from .row_notes import NO_CHECKS, RowChecks

RollupVerdict = Literal["read", "smaller_read", "stale", "not_built", "not_fit"]


@dataclass(frozen=True, slots=True)
class RollupUse:
    """How a measure in its context met a rollup that holds it: read from it, or not, and why (what Looker writes as
    comments in its SQL tab). Information for whoever tunes the model, not a note of the answer: a rollup that is not
    read changes no number, the rows give the same."""
    measure: str                # the measure in its context, as a request names it (revenue@paid)
    rollup: str
    verdict: RollupVerdict
    why: str = ""               # why it is not read; when it is, what is read next to it (the fact's rows after the day it was built as of)
    rows: str = ""              # the rows of the answer it is about: empty for the rows of the breakdown, else "the totals row", ...

    def __str__(self) -> str:
        where = f" ({self.rows})" if self.rows else ""
        match self.verdict:
            case "read":
                return f"{self.measure}{where}: read from {self.rollup}" + (f" {self.why}" if self.why else "")
            case "smaller_read" | "stale" | "not_built" | "not_fit":
                return f"{self.measure}{where}: not read from {self.rollup}: {self.why}"
            case _:
                assert_never(self.verdict)


@dataclass(frozen=True, slots=True)
class Use:
    """A column a statement compares (compared.py): `name` as a note says it (a dimension, or table.column), `number`:
    compared with a number; `text`: compared as text (a breakdown, a filter; a condition with a text literal)."""
    name: str
    table: str
    expr: str
    number: bool = False
    text: bool = True


@dataclass(frozen=True, slots=True)
class Lived:
    """A measure of rows with an entity, as an instance of the statement (lives_end.py): `window`, its days of life by name and the last of them;
    `steps`, the steps of life it is broken down by; neither: counted without days of life."""
    shown: str
    fact: str
    last: dt.date                               # the last cohort day the request asks for
    window: tuple[str, int] | None = None
    steps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ShiftedFact:
    """What tells whether a shift leaves out rows of a fact (idle_shifts.py): `name`, the fact whose latest row says it (None: it always does, a fact read up to its own
    last day of data; empty: only the lives do), `starts`, over a life window, the facts whose latest row is the last day a life starts on, `lived`, the days one must have lived."""
    name: str | None
    starts: tuple[str, ...] | None
    lived: int


@dataclass(frozen=True, slots=True)
class Shifted:
    """A shifted measure of the request (idle_shifts.py)."""
    shown: str                                  # revenue@shift(-1, month)
    plain: str                                  # ... without its shift
    shift: Shift
    words: tuple[str, ...]                      # the comparisons (@delta, @relative_change) it is a side of, as written
    facts: tuple[ShiftedFact, ...]
    free: bool                                  # no `period` cuts it
    moved: tuple[str, ...]                      # the keys it is broken down by that read the day a row is moved to (month)
    dated: tuple[str, ...]                      # ... and those that read the row's own date (a column of a joined table of dates)
    cohorts: bool                               # over a life window, whose days are given as cohorts
    filtered: tuple[DatedFilter, ...]           # the filters on what the row's own date says


@dataclass(frozen=True, slots=True)
class DatedFilter:
    """A filter on a dimension read from the row's own date (`cal_month`) under a shift, which reads the rows of the days `first` (None: any) to `last`."""
    dimension: str
    since: dt.date                              # the first day the filter keeps
    first: dt.date | None
    last: dt.date
    cuts: bool                                  # it keeps out rows the shift reads


Window = tuple[str, dt.date, tuple[str, ...]]      # a value per entity counted in days of its own: its name, their last day known by as_of, the facts it reads
Beside = tuple[str, str, dt.date, dt.date]       # a measure that reads days outside `period`: its fact, the measure as a request names it, the first and the last day it reads
Apart = tuple[str, bool]      # a fact read for values per entity alone, not in the request's period; true: one of them counts every day up to as_of


@dataclass(frozen=True, slots=True)
class Compiled:
    sql: str
    columns: tuple[str, ...]
    notes: tuple[str, ...]
    keys: tuple[str, ...]               # the columns of the breakdown (`by`), the rest are measures and the flags
    as_of: dt.date                      # the day the answer is as of (given, or today minus the model's as_of_lag)
    period: tuple[dt.date, dt.date] | None = None   # the dates of `period` and `cohort`, a relative one ("last 3 months") resolved
    cohort: tuple[dt.date, dt.date] | None = None
    snapshot: int | None = None         # the snapshot of the data the answer reads (time travel), when the request gives one
    anchor: str | None = None           # the anchor the request chose (a name of entity.anchors); None: the model's default
    entity: str | None = None           # the entity the request picked (a name of the model's entities); None: the model's `entity`
    flags: tuple[str, ...] = ()         # the columns that mark total rows: is_total_<dimension> (subtotals), then is_total
    # how people read the keys of a bracketed step of life of `by`: column -> ((1, "1-6"), ...); the rows keep the key
    labels: dict[str, tuple[tuple[Any, str], ...]] = field(default_factory=dict)
    rollups: tuple[RollupUse, ...] = ()  # every measure and each rollup that holds it: read, or not and why (empty: no rollup may be read)
    probe: Probe | None = None           # the statement `run` sends: the answer and its filter values looked for in the data
    joins: tuple[str, ...] = ()          # the keyed tables the statement reads (recorded.py): KEY_REPEATED, KEYS_NOT_CHECKED
    reads: tuple[tuple[str, bool], ...] = ()   # (fact, whether it is counted per entity) of the measures: the data profile's notes
    summed: tuple[tuple[str, str], ...] = ()   # (fact, measure) of the flows' sums and counts of facts of events added up over rows of several days, and of
                                               # the sums and averages of facts of intervals
    known_as_of: dt.datetime | None = None     # the moment (UTC) whose loaded rows the answer reads, when the request gives one
    experiment: Any = None               # a request of an experiment: how `run` reads its answer (experiments.Plan)
    filtered: tuple[tuple[str, Hop, tuple[str, ...]], ...] = ()   # the (fact, join, dimensions) of the request's filters that keep no row the join finds none for
    uncounted: tuple[tuple[str, Hop], ...] = ()   # the (fact, join) whose orphans the statement does not count: the profile's say (data_notes.py)
    compared: tuple[Use, ...] = ()       # the columns the statement compares (compared.py): the profile's notes of their types and collation
    lookups: tuple[str, ...] = ()        # facts the statement looks a value up in (a state, a first or last value)
    # (fact, the dimensions from a measure, a value per entity, its rows are filtered or broken down by): the rows without one are told of
    entity_values: tuple[tuple[str, tuple[str, ...]], ...] = ()
    parts: tuple[tuple[str, tuple[str, ...]], ...] = ()              # of each fact on a union, the parts the answer counts (union_reads.py): the profile's notes of one that skipped a month
    windows: tuple[Window, ...] = ()     # the values per entity counted in days of their own (days_read.py): the profile's note of data that ends inside them
    lived: tuple[Lived, ...] = ()        # the measures of rows with an entity, with their days of life (lives_end.py): the profile's note of data that ends inside them
    shifted: tuple[Shifted, ...] = ()    # the shifted measures (idle_shifts.py): the note of a shift that brings no other period into a row
    in_lives: tuple[str, ...] = ()       # the facts a measure counts by the cohort or the day of life of their rows, which a row without a date has none of
    # (fact, the anchor's column) of those counted from the anchor's day on: a row dated before it is in no cohort and no day of life from 0
    from_anchor: tuple[tuple[str, str], ...] = ()
    own_dated: tuple[tuple[str, str], ...] = ()     # (fact without an entity, measure) counted in a cohort or a life window by the rows' own dates (undeclared.py)
    apart: tuple[Apart, ...] = ()        # the facts no measure of the answer counts in its period: their own days are told of, not the period's
    beside: tuple[Beside, ...] = ()      # the measures that read days outside `period`, by a shift or a window (gaps_beside.py): the profile's note of a gap there
    told: tuple[tuple[str, str, tuple[str, ...]], ...] = ()     # (fact, measure, the columns its rows are told apart by): the profile's TOTALS_LIKELY (totals_likely.py)
    ends: tuple[str, ...] = ()           # the facts of intervals a measure reads the ends of (not its starts alone): ROWS_UNORDERED (unordered.py)
    checks: RowChecks = NO_CHECKS        # the measures whose rows `run` looks at (row_notes.py)
    # the keys the statement relies on (`campaigns.id`): one that repeats counts the rows joined to it more than once. For whoever runs or keeps the SQL
    # elsewhere: it is not checked there, nor after a load
    assumes: tuple[str, ...] = ()
    label_rules: dict[str, LabelRule] = field(default_factory=dict)     # what names the keys of `by` that `labels` does not list, once the rows are read (key_labels.py)
