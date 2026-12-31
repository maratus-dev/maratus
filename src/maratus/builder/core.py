"""The core of the builder: its attributes, what an instance keeps of the request, and the interface of the topics."""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, assert_never

from sqlglot import exp

from .. import sqltree as t
from ..allowed import Allowed, _lit_t
from ..calcs_along import Together, start_t, together
from ..derived import relation
from ..dialect import DuckDB
from ..errors import Conflict
from ..filter_tree import FilterTree
from ..formula import dimensions_of, fill
from ..model import (
    DAY,
    ENTITY,
    EVERY,
    LIFECYCLE,
    PERIOD,
    STATES,
    Fact,
    Funnel,
    Hop,
    Model,
    Role,
    Rollup,
    Unit,
    before_anchor,
    value_dims,
)
from ..model.durations import seconds_in
from ..model.sources import is_table_name, source_of
from ..model.sources import relation as physical_relation
from ..notes import Note
from ..one_row import key_of, one_row_sql, written_sql
from ..recorded import record
from ..repeated import ONCE, ROWS
from ..request import Key, Query, RollupUse, chosen, inner_key
from ..resolve import Inst
from ..rows_differ import told
from ..sqltree import Piece
from .declared import _Declared
from .grains import grain_missing

if TYPE_CHECKING:
    from .noise_kinds import NoiseKind
    from .noise_tied import Ranked
    from .reranked import Rerank


