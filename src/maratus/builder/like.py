"""Like-for-like: the rows of the entities present in both periods of a comparison (`@same_entities`), or in every period
of the answer (`@same_entities(all)`).

A cell of the answer is a row's date key (the month of `by: [month]`), or the whole `period` without one. An entity is
present in a cell when the fact has a row of it on a day the cell holds (P0) and in the cell `like` away (P1: the rows
moved into the cell by the shift, as the shifted measure reads them). An instance with `like` keeps the rows of the
(entity, cell) pairs in both sets, whether it reads the cell's own rows or the moved ones, so both sides of a comparison
count the same entities. With `@same_entities(all)`, one set of entities present in every cell of the answer is kept for
every row, so the rows make one comparable series and their changes chain.

With `entity.present` in the model, presence is read from that state fact: an entity is present in a cell when a row of
the state fact is in force on some day of the cell, instead of a row of the measure's fact. Presence is a row of the fact
on a date (or a state in force): the request's filters and the measure's own do not change who was present (as for the
lifecycle, SEMANTICS section 5). The sets read the fact's table up to `period` and as_of, a subquery shared by the
instances that read the same one (Dialect.lookups_apart).
"""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..errors import Conflict
from ..formula import dimensions_of
from ..model import Fact, Hop, LikeAll, Shift, Unit
from ..request import inner_key
from ..resolve import Inst, _show
from ..sqltree import Piece
from .core import _Core
from .sql import spine_together_t


