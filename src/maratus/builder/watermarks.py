"""Each fact's own last day of data (its `watermark`), read in the statement: what as_of bounds for a fact, the earlier
of as_of and that day bounds (Rill's watermark, SQLBI's DatesWithSales per fact; docs/design/comparisons.md)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

from sqlglot import exp

from .. import sqltree as t
from ..grains import whole_until
from ..last_day_sql import mark_row_t
from ..model import Fact
from ..notes import Note
from ..resolve import Inst
from ..savings import saves
from .core import _Core
from .grains import grain_known_note, grain_mark_t
from .samples import _bases
from .sql import most_t

# the last day where the data tell none (a table without rows, no load time on any): no row is after it, and as_of comes first. Here, in one row, and not in the
# condition on the fact's rows: there DuckDB no longer skipped rows by it (40M rows: 0.15 -> 0.3 s). Within ClickHouse's Date32, which ends in 2299
NO_LAST_DAY = dt.date(2200, 1, 1)


class _Watermarks(_Core):
    """Each fact's own last day of data (its `watermark`), read in the statement."""

    def mark_day(self, f: Fact) -> dt.date | None:
        """The last day a fact of whole periods (`grain`) is known on, where the request's day alone tells it: the end of its last whole
        period by as_of. None where the data tell it too (a `watermark`), and for a fact without either."""
        return whole_until(f.grain, self.as_of, self.m.calendar) if f.bounded and f.grain is not None and f.watermark is None and saves("known_day") else None

    def mark_t(self, f: Fact) -> exp.Expr | None:
        """SQL: the last day of the fact's data, a CTE read once (`wm_<fact>`); None when the fact has no watermark
        (nor a grain: then the end of its last whole period, a literal where nothing of the data is asked: mark_day)."""
        if not f.bounded:
            return None
        if (last := self.mark_day(f)) is not None:
            return self.d.date_t(last)
        if f.name not in self.marks:
            day = t.func("coalesce", t.cast(str(f.watermark), "DATE"), self.d.date_t(NO_LAST_DAY)) if f.grain is None else grain_mark_t(self.d, f, self.as_of, self.m.calendar)
            cte = t.cte(f"wm_{f.name}", mark_row_t([t.alias(day, "__wm", quoted=False)], f.watermark, f"{self.rows_of(self.m.marked(f))} AS {self.m.marked(f)}"),
                        materialized=self.d.once_t)
            self.marks[f.name] = cte
        return t.scalar(t.select([t.column("__wm")], t.table(f"wm_{f.name}")))

    def known_t(self, f: Fact, day: dt.date | None = None, back: int = 0) -> exp.Expr:
        """SQL: the last day the fact is known on: `day` (as_of when not given) as a literal, or the fact's own last day of
        data `back` days back (a life window up to day b: the last cohort day old enough is b days before it), the
        earlier of the two. An empty table has no last day: then the literal alone."""
        if (fixed := self.mark_day(f)) is not None:
            return self.d.date_t(min(day or self.as_of, fixed - dt.timedelta(days=back)))
        lit = self.d.date_t(self.as_of if day is None else day)
        mark = self.mark_t(f)
        if mark is None:
            return lit
        if back:
            mark = self.d.shift_t(mark, -back, "day")
        return t.func("least", lit, t.func("coalesce", mark, t.fresh(lit)))

    def known_among_t(self, facts: Iterable[Fact | None | tuple[Fact, ...]], latest: bool = False, day: dt.date | None = None, back: int = 0) -> exp.Expr:
        """SQL: the last day several facts are known on, not after `day` (as_of when not given): the earliest of their last
        days (every one of them is known up to it), or with `latest` the latest (one of them is). A fact without a
        watermark (None: an inner statement's, which reads its own) is known up to `day`. For one fact, `known`; `back`: as its.
        A tuple of facts is one measure's (an inner statement over several): known up to the earliest of theirs, with `latest` too."""
        lit = self.d.date_t(self.as_of if day is None else day)

        def group(x: Fact | None | tuple[Fact, ...]) -> exp.Expr | None:       # several facts counted together: by the earliest
            found = dict.fromkeys(m for f in (x if isinstance(x, tuple) else (x,)) if f is not None and (m := self.mark_t(f)) is not None)
            if not found:
                return None
            return most_t("least", [t.func("coalesce", self.d.shift_t(m, -back, "day") if back else m, t.fresh(lit)) for m in found])
        each = dict.fromkeys(group(x) for x in facts)
        marks = [m for m in each if m is not None]
        if not marks or (latest and len(marks) < len(each)):
            return lit
        inner = marks[0] if len(marks) == 1 else t.func("greatest" if latest else "least", *(t.fresh(m) for m in marks))
        return t.func("least", lit, inner)

    def known_of_t(self, i: Inst, day: dt.date | None = None, back: int = 0) -> exp.Expr:
        """SQL: the last day the instance is known on, as `known`: by its fact's last day of data, or, counted by an inner
        statement, by the earliest of those of the facts under it."""
        return self.known_among_t(self.facts_of(i), day=day, back=back) if self.nest(i) else self.known_t(self.fact(i), day, back)

    def marked(self, i: Inst) -> bool:
        """Whether a fact the instance is counted on has a watermark."""
        return any(f.bounded for f in self.facts_of(i))

    def knows(self, i: Inst) -> bool:
        """Whether the instance's fact has a watermark (its days known may end before as_of)."""
        return self.fact(i).bounded

    def facts_of(self, i: Inst) -> list[Fact]:
        """The facts whose rows the instance is counted on: its own, or, counted by an inner statement (a nested measure
        over a formula, another anchor), those of the base measures under it."""
        if not self.nest(i):
            return [self.fact(i)]
        return list({x.fact: self.m.facts[str(x.fact)] for x in _bases(self.m, i.measure)}.values())

    def marks_of_t(self, i: Inst) -> list[exp.Expr]:
        """SQL of the last day of data of each fact of the instance that has a watermark."""
        return [m for f in self.facts_of(i) if (m := self.mark_t(f)) is not None]

    def mark_ctes_t(self) -> list[exp.CTE]:
        """The CTEs of the watermarks read: before every other, which may read them; and before them those a sample's cut
        reads (sampling.py), in the answer's own statement."""
        return [*(c.copy() for c in self.first), *(t.once(c) for c in self.marks.values())]

    def known_notes(self, live: list[Inst]) -> None:
        """The note of the days known: the facts read up to their own last day of data."""
        marked = list(dict.fromkeys(self.fact(i).name for i in live if self.fact(i).watermark is not None))
        self.notes.extend(grain_known_note(self, list({self.fact(i).name: self.fact(i) for i in live}.values())))
        if marked:
            self.notes.append(Note("WATERMARK", f"{', '.join(marked)}: read up to the last day of {'its' if len(marked) == 1 else 'their'} data "
                                   f"(watermark) where it comes before as_of, {self.as_of}: that day is {'its' if len(marked) == 1 else 'their'} "
                                   f"as_of, so nothing after it is read, and a row or a `period` after it is empty"))
