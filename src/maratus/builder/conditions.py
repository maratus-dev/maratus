"""The conditions on an instance's rows: the request's filters left to it, the measure's own, its modifiers'."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import TypeVar

from sqlglot import exp

from .. import sqltree as t
from ..dates import LONGEST, _start, _whole
from ..dialect_trees import shaped
from ..filter_tree import FilterTree, every_t
from ..formula import AS_OF, dimensions_of, placeholders
from ..model import (
    LIFECYCLE,
    lived_day,
)
from ..resolve import Inst, _show
from ..savings import saves
from .around import EVENT_DAY
from .core import _Core
from .later import DAY

A = TypeVar("A", dt.date, dt.date | None)
B = TypeVar("B", dt.date, dt.date | None)


def filled_t(text: str, column: Callable[[str], exp.Expr], many: Callable[[str], bool] | None = None) -> exp.Expr:
    """A model's condition with every {dimension} replaced by its node; the text around the placeholders is parsed once
    per text (dialect_trees.shaped). `every(c)` in it: where `c` reads a dimension that `many` says has several values per
    row, a mark for the rows met through its bridge (where.every_t); elsewhere a row has one value and it is `c`."""
    parts: list[str] = []
    pieces: list[exp.Expr] = []
    last = 0
    for start, end, d in placeholders(text):
        parts += [text[last:start], f"__hole{len(pieces)}"]
        pieces.append(column(d))
        last = end + 1
    tree = shaped("".join([*parts, text[last:]]), *pieces)
    if "every" not in text.lower():
        return tree
    bridged = [p.sql() for (_, _, d), p in zip(placeholders(text), pieces, strict=True) if many is not None and many(d)]

    def every(node: exp.Expr) -> exp.Expr:
        if not (isinstance(node, exp.Anonymous) and str(node.this).lower() == "every"):
            return node
        cond = node.expressions[0]
        if any(x.sql() in bridged for x in cond.walk()):
            return every_t(t.paren(cond))
        return t.paren(t.compare(t.case([(cond, t.lit(1))], t.lit(0)), "=", t.lit(1)))     # true, else false: never empty
    return tree.transform(every)


class _Conditions(_Core):
    """The conditions on an instance's rows: the request's filters left to it, the measure's own, its modifiers'."""

    def conds_t(self, i: Inst, bridged: bool = False) -> list[exp.Expr]:
        """Conditions on the instance's rows; `bridged`: only those that read a dimension through a bridge, which its
        source applies (source()), and which the rest leaves out."""
        d, q, period, f = self.d, self.q, self.span(i), self.fact(i)
        out: list[exp.Expr] = []
        until: dt.date | None = None                  # the last day known, where the condition of `period` ends on it
        markers = self.dormant_markers(f)             # the grains whose rows of dormant entities this fact's CTE carries

        def coh() -> exp.Expr:
            return self.coh_t(i)

        def own() -> exp.Expr:                    # `cohort` reads the rows' own cohorts: a shift moves their dates only
            return self.own_coh_t(i)

        if i.life:
            # a life-window measure is about cohorts: the period picks cohort days, days of life are not cut by it
            out.append(t.not_(t.is_null(coh())))      # a window over cohort days reaches back before the period
            out.extend(t.between(c(), d.date_t(s[0]), d.date_t(s[1])) for c, s in ((coh, None if i.window else period), (own, q.cohort)) if s)
            first, last, hours = i.life
            back = lived_day(i.life)                 # the cohort has lived up to that day (by the fact's own last day of data, when before)
            # ... in the dates the row is read by; shifted forward, in its own (later.py)
            out.append(t.compare(own() if self.later(i) else coh(), "<=", self.known_t(f, self.as_of - dt.timedelta(days=back), back)))
            if any(self.by[j].name in q.mature for j in self.kept(i)):
                # the average cohort (a cohort key of a nested measure's `per`): a cohort is a group once the whole of it has
                # lived the window, as a cell of the triangle its step; one a part of which has is no group yet
                out.append(t.compare(t.lit(back), "<=", d.days_t(self.known_t(f), self.cell_end_t(i, left=False))))
            if self.role(i) == "entity" and not self.m.is_anchor_fact(self.fact(i)):
                def day() -> exp.Expr:        # shifted, by the row's own dates (a month's clamping changes no day of life)
                    own = bool(i.shift) and not self.state(i)
                    return d.days_t(t.column("__date0" if own else "__date"), t.column("__anchor0" if own else "__anchor"))
                if hours is not None:      # the moments of the window's hours (hours.py); the days that hold them cut nothing more
                    out.append(self.in_hours_t(i))
                    if self.events_off_the_day():        # an event is old enough when the hours after its own time are over too
                        at = t.column(EVENT_DAY)
                        out.append(t.compare(d.shift_t(at, -i.shift.n, i.shift.unit) if i.shift and not self.later(i) else at, "<=",
                                             self.known_t(f, self.as_of - dt.timedelta(days=back), back)))
                    if self.life_keys(i) and self.off_the_day(i):      # a step of life is one of dates: the days before the anchor lie in none
                        out.append(t.compare(day(), ">=", t.lit(0)))
                elif last is None:       # day `first` or later, the rows up to as_of: each cohort is seen as long as it has lived
                    out += [t.compare(day(), ">=", t.lit(first)), t.compare(t.column(self.dated(i)), "<=", self.known_t(f))]
                elif first == last:
                    out.append(t.compare(day(), "=", t.lit(last)))
                elif first == 0:
                    out.append(t.compare(day(), "<=", t.lit(last)))
                else:
                    out.append(t.between(day(), t.lit(first), t.lit(last)))
        elif self.life_keys(i):
            # a breakdown by day of life is about cohorts, as a life window: the period picks cohort days
            out.append(t.compare(coh(), "<=", self.known_t(f)))
            out.extend(t.between(c(), d.date_t(s[0]), d.date_t(s[1])) for c, s in ((coh, period), (own, q.cohort)) if s)
        else:
            if period and not i.window and not self.funnel_of(i) and i.shift and i.shift.whole:   # whole periods: by the unit a row moved to
                out.append(t.between(d.trunc_t(i.shift.unit, t.column("__date")),
                                     d.date_t(_start(i.shift.unit, period[0], self.m.calendar)), d.date_t(period[1])))
            elif period and not i.window and not self.funnel_of(i):   # a window reaches back before the period; a funnel's period cuts its starts
                until = None if markers else self.cut_day(i)
                span = (period[0], min(period[1], until or period[1]))
                column, start, end = ("__date", *span) if markers else self.own_days(i, *span)
                plain: exp.Expr = t.between(t.column(column), d.date_t(start), d.date_t(end))
                if markers:      # a dormant row is dated on the first day of its period: a period that cuts that period keeps it
                    plain = t.paren(t.or_(plain, *(t.and_(t.not_(t.is_null(t.col(f"__dm_{g}"))),
                                                         t.between(t.column("__date"), d.date_t(_start(g, period[0], self.m.calendar)), d.date_t(period[1])))
                                                  for g in markers)))
                out.append(plain)
            if q.cohort:
                out.append(t.between(own(), d.date_t(q.cohort[0]), d.date_t(q.cohort[1])))
            elif self.role(i) == "entity" and self.cohort_by(i):
                out.append(t.not_(t.is_null(own())))      # a cohort breakdown counts only rows that belong to a cohort
        if (i.life or self.life_keys(i)) and own() != coh() and self.cohort_by(i) and not q.cohort:
            out.append(t.not_(t.is_null(own())))          # ... its own cohort, which a shift does not move
        if i.cut:                                  # @before, @after: the days `period` cuts (cohort days for cohorts), cut further
            def cut_day() -> exp.Expr:
                return coh() if i.life or self.life_keys(i) else t.column("__date")
            out += [t.compare(cut_day(), ">=", d.date_t(i.cut.first))] if i.cut.first else []
            out += [t.compare(cut_day(), "<=", d.date_t(i.cut.last))] if i.cut.last else []
        if self.life_keys(i):
            out.append(self.lived_t(i))
            if any(isinstance(s, tuple) and s[-1][1] is None for s in (self.m.steps[self.by[j].name] for j in self.life_keys(i))):
                out.append(t.compare(t.column(self.dated(i)), "<=", self.known_t(f)))     # an open bracket (30+): its rows up to as_of, as DAY30+
        if self.cut_to_known(i) and i.shift and i.shift.whole:      # whole periods: the unit a row moved to starts by as_of
            out.append(t.paren(t.or_(t.is_null(t.column("__date")), t.compare(d.trunc_t(i.shift.unit, t.column("__date")), "<=", self.known_t(f)))))
            if period:      # a period that starts after as_of leaves the row no day to move, though its unit starts before
                out.append(t.compare(d.date_t(period[0]), "<=", self.known_t(f)))
        elif self.cut_to_known(i) and until is None:          # nothing after as_of (or the fact's last day of data) is counted; the rows without
            out.append(t.paren(t.or_(t.is_null(t.column("__date")), t.compare(t.column("__date"), "<=", self.known_t(f)))))     # a date are after no day
        if self.moved_ahead(i):             # shifted forward, an end or an arrival is moved back: its own day is up to as_of too
            out.append(t.paren(t.or_(t.is_null(t.column("__date0")), t.compare(t.column("__date0"), "<=", self.known_t(f)))))
        if self.fact(i).entity and not self.funnel_of(i):        # where a row lies on an axis of its entity (without one: NO_LINK)
            out += [a.sql_t(self.axis_key_t(i, k), d) for k, a in self.on_axes(i)]
        for k, a in self.on_parts(i):           # the day of the week of the date a key reads; its month, as days
            periods = None if markers else self.on_period_t(i, k, a)
            out.append(a.sql_t(self.part_key_t(i, k), d) if periods is None else periods)
        out += [a.sql_t(self.lifecycle_key_t(i, f"{LIFECYCLE}{g}"), d) for g, a in self.q.on_lifecycles]   # new, returning, ... or dormant
        for g in markers:          # the rows of dormant entities: where the instance keeps the lifecycle key, and has no day of life
            if not self.dormant_kept(i, g):
                out.append(t.paren(t.or_(t.is_null(t.col(f"__dm_{g}")), t.not_(t.compare(t.col(f"__dm_{g}"), "=", t.lit(1))))))
        if i.like:                                  # @same_entities: the entities that have rows in both periods (like.py)
            out.append(self.like_cond_t(i))
        if i.per:
            out.append(t.not_(t.is_null(self.per_t(i))))     # a row without an entity or a value of the dimension is in no group
        if (union := self.union_key_t(i)) is not None:      # ... nor in a union of the time of one
            out.append(t.not_(t.is_null(union)))
        if i.trim and self.m.modifiers[i.trim[0]].unranked == "drop":
            out.append(t.not_(t.is_null(self.trim_key_t(i.trim[0]))))    # `unranked: drop`: the rows no trim ranks (guests) are left out too
        f = self.fact(i)
        tail = [c for c, ds in self.tail_t(i) if any(self.m.many(f, self.m.dimensions[x]) for x in ds) == bridged]
        return tail if bridged else out + self.stratum_t(i) + tail

    def cut_day(self, i: Inst) -> dt.date | None:
        """The last day the instance's rows are counted on where its conditions must say it (cut_to_known) and the request alone tells it; None
        where nothing is to be said, and where the fact's data tell it (a `watermark`)."""
        f = self.fact(i)
        return None if not self.cut_to_known(i) or f.bounded and self.mark_day(f) is None else self.mark_day(f) or self.as_of

    def own_days(self, i: Inst, first: A, last: B) -> tuple[str, A, B]:
        """The column and the days to ask the rows of days `first` to `last` by: under a shift the rows' own date, before it was moved. A shift never
        turns two days round, so the rows moved into some days are those of a stretch of their own; asked of the date as it is, the condition
        reaches the scan and no row's date is moved to be left out (26 million rows moved by a quarter: 2.5 s, 2 threads)."""
        if not saves("own_days") or not i.shift or i.shift.whole or i.shift.unit in LONGEST or self.state(i):        # (the days of a state are read as the shift reads them)
            return "__date", first, last
        return "__date0", first and self.own_day(i, first - DAY) + DAY, last and self.own_day(i, last)

    def parallel_refused(self, i: Inst) -> str | None:
        """Why a measure shifted by whole periods (parallel(n, unit)) cannot be read by the request's keys (None: it can):
        each row reads the whole periods its days move to, which the moved rows give only where every period of a
        calendar key is whole units (a quarter of months, not a week of months: refused), and not by a step of life
        (not built). A funnel's step takes no shift at all (resolve_base)."""
        if not i.shift or not i.shift.whole:
            return None
        n, unit, word = i.shift.n, i.shift.unit, f"parallel({i.shift.n}, {i.shift.unit})"
        if steps := [self.by[j].name for j in self.life_keys(i)]:
            return f"{word} by a step of life ({', '.join(steps)}) is not built; shift({n}, {unit}) moves the days as they are"
        if fine := [k.name for k in self.by if k.kind == "clock"]:
            return f"{word} reads the whole {unit}s a row's days move to, and {', '.join(fine)} is a part of a day: break it down by {unit} or use shift({n}, {unit})"
        # every calendar key of the request, kept or not (@total): a trim's ranking and the rows of a measure under @total read them
        if part := [k.name for k in self.by if k.kind == "date" and not _whole(unit, k.grain, self.m.calendar)]:
            return (f"{word} reads the whole {unit}s a row's days move to, and {', '.join(part)} {'is' if len(part) == 1 else 'are'} not whole {unit}s "
                    f"(each of its rows would read the whole {unit} around it): break it down by {unit} or a longer period, or use "
                    f"shift({n}, {unit})")
        return None

    def rows_refused(self, s: Inst, i: Inst) -> str | None:
        """Why the rows of an answer whose measures make none cannot be those of `s`, the instance `i` asked for without its @total, @by and @ignore
        (SEMANTICS section 5): whole periods by a step of life, which `i` itself is not broken down by. None: they can, or another refusal says why not."""
        steps = [self.by[j].name for j in self.life_keys(s)]
        if not s.shift or not s.shift.whole or not steps or self.lifeless(s) or self.parallel_refused(i):
            return None
        if not any(f.entity for f in self.facts_of(s)) if self.nest(s) else self.missing(s)[1]:       # no link to the step: no rows, said by a note
            return None
        names, keys = ", ".join(steps), ", ".join(k.name for k in self.by)
        broken = f"every key of `by` ({keys})" if len(self.by) > 1 else keys
        shown = _show(s)
        return (f"no measure of the answer is broken down by {broken}, so its rows would be those of {shown}, and whole periods by a step of life ({names}) "
                f"are not built: add a measure that is ({shown.split('@')[0]}), or leave {names} out of `by`")

    def moved_to_known(self, i: Inst) -> bool:
        """Whether the instance is counted on its rows' days moved by a shift, read up to as_of (DAX's DATEADD over the
        days up to the last complete day): a window ends there by its own rule, a state reads the days a shift reads, a
        life window and a step of life count cohorts old enough by as_of."""
        return bool(i.shift) and not i.window and not self.state(i) and not i.life and not self.life_keys(i) and not self.funnel_of(i)

    def cut_to_known(self, i: Inst) -> bool:
        """Whether the instance's own conditions must say that it counts no row after as_of (after the fact's last day
        of data, when before; SEMANTICS section 2). Its fact's rows are read without those dated after that day
        (dates(); a rollup's too, rollup_rows_t()), so only where it counts a row on another day than the row's date (moved
        by a shift; the day a row of intervals ends, or arrives in a cohort); and not where another condition says it already: a window, a
        state, a life window, a step of life and a funnel's step end there, and so does `period` when it ends on or
        before as_of and the fact has no watermark. A step of life ends there only while the rows are not moved later: it
        is judged by the row's own cohort, which a shift does not move, so a shift back moves rows past as_of. A closed life window holds what cohorts
        old enough on the moved dates have lived: its last days, moved, may be past as_of (22 February's 30th day a month back) and are counted."""
        later = i.shift is not None and i.shift.n < 0
        if later and i.life and i.life.hours is not None and not self.ahead(i):       # hours choose the rows by their time: a life old
            return True                                                              # enough may hold one whose moved date is after as_of
        if i.window or self.state(i) or i.life or (self.life_keys(i) and not later) or self.funnel_of(i) or self.ahead(i):   # dated ahead: not cut
            return False
        if self.life_keys(i):       # `period` picks cohort days there, not the rows' days
            return True
        if not (i.shift or self.on(i) == "ended" or self.arrives(i)):
            return False
        return self.knows(i) or (span := self.span(i)) is None or span[1] > self.as_of

    def moved_ahead(self, i: Inst) -> bool:
        """Whether the instance counts the ends or the arrivals of a fact of intervals moved back by a shift forward: an
        end's own day (__date0 of the moved copy) is not cut by the fact's rows (they are cut by their start), nor by the
        moved day up to as_of, which is n units before it; so as of 20 March a February row a month ahead counted the ends
        of 21-31 March (SEMANTICS section 2: a measure read `ended` counts no end after as_of)."""
        if not i.shift or i.shift.n <= 0 or i.window or i.life or self.funnel_of(i) or self.ahead(i):
            return False
        return self.on(i) == "ended" or self.arrives(i)

    def trees_left(self, i: Inst) -> list[int]:
        """Positions of the conditions of the request's `or` and `and` the instance applies to its own rows, not its fact's CTE: those
        its @ignore changes, those reading a dimension through a bridge (applied to the rows met through it), and, for
        a state, those reading a dimension of a state (read on the days read), as for a measure of the ends of rows (read
        at the moment a row ends: the fact's CTE reads it when the row starts), as the request's filters are."""
        f = self.fact(i)
        def left(w: FilterTree) -> bool:
            dims = [self.m.dimensions[d] for d in w.dims()]
            return (w.without(i.ignore) is not w or any(self.m.many(f, x) for x in dims)
                    or ((self.state(i) or self.on(i) == "ended") and any(x.state for x in dims)))
        return [k for k, w in enumerate(self.q.filter_trees) if left(w)]

    def tail_t(self, i: Inst) -> list[tuple[exp.Expr, list[str]]]:
        """(condition, dimensions it reads): the request's filters left to the instance, the measure's `where`, its filter
        modifiers. Those reading a dimension through a bridge are applied to the rows met through it (bridged()); a filter
        there that each value must pass (`every`) to all of them at once (everies())."""
        # a rollup is cut here by every filter (the fact's CTE is not read); its measures' own `where` is in its columns
        applied = set() if i in self.rolled else self.applied.get(self.fact(i).name, {d for d, _ in self.q.filters})
        out: list[tuple[exp.Expr, list[str]]] = [
            (a.sql_t(t.col(f"__d_{d}"), self.d), [d]) for d, a in self.filters(i) if d not in applied and not self.each(i, d, a)]   # left to the instances
        done = set() if i in self.rolled else self.applied_trees.get(self.fact(i).name, set(range(len(self.q.filter_trees))))
        def many(d: str) -> bool:           # `every` in a condition is read on all of the row's values at once
            return d != AS_OF and self.m.many(self.fact(i), self.m.dimensions[d])
        out += [(w.sql_t(lambda d: t.col(f"__d_{d}"), self.d, many), list(w.dims())) for k, w in self.filter_trees(i) if k not in done]

        def column(d: str) -> exp.Expr:        # {as_of}: the request's day, or the fact's own last day of data when before
            if d != AS_OF:
                return t.col(f"__d_{d}")
            f = self.fact(i)        # a date by its form, as the literal is: a dialect adds days to it its own way (`{as_of} - 20`)
            return self.d.as_date_t(self.known_t(f)) if self.mark_t(f) is not None else self.known_t(f)
        out += [(c, []) for c in self.version_conds_t(i)]          # of each record, the version the instance reads
        out += [(c, []) for c in self.kind_conds_t(i)]             # of rows of several kinds, those of one
        x = self.m.measures[i.measure]
        if i in self.rolled and (x.where or self.state(i)):
            out.append((t.compare(t.col(f"__rows_{i.measure}"), ">", t.lit(0)), []))     # a rollup's row makes a row of the answer where the measure has rows of its own
        elif x.where:
            out.append((t.paren(filled_t(x.where, column, many)), list(dimensions_of(x.where))))
        if x.ended_by and self.on(i) == "ended":         # the ends its fact's latest_end made, or the rows' own (own_end)
            out.append((t.compare(t.column("__own"), "=", t.lit(1 if x.ended_by == "itself" else 0)), []))
        for f in i.filters:
            mod = self.m.modifiers[f]
            out.extend((a.sql_t(t.col(f"__d_{dim}"), self.d), [dim]) for dim, a in mod.filters if not self.each(i, dim, a))
            if mod.where:
                out.append((t.paren(filled_t(mod.where, column, many)), list(dimensions_of(mod.where))))
        return out