class _Like(_Core):
    """The conditions of an instance that is like-for-like."""

    def like_cell(self, i: Inst) -> Unit | None:
        """The grain of the date key the instance's cells are (None: the whole period); refused with several date keys."""
        if isinstance(i.like, LikeAll):
            # all rows of the answer share the date keys of its breakdown, total and subtotal rows too
            by = {k.name: k for k in self.by}
            keys = [by.get(n) or inner_key(self.m, n) for n in (self.q.like_by or self.q.by)]
            keys = [k for k in keys if k.kind in ("date", "clock")]
        else:
            keys = [self.by[j] for j in self.kept(i) if self.by[j].kind in ("date", "clock")]
        if fine := [k.name for k in keys if k.kind == "clock"]:
            raise Conflict(f"{_show(i)}: like-for-like reads the entities present in a period of days, and by {', '.join(fine)} it is not built: break it down "
                           f"by day, or count the entities of the whole day (@total({', '.join(fine)}))")
        if len({k.name for k in keys}) > 1:
            raise Conflict(f"{_show(i)}: like-for-like reads the entities present in a cell, and {', '.join(k.name for k in keys)} are several date keys "
                           f"(break down by one, or put the others in @total)")
        return keys[0].grain if keys else None

    def like_state(self, i: Inst) -> bool:
        """Whether presence is read from the entity's state fact (`entity.present`)."""
        return bool(self.m.entity and self.m.entity.present)

    def like_fact(self, i: Inst) -> Fact:
        """The fact whose rows (or whose state) say who is present: the entity's state fact, else the measure's fact."""
        if self.m.entity and self.m.entity.present:
            return self.m.facts[self.m.entity.present]
        return self.fact(i)

    def like_set_t(self, i: Inst, moved: bool, known: Piece | None = None) -> exp.Select:
        """SELECT of the keys (__k) of the entities (and cells) the fact has rows of: on the days of the cells (`moved`: the
        days moved into them by the shift `like`); `known`: the last day read, as_of's literal where the statement has no watermark CTE."""
        assert i.like is not None
        if not isinstance(i.like, Shift):
            raise TypeError("@same_entities(all) has no two-period set; use the all form")
        if self.like_state(i):
            return self._state_pairs_t(i, moved, known)
        like, f, d, g = i.like, self.fact(i), self.d, self.like_cell(i)
        tab = f.table

        def day() -> exp.Expr:
            return d.as_date_t(f.start(tab))

        def at() -> exp.Expr:                     # where a row of the fact lands
            return d.shift_t(day(), -like.n, like.unit) if moved else day()

        def upto() -> exp.Expr:
            return self.known_t(f) if known is None else t.fresh(known)

        def entity() -> exp.Expr:
            return t.column(str(f.entity), tab)
        span = self.span(i)
        conds = [t.not_(t.is_null(entity())), *([] if f.ahead else [t.compare(day(), "<=", upto()), t.compare(at(), "<=", upto())])]   # ahead: as_of cuts none of its rows
        if span:
            conds.append(t.between(at(), d.date_t(span[0]), d.date_t(span[1])))
        key = entity() if g is None else _in_cell(entity(), d.trunc_t(g, at()))
        return t.select([t.aliased(key, "__k")], self.rel_t(tab, tab), where=t.and_(*conds), distinct=True)

    def like_cond_t(self, i: Inst) -> exp.Expr:
        """The condition that keeps the rows of the entities present in both periods, in the cell of each row, or in every
        period of the answer (`all`)."""
        assert i.like is not None
        g = self.like_cell(i)
        if isinstance(i.like, LikeAll):
            return t.in_query(t.column("__entity"), t.select([t.column("__k")], self.lookup_t(self._all_set_t(i), "__like")))
        both = self.lookup_t(t.intersect(self.like_set_t(i, False), self.like_set_t(i, True)), "__like")
        row = t.column("__entity") if g is None else _in_cell(t.column("__entity"), self.d.trunc_t(g, t.column("__date")))
        return t.in_query(row, t.select([t.column("__k")], both))

    # --- the cells of the answer (a date key's calendar periods in `period`, or the fact's cells without one)
    def _cells_t(self, i: Inst) -> exp.Select:
        """SELECT __c (first day), __e (last day) of the answer's cells of the date key, capped at as_of."""
        g = self.like_cell(i)
        assert g is not None
        d = self.d
        raw = self.span(i)
        if raw is not None:
            last = raw[1] if self.fact(i).ahead else min(raw[1], self.as_of)
            if raw[0] > last:
                return self._empty_cells()
            body = spine_together_t(d, [(0, g)], (raw[0], last), self.m.calendar)
            sub = t.subquery(body, "sp")
            c = t.col("k0", "sp", quoted=False)
            return t.select([t.alias(t.fresh(c), "__c", quoted=False),
                             t.alias(d.period_last_t(t.fresh(c), g), "__e", quoted=False)], sub)
        f = self.fact(i)
        tbl = f.table
        day = d.as_date_t(f.start(tbl))
        conds = [] if f.ahead else [t.compare(t.fresh(day), "<=", self.known_t(f))]
        inner = t.select([t.alias(d.trunc_t(g, day), "__c", quoted=False)], self.rel_t(tbl, tbl),
                         where=t.and_(*conds) if conds else None, distinct=True)
        c = t.col("__c", "in0", quoted=False)
        return t.select([t.alias(t.fresh(c), "__c", quoted=False),
                         t.alias(d.period_last_t(t.fresh(c), g), "__e", quoted=False)], t.subquery(inner, "in0"))

    def _empty_cells(self) -> exp.Select:
        """No cell: a query of the cell columns with no row."""
        def null_date() -> exp.Expr:
            return t.cast(exp.Null(), "DATE")
        return t.select([t.alias(null_date(), "__c", quoted=False), t.alias(null_date(), "__e", quoted=False)],
                        where=exp.EQ(this=t.lit(1), expression=t.lit(0)))

    def _cells_count_t(self, i: Inst) -> exp.Expr:
        """Scalar subquery: how many cells the answer has."""
        return t.scalar(t.select([t.alias(t.agg("count"), "__n", quoted=False)], t.subquery(self._cells_t(i), "cc")))

    # --- a state fact's rows as presence spans (__e, __s, __l): days an entity is present, moved as the shift reads
    def _state_spans_t(self, i: Inst, moved: bool, known: Piece | None = None) -> exp.Select:
        """SELECT __e, __s (first day present), __l (last day present; NULL: open) from the entity's state fact, cut at
        known (as_of or its watermark), the days moved by -like.n when `moved`; of the request's `period`, its days only."""
        f = self.like_fact(i)
        d, tbl = self.d, f.table
        assert f.interval and f.entity is not None
        known_expr = t.piece(known) if known is not None else self.known_t(f)
        cut_known = not f.ahead
        base: Piece = self.rel_t(tbl, tbl)
        if f.until == "until_next":
            assert f.end is not None
            inner = t.select([t.star("__x"), *self.next_row_t(f, "__x")], self.rel_t(tbl, "__x"))
            base = t.subquery(inner, tbl)
        joins: list[exp.Join] = []
        if f.latest_end and dimensions_of(f.latest_end):
            hops: list[Hop] = []
            for dim_name in dimensions_of(f.latest_end):
                hops.extend(self.m.route(f, self.m.dimensions[dim_name].table) or ())
            joins = self.joined_t(list(dict.fromkeys(hops)))
        entity = t.col(f.entity, tbl, quoted=False)
        start0 = d.as_date_t(t.piece(f.start(tbl)))
        held = self.held_t(f)
        last_alias = held[0]
        assert isinstance(last_alias, exp.Alias)
        cols: list[Piece] = [t.alias(entity, "__e", quoted=False), t.alias(start0, "__s0", quoted=False),
                             t.alias(t.fresh(last_alias.this), "__l0", quoted=False)]
        cap_name: str | None = None
        if f.latest_end:
            cap_alias = held[2]
            assert isinstance(cap_alias, exp.Alias)
            cols.append(t.alias(t.fresh(cap_alias.this), "__c0", quoted=False))
            cap_name = "__c0"
        raw = t.select(cols, base, where=t.not_(t.is_null(t.fresh(entity))), joins=joins)
        s0 = t.col("__s0", "r0", quoted=False)
        l0 = t.col("__l0", "r0", quoted=False)
        if cap_name is not None:
            c0 = t.col(cap_name, "r0", quoted=False)
            last_raw: exp.Expr = t.case([(t.or_(t.is_null(t.fresh(l0)), t.compare(t.fresh(c0), "<", t.fresh(l0))), t.fresh(c0))], t.fresh(l0))
        else:
            last_raw = t.fresh(l0)
        if cut_known:
            effective: exp.Expr = t.case([(t.or_(t.is_null(t.fresh(last_raw)), t.compare(t.fresh(last_raw), ">", t.fresh(known_expr))), t.fresh(known_expr))],
                                         t.fresh(last_raw))
        else:
            effective = t.fresh(last_raw)
        valid0 = t.or_(t.is_null(t.fresh(effective)), t.compare(t.fresh(effective), ">=", t.fresh(s0)))
        delta: Shift | None = None
        if moved:
            assert isinstance(i.like, Shift)
            delta = Shift(-i.like.n, i.like.unit)
        if delta is None:
            s1, l1 = t.fresh(s0), t.fresh(effective)
        else:
            s1 = d.shift_t(t.fresh(s0), delta.n, delta.unit)
            l1 = d.shift_t(t.fresh(effective), delta.n, delta.unit)
            if cut_known:
                l1 = t.case([(t.is_null(t.fresh(l1)), t.cast(exp.Null(), "DATE")),
                             (t.compare(t.fresh(l1), ">", t.fresh(known_expr)), t.fresh(known_expr))], t.fresh(l1))
        r1 = t.select([t.alias(t.col("__e", "r0", quoted=False), "__e", quoted=False),
                       t.alias(s1, "__s", quoted=False), t.alias(l1, "__l", quoted=False)],
                      t.subquery(raw, "r0"), where=valid0)
        first: exp.Expr = t.col("__s", "r1", quoted=False)
        last: exp.Expr = t.col("__l", "r1", quoted=False)
        if span := self.span(i):          # the days of `period` only: its first and last cells may be parts of a month
            a, b = self.d.date_t(span[0]), self.d.date_t(span[1])
            last = t.case([(t.or_(t.is_null(t.fresh(last)), t.compare(t.fresh(last), ">", b)), t.fresh(b))], t.fresh(last))
            first = t.case([(t.compare(t.fresh(first), "<", a), t.fresh(a))], t.fresh(first))
        valid = t.or_(t.is_null(t.fresh(last)), t.compare(t.fresh(last), ">=", t.fresh(first)))
        return t.select([t.col("__e", "r1", quoted=False), t.alias(first, "__s", quoted=False), t.alias(last, "__l", quoted=False)],
                        t.subquery(r1, "r1"), where=valid)

    def _state_cells_t(self, i: Inst, moved: bool, known: Piece | None = None) -> exp.Select:
        """SELECT DISTINCT __e, __c: the entities with a state in force on a day of a cell; without a date key __e alone."""
        spans = t.subquery(self._state_spans_t(i, moved, known), "sp")
        entity = t.col("__e", "sp", quoted=False)
        if self.like_cell(i) is None:          # the spans are cut at the period already
            return t.select([entity], spans, distinct=True)
        last, cell = t.col("__l", "sp", quoted=False), t.col("__c", "cc", quoted=False)
        on = t.and_(t.compare(t.col("__s", "sp", quoted=False), "<=", t.col("__e", "cc", quoted=False)),
                    t.paren(t.or_(t.is_null(last), t.compare(t.fresh(last), ">=", t.fresh(cell)))))
        return t.select([entity, cell], spans, joins=[t.join(t.subquery(self._cells_t(i), "cc"), on)], distinct=True)

    def _state_pairs_t(self, i: Inst, moved: bool, known: Piece | None = None) -> exp.Select:
        """SELECT __k of the state presence pairs (entity and cell; entity alone without a date key)."""
        entity: exp.Expr = t.col("__e", "st", quoted=False)
        if self.like_cell(i) is not None:
            entity = _in_cell(entity, t.col("__c", "st", quoted=False))
        return t.select([t.alias(entity, "__k", quoted=False)], t.subquery(self._state_cells_t(i, moved, known), "st"))

    # --- entities present in every cell of the answer (@same_entities(all))
    def _present_t(self, i: Inst, known: Piece | None = None) -> exp.Select:
        """SELECT DISTINCT __e, __c: who is present in which cell of the answer; without a date key __e alone."""
        if self.like_state(i):
            return self._state_cells_t(i, False, known)
        f, g = self.fact(i), self.like_cell(i)
        assert f.entity is not None
        day, entity = self.d.as_date_t(f.start(f.table)), t.col(f.entity, f.table, quoted=False)
        conds: list[exp.Expr] = [t.not_(t.is_null(entity))]
        if not f.ahead:
            conds.append(t.compare(t.fresh(day), "<=", t.piece(known) if known is not None else self.known_t(f)))
        if span := self.span(i):
            conds.append(t.between(t.fresh(day), self.d.date_t(span[0]), self.d.date_t(span[1])))
        cols: list[Piece] = [t.alias(t.fresh(entity), "__e", quoted=False)]
        if g is not None:
            cols.append(t.alias(self.d.trunc_t(g, t.fresh(day)), "__c", quoted=False))
        return t.select(cols, self.rel_t(f.table, f.table), where=t.and_(*conds), distinct=True)

    def _cells_of_t(self, i: Inst, known: Piece | None = None) -> exp.Select:
        """SELECT __e, __n: in how many cells of the answer each entity is present (without a date key, in the one)."""
        entity, one = t.col("__e", "en", quoted=False), self.like_cell(i) is None
        n = t.lit(1) if one else t.agg("count", t.col("__c", "en", quoted=False), distinct=True)
        return t.select([entity, t.alias(n, "__n", quoted=False)], t.subquery(self._present_t(i, known), "en"),
                        group_by=[] if one else [t.fresh(entity)])

    def _all_set_t(self, i: Inst, known: Piece | None = None) -> exp.Select:
        """SELECT __k: the entities present in every cell of the answer, one set for all rows."""
        every = None if self.like_cell(i) is None else t.compare(t.col("__n", "gg", quoted=False), "=", self._cells_count_t(i))
        return t.select([t.alias(t.col("__e", "gg", quoted=False), "__k", quoted=False)],
                        t.subquery(self._cells_of_t(i, known), "gg"), where=every)

    def like_probe_t(self, i: Inst, known: Piece) -> exp.Select:
        """The three counts of an all context for the probe: counted, left out, and the number of cells."""
        n = t.col("__n", "gg", quoted=False)
        cells = t.lit(1) if self.like_cell(i) is None else self._cells_count_t(i)

        def those(cond: exp.Expr) -> exp.Expr:
            return t.agg("count", t.case([(cond, t.lit(1))]))
        return t.select([t.alias(those(t.compare(t.fresh(n), "=", t.fresh(cells))), "__a", quoted=False),
                         t.alias(those(t.compare(t.fresh(n), "<", t.fresh(cells))), "__b", quoted=False),
                         t.alias(t.fresh(cells), "__c", quoted=False)], t.subquery(self._cells_of_t(i, known), "gg"))


def _in_cell(entity: Piece, cell: Piece) -> exp.Expr:
    """An entity in a cell of the answer (the first day of its period), as one text."""
    return t.concat(t.cast(entity, "VARCHAR"), t.lit("|"), t.cast(cell, "VARCHAR"))
