"""Empty, not 0, where nothing can be known of a measure in a row: days after as_of or the fact's last data, cohorts too young, a day
with no day before it."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .builder.samples import SHOWN_ON
from .builder.sql import most_t
from .dates import _move, _start
from .dialect import DuckDB
from .model import FIXED, Shift
from .resolve import Inst, cohorts_inside
from .statement_ctes import never


def _reach(node: exp.Expr, b: _Builder, insts: dict[Inst, str]) -> exp.Expr:
    """Empty, not 0, where nothing can be known: a row of a window or a state whose period starts after the end of `period`
    or as_of, and a state read on a day before its fact's data starts."""
    if not isinstance(node, exp.Column) or node.table:
        return node
    i = next((i for i, alias in insts.items() if alias == node.name), None)
    if i is None:
        return node
    # read on the days of the answer's calendar (in a life window: as any life window); of another anchor too: the inner
    # statement made its rows empty before its data starts, and a key it has no row for is empty there as well, not 0
    # (the statement holds the CTE of that day for it: anchored_data_starts)
    state = b.state(i) and not b.in_life(i)
    if not b.nest(i) and b.missing(i)[1]:        # an instance with no link is empty already
        return node
    if b.ahead(i):                               # dated ahead (a plan): known after as_of too, `period` cuts it
        return node
    if not (i.windowed or state or _too_young(b, i)):
        return _known(node, b, i)
    d, q, cap = b.d, b.q, b.window_cap(i)
    last, later = b.last_read_t(i, cap), b.later(i)     # by its fact's own last day of data too
    cal = b.cohort_keys(i) if _too_young(b, i) else b.calendar(i)
    starts = [*([span[0]] if (span := b.span(i)) else []), *([q.cohort[0]] if _too_young(b, i) and q.cohort else [])]
    cut = [_moved_first(b, later, i.cut.first) if later else i.cut.first] if i.cut and i.cut.first else []     # its own cut (`@after`): the days it asks for start there
    # `cohort` and a `cohort_` key read the rows' own cohorts, which a shift does not move: old enough by the moved dates
    lim = [cap] * (1 if span else 0) + [b.own_old(i, cap)] * (len(starts) - (1 if span else 0))
    ahead = i.shift if state and i.shift and i.shift.n > 0 else None      # a state shifted forward reads later days
    if any(day > end for day, end in zip(starts, lim)) or any(day > b.as_of for day in (*cut, *(q.cohort or ())[:1])):     # nothing of them is known yet
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("DOUBLE"))
    if ahead and any(_state_first(b, ahead, day) > b.as_of for day in starts[:1]):     # ... the days of `period` moved past as_of
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("DOUBLE"))
    there = [_by(j, _k(j), b.old_by_t(i, j, last) if b.marked(i) else d.date_t(b.old_by(i, j, cap))) for j in cal]
    if ahead:        # a row whose first day, moved forward, is after the last day known: none of its days is known yet
        there += [_by(j, b.moved_day_t(most_t("greatest", [_k(j), *([d.date_t(span[0])] if span else [])]), i, False), b.known_of_t(i)) for j in cal]
    there += [_by(j, _k(j), b.known_of_t(i)) for j in b.cohort_keys(i) if j not in cal]     # a cohort that starts after it
    if b.marked(i):                      # `period` (`cohort`) starts after the last day of data: nothing is known of it
        there += [t.compare(d.date_t(day), "<=", last) for day in (span[:1] if later and span else [] if later else starts)]
        there += [t.compare(d.date_t(day), "<=", b.known_of_t(i)) for day in cut]
        there += [_marked_from(d, q.cohort[0], mark) for mark in b.marks_of_t(i) if q.cohort]
        there += [t.compare(d.date_t(_state_first(b, ahead, day)), "<=", b.known_of_t(i)) for day in starts[:1] if ahead]     # ... or its first day moved forward does
        if later and q.cohort and _too_young(b, i):     # ... `cohort`, by the cohorts' own days
            there.append(t.compare(d.date_t(q.cohort[0]), "<=", b.own_last_t(i)))
    if state and not b.axis_state(i):    # each entity's own steps of an axis: one read before the data start is not read
        if b.on(i) == "opening":
            first = most_t("greatest", [*([d.date_t(span[0])] if span else []), *(_k(j) for j in cal)]) if span or cal else None
            day = None if first is None else b.read_day_t(i, first, first)
            if not span:        # read on the day before the data starts (no key, the totals row): nothing is known then
                there.append(t.paren(t.or_(*(t.not_(t.is_null(_k(j))) for j in cal))) if cal else never())
        else:
            end = most_t("least", [last, *(d.period_last_t(_k(j), b.by[j].grain) for j in cal)])
            day = b.read_day_t(i, end, end)
        if day is not None:
            there.append(t.compare(day, ">=", t.scalar(t.select([t.col("lo", quoted=False)], t.table(f"lo_{b.fact(i).name}")))))
    if not there:
        return node
    return shown_on(there, node)


