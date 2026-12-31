"""The objects of a model's facts and tables: Fact with its dates, how old it may be and the changes it is derived from,
the join of a fact's way to a table (Hop), a table's sampling key and what its orphan rows are."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Literal, assert_never

from ..formula import columns_in, qualify
from .coverage import Gaps
from .moments import Moment
from .pair import Pair
from .refs import IDENT, Unit, Until, Within
from .row_zones import RowZone
from .zones import CHANGED_AT, UTC, column_at, local_time


@dataclass(frozen=True, slots=True)
class Freshness:
    """How old a fact's latest row may be (dbt's `freshness`): older than `warn_after` warns, older than `error_after` fails."""
    warn_after: dt.timedelta | None
    error_after: dt.timedelta | None


def written_at(alias: str, text: str) -> str:
    """A column, or SQL over the columns, of the row `alias` as the table holds it: an instant is an instant."""
    return f"{alias}.{text}" if IDENT.fullmatch(text) else f"({qualify(text, alias)})"


Columns = tuple[tuple[str, str], ...]           # of a table: (name, SQL over the row), the columns the model gives its rows (model/own_columns.py)
Unlinked = Literal["empty", "whole"]
TotalRead = Literal["total", "parts"]            # what a measure that does not name the column of a stored total reads
UNLINKED: tuple[Unlinked, ...] = ("empty", "whole")
Pick = Literal["max", "min", "avg"]     # of a key's rows at one moment: the one with the greatest (smallest) values, or their mean
PICKS: tuple[Pick, ...] = ("max", "min", "avg")
GroupAgg = Literal["first", "last", "min", "max", "sum", "count", "count_distinct", "end"]        # end: when the last of the group's rows of intervals ends
GROUP_AGGS: tuple[GroupAgg, ...] = ("first", "last", "min", "max", "sum", "count", "count_distinct", "end")
TAKEN: tuple[GroupAgg, ...] = ("first", "last")        # the value of one row of the group, in the order of its rows
Reset = Literal["restart", "ignore", "refuse"]     # what a reading of a counter below the one before it means
RESETS: tuple[Reset, ...] = ("restart", "ignore", "refuse")


@dataclass(frozen=True, slots=True)
class Changes:
    """A fact of intervals the engine derives from a column of another fact's rows (dbt's snapshot with the `check`
    strategy): per value of `key`, a row at each moment the values seen change, holding until the key's next change.
    The rows of `of` that pass `where` and have a key and a time are read in time order; of a key's rows at one moment
    the one with the greatest (`pick: max`) or smallest values counts, the mean of their one value (`avg`), or the last in the
    order the source fact states (`ties` there); a row starts where its values differ from the
    key's row before (an empty value is a value: a change to empty starts a row)."""
    of: str                                         # the fact whose rows carry the values (its `time`, else its date, orders them)
    key: str                                        # its column: whose values they are (a product, a customer)
    values: tuple[tuple[str, str], ...]             # (name, SQL over the fact's table): the values whose change starts a row
    pick: Pick | None                               # None: the last of them in the order the source fact states (its `ties`)
    where: str | None = None                        # SQL over the fact's table: the rows that carry a value (price > 0)

    @property
    def columns(self) -> tuple[str, ...]:
        """The columns of the derived table: the key, the moment, the values."""
        return (self.key, CHANGED_AT, *(n for n, _ in self.values))


@dataclass(frozen=True, slots=True)
class Versions:
    """The publications of a fact's records: `version` tells them apart (compared one by one), rows with the same `per` are one
    record (columns of the fact's table, or SQL over them), `lines` tell the rows of one version of it apart (none: it is one row), `values` the versions from the first to the last
    when their values do not sort so, `default` the one a request that names none reads."""
    version: tuple[str, ...]
    per: tuple[str, ...]
    lines: tuple[str, ...] = ()
    values: tuple[str | int | float, ...] = ()
    default: Literal["last", "first"] = "last"

    @property
    def columns(self) -> tuple[str, ...]:
        """The columns of the table read by `version`, `per` and `lines`."""
        return tuple(dict.fromkeys(c for x in (*self.version, *self.per, *self.lines) for c in columns_in(x)))

    @property
    def telling(self) -> frozenset[str]:
        """The columns whose values tell versions apart, in lower case: those `version` reads, but one that `per` names, the same in every version."""
        return frozenset(c.lower() for x in self.version for c in columns_in(x)) - {c.lower() for c in self.per}


