"""CTEs of a statement that stand apart from its parts: the entities an inner statement by entity leaves out, the
readings of the interval facts (states, ends), the part of an inner statement with no rows; what the CTE of a fact's
rows reads, shared by the answer's statement and its inner statement of min_group."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from functools import partial

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.sql import count_to_t
from .dialect_trees import SqlType
from .formula import AS_OF, columns_in, fill, parse_reference, qualify
from .model import Hop, Model
from .model.neighbours import reading
from .request import Key
from .resolve import Inst
from .row_order import valued_t
from .sqltree import duckdb_text


@dataclass(slots=True)
class FactRows:
    """What the CTE of a fact's rows reads, gathered over the instances that read the fact: dimensions, columns, and per
    instance whether it reads the anchor, the dates its conditions keep, the day its rows must hold on or after, whether
    it reads states, whether it counts rows without a date. More instances only widen it: each part keeps its own rows."""
    dims: list[str]
    cols: list[str]
    anchor: list[bool]
    dates: list[tuple[dt.date | None, dt.date | None]]
    held: list[dt.date | None]
    states: list[bool]
    undated: list[bool]
    times: list[tuple[dt.date | None, dt.date | None]] = field(default_factory=list)
    starts: list[tuple[dt.date, dt.date, int] | None] = field(default_factory=list)
    ranks: dict[str, tuple[exp.Expr, tuple[Hop, ...]]] = field(default_factory=dict)       # of `cols`, those that rank the versions of a record (builder/versions.py)

    def add(self, other: FactRows) -> FactRows:
        """Widened by what `other` reads, in place (the dimensions and columns in this one's order first)."""
        self.dims.extend(d for d in other.dims if d not in self.dims)
        self.cols.extend(c for c in other.cols if c not in self.cols)
        self.anchor += other.anchor
        self.dates += other.dates
        self.held += other.held
        self.states += other.states
        self.undated += other.undated
        self.times += other.times
        self.starts += other.starts
        self.ranks |= other.ranks
        return self

    def copy(self) -> FactRows:
        return FactRows([*self.dims], [*self.cols], [*self.anchor], [*self.dates], [*self.held], [*self.states], [*self.undated], [*self.times], [*self.starts], {**self.ranks})

    def started(self) -> tuple[dt.date, dt.date, int] | None:
        """The days the funnels start on and the longest limit of theirs, when nothing but their steps is read (builder's starts())."""
        every = [s for s in self.starts if s is not None]
        if not every or len(every) < len(self.starts):
            return None
        return min(s[0] for s in every), max(s[1] for s in every), max(s[2] for s in every)


@dataclass(slots=True)
class SharedRows:
    """The rows of the facts an answer with min_group and its inner statements (CTE `small`, the groups of a nested
    measure) read, written once: the CTE of each fact reads what all of them read, and the inner statements read the
    answer's. Two copies of a fact's rows that differ in their columns let DuckDB 2.0.1 (its `common_subplan` optimizer)
    take a dimension joined twice (a customer's acquisition agency and an order's agency) one for the other: the rows of
    every agency were merged into the row of none. The answer's statement is compiled twice: the first time each
    statement adds what it reads to `seen`; the second time `given` holds all of it, the answer's statement (`answer`)
    writes it, and an inner statement whose first CTEs are among those the answer wrote before its inner statements
    (`written`) reads them there."""
    given: dict[str, FactRows] = field(default_factory=dict)
    seen: dict[str, FactRows] = field(default_factory=dict)
    written: set[exp.CTE] = field(default_factory=set)
    answer: bool = False


def _left_out(b: _Builder, cols: dict[Inst, str], trims: dict[tuple[str, Inst], str], final: str, k: str,
              nothing: dict[str, exp.Expr]) -> exp.CTE | None:
    """The CTE lo of an inner statement by entity: a row for every entity of the entity table; a base measure that leaves
    the entity out (a trim, not a cap; a condition on the entity's own dimensions) is empty for it, one that keeps it but
    has no rows of it the value over none. None when no base measure leaves anybody out."""
    ent = b.m.entity
    assert ent
    values: list[exp.Expr] = []
    leaves = False
    for i, a in cols.items():
        why: list[exp.Expr] = []
        if i.trim and b.m.modifiers[i.trim[0]].kind != "cap" and b.m.modifiers[i.trim[0]].per is None and i.trim in trims and not i.window:
            why.append(t.in_query(_c("__k", "__a"), _outliers(trims[i.trim])))
        if (kept := b.entity_kept_t(i)) is not None:
            why.append(t.not_(t.in_query(_c("__k", "__a"), kept)))
        leaves = leaves or bool(why)
        out = [(t.or_(*why), exp.Null())] if why else []
        values.append(t.alias(t.case([*out, (t.is_null(_c(k, final)), t.fresh(nothing[a]) if a in nothing else b.d.empty_t())], t.col(a, final)), a))
    if not leaves:
        return None
    every = t.select([t.alias(_c(ent.key), "__k", quoted=False)], b.rel_t(ent.table, "__e"), where=t.not_(t.is_null(_c(ent.key))))
    return t.cte("lo", t.select([t.alias(_c("__k", "__a"), k, quoted=False), *values], t.subquery(every, "__a"),
                                joins=[t.join(t.table(final), t.compare(_c(k, final), "=", _c("__k", "__a")), "LEFT")]))


def _c(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted): __a.__k, k0."""
    return t.col(name, table, quoted=False)


def _outliers(cte: str) -> exp.Select:
    """The entities a trim leaves out (its CTE's)."""
    return t.select([_c("__entity")], t.table(cte))


def _entity_left_out(b: _Builder, cols: dict[Inst, str], trims: dict[tuple[str, Inst], str], final: str, k: str,
                     keys: list[str]) -> exp.CTE | None:
    """The CTE sl of a feature table's statement by the entity's key (Query.entity_rows, column `k`): in every row, a base
    measure that leaves the entity out is empty for it, not its value over no rows (the rows another measure makes, the
    rows a spine adds alike), as _left_out says for a dimension from a measure (DAX's BLANK): an outlier of its trim
    (ranked among every entity, of the row's window too: trims.ranking; `trims` those written), an entity its conditions
    on the entity's own dimensions leave out (the
    request's filters too: each instance's own conditions here). A row without an entity keeps its values.
    None when no base measure leaves anybody out."""
    own = _Builder(b.m, b.q, b.tables, b.d)       # the request's conditions not yet applied by any fact: entity_kept reads them
    own.applied = {f: set() for f in b.m.facts}
    own.applied_trees = {f: set() for f in b.m.facts}
    out: dict[str, list[exp.Expr]] = {}
    for i, a in cols.items():
        why = out.setdefault(a, [])
        mod = b.m.modifiers[i.trim[0]] if i.trim else None
        if i.trim and mod and mod.kind != "cap" and mod.per is None and i.trim in trims:     # its outliers, of every entity together
            why.append(t.in_query(_c(k, final), _outliers(trims[i.trim])))
        if (kept := own.entity_kept_t(i)) is not None:       # an empty key is not IN an empty list, and unknown beside any other
            why.append(t.and_(t.not_(t.is_null(_c(k, final))), t.not_(t.in_query(_c(k, final), kept))))
    if not any(out.values()):
        return None
    values = [t.alias(t.case([(t.or_(*why), exp.Null())], t.col(a, final)) if why else t.col(a, final), a) for a, why in out.items()]
    return t.cte("sl", t.select([*(t.aliased(t.column(c, final), c) for c in keys), *values], t.table(final)))


def _intervals(b: _Builder, every: list[Inst], reads: dict[str, FactRows]) -> list[exp.CTE]:
    """CTEs of the interval facts' readings: the days of the data, the pieces of the calendar, the rows held on them."""
    states: dict[str, list[Inst]] = {}
    for i in every:
        if b.state(i):
            states.setdefault(b.origin(i), []).append(i)
    ends = {b.fact(i).name: b.fact(i) for i in every if b.on(i) == "ended"}
    out: list[exp.CTE] = []
    if states:
        out.append(t.cte("__n", count_to_t(5)))    # 100 000 days: 273 years
        facts = {b.fact(xs[0]).name: b.fact(xs[0]) for xs in states.values()}
        out += [b.data_start_t(f) for f in facts.values()]
        out += b.bridged_t()                      # the rows of the states that read dimensions through a bridge
        for i, *_ in states.values():
            if not b.in_life(i) and not b.axis_state(i):      # read on the days of each entity's life (axis): no pieces of the calendar
                b.pieces.setdefault(b.piece_key(i), f"sg_{b.fact(i).name}_{len(b.pieces)}")
        out += [b.segments_t(name, b.m.facts[f], g, base, end) for (f, g, base, end), name in b.pieces.items()]
        for xs in states.values():
            read = (r := reads[b.fact(xs[0]).name]).dims, r.cols
            out += b.running_ctes_t(xs, *read) if b.running(xs[0]) else [b.state_cte_t(xs, *read)]
    out += [b.end_cte_t(f, reads[f.name].dims, reads[f.name].cols) for f in ends.values()]
    out += [b.arrive_cte_t(f) for f in {b.fact(i).name: b.fact(i) for i in every if b.arrives(i)}.values()]
    return out


def _anchored_data_starts(b: _Builder, insts: dict[Inst, str], ctes: list[exp.CTE]) -> list[exp.CTE]:
    """CTEs of the first day of data of the states of another anchor (read on the answer's calendar) that the statement
    has none of yet: their inner statement counts them, and the answer reads that day to tell a key the inner answer has
    no row for (0) from one read before the data starts (empty, as the inner answer's own rows: calcs._reach)."""
    have = {c.alias for c in ctes}
    out: dict[str, exp.CTE] = {}
    for i in insts:
        if i.anchor is not None and b.state(i) and not b.in_life(i) and (name := f"lo_{b.fact(i).name}") not in have:
            out.setdefault(name, b.data_start_t(b.fact(i)))
    return list(out.values())


def _every_key(b: _Builder, ks: list[str], full: list[str]) -> exp.CTE | None:
    """The CTE ka of an inner statement of another anchor whose measures make no rows (windows, @ignore(period)): the keys
    of its rows (g, those of the same measures without that) and every key a value by every key has. The answer reads the
    value of each of its own rows' keys, as a part of it would be: a key left out of g would read 0 there (the inner
    statement of `orders@D30@to_date(year)@anchor(first_order)` had rows only for the cohorts in `period` old enough).
    `full`: the parts of the values by every key; None when there is none."""
    if not full or ks != [f"k{j}" for j in range(len(b.by))]:
        return None
    return t.cte("ka", t.union([t.select([_c(k) for k in ks], t.table(p)) for p in ["g", *full]]))


def _key_type(model: Model, k: Key) -> SqlType:
    """The SQL type of an empty key, for a part with no rows: a step of life is a number of days, a calendar key a date,
    a dimension from a measure a number (whole for a count); any other dimension (a stage, new or returning, too) is taken for text."""
    if k.kind in ("life", "axis", "part"):
        return "INTEGER"
    if k.kind == "clock":
        return "TIMESTAMP"
    if k.calendar or k.kind == "own":
        return "DATE"
    d = model.dimensions.get(k.name)
    if d is not None and d.bins and not d.measure:
        return "BIGINT" if d.whole_bins else "DOUBLE"
    if d is None or not d.measure:
        return "VARCHAR"
    if d.ranked:
        return "BIGINT"
    r = parse_reference(d.measure, frozenset(model.measures))
    x = model.measures[r.name] if r else None
    counted = x is not None and x.base and x.agg in ("count", "count_distinct")
    # a count stays a whole number (orders in the visit: 2, not 2.0) unless its bins have a fraction or a bin below the
    # first edge (minus infinity, a double)
    return "BIGINT" if counted and d.whole_bins else "DOUBLE"


def _empty_key(model: Model, b: _Builder, k: Key) -> exp.Expr:
    """An empty value of the type the key has in the parts with rows. A dimension of rows is SQL of the model, of a type
    the model does not say (an hour is a number, a flag a boolean): its own expression over no rows of its table has
    that type on every database. The others as _key_type says."""
    d = model.dimensions.get(k.name) if k.kind == "dimension" else None
    if d is None or d.measure or d.bins:
        return b.d.null_of_t(_key_type(model, k))
    if d.over:        # over dimensions: its expression over the empty values of theirs, a value of the type it has with rows
        return t.piece(fill(d.expr, lambda x: duckdb_text(b.d.date_t(b.as_of) if x == AS_OF else t.paren(_empty_key(model, b, Key(x, "dimension"))))))
    if d.of_facts:
        f = model.facts[d.of_facts[0][0]]
        return t.scalar(t.select([t.piece(qualify(d.of_facts[0][1], f.table))], valued_t(model, reading(f, columns_in(d.of_facts[0][1])), partial(b.rel_t, f.table), f.table, b.joined_t), where=never()))
    return t.scalar(t.select([t.piece(qualify(d.expr, d.table))], b.rel_t(d.table, d.table), where=never()))


def never() -> exp.Expr:
    """1 = 0, the condition of a query with no rows."""
    return t.compare(t.lit(1), "=", t.lit(0))


def _empty_part(model: Model, b: _Builder, p: str, js: list[int], alias: str, ko: bool = False) -> exp.CTE:
    """The CTE of an inner statement known to have no rows: its keys typed as the key is, so that they stack with another
    part's keys (PostgreSQL and Trino do not cast a text NULL to a number); without keys, one row, as over no rows.
    `ko`: a part of an answer that merges its small groups."""
    cols = [*(t.alias(_empty_key(model, b, b.by[j]), f"k{j}", quoted=False) for j in js), *([t.alias(t.lit(0), "ko", quoted=False)] if ko else []),
            t.alias(t.cast(exp.Null(), "DOUBLE"), alias), t.alias(t.lit(0), "__h", quoted=False)]
    return t.cte(p, t.select(cols, where=never() if js else None))