def _k(j: int) -> exp.Column:
    """The answer row's key at j."""
    return t.col(f"k{j}", quoted=False)


def _by(j: int, day: exp.Expr, last: exp.Expr) -> exp.Expr:
    """The row's key at j is empty, or `day` (read from it) is not after `last`."""
    return t.paren(t.or_(t.is_null(_k(j)), t.compare(day, "<=", last)))


def _marked_from(d: DuckDB, day: dt.date, mark: exp.Expr) -> exp.Expr:
    """`day` is not after a fact's last day of data (`mark`; an empty table has none: true)."""
    return t.compare(d.date_t(day), "<=", t.func("coalesce", mark, d.date_t(day)))


def shown_on(there: Sequence[exp.Expr], node: exp.Expr) -> exp.Expr:
    """The measure's value on the rows where the conditions `there` hold (its calendar key known), empty on the others: the same
    measure, marked so (`SHOWN_ON` in its meta) for what reads it as one instance (a sample's interval)."""
    out = t.case([(t.and_(*there), t.fresh(node))])
    out.meta[SHOWN_ON] = True
    return out


def _known(node: exp.Expr, b: _Builder, i: Inst) -> exp.Expr:
    """Empty, not 0, where nothing of the instance is known (SEMANTICS section 2): in a row one of whose calendar or
    cohort keys starts after its last day known (as_of, or its fact's last day of data when before; a measure counted by
    an inner statement reads the facts under it), and in every row when `period`, `cohort` or its own cut (`@after`)
    starts after that day. A measure shifted forward shows rows dated later than the row's days: it is judged by the
    days they are dated on; a `cohort_` key and `cohort` read the rows' own cohorts, which the shift does not move."""
    d, q = b.d, b.q
    ahead, moved_keys = _ahead(b, i), _moved_keys(b, i)

    def read_key(j: int) -> exp.Expr:
        clock = b.by[j].kind == "clock"
        day = b.key_day_t(j, _k(j)) if clock else _k(j)
        if ahead is None or (j not in moved_keys and not clock):
            return day
        moved = d.shift_t(day, ahead.n, ahead.unit)
        return d.trunc_t(ahead.unit, moved) if ahead.whole else moved
    starts = _read_from(b, i)
    if any(day > b.as_of for day in starts):
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("DOUBLE"))
    # a row that starts after as_of is there only when `fill` adds it (`period` or `cohort` reaches past as_of) or the
    # statement around gives the keys (a nested measure's groups): no instance has rows after as_of, but one moved back
    # by whole periods, whose rows of the days after as_of in its unit carry their cohort there, moved with them
    late = b.late_row_t("g")
    back = bool(i.shift and i.shift.whole and i.shift.n < 0 and any(b.by[j].kind == "cohort" for j in b.cohort_keys(i)))
    past = ahead is not None or back or b.marked(i) or (late is not None and (late.filled or q.frame is not None))
    last = b.known_of_t(i)
    there = [_by(j, read_key(j), last) for j in [*b.cohort_keys(i), *b.clock_keys(i)]] if past else []
    there += [_by(j, _shown_day(b, i, j), last) for j in b.own_keys(i)] if past else []
    for x, start in b.told_together() if past else []:          # by year and month_of_year: the month the two tell
        if x.of <= set(b.kept(i)) and x.key.kind == "date":
            moved = start if ahead is None or not x.of & set(moved_keys) else d.shift_t(start, ahead.n, ahead.unit)
            there.append(t.paren(t.or_(t.is_null(t.fresh(start)), t.compare(d.trunc_t(ahead.unit, moved) if ahead and ahead.whole else moved, "<=", last))))
    there += [_marked_from(d, day, mark) for day in starts for mark in b.marks_of_t(i)]
    return shown_on(there, node) if there else node


