"""Dormant rows of the lifecycle keys: PostHog's dormant, the entities active in the period before and not in this one.

The rows of a fact on a date can carry new, returning and resurrecting; a dormant entity has no row in the period at all.
A filter on a lifecycle key that lets `dormant` through (`filters: {"lifecycle_week": {"in": ["returning", "dormant"]}}`)
asks for those rows: when `by` has the period key of the lifecycle's grain and the lifecycle key, the fact's rows carry,
next to the fact's own rows, a row per dormant entity and period (docs/design/cohort-triangle.md, "Dormant rows").
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable

from sqlglot import exp

from .. import sqltree as t
from ..allowed import Allowed
from ..dates import _next_start, _start
from ..model import IDENT, LIFECYCLE, Fact, Grain
from ..notes import Note
from ..resolve import Inst, _show
from .core import _Core

DORMANT = "dormant"


def admits(a: Allowed, value: str) -> bool:
    """Whether a filter of a lifecycle key lets the value through (the filters of a lifecycle key are lists of the four
    values: in, not or empty, checked by request._on_lifecycle)."""
    return not ((a.one_of is not None and value not in a.one_of) or (a.none_of is not None and value in a.none_of))


def seen_name(f: Fact, g: Grain) -> str:
    """The CTE of the fact's rows up to as_of by entity and period of g (who was active when)."""
    return f"lc_seen_{f.name}_{g}"


def dorm_name(f: Fact, g: Grain) -> str:
    """The CTE of the entities dormant in a period of g: __entity, __t the first day of the period."""
    return f"dorm_{f.name}_{g}"


def marker(g: Grain) -> str:
    """The column of a fact's rows that is 1 in a dormant row of grain g, NULL in the fact's own rows."""
    return f"__dm_{g}"