class _Core(_Declared):
    """The attributes of a statement's builder, what an instance keeps of the request (breakdown, filters, period), its fact and keys;
    and, for the type checker, the methods the topics call on one another (each is defined in its topic's module)."""
    def __init__(self, model: Model, q: Query, tables: dict[str, str], dialect: DuckDB, built: dict[str, dt.date | None] | None = None,
                 key_checks: Mapping[str, int] | None = None):
        self.m, self.q, self.tables, self.d = model, q, tables, dialect.with_calendar(model.calendar)
        assert q.as_of is not None, "a statement is built as of a day"
        self.as_of: dt.date = q.as_of
        # under @each, the model whose lives start on the entity's own anchor: a dimension from a measure has a value per
        # entity, not per event, and the events are counted by their measure alone
        self.own_m = model if model.entity is None or model.entity.each is None else replace(model, entity=replace(model.entity, each=None))
        self.built = built or {}                         # rollup -> the day it was built as of (None: not built); only these are read
        self.key_checks = key_checks                     # keyed table -> rows repeating its key (None: keys not checked)
        self.version_ranks: dict[str, tuple[exp.Expr, tuple[Hop, ...]]] = {}     # a column of a fact's rows that ranks the versions of a record, the joins it reads (versions.py)
        self.rolled: dict[Inst, Rollup] = {}             # instance -> the rollup it is read from
        self.lambdas: dict[Inst, dt.date] = {}           # instance -> the day its rollup was built as of, the fact's rows after it added
        self.tails: dict[str, frozenset[str]] = {}       # rollup -> the dimensions the rows after its day are grouped by
        self.used: list[RollupUse] = []                  # each instance and every rollup that holds its measure: read, or why not
        self.by = [inner_key(model, n) for n in q.by]
        self.notes: list[Note] = []
        self.not_ranked: dict[tuple[str, str], Note] = {}      # (trim or cap, fact) -> its NOT_RANKED, whose rows the statement counts (statement_warned.py)
        self.applied: dict[str, set[str]] = {}         # fact -> dimensions whose request filters its CTE applies
        self.applied_trees: dict[str, set[int]] = {}    # fact -> the conditions of the request's `or` and `and` (positions) its CTE applies
        self.readings: dict[tuple[Any, ...], str] = {}            # (fact, read, grains, first day, shift) -> the CTE of a state's rows
        self.pieces: dict[tuple[str, tuple[Unit, ...], exp.Expr, dt.date], str] = {}     # (fact, grains, first day, last day) -> the CTE of the pieces of the calendar
        self.names: dict[str, list[str]] = {}           # CTE of a fact's rows -> its columns
        self.bridges: dict[tuple[Any, ...], str] = {}             # (CTE, values joined, conditions) -> the CTE of its rows met through bridges
        self.written: set[str] = set()                  # the CTEs of bridges already written into the statement
        self.slots: dict[tuple[Any, ...], int] = {}               # (CTE, agg, expr) -> the running totals of a state's value in that CTE
        self.apart: dict[exp.Expr, str] = {}                 # a subquery joined to rows by its key -> its CTE (see lookup())
        self.whole_rows: set[str] = set()               # CTEs of durations whose rows are numbered before they are cut (durations.py)
        self.ended: set[str] = set()                    # interval facts whose ends a dimension of a state labels (at the end)
        self.ranked: set[Inst] = set()                  # the instances that rank entities for a trim or a cap (see ranking())
        self.cut_rows: dict[str, list[str]] = {}       # a CTE of rows met through bridges whose rows are in parts -> their groups (once.py)
        self.first: tuple[exp.CTE, ...] = ()            # the CTEs a sample's cut reads (Sampling.ctes): written in the answer's statement
        self.span_ctes: dict[tuple[str, ...], str] = {}     # the rows of a state counted by their span -> the CTE that counts them (spans_told)
        self.marks: dict[str, exp.CTE] = {}                 # fact -> the CTE of its last day of data (watermark), shared with inner builders
        self.rank_per: dict[Inst, set[str]] = {}         # a ranking instance -> the dimensions whose values it ranks (a trim's `per`)
        self.orphaned: dict[str, list[tuple[str, Hop]]] = {}    # fact -> (column of its CTE, join): 1 where the row's key finds no row
        self.orphan_joins: dict[str, list[Hop]] = {}    # fact -> the joins its CTE counts, or would where the dialect counts them
        # `intervals`, an instance whose noise an inner statement gives (statement_groups.py): how it is read, the CTE of its values
        # per replicate, or why it has none; the components counted from 0 (the bootstrap adds their change to the value)
        self.kinds: dict[Inst, NoiseKind] = {}
        self.replicated: dict[Inst, str] = {}
        self.whynot: dict[Inst, str] = {}
        self.weighed: dict[Inst, str] = {}              # ... the CTE of its sums by the full weight and by each replicate
        self.redrawn: dict[Inst, str] = {}              # a weighted sum of a sample design -> the CTE of its change per replicate weight (survey.py)
        self.centred: set[str] = set()
        self.let_in: set[str] = set()                   # the components whose pulls on a threshold do not sum to 0 (a `drop_largest` trim's: thresholds.py)
        self.reranked: dict[Inst, Rerank] = {}          # ... whose trim's outliers the bootstrap ranks again per replicate (reranked.py)
        self.scored: set[str] = set()                   # the trims whose scores' parts per entity are written for it
        self.thin: set[Inst] = set()                    # ... read from an inner statement whose quantiles have no value where too few entities lie beyond
        self.scaling = True                             # a sample's values are scaled back in this statement (not in an inner one read as it is)
        self.counting = False                           # the units with a value in each nested measure's groups are counted (noise_small.py)
        self.guests: frozenset[str] = frozenset()       # the tables whose rows without an entity are named by their key, so that two parts meet on them (guests.py)
        self.gaps_told = False                          # the statement counts the growth over gaps in a counter's readings (statement_warned.py)
        self.instants: list[Inst] = []                  # by hour or minute: those that count rows at instants, a clock that is turned (clock.py)
        self.tied: dict[str, Ranked] = {}               # a reading -> the threshold its rows are cut at, whose scores may tie (noise_tied.py)
        self.grouped = False                            # an inner statement asked for its units: a group none of them is drawn in has no value
        self.drill_w: exp.Expr | None = None             # the one window of the answer row a drill reads (drill_window.py)
        self.merged = False                              # groups are merged into one row (min_group, `others`): a window makes no rows
        self.lifted = False                              # every measure of the answer lifts `period`: the rows are those without it (statement.lifts_period)
        self.emptied: frozenset[str] = frozenset()       # ... the keys of `by` that merge empties
        self.ending = False                              # a windowed part that makes rows is being written, before the rows are known (window_ends.py)
        self.drilling = False                            # the statement is the rows behind a cell, not the answer (drill.py)
        self.fact_orphans: dict[str, tuple[Hop, ...]] = {}  # fact -> the joins the answer counts orphans of (orphans.fact_orphan_hops)

    @property
    def merger(self) -> str:
        """What merges groups into one row, and how to turn it off, for a refusal: `without ...`."""
        return '`"totals": "shown"`' if self.q.of_shown else "`others`" if self.q.kept is not None else "the merged small groups of min_group (\"min_group\": false)"

    @property
    def alone_counted(self) -> bool:
        """Whether the units behind a count of values or of groups are counted, for a row where nobody is alone with one (noise_few.bare_t): in every
        statement of intervals but a sample's and the units' own (a difference's)."""
        return self.counting or (self.q.intervals is not None and self.q.sample is None and not self.q.influence)

    @property
    def fraction(self) -> float | None:
        """The request's `sample` where the statement scales its values back, None in an inner statement that leaves them."""
        return self.q.sample if self.scaling else None

    # --- the breakdown and the filters an instance keeps (@total, @ignore)
    def kept(self, i: Inst) -> list[int]:
        """Positions of the breakdown dimensions the instance is broken down by. The entity table's own measures (cohort
        size) are not broken down by a step of life: an entity is in every step it has lived, its value repeats there; the
        cohort size of another anchor (@anchor) too, in the inner statement under that anchor."""
        anchor = not self.m.measures[i.measure].nested and self.m.is_anchor_fact(self.fact(i), i.anchor)
        return [j for j, k in enumerate(self.by)
                if EVERY not in i.whole and k.name not in i.whole and (i.keep is None or k.name in i.keep) and not (anchor and k.kind == "life")]

    def filters(self, i: Inst) -> list[tuple[str, Allowed]]:
        return [(d, a) for d, a in self.q.filters if d not in i.ignore]

    def on_axes(self, i: Inst) -> list[tuple[str, Allowed]]:
        """The request's filters on keys of axes (course_week) that cut the instance: not those in its @ignore."""
        return [(d, a) for d, a in self.q.on_axes if d not in i.ignore]

    def on_parts(self, i: Inst) -> list[tuple[str, Allowed]]:
        """The request's filters on parts of a date (day_of_week) that cut the instance: not those in its @ignore."""
        return [(d, a) for d, a in self.q.on_parts if d not in i.ignore]

    def filter_trees(self, i: Inst) -> list[tuple[int, FilterTree]]:
        """(position, condition) of the request's `or` and `and` as it cuts the instance: without its parts on dimensions in
        its @ignore (a condition left with none cuts nothing)."""
        return [(k, w) for k, c in enumerate(self.q.filter_trees) if (w := c.without(i.ignore)) is not None]

    def makes_rows(self, i: Inst) -> bool:
        """Whether the instance's keys are rows of the answer: its @total and @ignore change nothing in this request. One
        with a window over dates makes those its windows hold rows for (window_ends.py), but not where the model merges small
        groups: a window has no value in the merged row. Among the groups of a nested measure (Query.frame) it makes those of each
        row's window whatever `period` (@ignore(period) moves the end of the window, and the window's days are the groups), and
        beside it an instance that lifts only `period` makes groups too, with the rows it has: the answer without `period`. So
        does one in an answer whose every measure lifts `period` (`lifted`)."""
        return (len(self.kept(i)) == len(self.by) and len(self.filters(i)) == len(self.q.filters) and [w for _, w in self.filter_trees(i)] == list(self.q.filter_trees)
                and len(self.on_axes(i)) == len(self.q.on_axes) and len(self.on_parts(i)) == len(self.q.on_parts)
                and (self.q.frame is not None or ((self.lifted or self.span(i) == self.q.period) and not (i.over_dates and self.merged))))

    def span(self, i: Inst) -> tuple[dt.date, dt.date] | None:
        """The request's `period` as it cuts the instance: none with @ignore(period)."""
        return None if PERIOD in i.ignore else self.q.period

    def told_together(self, rel: str = "") -> list[tuple[Together, exp.Expr]]:
        """The periods the keys of the breakdown tell together (calcs_along.py) and the first day of each, over an answer row's keys (of the relation `rel`)."""
        found = together(self.by, self.m.calendar)
        made: list[exp.Expr] = []
        for x in found:
            made.append(start_t(x, lambda j: t.col(f"k{j}", rel or None, quoted=False) if j < len(self.by) else t.paren(t.fresh(made[j - len(self.by)])), self.by, self.d, self.m.calendar))
        return list(zip(found, made, strict=True))

    def nest(self, i: Inst) -> bool:
        """Whether the instance is counted by an inner statement: a nested measure over a formula (or per a calendar grain,
        or per several keys), or a measure whose lives start on another anchor than the request's (@anchor)."""
        return self.m.measures[i.measure].nested or i.anchor is not None

    def ahead(self, i: Inst) -> bool:
        """Whether the instance counts a fact dated ahead (`ahead: true`, a plan): as_of does not cut its rows, nor
        empty its rows after it; `period` and the calendar keys still do (SEMANTICS section 2). Of a nested measure counted by an inner
        statement, whether one of the facts under it is: its groups are there after as_of too (statement_head.check_ahead)."""
        if i.anchor is not None:
            return False
        return any(f.ahead for f in self.facts_of(i))

    # --- which dimensions an instance needs, and whether its fact can provide them
    def fact(self, i: Inst) -> Fact:
        return self.m.facts[str(self.m.measures[i.measure].fact)]

    def dims(self, i: Inst, keys: bool = True) -> list[str]:
        """The dimensions the instance reads: of the breakdown (unless `keys` is false), the filters, its value, its conditions."""
        x = self.m.measures[i.measure]
        out = [self.by[j].name for j in self.kept(i) if self.by[j].kind == "dimension" and keys] + [d for d, _ in self.filters(i)] + list(dimensions_of(x.where))
        out += [d for _, w in self.filter_trees(i) for d in w.dims()]
        out += value_dims(x.expr)                        # the value read through a dimension: amount * {rate}
        out += [x.merge_overlaps] if x.merge_overlaps and x.merge_overlaps != ENTITY else []
        for f in i.filters:
            out.extend(self.m.modifiers[f].dims)
        if i.per and i.per[2] != ENTITY:
            out.append(i.per[2])
        if i.trim and (p := self.m.modifiers[i.trim[0]].per):    # a trim per a dimension leaves out the rows of its outlying values
            out.append(p)
        out.extend(sorted(self.rank_per.get(i, ())))     # ... which its ranking instance ranks
        if fn := self.funnel_of(i):
            out.extend(fn.dims)
        out.extend(dimensions_of(self.fact(i).latest_end))      # an open row of an interval fact stops at its latest_end
        # a state per a value of a dimension (the rate of a currency) is looked up by the row's value of that dimension
        out += [str(dim.per) for d in out if (dim := self.m.dimensions[d]).state and dim.per and not dim.pick]
        if self.m.repeats:              # a table read one row per key: which of its columns this reads (rows_differ.py)
            shown = [self.by[j].name for j in self.kept(i) if self.by[j].kind == "dimension" and keys]
            on = self.fact(i)
            for text in (*(x for d in shown for x in told(self.m, on, self.m.dimensions[d], "by")), *(x for d in out[len(shown):] for x in told(self.m, on, self.m.dimensions[d], "condition"))):
                record(text)
        return list(dict.fromkeys(out))

    def funnel_of(self, i: Inst) -> Funnel | None:
        f = self.m.measures[i.measure].funnel
        return self.m.funnels[f[0]] if f else None

    def missing(self, i: Inst) -> tuple[str, list[str]]:
        """(fact, dimensions it cannot reach) for the instance, or for its ranking instance."""
        f = self.fact(i)
        out = [d for d in self.dims(i) if not self.m.reachable(f, self.m.dimensions[d])]
        if self.role(i) == "event" or self.funnel_of(i):    # a row counted by the date of the event has no day of life
            why = " (a funnel's step)" if self.funnel_of(i) else " (counted by the date of the event)" if f.entity else ""
            out += [self.by[j].name + why for j in [*self.life_keys(i), *self.stage_keys(i)]]
        if not f.entity or self.funnel_of(i):           # a row without an entity is on no axis of one
            out += [self.by[j].name + (" (a funnel's step)" if self.funnel_of(i) else "") for j in self.axis_keys(i)]
            out += [d + (" (a funnel's step)" if self.funnel_of(i) else "") for d, _ in self.on_axes(i)]
        if not f.entity and any(self.by[j].kind == "entity" for j in self.kept(i)):
            out.append("the entity")
        if not f.date:                                  # a fact without a date: its rows are on no day (docs/design/undated-facts.md)
            no = " (it has no date)"
            out += [self.by[j].name + no for j in self.kept(i) if self.by[j].kind not in ("dimension", "entity")]
            out += [d + no for d, _ in [*self.on_parts(i), *self.on_axes(i)]]
            out += ["period" + no] if self.span(i) else []
            out += ["cohort" + no] if self.q.cohort else []
            out = list(dict.fromkeys(out))
        out += grain_missing(self, i, f)
        if i.trim and not out:
            return self.missing(i.trim[1])
        return f.name, out

    # --- pieces of SQL
    def rel(self, table: str) -> str:
        """What stands in FROM for a model table; a role reads the rows of its table. With a snapshot in the request,
        the table as of that snapshot (DuckLake's time travel), which needs a table's name, not a file or a query."""
        if (x := self.m.repeats.get(table)) is not None and x.own:
            record(ROWS + table)
        return self.rows_of(table)

    def one_rel(self, table: str, hop: Hop | None = None) -> str:
        """The table as it is read by its key (`hop`: by which join, which may compare it converted), or the entity's by itself: rel()'s relation,
        one row per key where the key is known to repeat (one_row.py)."""
        x = self.m.repeats.get(table)
        side = None if hop is None else (hop.frm, hop.column)
        if x is None or (hop is not None and hop.key != key_of(self.m, table)) or not (x.own or side in x.compared or None in x.compared):
            return self.read(table)
        record(ONCE + table)
        return one_row_sql(self.m, table, self.rows_of(table), side)

    def read(self, table: str) -> str:
        """The rows of a table, each its own: a fact's, a bridge's; the column that names the entity in one writing (join_types.py)."""
        if table not in self.m.rewritten:
            return self.rel(table)
        record(ONCE + table)
        return written_sql(self.m, table, self.rel(table))

    def rows_of(self, table: str) -> str:
        """rel() for a reading that a repeated row does not change (a last day of data)."""
        record(table)                    # the tables an answer reads, for its key notes (recorded.py)
        if (derived := relation(self.m, table, self.rel, self.d, self.tables)) is not None:     # a fact of changes: over its source's table
            return derived
        rel = physical_relation(self.m, table, self.tables)
        if self.q.snapshot is None:
            return rel
        plain = source_of(self.m, table) if table not in self.tables and self.m.source(table) not in self.tables else rel
        if not is_table_name(plain):
            raise Conflict(f"snapshot: table {table} is read from {plain!r}; time travel reads a table of a catalog by its name "
                           f"(lake.orders), not a file or a query")
        return self.d.at_version(rel, self.q.snapshot)

    # --- facts of intervals: a row holds from its `from` until its end
    def on(self, i: Inst) -> str | None:
        return self.m.measures[i.measure].on

    def state(self, i: Inst) -> bool:
        """Whether the instance reads the rows that hold on the days of each answer row (not rows on a date)."""
        return self.on(i) in STATES

    def role(self, i: Inst) -> Role:
        return "entity" if self.fact(i).entity and self.m.measures[i.measure].life else "event"

    def shifted_state(self, i: Inst, stage: bool) -> bool:
        """Whether coh() reads the cohort on the day a shifted state reads (not a stage, nor a state in a life window or of an axis)."""
        return bool(i.shift) and self.state(i) and not stage and not self.in_life(i) and not self.axis_state(i)

    def moves_cohort(self, i: Inst) -> bool:
        """Whether a shifted instance's rows are moved (not a state's) and it reads their cohort: a `cohort_` key, `cohort`,
        a cohort key of the answer it leaves out (its cell), or it is over a life window or by a step of life, whose days
        of life are those of the rows' own dates (31 January and an anchor on the 30th both move to 28 February, a day apart). Then its moved copy keeps
        the row's own anchor (__anchor0)."""
        if not i.shift or self.state(i) or self.role(i) != "entity":
            return False
        return bool(self.q.cohort or self.cohort_by(i) or self.left_cohorts(self.kept(i)) or i.life or self.life_keys(i))

    def key_dates(self, i: Inst) -> tuple[str, ...]:
        """For every calendar dimension of the breakdown, the date that puts the instance's rows in a row of the answer."""
        f, out = self.fact(i), []
        for j in self.kept(i):
            k = self.by[j]
            if k.kind in ("dimension", "stage", "axis", "entity"):
                continue
            if k.kind == "life":
                out.append("the day of life")
                continue
            cohort = k.kind == "cohort" or bool(i.life) or self.m.is_anchor_fact(f)
            out.append("the cohort date" if self.role(i) == "entity" and cohort else
                       f"the day {f.name} is read on as a state" if self.state(i) else f"the date of {f.name}")
        return tuple(out)

    def cohort_keys(self, i: Inst) -> list[int]:
        """Positions of the calendar and cohort dimensions the instance is broken down by: over a life window both read
        the cohort date."""
        return [j for j in self.kept(i) if self.by[j].calendar]

    def calendar(self, i: Inst) -> list[int]:
        """Positions of the calendar dimensions (not cohort_) the instance is broken down by: they say a row's last day."""
        return [j for j in self.kept(i) if self.by[j].kind == "date"]

    def own_keys(self, i: Inst) -> list[int]:
        """Positions of the periods of the rows' dates before the shift (PER_OWN), the groups of a nested measure."""
        return [j for j in self.kept(i) if self.by[j].kind == "own"]

    # --- the pieces every topic writes, as trees (sqltree.py, docs/design/sql-tree.md)
    def rel_t(self, table: str, as_: str) -> exp.Expr:
        """The rows of a table with an alias, as FROM reads them: rel()'s, the entity's table one row per entity."""
        x = self.m.repeats.get(table)
        return t.relation(f"{self.read(table) if x is None or not x.entity else self.one_rel(table)} AS {as_}")

    def one_rel_t(self, table: str, as_: str, hop: Hop | None = None) -> exp.Expr:
        """one_rel()'s relation with an alias, as a JOIN by the key reads it."""
        return t.relation(f"{self.one_rel(table, hop)} AS {as_}")

    def joined_t(self, hops: list[Hop] | tuple[Hop, ...], alias: dict[str, str] | None = None) -> list[exp.Join]:
        """LEFT JOINs of the tables on the way, each by its key to the column of the table before it (`alias`: another
        name for a table already in FROM)."""
        names = alias or {}
        return [t.join(self.one_rel_t(h.to, h.to, h), t.compare(hop_column(h.key, h.to), "=", hop_column(h.column, names.get(h.frm, h.frm))), "LEFT") for h in hops]

    def coh_t(self, i: Inst, day: Piece | None = None, stage: bool = False) -> exp.Expr:
        """The date the cohort window cuts: the entity's anchor (days before it belong to no cohort) or the fact's own date
        (`day`: the row's date, or the day a stage is read on). The opening of a row (`opening`) is the close of its eve:
        in a cohort when the eve is not before the anchor (its rows are dated by the row's first day); `stage`: the
        stage of the day itself, the row's first day for an opening."""
        def day_() -> exp.Expr:
            return t.col("__date", quoted=False) if day is None else t.fresh(day)

        def anchor() -> exp.Expr:
            return t.col("__anchor", quoted=False)
        if self.role(i) == "entity" and i.life and i.life.hours is not None and day is None and not stage:
            return anchor()          # the row's time decides (in_hours_t), which may lie on another day than its date: a sale after midnight
        if self.role(i) == "entity" and i.life and before_anchor(i.life):
            own = day is None and not stage and i.shift and not self.state(i)      # shifted: by its own dates
            lived = self.d.days_t(t.col("__date0", quoted=False), t.col("__anchor0", quoted=False)) if own else self.d.days_t(day_(), anchor())
            return t.case([(t.compare(lived, ">=", t.lit(i.life.first)), anchor())])
        if self.role(i) != "entity":
            return day_()
        if i.shift and (i.life or self.life_keys(i)) and day is None and not stage and not self.state(i):       # shifted: on or after its anchor in its own dates
            return t.case([(t.compare(t.col("__date0", quoted=False), ">=", t.col("__anchor0", quoted=False)), anchor())])
        if self.shifted_state(i, stage):
            return t.case([(t.compare(t.col("__rd", quoted=False), ">=", anchor()), anchor())]) if self.on(i) in ("closing", "opening") else anchor()
        return t.case([(t.compare(day_(), ">" if self.opening(i) and not stage else ">=", anchor()), anchor())])

    def own_coh_t(self, i: Inst) -> exp.Expr:
        """The cohort date of the instance's rows as they are, before a shift moved them (__date0, __anchor0 of the moved
        copy): a shift moves the dates a row is read by (its date; over a life window its cohort date, which `period` and
        the calendar keys read), not the cohort it is in, as DAX's DATEADD and PARALLELPERIOD move the date filter and
        keep every other: a `cohort_` key and `cohort` read this (SEMANTICS section 4). coh(i) when nothing is moved (a
        state reads moved days, its rows stay)."""
        if not i.shift or self.state(i) or (self.role(i) == "entity" and not self.moves_cohort(i)):
            return self.coh_t(i)
        if self.role(i) != "entity":
            return t.col("__date0", quoted=False)

        def anchor0() -> exp.Expr:
            return t.col("__anchor0", quoted=False)
        if i.life and i.life.hours is not None:
            return anchor0()
        if i.life and before_anchor(i.life):
            return t.case([(t.compare(self.d.days_t(t.col("__date0", quoted=False), anchor0()), ">=", t.lit(i.life.first)), anchor0())])
        return t.case([(t.compare(t.col("__date0", quoted=False), ">=", anchor0()), anchor0())])

    def key_t(self, i: Inst, k: Key, j: int) -> exp.Expr:
        """The expression of the key k (at j) on a row of the instance."""
        match k.kind:
            case "dimension":
                return t.col(f"__d_{k.name}")
            case "entity":
                return t.col("__entity", quoted=False)
            case "life":
                return self.step_key_t(j, bool(i.shift) and not self.state(i))
            case "axis":
                return self.axis_key_t(i, k.name)
            case "part":
                return self.part_key_t(i, k.name)
            case "clock":
                return self.clock_key_t(i, k.name)
            case "stage" if k.name.startswith(LIFECYCLE):
                return self.lifecycle_key_t(i, k.name)
            case "stage":
                day = t.col("__sd" if self.stage_days(i) else "__date", quoted=False)
                same = t.compare(self.d.trunc_t(k.grain, day.copy()), "=", self.d.trunc_t(k.grain, t.col("__anchor", quoted=False)))
                return t.case([(t.is_null(self.coh_t(i, day, stage=True)), exp.Null()), (same, t.lit("new"))], t.lit("returning"))
            case "cohort":
                return self.d.trunc_t(k.grain, self.own_coh_t(i))
            case "date":
                return self.d.trunc_t(k.grain, self.coh_t(i) if i.life else t.col("__date", quoted=False))
            case "own":                # before the shift: a cohort date over a life window, as the calendar keys
                return self.d.trunc_t(k.grain, self.own_coh_t(i) if i.life else t.col("__date0" if i.shift else "__date", quoted=False))
            case _:
                assert_never(k.kind)

    def keys_t(self, i: Inst) -> list[tuple[int, exp.Expr]]:
        """(position in the breakdown, expression) of every key the instance is broken down by."""
        return [(j, self.key_t(i, self.by[j], j)) for j in self.kept(i)]

    def value_t(self, i: Inst) -> exp.Expr:
        x = self.m.measures[i.measure]
        if i in self.rolled:
            return t.col(f"__v_{i.measure}")
        if self.running(i):
            n = self.slots[(self.origin(i), x.agg, x.expr)]
            count = t.col(f"__c{n}", quoted=False)
            return count if x.agg == "count" else t.case([(t.compare(count, ">", t.lit(0)), t.col(f"__v{n}", quoted=False))])
        weight = t.col("__w", quoted=False)
        if self.summed(i):
            return t.times(t.col(f"__v{self.slots[(self.origin(i), x.agg, x.expr)]}", quoted=False), weight)
        expr = x.expr and fill(x.expr, lambda d: self.day_read(i) if d == DAY else f'"__d_{d}"')     # the model's SQL: text
        if x.on == "duration":       # whole seconds, in the unit of the measure
            return t.div(t.cast(weight, "DOUBLE"), t.lit(float(seconds_in(x))))
        if x.agg == "count":
            return t.case([(t.not_(t.is_null(t.paren(expr))), t.lit(1))]) if expr else t.lit(1)
        if x.on == "each_day" and x.agg == "count_distinct":
            return t.concat(t.cast(t.col("__day", quoted=False), "VARCHAR"), t.lit("|"), t.cast(t.paren(str(expr)), "VARCHAR"))
        if x.on in ("each_day", "average"):
            return t.times(t.paren(str(expr)), weight)
        return t.paren(str(expr))

    def same_keys_t(self, a: str, b: str, js: list[int] | None = None, keyed: bool = False) -> exp.Expr | None:
        """Join condition: the breakdown keys of a and b (those at positions js, every one by default) are equal, empty
        equal to empty; `keyed`: the join also has a plain equality (`Dialect.same`)."""
        ks = range(len(self.by)) if js is None else js
        return t.and_(*(self.d.same_t(t.col(f"k{j}", a, quoted=False), t.col(f"k{j}", b, quoted=False), keyed) for j in ks)) if ks else None

    def state_by_t(self, x: str, column: Piece) -> exp.Expr:
        """What a row looks the dimension of a state `x` up by: the request's value of its parameter (a literal, the same
        for every row: the report currency), else `column`, the row's value of `per` or its entity."""
        dim = self.m.dimensions[x]
        return _lit_t(chosen(self.m, self.q, dim.pick)) if dim.pick else t.piece(column)

    def held_value_t(self, x: str, alias: str, key: exp.Expr) -> exp.Expr:
        """The value of the dimension of a state `x` in its span joined as `alias` for a row looked up by `key`: a count
        (`agg: count`) is 0 where no row is in force, nothing for a row without a key."""
        value = t.col("__v", alias, quoted=False)
        return t.case([(t.not_(t.is_null(key)), t.func("coalesce", value, t.lit(0)))]) if self.m.dimensions[x].held else value

    def per_t(self, i: Inst) -> exp.Expr:
        """What a nested instance groups its rows by before its own aggregate."""
        assert i.per
        return t.col("__entity", quoted=False) if i.per[2] == ENTITY else t.col(f"__d_{i.per[2]}")


def hop_column(n: str, table: str) -> exp.Column:
    """A hop's column of a table: a model's column (a plain name), or one the engine names, quoted ("__b_<table>")."""
    quoted = len(n) > 1 and n[0] == n[-1] == '"'
    return t.col(n[1:-1] if quoted else n, table, quoted=quoted)