def _shown_day(b: _Builder, i: Inst, j: int) -> exp.Expr:
    """The day that tells whether a period before a shift (PER_OWN) is known: the one the shift moves its first day to, which as_of cuts the rows by;
    shifted forward, that first day itself, the later of the two."""
    if i.shift is None or i.shift.n > 0:
        return _k(j)
    moved = b.d.shift_t(_k(j), -i.shift.n, i.shift.unit)
    return b.d.trunc_t(i.shift.unit, moved) if i.shift.whole else moved


def _read_from(b: _Builder, i: Inst) -> list[dt.date]:
    """The first days of what the request asks of the instance, as its rows show them: of `period` and of its own cut
    (`@after`), moved by a shift forward (_first_read); of `cohort` as it is when the instance reads the rows' own
    cohorts, which a shift does not move (cohorts.keeps_cohort)."""
    span, cohort, own = b.span(i), b.q.cohort, b.keeps_cohort(i)
    return [*([_first_read(b, i, span[0])] if span else []), *([cohort[0] if own else _first_read(b, i, cohort[0])] if cohort else []),
            *([_first_read(b, i, i.cut.first)] if i.cut and i.cut.first else [])]


def _moved_keys(b: _Builder, i: Inst) -> list[int]:
    """The calendar and cohort keys whose rows a shift forward shows later days in: not a `cohort_` key that reads the
    rows' own cohorts (cohorts.keeps_cohort)."""
    return [j for j in b.cohort_keys(i) if not (b.by[j].kind == "cohort" and b.keeps_cohort(i))]


def _ahead(b: _Builder, i: Inst) -> Shift | None:
    """The shift of an instance that shows rows dated later than the row's days (forward, counted on its rows' days)."""
    return i.shift if i.shift and i.shift.n > 0 and not b.nest(i) and (b.moved_to_known(i) or b.later(i)) else None


def _first_read(b: _Builder, i: Inst, day: dt.date) -> dt.date:
    """The first day of the rows the instance shows in a row (a period) that starts on `day`: that day, moved by a
    shift forward (to the start of its unit for `parallel`)."""
    ahead = _ahead(b, i)
    return day if ahead is None else _moved_first(b, ahead, day)


def _state_first(b: _Builder, shift: Shift, day: dt.date) -> dt.date:
    """The first day a shifted state reads of a period that starts on `day`: as moved_day_t in SQL, the day after the one its
    eve moves to when that is later (30 January, a month ahead: 1 March, so none of its days is known on 28 February)."""
    first = _moved_first(b, shift, day)
    if shift.whole or shift.unit in FIXED:
        return first
    return max(first, _moved_first(b, shift, day - dt.timedelta(days=1)) + dt.timedelta(days=1))