@dataclass(frozen=True, slots=True)
class StoredTotal:
    """Rows of a fact that are totals of its other rows over `column`: those where it is one of `values` ("All Grades" beside each grade).
    `default`: what a measure reads that does not name the column, the total rows or the parts added up."""
    column: str
    values: tuple[str | int | float | bool, ...]
    default: TotalRead


@dataclass(frozen=True, slots=True)
class GroupColumn:
    """A column of a table of groups: an aggregate over the group's rows (those that pass `where`), or the value on the
    first (last) of them that has one."""
    name: str
    agg: GroupAgg
    expr: str | None                                # SQL over the fact's table; None: count counts the rows, end reads the fact's own end
    where: str | None = None
    skip_empty: bool = True                         # of first and last; False: the first (last) row's value, whatever it holds


@dataclass(frozen=True, slots=True)
class Groups:
    """A table derived from the rows of the fact `of`: a row per value of `per` among those that pass `where`."""
    table: str
    of: str
    per: tuple[str, ...]                            # the columns that tell its rows apart ...
    read: tuple[str, ...]                           # ... and the column of the fact's table each is: of the same name, or a value through a join (joined__person)
    columns: tuple[GroupColumn, ...]
    where: str | None = None
    order: tuple[tuple[str, bool], ...] = ()        # (SQL over the fact's table, descending): the order of a group's rows; its time when empty

    @property
    def names(self) -> tuple[str, ...]:
        """The columns of the derived table: the key, then the values."""
        return (*self.per, *(c.name for c in self.columns))


@dataclass(frozen=True, slots=True)
class TableQuery:
    """A table given by SQL: a SELECT in DuckDB's SQL over the tables `reads`, each written {table} with an alias. `columns`: None when a
    star leaves them to the database. `gathers`: a row may be made of several rows of the tables, those after as_of too."""
    table: str
    sql: str
    reads: tuple[str, ...]
    columns: tuple[str, ...] | None
    gathers: bool


@dataclass(frozen=True, slots=True)
class UnionPart:
    """The rows one table brings to a union: SQL over its columns for each column of the union, None where it has nothing to say."""
    name: str
    table: str
    columns: tuple[tuple[str, str | None], ...]     # every column of the union, in its order
    where: str | None = None


