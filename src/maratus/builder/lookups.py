"""Dimensions from measures: a measure per entity or per value of a dimension, joined to the rows as a value."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from .. import sqltree as t
from ..dialect import DuckDB
from ..filter_tree import lift_every
from ..formula import columns_in, dimensions_of, fill, parse_formula, parse_reference
from ..model import (
    ENTITY,
    STATES,
    Dimension,
    Fact,
    Hop,
    Model,
    anchor_of,
    each_of,
    life_window,
    lived_day,
    value_dims,
)
from ..notes import Note
from ..request import PER_ENTITY, REPEATS, Query
from ..request_periods import counted_days
from ..resolve import Inst, Resolver
from ..savings import saves
from ..sqltree import Piece
from .core import _Core
from .samples import _bases
from .sql import ADDITIVE_EMPTY, agg_t


class _Lookups(_Core):
    """Dimensions from measures: a measure per entity or per value of a dimension, joined to the rows as a value."""

    def lookup_t(self, query: Piece, as_: str) -> exp.Expr:
        """A subquery joined to a fact's rows by its key (a state in force, a dimension from a measure), as a FROM item under an
        alias: in place, or where the dialect says so (Dialect.lookups_apart) the name of a CTE of its own, computed once
        before the CTEs that read it (lookup_ctes) and shared by every reader of the same subquery."""
        return t.table(self.apart.setdefault(t.piece(query), f"__l{len(self.apart)}"), as_) if self.d.lookups_apart else t.subquery(query, as_)

    def steady_t(self, ref: str, v: Piece) -> exp.Expr:
        """The value v (SQL) of a dimension from the measure `ref`, rounded to STEADY_PLACES when it may come from adding
        floats (_adds): Trino and ClickHouse compute a CTE again at each reference and add in another order, and a value
        read twice (the parts of an answer, a state's starts and ends, a condition such as `{spent} > 1500`) must be one
        key and pass or fail one way (SEMANTICS: dimensions from measures). A count, a minimum, a maximum or a median is
        exact: left as it is, in its own type."""
        return self.d.steady_t(v) if _adds(self.m, ref) else t.piece(v)

    def lookup_ctes_t(self) -> list[exp.CTE]:
        """The CTEs of lookup(), each after the ones it reads (they were written before it)."""
        return [t.cte(name, t.once(sql), materialized=self.d.once_t) for sql, name in self.apart.items()]

    def young(self, i: Inst) -> None:
        """A note when the instance reads a dimension from a life-window measure and counts entities too young for it: they
        have no value there (an instance with a life window as long or longer from the same anchor counts none of them; one
        from another anchor may count them: a dimension pinned to its own anchor, @anchor)."""
        for name in self.dims(i):
            dim = self.m.dimensions[name]
            if not dim.measure or dim.per or dim.peers:
                continue
            ent = self.m.entity
            assert ent
            lives = _lived_by(self.own_m, str(dim.measure))
            day = 0 if ent.anchor is None else lives.get(ent.anchor, 0)
            other = any(d > 0 for column, d in lives.items() if column != ent.anchor)
            note = Note("YOUNG_ENTITIES", f"{name}: has no value for entities that have not lived the life window of {dim.measure} by as_of")
            if (other or day > 0 and not (i.life and lived_day(i.life) >= day)) and note not in self.notes:
                self.notes.append(note)

    def left_out_note(self, i: Inst) -> None:
        """A note when the instance reads a dimension from a measure (per entity) whose base measures leave entities out (a
        trim, a condition on the entity's own dimensions): those entities have no value of it, not 0 (SEMANTICS section 1)."""
        for name in self.dims(i):
            dim = self.m.dimensions[name]
            if not dim.measure or dim.per or dim.peers:
                continue
            why = _leaves_out(self.own_m, str(dim.measure), self.as_of, self.tables, self.d)
            note = Note("LEFT_OUT", f"{name}: the entities {dim.measure} leaves out ({', '.join(why)}) have no value of it, not 0: "
                                    f"they are in its empty row, and a filter reads them as empty")
            if why and note not in self.notes:
                self.notes.append(note)

    def read_through(self, i: Inst) -> None:
        """Notes on a value read through dimensions (`amount * {rate}`, `{review_score}`): a row without a dimension of a
        state in force has none; a value of a coarser table alone (an order's score read on its items) is repeated on every
        row of the fact that reaches it: a nested measure per that table's rows counts each once (Cube's deduplication by
        primary key, written in the model). Said only for a table some fact is on, or a measure's value: a lookup table
        (a campaign's channel, a currency's name) holds attributes, which is what reading it is for."""
        x, f = self.m.measures[i.measure], self.fact(i)
        read = value_dims(x.expr)
        states = [d for d in read if self.m.dimensions[d].state and not self.m.dimensions[d].held]
        notes: list[Note] = []
        if states:
            notes.append(Note("NOT_IN_FORCE", f"{x.name}: a row of {f.name} with no {', '.join(states)} in force at its time has no value: a sum "
                                              "leaves it out, and has no value where no row has one"))
        own = [c for c in columns_in(fill(str(x.expr), lambda d: f'"__d_{d}"')) if not c.startswith("__")] if read else []
        coarser = [d for d in read if not self.m.dimensions[d].state and (self.m.dimensions[d].measure or self.m.dimensions[d].take or self.m.dimensions[d].table != f.table)]
        # a value repeats when it is a row of a fact's table (an order's review on its items) or a measure's value; a
        # lookup table no fact is on (campaigns, currencies) holds attributes: reading one is what it is for
        facts = {self.m.source(g.table) for g in self.m.facts.values()}
        rows = [d for d in coarser if (self.m.dimensions[d].measure or self.m.dimensions[d].take or self.m.source(self.m.dimensions[d].table) in facts)
                and not self.read_once(f, self.m.dimensions[d])]
        repeated = x.agg in REPEATS or str(x.agg).startswith("quantile")
        if rows and len(coarser) == len(read) and not own and repeated:
            dim = self.m.dimensions[rows[0]]
            per = dim.per or (ENTITY if dim.measure or dim.take else None)
            of = f"each {per}" if per else f"a row of {dim.table}"
            notes.append(Note("VALUE_REPEATED", f"{x.name}: reads {{{rows[0]}}}, a value of {of}, on every row of {f.name}: it counts once "
                                                f"per row of {f.name}, not once per row of the answer; a nested measure per "
                                                f"{per or f'a dimension of {dim.table}'} over its max counts each once"))
        self.notes.extend(n for n in notes if n not in self.notes)

    def read_once(self, f: Fact, dim: Dimension) -> bool:
        """Whether each value of the dimension is read by one row of the fact at most: a value per entity on a fact with a row per entity (the table
        of the entities, one keyed by them), a row reached by keys of the tables on the way, each a row's own."""
        if dim.measure or dim.take:
            return not dim.per and f.entity is not None and self.m.is_key(f.table, f.entity)
        return all(self.m.is_key(h.frm, h.column) for h in self.m.route(f, dim.table) or ())

    def entity_way(self, f: Fact, d: str) -> tuple[Hop, ...] | None:
        """The joins from the entity's row to the dimension's table when the dimension is the entity's own (on the entity
        table, or reached through it: the same on every row of the entity), else None."""
        ent, dim = self.m.entity, self.m.dimensions[d]
        if not ent or not f.entity or dim.measure or dim.take or dim.state or (route := self.m.route(f, dim.table)) is None:
            return None
        if f.table == ent.table:                       # a fact on the entity table: one row per entity
            return route
        k = next((n for n, h in enumerate(route) if h.to == ent.table), None)
        return None if k is None else route[k + 1:]

    def entity_kept_t(self, i: Inst) -> exp.Select | None:
        """SELECT of the keys (__k) of the entities that the instance's conditions on the entity's own dimensions keep (a
        filter on the customer's country, not on the order's status); None when it has no such condition. An entity they
        leave out is not in the measure at all: its value is empty, not the value over no rows (DAX's BLANK)."""
        ent = self.m.entity
        if not ent or self.nest(i):
            return None
        f = self.fact(i)
        tail = self.tail_t(i)
        conds: list[exp.Expr] = []
        dims: list[str] = []
        hops: list[Hop] = []
        alls: list[exp.Expr] = []                           # each of the entity's values passes (`every`, through a bridge)
        for n, (c, ds) in enumerate([*tail, *self.everies_t(i)]):
            ways = [self.entity_way(f, d) for d in ds]
            if not ds or any(w is None for w in ways) or any(not x.startswith("__") for x in _columns(c)):
                continue                               # reads a row's own dimension or column: a condition on rows
            (conds if n < len(tail) else alls).append(c)
            dims.extend(d for d in ds if d not in dims)
            hops.extend(h for w in ways for h in w or () if h not in hops)
        if not conds and not alls:
            return None
        cols: list[exp.Expr] = [t.alias(t.col(ent.key, ent.table, quoted=False), "__k", quoted=False),
                                *(t.alias(t.paren(self.m.dimensions[d].sql_at(ent.table)), f"__d_{d}") for d in dims)]
        rows = t.select(cols, self.rel_t(ent.table, ent.table), joins=self.joined_t(hops))
        conds, flags = lift_every(conds)
        if flags:          # `every` in a condition: of all the entity's rows met through the bridges
            windows = [t.alias(self.all_pass_t(c, t.col("__k", "r", quoted=False)), name) for name, c in flags.items()]
            rows = t.select([t.star("r"), *windows], t.subquery(rows, "r"))
        if alls:           # one of its rows met through the bridges passes the other conditions, and each passes these
            least = t.compare(t.agg("min", t.case([(t.and_(*alls), t.lit(1))], t.lit(0))), "=", t.lit(1))
            having = t.and_(t.compare(t.agg("max", t.case([(t.and_(*conds), t.lit(1))], t.lit(0))), "=", t.lit(1)), least) if conds else least
            return t.select([t.col("__k", "e", quoted=False)], t.subquery(rows, "e"), where=t.not_(t.is_null(t.col("__k", "e", quoted=False))),
                            group_by=[t.col("__k", "e", quoted=False)], having=having)
        return t.select([t.col("__k", "e", quoted=False)], t.subquery(rows, "e"),
                        where=t.and_(t.not_(t.is_null(t.col("__k", "e", quoted=False))), *conds), distinct=True)

    def per_entity_t(self, name: str) -> exp.Expr:
        """(__k, __v): every entity and the value of the dimension's measure for it, counted on the rows up to as_of and in
        its own context only (its filters and life window; not the request's). An entity that has not lived the life
        window, or whose anchor is after as_of, has no value; one without rows has the measure's value over no rows."""
        dim, ent, d, as_of = self.m.dimensions[name], self.m.entity, self.d, self.as_of
        assert dim.measure and ent
        r = Resolver(self.own_m)
        r.ref(dim.measure)
        (i,) = r.insts
        from . import _Builder  # the whole builder: this module is one of its parts
        sub = _Builder(self.own_m, Query((dim.measure,), as_of=as_of, period=self.counted(name), params=self.q.params,
                                    snapshot=self.q.snapshot), self.tables, d)     # the tables as of the request's snapshot
        sub.marks = self.marks                             # its watermarks are written with this statement's
        sub.apart = self.apart                             # its lookups are CTEs of the statement that reads it
        f, x = sub.fact(i), self.m.measures[i.measure]
        lo, hi = sub.dates(i)
        # a row without a date counts, as in an answer without `period`
        undated = not i.life and not sub.funnel_of(i) and not sub.state(i) and not self.counted(name)
        rows = sub.fact_select(f, sub.dims(i), sub.used_columns(i), sub.uses_anchor(i), (lo, min(hi, as_of) if hi else as_of), undated=undated, times=sub.times(i))
        conds = sub.conds_t(i)                             # the rows are read up to as_of (the dates above)
        inner_cols: list[exp.Expr] = [t.col("__entity", quoted=False), t.alias(sub.value_t(i), "__v", quoted=False)]
        inner = t.select(inner_cols, t.subquery(rows, f.table), where=t.and_(*conds) if conds else None)
        each_cols: list[exp.Expr] = [t.alias(t.col("__entity", "r", quoted=False), "__k", quoted=False),
                                     t.alias(agg_t(str(x.agg), t.col("__v", "r", quoted=False), d), "__v", quoted=False)]
        each = t.select(each_cols, t.subquery(inner, "r"), group_by=[t.col("__entity", "r", quoted=False)])
        back = lived_day(i.life) if i.life else 0
        old = sub.known_t(f, as_of - dt.timedelta(days=back), back)    # by the fact's own last day of data too
        value: exp.Expr = (
            t.col("__v", "s", quoted=False) if dim.of_rows else     # an entity without rows is not ranked: no value
            t.case([(t.is_null(t.col("__k", "s", quoted=False)), t.lit(0))], t.col("__v", "s", quoted=False)) if x.agg == "sum"      # no rows: 0; only empty values: empty
            else t.func("coalesce", t.col("__v", "s", quoted=False), t.lit(0)) if x.agg in ADDITIVE_EMPTY else t.col("__v", "s", quoted=False))
        kept = sub.entity_kept_t(i)                          # an entity its filters leave out: empty
        born = ent.anchor_at("__e")
        conds = [*([t.compare(d.as_date_t(born), "<=", old)] if born is not None else []),       # an entity without an anchor: a value whatever as_of
                 *([t.in_query(t.col(ent.key, "__e", quoted=False), kept)] if kept is not None else [])]
        if conds:
            value = t.case([(t.and_(*conds), value)])
        cols: list[exp.Expr] = [t.alias(t.col(ent.key, "__e", quoted=False), "__k", quoted=False),
                                t.alias(self.steady_t(str(dim.measure), value), "__v", quoted=False)]
        join = t.join(t.subquery(each, "s"), t.compare(t.col("__k", "s", quoted=False), "=", t.col(ent.key, "__e", quoted=False)), "LEFT")
        return t.select(cols, self.rel_t(ent.table, "__e"), joins=[join])

    def counted(self, name: str) -> tuple[dt.date, dt.date] | None:
        """The dates a dimension from a measure (a first or last value) reads its rows in, besides up to as_of (counted_days)."""
        return counted_days(self.m.dimensions[name].period, self.q.period, self.m.calendar)

    def inner_t(self, ref: str, by: str, period: tuple[dt.date, dt.date] | None = None) -> tuple[exp.Select, exp.Expr]:
        """(SELECT of (__k, __v), the reference's value over no rows): a measure of any kind, in its own context only, per
        value of `by` (the entity, or a dimension) on the rows up to as_of (and in `period`, when given); an inner
        statement broken down by `by`."""
        q = Query((ref,), (by,), period=period, as_of=self.as_of, fill=False, min_group=False, per=(by,),
                  snapshot=self.q.snapshot, left_out=by == PER_ENTITY,    # the tables as of the request's snapshot, as every other read
                  params=self.q.params)                     # and the values the request chose for the model's parameters
        from ..statement import _statement  # the statement is built from the builder's pieces: imported when used
        info: dict[str, Any] = {}
        sql, notes, _ = _statement(self.own_m, q, self.tables, self.d, info=info)
        self.notes.extend(n for n in notes if n not in self.notes)
        query = t.select([t.alias(t.col(by, "s"), "__k", quoted=False), t.alias(t.col(ref, "s"), "__v", quoted=False)],
                         t.subquery(sql, "s"), where=t.not_(t.is_null(t.col(by, "s"))))
        return query, info["empty"][ref]

    def per_entity_any_t(self, name: str) -> exp.Expr:
        """per_entity for a derived or nested measure, or one with a trim or a shift: an inner statement by entity. An
        entity without rows has the measure over none (the formula over 0 and empty values); one younger than the longest
        life window, or whose anchor is after as_of, has none."""
        dim, ent, d = self.m.dimensions[name], self.m.entity, self.d
        assert dim.measure and ent
        each, none = self.inner_t(str(dim.measure), PER_ENTITY, self.counted(name))
        facts = [self.m.facts[str(x.fact)] for x in _bases(self.m, str(dim.measure))]      # by their own last days of data too
        terms: list[exp.Expr] = []
        for column, day in _lived_by(self.own_m, str(dim.measure)).items():
            known = self.known_among_t(facts, day=self.as_of - dt.timedelta(days=day), back=day)
            terms.append(t.compare(d.as_date_t(t.col(column, "__e", quoted=False)), "<=", known))
        inner_case = t.col("__v", "s", quoted=False) if dim.of_rows else t.case([(t.is_null(t.col("__k", "s", quoted=False)), none)], t.col("__v", "s", quoted=False))
        value = self.steady_t(str(dim.measure), t.case([(t.and_(*terms), inner_case)]) if terms else inner_case)
        cols: list[exp.Expr] = [t.alias(t.col(ent.key, "__e", quoted=False), "__k", quoted=False), t.alias(value, "__v", quoted=False)]
        join = t.join(t.subquery(each, "s"), t.compare(t.col("__k", "s", quoted=False), "=", t.col(ent.key, "__e", quoted=False)), "LEFT")
        return t.select(cols, self.rel_t(ent.table, "__e"), joins=[join])

    def per_value_any_t(self, name: str) -> exp.Expr:
        """per_value for a derived or nested measure, or one with a trim or a shift: an inner statement by the `per`
        dimension, joined to every value of it in its table (a value without rows has the measure over none)."""
        dim = self.m.dimensions[name]
        assert dim.measure and dim.per
        per = self.m.dimensions[dim.per]
        each, none = self.inner_t(str(dim.measure), dim.per, self.counted(name))
        values = t.select([t.alias(t.piece(per.sql), "__k", quoted=False)], self.one_rel_t(per.table, per.table),
                          where=t.not_(t.is_null(t.piece(per.sql))), distinct=True)
        of_rows = t.col("__v", "s", quoted=False)
        value = self.steady_t(str(dim.measure), of_rows if dim.ranked else t.case([(t.is_null(t.col("__k", "s", quoted=False)), none)], of_rows))
        cols: list[exp.Expr] = [t.alias(t.col("__k", "v", quoted=False), "__k", quoted=False), t.alias(value, "__v", quoted=False)]
        join = t.join(t.subquery(each, "s"), t.compare(t.col("__k", "s", quoted=False), "=", t.col("__k", "v", quoted=False)), "LEFT")
        return t.select(cols, t.subquery(values, "v"), joins=[join])

    def per_value_of(self, name: str) -> PerValue:
        """How a dimension per value counts its measure: the base measure's instance in its own context only (its filters;
        not the request's), the builder of that context, and the dates its rows are read in (up to as_of)."""
        dim, as_of = self.m.dimensions[name], self.as_of
        assert dim.measure and dim.per
        r = Resolver(self.own_m)
        r.ref(dim.measure)
        (i,) = r.insts
        from . import _Builder  # the whole builder: this module is one of its parts
        sub = _Builder(self.own_m, Query((dim.measure,), as_of=as_of, period=self.counted(name), params=self.q.params,
                                    snapshot=self.q.snapshot), self.tables, self.d)     # the tables as of the request's snapshot
        sub.marks = self.marks                             # its watermarks are written with this statement's
        sub.apart = self.apart                             # its lookups are CTEs of the statement that reads it
        lo, hi = sub.dates(i)
        undated = not sub.funnel_of(i) and not sub.state(i) and not self.counted(name)     # a row without a date counts, as in an answer
        return PerValue(name, dim.per, sub.fact(i), i, sub, (lo, min(hi, as_of) if hi else as_of), undated)

    def value_groups(self, names: Sequence[str]) -> list[list[str]]:
        """The dimensions per value of `names` (each counted the direct way, _simple) in groups counted by one GROUP BY:
        those of the same `per` whose measures are over the same fact, read on the same dates (a session's carts and
        purchases, an order's warehouses and returned lines). A funnel's step is counted alone."""
        groups: dict[tuple[Any, ...], list[str]] = {}
        for name in names:
            v = self.per_value_of(name)
            key = (v.fact.name, v.per, v.dates, v.undated) if not v.sub.funnel_of(v.inst) and saves("values_together") else (name,)
            groups.setdefault(key, []).append(name)
        return list(groups.values())

    def per_value_t(self, names: Sequence[str], outer: Outer | None = None) -> exp.Expr:
        """(__k, __v): every value of the dimension's `per` that the measure's rows up to as_of have, and the measure over
        them, in its own context only (its filters; not the request's). A value without rows is not here: the dimension's
        expression gives it the value over no rows. When the measure is over the table of the fact that reads the
        dimension (`outer`: that fact, the filters its CTE applies, its dates), only the values that fact's rows can have
        are counted (see among(); not when that fact reads the dates the count reads), each still over all its rows up
        to as_of: a January question about sessions in one country groups those sessions, not every session ever; when
        the model says how long a value lasts (`longest`), over its rows near the outer fact's dates (near()). A measure
        over another table (a small one, as items) is counted for every value: narrowing it would cost a read of the
        outer fact for little.
        Several dimensions of one group of value_groups(): one GROUP BY, a column "__v_<dimension>" each, its measure's
        own conditions inside its aggregate (the rows pass those of one of them at least): the rows are read once."""
        values = [self.per_value_of(n) for n in names]
        first, d = values[0], self.d
        sub, f, i, per = first.sub, first.fact, first.inst, first.per
        lo, hi = first.dates
        dims = list(dict.fromkeys([*(x for v in values for x in v.sub.dims(v.inst)), per]))
        columns = list(dict.fromkeys(c for v in values for c in v.sub.used_columns(v.inst)))
        for v in values:
            sub.version_ranks |= v.sub.version_ranks
        keep: list[exp.Expr] = [t.not_(t.is_null(t.col(f"__d_{per}")))]
        # on the count's own dates (all that is known: no `period`) the subquery would read every row the count reads
        narrower = outer is not None and outer.dates != (lo, hi)
        if outer is not None and narrower and outer.fact.table == f.table and (among := self.among_t(outer.fact, per, outer.applied, outer.span)):
            if saves("values_met"):
                keep.append(t.in_query(t.col(f"__d_{per}"), among))
            lo, hi = self.near(outer, f, per, lo, hi)
        rows = sub.fact_select(f, dims, columns, any(v.sub.uses_anchor(v.inst) for v in values), (lo, hi), undated=first.undated)
        if len(values) == 1:
            x = self.m.measures[i.measure]
            inner_cols: list[exp.Expr] = [t.alias(t.col(f"__d_{per}"), "__k", quoted=False), t.alias(sub.value_t(i), "__v", quoted=False)]
            inner = t.select(inner_cols, t.subquery(rows, f.table), where=t.and_(*sub.conds_t(i), *keep))
            agg = self.steady_t(str(self.m.dimensions[first.name].measure), agg_t(str(x.agg), t.col("__v", "r", quoted=False), d))
            cols: list[exp.Expr] = [t.alias(t.col("__k", "r", quoted=False), "__k", quoted=False), t.alias(agg, "__v", quoted=False)]
            return t.select(cols, t.subquery(inner, "r"), group_by=[t.col("__k", "r", quoted=False)])
        conds = [v.sub.conds_t(v.inst) for v in values]
        common = [c for c in conds[0] if all(c in cs for cs in conds)]
        own = [[c for c in cs if c not in common] for cs in conds]
        if all(own):                                       # a row that none of them counts is not read
            or_parts: list[exp.Expr] = []
            for o in own:
                or_parts.append(t.fresh(o[0]) if len(o) == 1 else t.paren(t.and_(*(t.fresh(c) for c in o))))
            common.append(t.paren(t.or_(*or_parts)))
        inner_cols = [t.alias(t.col(f"__d_{per}"), "__k", quoted=False)]
        for v, o in zip(values, own):
            val: exp.Expr = v.sub.value_t(v.inst)
            if o:
                val = t.case([(t.and_(*o), val)])
            inner_cols.append(t.alias(val, f"__v_{v.name}"))
        inner_where = t.and_(*common, *keep)
        inner = t.select(inner_cols, t.subquery(rows, f.table), where=inner_where)
        aggs: list[exp.Expr] = []
        for v in values:
            col = t.col(f"__v_{v.name}", "r")
            agg = self.steady_t(str(self.m.dimensions[v.name].measure), agg_t(str(self.m.measures[v.inst.measure].agg), col, d))
            aggs.append(t.alias(agg, f"__v_{v.name}"))
        cols = [t.alias(t.col("__k", "r", quoted=False), "__k", quoted=False), *aggs]
        return t.select(cols, t.subquery(inner, "r"), group_by=[t.col("__k", "r", quoted=False)])

    def near(self, outer: Outer, f: Fact, per: str, lo: dt.date | None, hi: dt.date) -> tuple[dt.date | None, dt.date]:
        """The dates a dimension per value reads its measure's rows in, `lo` to `hi` (up to as_of), cut to the outer fact's
        dates widened by how long a value of `per` lasts (`longest: 1 day`: a session's rows are within a day of each other,
        so those of a session met in January are from 31 December to 1 February), when both facts date the rows of the
        same table by the same column and the outer fact reads no row without a date. The model promises it; nothing in
        the data does: a session's rows farther away are not counted."""
        longest = self.m.dimensions[per].longest
        if longest is None or outer.undated or outer.fact.table != f.table or outer.fact.start(f.table) != f.start(f.table):
            return lo, hi
        n, unit = longest
        margin = dt.timedelta(days=-(-n * {"minute": 1, "hour": 60, "day": 1440}[unit] // 1440))
        first, last = outer.dates
        if first is not None:
            lo = max(lo or first - margin, first - margin)
        if last is not None:
            hi = min(hi, last + margin)
        return lo, hi


@dataclass(frozen=True, slots=True)
class Outer:
    """The fact whose rows read a dimension per value, as its CTE reads them: the filters it applies, its dates on the
    bare column (`span`), those dates, and whether it keeps the rows without a date."""
    fact: Fact
    applied: frozenset[str]
    span: tuple[exp.Expr, ...]
    dates: tuple[dt.date | None, dt.date | None]
    undated: bool


@dataclass(frozen=True, slots=True, eq=False)
class PerValue:
    """A dimension per value counted the direct way: its `per`, its base measure's fact and instance, the builder of the
    measure's own context, the dates its rows are read in (up to as_of), and whether it counts the rows without a date."""
    name: str
    per: str
    fact: Fact
    inst: Inst
    sub: _Core
    dates: tuple[dt.date | None, dt.date]
    undated: bool


ADDS = ("sum", "avg", "stddev")     # the aggregates that add floats: their result may differ in the last bit from one reading to another


def _adds(model: Model, ref: str, seen: frozenset[str] = frozenset()) -> bool:
    """Whether a reference's value may come from adding floats: a sum, an average or a standard deviation, a cap (rows
    scaled by a factor), or a formula or a nested measure over one; not a count, a minimum, a maximum or a quantile of
    exact values. A count of days of a state (`agg: count, read: each_day`) is a sum of 1s: whole, kept as it is."""
    r = parse_reference(ref, frozenset(model.measures))
    if r is None or r.name in seen:
        return False
    x = model.measures[r.name]
    if any(m in model.modifiers and model.modifiers[m].kind == "cap" for m in r.mods):
        return True
    if x.base:
        return str(x.agg) in ADDS and not (x.agg == "sum" and str(x.expr).strip() == "1" and x.on != "average")
    if x.nested:
        return x.agg == "stddev" or _adds(model, str(x.of), seen | {r.name})
    refs = parse_formula(str(x.expr), frozenset(model.measures)).refs
    return any(_adds(model, "@".join([f.name, *f.mods]), seen | {r.name}) for f in refs)


def _simple(model: Model, ref: str) -> bool:
    """Whether a dimension's measure is a base measure with filters and a life window only (counted the direct way); an
    @anchor naming the anchor in use changes nothing. A measure that counts values met through a bridge is not: its rows
    are met with them by the statement of an answer."""
    r = parse_reference(ref, frozenset(model.measures))       # a state: read on as_of by an inner statement (no `period`)
    ent = model.entity

    def plain(m: str) -> bool:
        a = anchor_of(m)
        return (m in model.modifiers and model.modifiers[m].kind == "filter" or bool(life_window(m))
                or (a is not None and ent is not None and ent.anchors.get(a) == ent.anchor))
    if not r or not (x := model.measures[r.name]).base or x.on in STATES or x.guard is not None:       # a guard: asked per entity, by an inner statement
        return False
    if any(model.many(model.facts[str(x.fact)], model.dimensions[d]) for d in value_dims(x.expr)):
        return False
    return all(plain(m) for m in r.mods)


def _leaves_out(model: Model, ref: str, as_of: dt.date, tables: dict[str, str], dialect: DuckDB) -> list[str]:
    """What makes the base measures of a dimension's measure leave entities out (empty for them, SEMANTICS section 1):
    a trim (not a cap) and a condition on the entity's own dimensions, named as the model writes them."""
    r = Resolver(model)
    r.ref(ref)
    from . import _Builder  # the whole builder, made of this module and the others
    sub = _Builder(model, Query((ref,), as_of=as_of), tables, dialect)
    out: list[str] = []
    for i in r.insts:
        if sub.nest(i):
            continue
        if i.trim and model.modifiers[i.trim[0]].kind != "cap" and model.modifiers[i.trim[0]].per is None:   # per an order: no entity left out
            out.append(f"the trim {i.trim[0]}")
        if sub.entity_kept_t(i) is not None:
            f = sub.fact(i)
            def mine(ds: Sequence[str], f: Fact = f) -> bool:
                return bool(ds) and all(sub.entity_way(f, d) is not None for d in ds)
            own = [f"the condition {m}" for m in i.filters if mine(model.modifiers[m].dims)]
            if mine(list(dimensions_of(model.measures[i.measure].where))):
                own.append(f"the condition of {i.measure}")
            out.extend(own or [f"a condition of {i.measure} on the entity's own dimensions"])
    return list(dict.fromkeys(out))


def _lived_by(model: Model, ref: str, period: tuple[dt.date, dt.date] | None = None) -> dict[str, int]:
    """Anchor column -> the day of life from it an entity must have reached by as_of to have a value of the reference: the
    last day of the longest life window counted from that anchor (0 without one: its anchor is on or before as_of). The anchor in use, and
    the anchors its instances name (@anchor), through formulas and nested measures: one pinned to the sign-up has a value
    for a customer who never ordered. `period`: the request's, for a measure of the request (shift(n, period) reads its
    length); a dimension's measure is counted in its own context, without one. Empty for an entity without an anchor."""
    ent = model.entity
    assert ent
    r = Resolver(model, period=period)
    r.ref(ref)
    out: dict[str, int] = {}

    def add(insts: Sequence[Inst], anchor: str | None) -> None:
        for i in insts:
            pinned = i.anchor or anchor
            if pinned and each_of(pinned):          # a window around each event: a value for any entity (over no events: over no rows)
                continue
            column = ent.anchors[pinned] if pinned else ent.anchor
            if column is None:                      # the entity has no life: a value whatever as_of
                continue
            out[column] = max(out.get(column, 0), lived_day(i.life) if i.life else 0)
            if model.measures[i.measure].nested:
                _, sub = r.inner(i)
                add(list(sub.insts), i.anchor or anchor)
    add(list(r.insts), None)
    return out or ({} if ent.anchor is None else {ent.anchor: 0})


def _longest_life(model: Model, ref: str) -> int:
    """The last day of life the longest life window of a reference needs lived (0 without one), through formulas and nested measures."""
    r = Resolver(model)
    r.ref(ref)
    day = 0
    for i in r.insts:
        if i.life:
            day = max(day, lived_day(i.life))
        if model.measures[i.measure].nested:
            _, sub = r.inner(i)
            day = max([day, *(lived_day(j.life) for j in sub.insts if j.life)])
    return day


def _columns(x: exp.Expr) -> list[str]:
    """The names of the columns a piece reads, the model's text in it too."""
    return [c for n in x.walk() for c in (columns_in(n.this) if isinstance(n, t.Text) else (n.name,) if isinstance(n, exp.Column) else ())]