def _moved_first(b: _Builder, shift: Shift, day: dt.date) -> dt.date:
    """The day a row's first day `day` moves to under a shift: n units away (the start of its unit for `parallel`)."""
    moved = _move(day, shift.n, shift.unit, b.m.calendar)
    return _start(shift.unit, moved, b.m.calendar) if shift.whole else moved


def _lived(node: exp.Expr, b: _Builder, insts: dict[Inst, str]) -> exp.Expr:
    """Empty, not 0, in a cell of the triangle that the instance's fact has not lived by its own last day of data (a
    watermark before as_of), where another fact of the request has: the row is there for that one."""
    if not isinstance(node, exp.Column) or node.table or not (any(k.kind == "life" for k in b.by) or b.curve_axis is not None):
        return node
    i = next((i for i, alias in insts.items() if alias == node.name), None)
    if i is None or not (b.nest(i) or b.life_keys(i) or b.curve_axis in b.axis_keys(i)) or (not b.nest(i) and b.missing(i)[1]):
        return node
    if not (b.marked(i) or b.later(i)) or b.q.cells:      # (an inner statement without a cohort key of the answer: the answer judges its row)
        return node
    if cohorts_inside(b.m, i.measure):    # the average cohort: each cohort is judged in its own cell, in the inner statement
        return node
    # the cell is the row's: its cohort keys, kept by the instance or not (@total(cohort_week): the cohorts together have a
    # value in a row whose own cohort has lived the step), and the instance's plain calendar keys read from the cohort date
    cohorts = None if b.nest(i) else [j for j, k in enumerate(b.by) if k.kind == "cohort" or (k.kind == "date" and j in b.kept(i) and b.from_cohort(i, j))]
    if b.later(i):                        # the later cohorts of the cell, by their own dates
        own = cohorts if cohorts is not None else [j for j, k in enumerate(b.by) if k.kind == "cohort"]
        there = b.lived_later_t(i, own)
        return shown_on(there, node) if there else node        # no step of life among its keys (@by(status)): nothing to have lived
    return shown_on(b.cell_lived_t([_k(j) for j in range(len(b.by))], facts=b.facts_of(i), cohorts=cohorts), node)


def _too_young(b: _Builder, i: Inst) -> bool:
    """A life window without a window over dates: empty in a row whose cohorts are all too young for it (the row's cohort
    key, or a calendar key, which reads the cohort date, starts after the last cohort day old enough), not 0."""
    return bool(i.life) and not i.windowed


def _no_day_before(node: exp.Expr, b: _Builder, insts: dict[Inst, str]) -> exp.Expr:
    """A measure shifted by months, quarters or years is empty on a day with no day before it: shifted back a month,
    30 March has no 30 February (as Power BI's DATEADD gives a blank there). The rows of 29-31 January still count on
    28 February, so the days of a month add up to the month before. A window has a value there: its other days. The day that two keys tell
    together (month and day_of_month) is a day of the row too."""
    if not isinstance(node, exp.Column) or node.table:
        return node
    i = next((i for i, alias in insts.items() if alias == node.name), None)
    if i is None or not i.shift or i.shift[1] in FIXED or i.windowed:   # a window reads the days before it too
        return node
    n, unit = i.shift.n, i.shift.unit
    days = [j for j in b.kept(i) if b.by[j].kind == "date" and b.by[j].grain == "day" or b.by[j].kind == "clock"]     # a cohort_ key reads the row's own cohort: not moved
    read: list[tuple[exp.Expr, exp.Expr]] = [(_k(j), b.key_day_t(j, _k(j))) for j in days]
    read += [(day, day) for x, day in b.told_together() if x.key.grain == "day" and x.key.kind == "date" and x.of <= set(b.kept(i))]
    if not read:
        return node
    d = b.d
    return shown_on([t.paren(t.or_(t.is_null(t.fresh(k)), t.compare(d.shift_t(d.shift_t(t.fresh(day), n, unit), -n, unit), "=", t.fresh(day)))) for k, day in read], node)
