"""Flows of a fact of intervals by a cohort: the opening of a row is the close of the eve, so its cohort is decided on
the eve; a row already held when its entity's anchor day comes arrives in the cohort that day, a start. So the
opening plus the starts minus the ends is the closing in every row of a cohort, the anchor's own period too (the
accounting convention: an opening balance is the previous period's close; SEMANTICS section 10)."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..model import Fact
from ..resolve import Inst
from .core import _Core


class _Arrivals(_Core):
    """Which instances read the opening and the arrivals of a cohort, and the rows of the starts with the arrivals."""

    def opening(self, i: Inst) -> bool:
        """Whether the instance reads the opening of each answer row on the answer's calendar (`opening`): the rows held
        at the end of the day before its first day, in a cohort when that eve is not before the anchor. Not on days of
        the entity's life or of an axis of its own, where a row is dated by the last day read."""
        return self.on(i) == "opening" and not self.in_life(i) and not self.axis_state(i)

    def arrives(self, i: Inst) -> bool:
        """Whether the instance counts starts by a cohort (`cohort`, a cohort key): then a row that started before its
        entity's anchor and is still held when the anchor day comes is a start on that day. Not in a life window or by a
        step of life: day 0 is the anchor day, and the opening of the days of life counts the rows held on its eve."""
        return (self.on(i) == "started" and self.role(i) == "entity" and bool(self.q.cohort or self.cohort_by(i))
                and not i.life and not self.life_keys(i))

    def arrive_cte_t(self, f: Fact) -> exp.CTE:
        """The starts of an interval fact as a cohort counts them: its rows, and once more, dated by its entity's anchor
        day, each row that started before that day and holds at the end of the day before it (as `opening` reads the eve:
        the arrivals of a day are the opening the cohort did not have). Every other column is the row's own: a
        dimension of a state, an hour or a step of an axis is read at the row's own start, and __date0 keeps its own
        date (the rows behind a cell show it). One read of the fact's rows."""
        base = f"f_{f.name}"
        eve = self.capped_t(f, "__eve")
        held = t.and_(t.compare(t.column("__date", "r"), "<", t.column("__anchor", "r")),
                      t.paren(t.or_(t.is_null(eve), t.compare(t.fresh(eve), ">=", self.d.day_before_t(t.column("__anchor", "r"))))))
        cols = [t.aliased(t.case([(t.compare(t.column("__in", "w"), "=", t.lit(1)), t.column("__anchor", "r"))], t.column("__date", "r")), "__date")
                if c == "__date" else t.aliased(t.column(c, "r"), c) for c in self.names[base]]
        self.names[f"{base}_in"] = [*self.names[base], "__date0"]
        w = t.subquery(t.union_all([t.select([t.alias(t.lit(0), "__in", quoted=False)]),
                                     t.select([t.alias(t.lit(1), "__in", quoted=False)])]), "w")
        return t.cte(f"{base}_in", t.select([*cols, t.alias(t.column("__date", "r"), "__date0", quoted=False)], t.table(base, "r"),
                                            joins=[t.join(w, how="CROSS")],
                                            where=t.or_(t.compare(t.column("__in", "w"), "=", t.lit(0)), t.paren(held))))
