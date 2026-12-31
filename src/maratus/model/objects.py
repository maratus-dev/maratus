"""Model, the whole of a model with its joins, and every object of a model under one name (they live in entities, facts,
dimensions, measures, saved, stored and error)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeAlias

from ..formula import at_as_of, reads_as_of
from .calendars import PLAIN, Calendar
from .dimensions import (
    DEPTH,
    DISTANCE,
    HIERARCHY_COLUMNS,
    IS_LEAF,
    NODE,
    AroundRequest,
    Bins,
    Code,
    Counting,
    Dimension,
    EvenBins,
    FixedDates,
    Hierarchy,
    Parameter,
    ValueType,
    counting_spec,
)
from .entities import Axis, Entity
from .error import ModelError
from .facts import (
    GROUP_AGGS,
    PICKS,
    TAKEN,
    UNLINKED,
    Changes,
    Columns,
    Fact,
    Freshness,
    GroupColumn,
    Groups,
    Hop,
    Orphans,
    Pick,
    SampleKey,
    Session,
    TableQuery,
    TableUnion,
    UnionPart,
    Unlinked,
    Via,
)
from .joined import Joined
from .measures import DAY, DAY_READS, ConvertTime, Exclusion, Funnel, Measure, Modifier, value_dims
from .refs import CALENDAR_STEPS, LIFE_GRAINS, AxisUnit, Step, each_of
from .row_zones import RowZone
from .saved import SAVED_KINDS, Control, DateSteps, Experiment, Saved
from .stored import ROLLUP_AGGS, ROLLUP_MEASURE_AGGS, Rollup, RollupAgg, StoredSample, Whole
from .zones import CHANGED_AT, UTC, today

__all__ = [
    "CHANGED_AT",
    "DAY",
    "DAY_READS",
    "DEPTH",
    "DISTANCE",
    "GROUP_AGGS",
    "HIERARCHY_COLUMNS",
    "IS_LEAF",
    "NODE",
    "PICKS",
    "ROLLUP_AGGS",
    "ROLLUP_MEASURE_AGGS",
    "SAVED_KINDS",
    "TAKEN",
    "UNLINKED",
    "AroundRequest",
    "Axis",
    "Bins",
    "Changes",
    "Code",
    "Control",
    "ConvertTime",
    "Counting",
    "DateSteps",
    "Dimension",
    "Entity",
    "EvenBins",
    "Exclusion",
    "Experiment",
    "Fact",
    "FixedDates",
    "Freshness",
    "Funnel",
    "GroupColumn",
    "Groups",
    "Hidden",
    "Hierarchy",
    "Hop",
    "Measure",
    "Model",
    "ModelError",
    "Modifier",
    "Orphans",
    "Parameter",
    "Pick",
    "Repeats",
    "Rewritten",
    "Rollup",
    "RollupAgg",
    "SampleKey",
    "Saved",
    "Session",
    "StoredSample",
    "TableQuery",
    "TableUnion",
    "UnionPart",
    "Unlinked",
    "ValueType",
    "Via",
    "Whole",
    "counting_spec",
    "value_dims",
]


@dataclass(frozen=True, slots=True)
class Placed:
    """A model's text and its parameters read in it where no literal of SQL stands (model/params.py)."""
    raw: dict[str, Any]
    names: tuple[str, ...]
    chosen: str | None = None              # the one of its `entities` it is read for, and what that leaves out (load._build)
    lost: dict[str, str] | None = None


Number: TypeAlias = Literal["exact", "double"]       # how a column holds numbers: whole numbers and decimals exactly, or as doubles


@dataclass(frozen=True, slots=True)
class Repeats:
    """A table whose key repeats in the data (the profile's word): every statement reads it one row per key (one_row.py)."""
    booleans: frozenset[str]               # its columns of true and false, compared as 0 and 1
    own: bool                              # its key repeats as it is kept, ...
    compared: dict[tuple[str, str] | None, str]     # ... or as a join from (table, its column) compares it: that join -> the key converted (SQL on __r);
    #                                        None: any reading of the entity's table (join_types.py)
    entity: bool                           # the entity's table: read so as a fact too, an entity being one


@dataclass(frozen=True, slots=True)
class Hidden:
    """A column no request may read: its name as written, and why it is one when the model does not say it itself (made of customers.email)."""
    name: str
    why: str = ""