class _Dormant(_Core):
    """Dormant rows of the lifecycle keys: who they are, the spine of (entity, period) they stand for, the rows a fact's
    CTE carries for them, and the checks of a request that asks for them."""

    def dormant_grains(self) -> tuple[Grain, ...]:
        """The grains whose lifecycle a request filter lets `dormant` through: the periods whose dormant rows it asks for."""
        return tuple(g for g, a in self.q.on_lifecycles if admits(a, DORMANT))

    def dormant_by(self, g: Grain) -> bool:
        """Whether `by` has both keys of a dormant row of grain g: the period key (`month`) and its lifecycle key."""
        return (any(k.kind == "date" and k.grain == g for k in self.by)
                and any(k.kind == "stage" and k.name == f"{LIFECYCLE}{g}" for k in self.by))

    def dormant_fact(self, f: Fact) -> bool:
        """Whether the fact can tell its dormant rows: it has an entity (not one started on each row, nor on its changes),
        and its date is a plain column of days (not SQL, not an instant)."""
        ent = self.m.entity
        return bool(ent is not None and f.entity and not f.interval and ent.each is None and f.changes is None
                    and f.date and IDENT.fullmatch(f.date) and f.date not in f.instants
                    and (f.of is None or IDENT.fullmatch(self.m.facts[f.of].date)))

    def dormant_markers(self, f: Fact) -> list[Grain]:
        """The grains whose dormant rows the fact's CTE carries: dormant is asked for g, `by` has its two keys, and the
        fact can tell them."""
        return [g for g in self.dormant_grains() if self.dormant_by(g) and self.dormant_fact(f)]

    def dormant_check(self, whole: str, facts: Iterable[Fact]) -> str | None:
        """Why the request cannot show the dormant rows its filter asks for (None when it can). The rows of the answer
        (not a total or subtotal row, `whole`): dormant needs the period key of its grain next to its lifecycle key in
        `by`, no other period or lifecycle key (a row of a period says which period it is), no step of life, axis key
        or part of a date (a dormant entity has no day in the period). The facts that make rows need a plain date column."""
        asked, made = self.dormant_grains(), list({f.name: f for f in facts}.values())
        if not asked or whole:
            return None
        ent = self.m.entity
        for g in asked:
            if not self.dormant_by(g):
                return (f"dormant: the filter on {LIFECYCLE}{g} lets dormant through, and a dormant row needs the period and its "
                        f"lifecycle in by: put {g} and {LIFECYCLE}{g} in by (or take 'dormant' out of the filter)")
            other = [k.name for k in self.by if (k.kind == "cohort" or k.kind == "date" and k.grain != g
                                                 or k.kind == "stage" and k.name.startswith(LIFECYCLE) and k.name != f"{LIFECYCLE}{g}")]
            if other:
                return (f"dormant: the dormant rows of {LIFECYCLE}{g} go with the key {g} alone: {', '.join(other)} is another period, "
                        f"which a row of {LIFECYCLE}{g} does not say; break down by {g} and {LIFECYCLE}{g}, and by other keys beside them")
            let_go = [k.name for k in self.by if k.kind in ("life", "axis", "part", "clock")]
            if let_go:
                return (f"dormant: a dormant entity has no row in the period, so no day of life, place on an axis or part of a date: "
                        f"take {', '.join(let_go)} out of by next to {LIFECYCLE}{g}")
            for f in made:
                if ent is not None and f.entity and not f.interval and not self.dormant_fact(f):
                    why = ("lives start on each event (each(…))" if ent.each is not None else
                           "its date is a column of instants" if f.date in f.instants else f"its date is {f.date!s}, not a plain column of days")
                    return f"dormant: {f.name} cannot tell its dormant rows: {why}"
        return None

    def dormant_open(self, live: Iterable[Inst]) -> None:
        """A note when the answer has dormant rows of a period not over by as_of: its number can only fall until the period
        ends (145 customers on the 5th of March, 101 at its end), so it does not say how many went dormant in it."""
        for g in self.dormant_grains():
            shown = [_show(i) for i in live if self.dormant_kept(i, g) and g in self.dormant_markers(self.fact(i))]
            first = _start(g, self.as_of, self.m.calendar)
            last = _next_start(first, g, self.m.calendar) - dt.timedelta(days=1)
            asked = self.q.period is None or self.q.period[0] <= self.as_of and first <= self.q.period[1]
            if shown and asked and last > self.as_of:
                self.notes.append(Note("DORMANT_SO_FAR", f"{', '.join(dict.fromkeys(shown))}: the {g} of {first} is not over by as_of, {self.as_of}: its dormant "
                                       f"row counts those active in the {g} before and not back yet, a number that can only fall until {last}, not "
                                       f"those who went dormant in it"))

    def dormant_ctes(self, facts: Iterable[str]) -> list[exp.CTE]:
        """The CTEs of the dormant rows of these facts (those of the instances read): the entity's rows up to as_of by
        period (`seen_name`) and the entities dormant in a period (`dorm_name`), for every grain in dormant_markers."""
        out: list[exp.CTE] = []
        for name in dict.fromkeys(facts):
            f = self.m.facts[name]
            for g in self.dormant_markers(f):
                seen, dorm = self.dormant_spine_t(f, g)
                out += [t.cte(seen_name(f, g), seen), t.cte(dorm_name(f, g), dorm)]
        return out

    def dormant_spine_t(self, f: Fact, g: Grain) -> tuple[exp.Expr, exp.Expr]:
        """(the fact's rows up to as_of: entity __e, period __p; the dormant entities: __entity, period __t). An entity is
        dormant in period t when it was active in t - 1 and not in t, its anchor is known and before t, and t has started
        by as_of. Activity is the fact's whole table up to as_of, whatever the filters, as `returning` reads it."""
        d, ent = self.d, self.m.entity
        assert ent is not None and f.entity
        day_one = ent.anchor_at(ent.table)
        assert day_one is not None         # a lifecycle without an anchor is refused (lifeless)
        e_col, day = t.col(f.entity, "__a", quoted=False), t.col(f.date, "__a", quoted=False)
        seen = t.select([t.alias(e_col, "__e", quoted=False), t.alias(d.trunc_t(g, d.as_date_t(t.fresh(day))), "__p", quoted=False)],
                        self.rel_t(f.table, "__a"),
                        where=t.and_(t.not_(t.is_null(t.fresh(e_col))),
                                     t.compare(t.fresh(day), "<", d.date_t(self.as_of + dt.timedelta(days=1)))),
                        distinct=True)
        e_s, p_s = t.col("__e", "__s", quoted=False), t.col("__p", "__s", quoted=False)
        e_n, p_n = t.col("__e", "__n", quoted=False), t.col("__p", "__n", quoted=False)
        anchor: exp.Expr = t.piece(day_one)

        def nxt() -> exp.Expr:
            return d.shift_t(t.fresh(p_s), 1, g)
        dorm = t.select([t.alias(t.fresh(e_s), "__entity", quoted=False), t.alias(nxt(), "__t", quoted=False)],
                        t.table(seen_name(f, g), "__s"),
                        joins=[t.join(t.table(seen_name(f, g), "__n"),
                                      t.and_(t.compare(t.fresh(e_n), "=", t.fresh(e_s)), t.compare(t.fresh(p_n), "=", nxt())), "LEFT"),
                               t.join(self.rel_t(ent.table, ent.table), t.compare(t.col(ent.key, ent.table, quoted=False), "=", t.fresh(e_s)), "JOIN")],
                        where=t.and_(t.is_null(e_n), t.compare(nxt(), "<=", d.date_t(self.as_of)),
                                     t.not_(t.is_null(anchor)), t.compare(t.fresh(anchor), "<", nxt())))
        return seen, dorm

    def dormant_columns(self, tab: str, pieces: Iterable[object], markers: list[Grain]) -> list[str]:
        """The columns of the fact's table (aliased `tab`) the pieces read: its tree nodes and the model's SQL leaves."""
        names: list[str] = []
        skip = {marker(g) for g in markers}

        def add(name: str) -> None:
            if name and name not in skip and name not in names:
                names.append(name)

        def take(x: object) -> None:
            if isinstance(x, str):
                for m in re.finditer(rf'(?<![\w"]){re.escape(tab)}\."?([A-Za-z_][A-Za-z0-9_]*)"?', x):
                    add(m.group(1))
                return
            if not isinstance(x, exp.Expr):
                return
            for node in x.walk():
                if isinstance(node, exp.Column) and node.table == tab:
                    add(node.name)
                elif isinstance(node, t.Text):
                    take(node.this)

        for piece in pieces:
            take(piece)
        return names

    def dormant_from_t(self, f: Fact, cols: list[str], source: exp.Expr, tab: str) -> exp.Expr:
        """The FROM of a fact's rows when they carry dormant rows (dormant_markers): the fact's rows (`source`) and, for each
        grain g, a row per dormant entity and period, UNION ALL'd: the entity in the fact's entity column, the first day of
        the period in its date column, NULL in every other column, and 1 in `marker(g)`. `cols`: the columns of the fact's
        table its rows read (the columns the instances read, the keys of its joins, its dates, the columns of its dimensions
        on its own table)."""
        markers = self.dormant_markers(f)
        if not markers or not f.entity or not f.date:
            return source

        def real() -> exp.Select:
            sel: list[exp.Expr] = [t.alias(t.col(c, tab, quoted=False), c, quoted=False) for c in cols]
            sel += [t.aliased(exp.Null(), f'"{marker(g)}"') for g in markers]
            return t.select(sel, source)

        def virtual(g: Grain) -> exp.Select:
            sel: list[exp.Expr] = [t.alias(t.col("__entity", "__s", quoted=False) if c == f.entity else
                                           t.cast(t.col("__t", "__s", quoted=False), "DATE") if c == f.date else exp.Null(), c, quoted=False) for c in cols]
            sel += [t.aliased(t.lit(1) if g2 == g else exp.Null(), f'"{marker(g2)}"') for g2 in markers]
            return t.select(sel, t.table(dorm_name(f, g), "__s"))
        return t.union_all([real(), *(virtual(g) for g in markers)])

    def dormant_kept(self, i: Inst, g: Grain) -> bool:
        """Whether the instance sees the dormant rows of grain g: it keeps the lifecycle key of g, and no life window, step
        of life, state or funnel's step of its own (a dormant entity has no day of activity in the period)."""
        name = f"{LIFECYCLE}{g}"
        return (any(self.by[j].name == name for j in self.kept(i)) and not i.life and not self.life_keys(i)
                and not self.state(i) and not self.funnel_of(i))
