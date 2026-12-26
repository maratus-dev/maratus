"""The rows of a fact around each event of their entity (`songs@each(downgrades)@life(-7, -1)`; each.py): the fact's rows
joined to the events, a row once per event, with the event's day where the anchor's would be, so that every rule of a
life window reads it. The events are the event measure's rows up to as_of (up to its fact's own last day of data, when
before), chosen by its own conditions; the request's filters and period cut the counted rows and the events' days as
they do under an anchor."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..each import event_of
from ..model import Fact
from ..request import Query
from ..sqltree import Piece
from .core import _Core

MOMENT = "__moment"         # a column of the events' rows: the event's time, in UTC when it is an instant
EVENT_DAY = "__event_day"   # the day of that time on the wall, on the events' rows and on the rows around them


class _Around(_Core):
    """The events a statement's lives start on, for a model with Entity.each."""

    def event_joins_t(self, entity: Piece) -> list[exp.Join]:
        """JOIN of a fact's rows to the events of their entity (`entity`: its column), as __ev(__k, __at, __moment); a
        row without one is in no window. None for a model whose lives start on a column of the entity."""
        ent = self.m.entity
        if ent is None or ent.each is None:
            return []
        return [t.join(self.lookup_t(self.events_t(ent.each), "__ev"), t.compare(t.column("__k", "__ev"), "=", entity))]

    def event_moment_t(self) -> tuple[exp.Expr, bool]:
        """(the event's time on the joined row, whether it is an instant's wall clock in UTC)."""
        ent = self.m.entity
        assert ent is not None and ent.each is not None
        f = self.m.facts[str(self.m.measures[event_of(self.own_m, ent.each).measure].fact)]
        return t.col(MOMENT, "__ev", quoted=False), self._moment_at_t(f) is not None

    def moment_column_t(self, f: Fact) -> exp.Expr:
        """MOMENT on a row of the event measure's fact."""
        at = self._moment_at_t(f)
        return at if at is not None else self.wall_t(f)

    def event_day_t(self, f: Fact) -> exp.Expr:
        """EVENT_DAY on a row of the event measure's fact, and on a row joined to the events (a statement whose lives start on them)."""
        ent = self.m.entity
        return t.col(EVENT_DAY, "__ev", quoted=False) if ent is not None and ent.each is not None else self.d.as_date_t(self.wall_t(f))

    def events_t(self, name: str) -> exp.Expr:
        """(__k, __at, __moment): the entity, the day and the time of each event; the day of the time too where it may be another."""
        from . import _Builder  # the whole builder: this module is one of its parts
        i = event_of(self.own_m, name)
        sub = _Builder(self.own_m, Query((name,), as_of=self.as_of, params=self.q.params, snapshot=self.q.snapshot), self.tables, self.d)
        sub.marks, sub.apart = self.marks, self.apart         # its watermarks and lookups are written with this statement's
        f, x = sub.fact(i), self.m.measures[i.measure]
        days = [EVENT_DAY] if self.events_off_the_day() else []
        rows = sub.fact_select(f, sub.dims(i), [*sub.used_columns(i), MOMENT, *days], False, sub.dates(i))
        conds: list[Piece] = [t.not_(t.is_null(t.col("__entity", quoted=False))), t.not_(t.is_null(t.col("__date", quoted=False))), *sub.conds_t(i)]
        if x.expr:                                             # a count of a column counts the rows where it is not empty
            conds.append(t.not_(t.is_null(sub.value_t(i))))
        cols = [t.alias(t.col("__entity", quoted=False), "__k", quoted=False), t.alias(t.col("__date", quoted=False), "__at", quoted=False),
                t.alias(t.col(MOMENT, quoted=False), MOMENT, quoted=False), *(t.alias(t.col(c, quoted=False), c, quoted=False) for c in days)]
        return t.select(cols, t.subquery(rows, f.table), where=t.and_(*conds))