@dataclass(frozen=True, slots=True)
class Rewritten:
    """A fact's table (a bridge) whose `column` names the entity as text beside a number, or as a number beside a rounded one, where two values are one."""
    column: str
    sql: str                               # the column in the writing all of them share, on the row __r
    others: tuple[str, ...]                # the table's other columns by the catalog; none on DuckDB, which replaces one in a star


@dataclass(frozen=True, slots=True)
class Model:
    name: str
    tables: dict[str, str | None]       # table -> primary key column (None when nothing joins to it)
    facts: dict[str, Fact]
    dimensions: dict[str, Dimension]
    measures: dict[str, Measure]
    modifiers: dict[str, Modifier]
    entity: Entity | None = None
    sources: dict[str, str] = field(default_factory=dict)   # role -> the table it is a role of (acq_campaigns -> campaigns)
    physical: dict[str, str] = field(default_factory=dict)  # model table -> the physical table its `source` names (with schema)
    controls: dict[str, Control] = field(default_factory=dict)   # name -> a request checked against a query written by hand
    as_of_lag: int = 1                  # a request without as_of is answered as of today minus this many days
    funnels: dict[str, Funnel] = field(default_factory=dict)
    saved: dict[str, Saved] = field(default_factory=dict)   # name -> a request `materialize` writes out
    min_group: str | None = None        # a condition over measures; rows of a breakdown failing it are merged into one row
    rollups: dict[str, Rollup] = field(default_factory=dict)   # name -> a pre-aggregated table the compiler may read
    samples: dict[str, StoredSample] = field(default_factory=dict)   # name -> a sample of the entities kept in tables
    joins: dict[str, dict[str, str]] = field(default_factory=dict)   # table -> {table it joins: its column holding that one's key}
    bridges: frozenset[str] = frozenset()   # tables with several rows per key (a product's categories): `bridge` instead of `key`
    bridge_weights: dict[str, str] = field(default_factory=dict)   # weighted bridges: table -> the column of each row's share (sums to 1 per key)
    routes: dict[str, dict[str, tuple[Hop, ...]]] = field(default_factory=dict)   # fact -> table -> the joins that reach it
    parameters: dict[str, Parameter] = field(default_factory=dict)   # name -> a value the request chooses (the report currency)
    calendar: Calendar = PLAIN          # the first day of the week, a fiscal year, a retail calendar: the periods of `by`, shifts, windows
    timezone: str | None = None         # the zone of the days (an IANA name): UTC when None, and today is the machine's date
    zoned: dict[str, frozenset[str]] = field(default_factory=dict)   # table -> its columns that hold instants (TIMESTAMP WITH TIME ZONE)
    row_zones: dict[str, tuple[RowZone, ...]] = field(default_factory=dict)   # table -> its columns on clocks of their own (model/row_zones.py)
    columns: dict[str, Columns] = field(default_factory=dict)   # table -> the columns the model gives its rows, SQL over them (model/own_columns.py)
    joined: dict[str, tuple[Joined, ...]] = field(default_factory=dict)   # table -> the columns its rows have through their joins (model/joined.py)
    # ("measure", name), ("dimension", name) -> the form in its SQL that takes the time between two moments by the clocks on the wall (model/moments.py)
    by_clocks: dict[tuple[str, str], str] = field(default_factory=dict)
    clock_values: frozenset[str] = frozenset()     # base measures whose value is what the clock of a moment shows: the least, the greatest of a column of them
    missing: dict[str, dict[str, tuple[Code, ...]]] = field(default_factory=dict)   # table -> column -> the values that mean no answer (missing.py)
    # a table (by its `source`) -> its columns no request may read, by their names in lower case (model/private.py)
    private: dict[str, dict[str, Hidden]] = field(default_factory=dict)
    orphans: dict[str, Orphans] = field(default_factory=dict)   # table -> what rows pointing to no row of it are (warn when absent)
    defined: tuple[str, ...] = ()       # measures a request's `define` added (define.py): in no model
    # the model as written, its SQL not yet read in a zone: a request in another zone reads it in that one (zones.at_zone)
    unzoned: Model | None = field(default=None, compare=False, repr=False)
    # the model as written with a marker where a parameter is read (model/params.py): a request choosing another value reads that one
    unbound: Model | None = field(default=None, compare=False, repr=False)
    # the model's text, when a parameter is read where no marker can stand (the length of a window): a request choosing another value reads it again
    placed: Placed | None = field(default=None, compare=False, repr=False)
    experiments: dict[str, Experiment] = field(default_factory=dict)   # name -> an A/B test (docs/design/experiments.md)
    # name -> the model an experiment's request is compiled against: the exposure an anchor, the variant a dimension (model/experiments.py)
    trials: dict[str, Model] = field(default_factory=dict, compare=False, repr=False)
    trial: Experiment | None = None     # in such a model: its experiment, whose exposures the entity's rows carry (derived.py)
    hierarchies: dict[str, Hierarchy] = field(default_factory=dict)   # role -> its hierarchy; the role is a bridge by the column NODE

    groups: dict[str, Groups] = field(default_factory=dict)   # table -> the groups of a fact's rows it is made of (model/groups.py)
    unions: dict[str, TableUnion] = field(default_factory=dict)   # table -> the tables whose rows it holds (model/unions.py)
    # the model's other entities (`entities`): name -> the model a request that picks it is compiled against (model/choices.py)
    entities: dict[str, Model] = field(default_factory=dict, compare=False, repr=False)
    other: str | None = None            # in such a model: the name of the model's own `entity`, ...
    lost: dict[str, str] = field(default_factory=dict, compare=False, repr=False)   # ... what the model leaves out: name -> why
    unnamed: tuple[str, ...] = ()       # ... and the facts whose rows name another entity and not this one
    queries: dict[str, TableQuery] = field(default_factory=dict)   # table -> the SELECT whose rows it holds (model/queries.py)
    read_to: dt.date | None = None      # the request's as_of (at()): a table of groups is made of the rows known by then
    repeats: dict[str, Repeats] = field(default_factory=dict)   # table whose key repeats in the data -> how it is read (one_row.py); empty over clean data
    rewritten: dict[str, Rewritten] = field(default_factory=dict)   # table whose column that names the entity is read in one writing (join_types.py)
    numbers: dict[str, dict[str, Number]] = field(default_factory=dict)     # table -> column a state adds up -> how it holds numbers, where the profile told (number_kinds.py)

    def default_as_of(self) -> dt.date:
        """as_of of a request without one: the last complete day, today (in the model's zone) minus as_of_lag."""
        return today(self.timezone) - dt.timedelta(days=self.as_of_lag)

    def source(self, table: str) -> str:
        """The physical table behind a model table: itself, or the table it is a role of."""
        return self.sources.get(table, table)

    def derived(self, table: str) -> Fact | None:
        """The fact of changes whose table this is (a table the engine derives from another fact's rows), None for a
        table of the database."""
        return next((f for f in self.facts.values() if f.changes is not None and f.table == table), None)

    def grouped(self, table: str) -> Groups | None:
        """The groups of a fact's rows this table (or a role of it) is made of, None for any other table."""
        return self.groups.get(self.source(table))

    def united(self, table: str) -> TableUnion | None:
        """The union this table (or a role of it) is, None for any other table."""
        return self.unions.get(self.source(table))

    def queried(self, table: str) -> TableQuery | None:
        """The SELECT this table (or a role of it) is given by, None for any other table."""
        return self.queries.get(self.source(table))

    def inputs(self, table: str) -> tuple[str, ...] | None:
        """The tables a union or a table given by SQL is made from, None for any other table."""
        if (u := self.united(table)) is not None:
            return tuple(p.table for p in u.parts)
        return None if (q := self.queried(table)) is None else q.reads

    def behind(self, table: str) -> tuple[str, ...]:
        """The tables a union or a table given by SQL is made from, and so on down; itself for any other."""
        made = self.inputs(table)
        return (self.source(table),) if made is None else tuple(dict.fromkeys(x for t in made for x in self.behind(t)))

    def is_derived(self, table: str) -> bool:
        """Whether the engine makes the table from a fact's rows (a fact of changes', a table of groups): it is in no catalog."""
        return self.grouped(table) is not None or self.derived(table) is not None

    def sessions_in(self, table: str) -> tuple[tuple[Fact, Session], ...]:
        """The sessions the engine makes of the table's rows, each with the fact that says them: columns every reading of the table has."""
        return tuple((f, s) for f in self.facts.values() if f.table == table and f.of is None for s in f.sessions)

    def adds_to(self, table: str) -> bool:
        """Whether the engine adds columns to the rows of the table: SQL over them, values of the tables they join, moments of clocks of their own, sessions."""
        return bool(self.columns_of(table) or self.joined.get(table) or self.zones_in(table) or self.sessions_in(table))

    def columns_of(self, table: str) -> Columns:
        """The columns the model gives the rows of the table (of the one it is a role of)."""
        return self.columns.get(self.source(table), ())

    def joined_to(self, table: str) -> tuple[str, ...]:
        """The tables the columns of the table's rows through joins are read from."""
        return tuple(dict.fromkeys(h.to for x in self.joined.get(table, ()) for h in x.hops))

    def zones_in(self, table: str) -> tuple[RowZone, ...]:
        """The columns of the table (of the one it is a role of) on clocks of their own."""
        return self.row_zones.get(self.source(table), ())

    def zoned_in(self, table: str) -> frozenset[str]:
        """The columns of the table (of the one it is a role of) that hold instants read in the model's zone."""
        held = self.zoned.get(table) or self.zoned.get(self.source(table), frozenset())
        return held - {z.column for z in self.zones_in(table)}

    def made_of(self, fact: Fact) -> Fact | None:
        """The fact whose rows the fact's own are made of (its changes, its groups), None for a fact on a table of the database."""
        if fact.changes is not None:
            return self.facts[fact.changes.of]
        return None if (g := self.grouped(fact.table)) is None else self.facts[g.of]

    def log_of(self, fact: Fact) -> Fact:
        """The fact on a table of the database whose rows a fact's own are made of (its changes, its groups), and so on down; for any other the
        fact itself, not its rows by another of their dates."""
        f = self.facts[fact.of] if fact.of else fact
        src = self.made_of(f)
        return f if src is None else self.log_of(src)

    def is_key(self, table: str, column: str) -> bool:
        """Whether the model says that the table has one row per value of the column: its key, the entity's table's, the key of its groups."""
        g, ent = self.grouped(table), self.entity
        return self.tables.get(table) == column or (ent is not None and (ent.table, ent.key) == (table, column)) or (g is not None and g.per == (column,))

    def redated(self, fact: Fact) -> Fact | None:
        """The fact whose own date the rows keep beside theirs, for a fact read by another of its dates; None for one read by its own."""
        own = None if fact.of is None else self.facts[fact.of]
        return None if own is None or (fact.via is not None and own.date == fact.date) else own

    def marked(self, fact: Fact) -> str:
        """The table a fact's `watermark` reads: its own; that of the fact its rows are made of (its changes, its groups),
        and so on down while the last day of data is that one's."""
        src = self.made_of(fact)
        if src is None:
            return fact.table
        return self.marked(src) if src.watermark == fact.watermark else src.table

    def route(self, fact: Fact, table: str) -> tuple[Hop, ...] | None:
        """The joins from a row of the fact to a table, in order (none for its own table); None when it cannot reach it."""
        return self.routes.get(fact.name, {}).get(table)

    def reachable(self, fact: Fact, dim: Dimension) -> bool:
        """Can rows of the fact be labelled with this dimension?"""
        if dim.of_facts:               # a value each fact named gives its rows
            return dim.given_by(fact) is not None
        if dim.pick:                   # the row in force for the request's value of a parameter: the same for every row
            return True
        if dim.state and not fact.date:    # the row in force at the time of the row: a row on no day has none
            return False
        if dim.state and dim.per:      # the row in force for the row's value of `per` (its currency): any fact that reaches it once
            per = self.dimensions[dim.per]
            return self.reachable(fact, per) and not self.many(fact, per)
        if dim.state:                  # the entity's row in force at the time of the row: any fact of the entity
            return bool(fact.entity and self.facts[dim.state].entity)
        if dim.take:                   # the entity's first (last) value: any fact of the entity
            return bool(fact.entity)
        if dim.over:                   # over dimensions: a fact that labels its rows with each, one value per row
            return all(self.reachable(fact, x) and not self.many(fact, x) for x in map(self.dimensions.__getitem__, dim.over))
        return self.route(fact, dim.table) is not None

    def gate(self, fact: Fact, table: str) -> Hop | None:
        """The join into the first bridge on the fact's route to the table, None when there is none."""
        n = self.bridge(fact, table)
        route = self.route(fact, table)
        return None if n is None or route is None else route[n]

    def bridge(self, fact: Fact, table: str) -> int | None:
        """The position on the fact's route to the table of the first join into a bridge: from there a row of the fact
        meets several rows (a product in several categories). None when the route has none."""
        return next((n for n, h in enumerate(self.route(fact, table) or ()) if h.to in self.bridges), None)

    def many(self, fact: Fact, dim: Dimension) -> bool:
        """Does a row of the fact have several values of the dimension (one per row of a bridge on the way)?"""
        return not dim.state and not dim.measure and not dim.take and not dim.over and self.bridge(fact, dim.table) is not None

    def weighted_bridges(self, fact: Fact, dims: Iterable[str]) -> tuple[str, ...]:
        """The weighted bridges a row of the fact meets on its way to the dimensions (`dims`), in the order of the
        routes, each once."""
        out: list[str] = []
        for d in dims:
            dim = self.dimensions.get(d)
            if dim is None:
                continue
            for h in self.route(fact, dim.table) or ():
                if h.to in self.bridge_weights and h.to not in out:
                    out.append(h.to)
        return tuple(out)

    def all_bridges(self, fact: Fact, dims: Iterable[str]) -> tuple[str, ...]:
        """The bridges (weighted or not) a row of the fact meets on its way to the dimensions (`dims`), each once."""
        out: list[str] = []
        for d in dims:
            dim = self.dimensions.get(d)
            if dim is None:
                continue
            for h in self.route(fact, dim.table) or ():
                if h.to in self.bridges and h.to not in out:
                    out.append(h.to)
        return tuple(out)

    @property
    def steps(self) -> dict[str, Step]:
        """Every step of life a request can break down by: the built-in ones (days in a step, months of the calendar) and
        the entity's own (days in a step, or brackets of days); none without an entity."""
        if not self.entity:
            return {}
        return {**{f"life_{g}": n for g, n in LIFE_GRAINS.items()}, **{f"life_{g}": u for g, u in CALENDAR_STEPS.items()}, **self.entity.steps}

    @property
    def own_keys(self) -> list[str]:
        """Names of `by` besides the calendar and the dimensions, which @total and @by take: steps of life, keys of axes."""
        return [*self.steps, *self.axes]

    @property
    def axes(self) -> dict[str, tuple[Axis, AxisUnit]]:
        """Every key of a second time axis a request can break down by (course_week -> the axis course, week); none
        without an entity."""
        return {a.key(u): (a, u) for a in self.entity.axes.values() for u in a.units} if self.entity else {}

    def at(self, day: dt.date) -> Model:
        """The model for a request as of `day`: {as_of} in the `where` of its measures and modifiers is that date (DAX's
        TODAY() is the moment of the query; here it is the request's as_of, so an answer for a past day is the same later).
        Left as it is where a fact's own last day of data may come before that day (a measure of a fact with a watermark,
        every modifier of a model with one): the statement reads the earlier of the two there (the builder's conditions).
        read_to: that day, which a table of groups is made up to and before(this month) is counted back from."""
        text = day.isoformat()
        marked = {f.name for f in self.facts.values() if f.bounded}
        measures = {n: replace(x, where=at_as_of(str(x.where), text)) for n, x in self.measures.items() if reads_as_of(x.where) and x.fact not in marked}
        modifiers = {n: replace(x, where=at_as_of(str(x.where), text)) for n, x in self.modifiers.items() if reads_as_of(x.where) and not marked}
        return replace(self, read_to=day, measures={**self.measures, **measures}, modifiers={**self.modifiers, **modifiers})

    @property
    def elapses(self) -> bool:
        """Whether a duration in hours may be elapsed time across a change of the clocks (a column of instants, in a zone
        other than UTC): two moments a day apart may then lie 23 or 25 hours apart on the wall."""
        return bool(self.row_zones) or self.timezone not in (None, UTC) and (any(f.zoned for f in self.facts.values()) or bool(self.entity and self.entity.zoned))

    def is_anchor_fact(self, fact: Fact, anchor: str | None = None) -> bool:
        """The entity table used as a fact: one row per entity, dated by the anchor (cohort size); by the anchor named
        `anchor` (one of entity.anchors) when given."""
        if self.entity is None or (self.entity.each is not None if anchor is None else each_of(anchor) is not None):
            return False                 # each event of the entity: no table has a row per life
        start = self.entity.anchors[anchor] if anchor is not None else self.entity.anchor       # None: no life, so no table has one's size
        return bool(start is not None and fact.table == self.entity.table and not fact.interval and fact.date == start)