@dataclass(frozen=True, slots=True)
class TableUnion:
    """A table of the rows of several tables under one another (UNION ALL), each row with the name of its part."""
    table: str
    column: str                                     # the column that holds the part's name
    columns: tuple[str, ...]
    parts: tuple[UnionPart, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return (self.column, *self.columns)


@dataclass(frozen=True, slots=True)
class Session:
    """Sessions of the fact's rows: a column of the table the engine makes (derived_sessions.py), the key of the session a row is in."""
    name: str
    per: str                                        # the column whose rows make sessions: a user, a device
    pause: tuple[int, Within]                       # the longest time between two rows of one session; of intervals 0 too: those that overlap or touch
    cut: Literal["day"] | None = None               # day: a session ends at midnight too
    where: str | None = None                        # SQL over the fact's table: the rows that make sessions, the others are in none


@dataclass(frozen=True, slots=True)
class Counter:
    """A value of a fact's row: how much a running total grew since the reading known before it (model/counters.py)."""
    name: str
    of: str                                         # SQL over the table: the reading
    reset: Reset
    dated: bool = False                             # with the date of the reading before it (since), for a note of the gaps

    @property
    def fell(self) -> str:
        """The value of the row that is 1 where the reading is below the one before."""
        return f"{self.name}_fell"

    @property
    def since(self) -> str:
        """The date of the reading before, on a row with one that grew since."""
        return f"__since_{self.name}"


@dataclass(frozen=True, slots=True)
class SampleKey:
    """A table's sampling key: a hash function over the entity's column, to an unsigned integer of `bits` bits."""
    function: str
    bits: int


SurveyMethod = Literal["brr", "fay", "jk1", "jk2"]
SURVEY_METHODS: tuple[SurveyMethod, ...] = ("brr", "fay", "jk1", "jk2")


@dataclass(frozen=True, slots=True)
class Survey:
    """One weight of a fact and the replicate weights that go with it (none: only the weight is published)."""
    weight: str
    replicates: tuple[str, ...] = ()
    method: SurveyMethod | None = None              # how the replicates were made; None without replicates
    factor: float = 0.0                             # Fay's: a unit left out keeps this part of its weight
    waves: str | None = None                        # the column that tells samples drawn apart (a survey's waves)

    @property
    def scale(self) -> float:
        """What the sum of the replicates' squared distances from the value is multiplied by."""
        n = len(self.replicates)
        match self.method:
            case "brr":
                return 1 / n
            case "fay":
                return 1 / (n * (1 - self.factor) ** 2)
            case "jk1":
                return (n - 1) / n
            case "jk2":
                return 1.0
            case None:
                raise ValueError(f"{self.weight}: no replicate weights")
            case _ as never:
                assert_never(never)

    @property
    def words(self) -> str:
        match self.method:
            case "brr":
                return "balanced repeated replication"
            case "fay":
                return f"Fay's method, factor {self.factor:g}"
            case "jk1":
                return "the jackknife of one group left out at a time"
            case "jk2":
                return "the jackknife of pairs"
            case None:
                return "no replicate weights"
            case _ as never:
                assert_never(never)


@dataclass(frozen=True, slots=True)
class Via:
    """How a fact is read by a measure with `via`: the fact (dated as the measure is), and which role's join leads to which table."""
    of: str
    tables: tuple[tuple[str, str], ...]             # (table, the role of it whose row is read)


@dataclass(frozen=True, slots=True)
class Fact:
    name: str
    table: str
    date: str                                       # a column, or SQL over the table (as `from`, `time` and `dates` are); empty: no date
    entity: str | None = None                       # column of the fact that holds the entity key
    joins: dict[str, str] = field(default_factory=dict)   # dimension table -> column of the fact that holds its key
    time: str | None = None                         # column with the time of a row, for the order of a funnel's steps
    needs_period: bool = False                      # a huge table: a request reading it must give `period` ...
    max_period: int | None = None                   # ... of at most this many days
    interval: bool = False                          # rows that hold from `date` (the model's `from`) until an end:
    until: Until | None = None                      # "to" (the first moment it no longer holds), "last_day" (its last day), "until_next"
    end: str | None = None                          # SQL over the table for to / last_day; for until_next, the column of the key
    open: dt.date | None = None                     # a value of to / last_day that also means "still open" (9999-01-01)
    latest_end: str | None = None                   # SQL over the table ({dimension} placeholders): an open row stops holding there
    observed_from: dt.date | None = None            # the first day the fact's data is complete: a state is empty before it, not after
    previous: tuple[tuple[str, str], ...] = ()      # (name, SQL over the table): the value in the entity's previous row (by date, time)
    next: tuple[tuple[str, str], ...] = ()          # (name, SQL over the table): the value in the entity's next row (by date, time)
    dates: tuple[tuple[str, str], ...] = ()         # (name, column or SQL): other dates of a row a measure may follow (`date: refunded`)
    of: str | None = None                           # the fact whose rows these are, dated by another of its `dates` (orders__refunded)
    order_by: tuple[str, ...] = ()                  # ... and the columns that order an entity's rows for `previous` there (its date, time)
    watermark: str | None = None                    # SQL, an aggregate over the table or a constant: the last day of its data (nothing known after it)
    zone: str = UTC                                 # the model's time zone, and the columns of the table that hold instants
    zoned: frozenset[str] = frozenset()             # (TIMESTAMP WITH TIME ZONE): `date` and `time` among them are read as local times
    own: tuple[RowZone, ...] = ()                   # the columns of the table on clocks of their own (`zone`), instants or not: in none of `zoned`
    end_instant: str | None = None                  # the column of instants `to` names, or its SQL that is a moment: `end` holds SQL that reads its wall clock
    moments: tuple[Moment, ...] = ()                # of `date`, `time` and `to` written as SQL, those that are moments (coalesce(closed_at, opened_at))
    loaded_at: str | None = None                    # SQL over the table: the time a row was loaded (dbt's loaded_at_field), in UTC
    freshness: Freshness | None = None              # how old its latest row may be (dbt's freshness): contracts
    changes: Changes | None = None                  # a fact derived from the changes of another fact's column: its table is derived
    previous_per: tuple[str, ...] = ()              # the columns whose rows `previous` and `next` go along (the entity's when none)
    ties: tuple[tuple[str, bool], ...] = ()         # (SQL over the table, descending): the order of a key's rows at one moment (row_order.py)
    skips_empty: frozenset[str] = frozenset()       # the names of `previous` and `next` read on the nearest row that has a value
    fits: tuple[tuple[str, str], ...] = ()          # (name of a value of `previous`, `next` or `row_number`, its `where`): which rows it is read among
    row_number: tuple[tuple[str, tuple[str, ...]], ...] = ()     # (name, columns): the row's number among those with the same values of them
    pairs: tuple[Pair, ...] = ()                    # what the row has of the other rows a condition over the two joins to it (model/pairs.py)
    counters: tuple[Counter, ...] = ()              # running totals read now and then: what each grew by is a value of the row
    unlinked: Unlinked = "empty"                    # a dimension of the request it cannot reach: empty (NO_LINK), or its value over all of it
    grain: Unit | None = None                       # the calendar period a row stands for (a monthly statement); None: its day
    latest: bool = False                            # watermark: true, the day of the latest row (with a grain, the end of its period)
    gaps: Gaps = "zero"                             # a period without any row of the fact: 0, or empty (nothing was loaded)
    ahead: bool = False                             # rows known before their day (a plan, a budget): as_of does not cut them
    not_null: tuple[str, ...] = ()                  # columns never empty in the table (dbt's test, `check` counts them): no note of rows without
    caveat: str = ""                                # the author's warning, a note on every answer that reads it (caveats.py)
    uncut: bool = False                             # a copy a sampled request reads in full (sketches.with_whole_counts): its distinct counts
    versions: Versions | None = None                # several publications of a record: which rows are one, which version is read
    via: Via | None = None                          # the fact `of`, some tables of dimensions reached by another relationship (model/via.py)
    sessions: tuple[Session, ...] = ()              # columns the engine adds to the table: the session of a row
    sample_by: SampleKey | None = None              # the table's own sampling key (ClickHouse's SAMPLE BY), a hash of the entity's column
    stored_totals: tuple[StoredTotal, ...] = ()     # the rows of its table that are totals of the others, never added up with them (model/total_rows.py)
    needs_one: tuple[str, ...] = ()                 # columns whose values are rows of different kinds: a measure reads one value of each
    survey: tuple[Survey, ...] = ()                 # a survey's: the weights of its rows, each with its replicate weights (model/survey.py)
    guests: int | None = None                       # its rows without an entity, by the data profile (noise_range.signed); None: not known
    nobodys: bool = False                           # `entity: null` is written: its rows are no entity's on purpose (undeclared.py)

    @property
    def sequence(self) -> tuple[str, ...]:
        """The columns whose rows `previous` and `next` go along: `previous_per`, else the entity (none without either)."""
        return self.previous_per or ((self.entity,) if self.entity else ())

    @property
    def bounded(self) -> bool:
        """Whether the fact may be known up to an earlier day than as_of: its last day of data, the end of its last whole period."""
        return self.watermark is not None or (self.grain is not None and not self.ahead)

    @property
    def looks_ahead(self) -> bool:
        """Whether a row reads rows that may come after it, which are not known before they are there."""
        return bool(self.next or self.pairs)

    @property
    def neighbours(self) -> tuple[tuple[str, str], ...]:
        """The values of the entity's row before and after (`previous`, `next`): columns its measures read."""
        return (*self.previous, *self.next)

    @property
    def along(self) -> tuple[tuple[str, str], ...]:
        """What is read of the other rows of `sequence`, (name, SQL): the neighbours' values and the counters' readings."""
        return (*self.neighbours, *((c.name, c.of) for c in self.counters))

    @property
    def row_values(self) -> tuple[str, ...]:
        """The names a row of the fact has beside the table's columns, read off the rows around it (model/neighbours.py)."""
        return (*(n for n, _ in self.neighbours), *(n for n, _ in self.row_number), *(p.name for p in self.pairs), *(n for c in self.counters for n in (c.name, c.fell)))

    @property
    def clock(self) -> str:
        """The column that orders the rows in time: `time`, else `date` (a timestamp there keeps the order within a day)."""
        return self.time or self.date

    def start(self, alias: str) -> str:
        """The row's date (a column, or SQL over the table: `coalesce(resolved_at, updated_at)`) on the row `alias`;
        a column that holds instants as its wall-clock time in the model's zone (SQL over one was converted when loaded, model/zones.py).
        A fact without a date: an empty date, on every row."""
        return self.local(alias, self.date) if self.date else "CAST(NULL AS DATE)"

    def local(self, alias: str, text: str) -> str:
        """A moment of the row `alias` the model wrote as a column or as SQL (`date`, `time`): its wall-clock time in the model's zone, a
        column on a clock of its own as that clock shows it."""
        if (own := self.own_zone(text)) is not None:
            return f"{alias}.{own.local_name}"
        return column_at(alias, text, self.zone, self.zoned) if IDENT.fullmatch(text) else written_at(alias, text)

    def own_zone(self, column: str | None) -> RowZone | None:
        """The zone of a column of the table on a clock of its own, None for any other and for SQL."""
        return next((z for z in self.own if z.column == column), None)

    def utc(self, alias: str, column: str | None) -> str | None:
        """A moment that is an instant (a column of `zoned` or on a clock of its own, named alone) on the row `alias`, as its wall clock in
        UTC; None for a time on the wall."""
        if (own := self.own_zone(column)) is not None:
            return f"{alias}.{own.utc_name}"
        if (sql := next((m for m in self.moments if m.wall == column), None)) is not None:
            return f"({qualify(sql.utc, alias)})"
        return local_time(f"{alias}.{column}", UTC) if column in self.zoned else None

    def instant(self, alias: str, text: str) -> str:
        """A moment of the model that is an instant, as the table holds it."""
        return written_at(alias, next((m.raw for m in self.moments if m.wall == text), text))

    def ended(self, alias: str) -> str | None:
        """The row's `to` that is an instant, as its wall clock in UTC; None for any other end."""
        return None if self.end_instant is None else self.utc(alias, self.end_instant)

    def ordered(self, alias: str, text: str) -> str:
        """A moment as the rows are ordered by it: as the table holds it, or in UTC where every row has a clock of its own."""
        if any(m.wall == text for m in self.moments):
            return self.instant(alias, text)
        return written_at(alias, text) if (own := self.own_zone(text)) is None or own.held == "instant" else f"{alias}.{own.utc_name}"

    @property
    def instants(self) -> frozenset[str]:
        """The columns of the table that hold instants, whichever clock they are read on."""
        return self.zoned | {z.column for z in self.own if z.held == "instant"}

    def moment(self, alias: str) -> str:
        """The row's time on the row `alias`: `time`, else its date (start)."""
        return self.local(alias, self.time) if self.time else self.start(alias)

    def clock_of(self, column: str) -> str:
        """`clock` read from a column of that name (the fact's rows in a CTE), as its local time when it holds instants."""
        return local_time(column, self.zone) if self.clock in self.zoned else column


@dataclass(frozen=True, slots=True)
class Hop:
    """One join on a fact's way to a table: the rows of `to` whose `key` equals the column `column` of `frm`."""
    frm: str
    column: str
    to: str
    key: str

Orphans = Literal["warn", "fail", "accept"]     # what the contract of a table's references says of rows that find no row of it
