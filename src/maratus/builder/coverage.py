"""A period in which a fact has no row at all (`gaps: empty`, model/coverage.py): its measures are empty in the answer's
rows of that period, not 0 (SEMANTICS section 2, docs/design/no-data.md).

The periods that have a row are read from the fact's table once more, whatever the request filters (nobody's row, not
no row of this group), as a CTE of distinct keys beside the watermarks'; the rows of the answer are then written again
with the values of the others left out, before any formula reads them."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlglot import exp

from .. import sqltree as t
from ..dates import _start
from ..model import Fact, lived_day
from ..resolve import Inst
from . import _Builder
from .calendar_steps import step_days_t
from .sql import most_t

COVERED = "gp"          # the CTE of the answer's rows with the values in the gaps left out


def _keys(b: _Builder, i: Inst) -> list[int]:
    """The keys of the answer's row that say its days: the calendar's and the clock's (an hour's day), and those of the days before a shift."""
    return [j for j in b.kept(i) if b.by[j].kind in ("date", "clock", "own")]


def _elsewhere(b: _Builder, i: Inst) -> bool:
    """Whether the instance counts rows on other days than those of its row: over a life window or a step of life (its row names cohorts), or a
    window over dates."""
    return bool(i.life or i.over_dates or b.life_keys(i))


def _judged(b: _Builder, i: Inst) -> bool:
    """Whether a gap empties the instance: every fact it counts says so, and it is known which days it reads (not of a nested measure with a life
    or a window: its groups read days of their own). One of another anchor reads the days its own cohorts do, counted by an inner statement or not."""
    return all(f.gaps == "empty" for f in b.facts_of(i)) and not (_elsewhere(b, i) and (b.m.measures[i.measure].nested or b.funnel_of(i) or i.shift and i.shift.whole))


def _text(keys: Sequence[exp.Expr]) -> exp.Expr:
    """Several keys as one value to look up: not every database has a row value in IN."""
    if len(keys) == 1:
        return keys[0]
    return t.concat(*(x for n, k in enumerate(keys) for x in ([t.lit("|")] if n else []) + [t.cast(k, "VARCHAR")]))


def _dated(f: Fact, b: _Builder, once: bool = False) -> exp.Subquery:
    """The dates of the fact's rows, `o`; `once`: each a single time, before they meet the rows of an answer."""
    day = t.piece(f.start(f.table))
    return t.subquery(t.select([t.aliased(b.d.as_date_t(day), "__date")], b.rel_t(f.table, f.table), where=t.not_(t.is_null(t.fresh(day))), distinct=once), "o")


def _covered(b: _Builder, i: Inst, f: Fact, keys: list[int]) -> str:
    """The CTE of the keys of the periods in which the fact has a row the instance could count: on a day of `period` (of its
    own cut), up to the last day known; moved as the instance's rows are."""
    d, cal, shift = b.d, b.m.calendar, i.shift
    own = t.column("__date", "o")

    def day() -> exp.Expr:
        return t.fresh(own) if shift is None else d.shift_t(own.copy(), -shift.n, shift.unit)

    def unit() -> exp.Expr:             # whole periods are read by the unit a row moved to
        return d.trunc_t(shift.unit, day()) if shift is not None and shift.whole else day()
    conds: list[exp.Expr] = []
    if span := b.span(i):
        first = _start(shift.unit, span[0], cal) if shift is not None and shift.whole else span[0]
        conds.append(t.between(unit(), d.date_t(first), d.date_t(span[1])))
    if i.cut:
        conds += [t.compare(day(), ">=", d.date_t(i.cut.first))] if i.cut.first else []
        conds += [t.compare(day(), "<=", d.date_t(i.cut.last))] if i.cut.last else []
    if not f.ahead:
        conds += [t.compare(own.copy(), "<=", b.known_t(f)), *([t.compare(unit(), "<=", b.known_t(f))] if shift else [])]

    def key(j: int) -> exp.Expr:
        k = b.by[j]
        return day() if k.kind == "clock" else d.trunc_t(k.grain, t.fresh(own) if k.kind == "own" else day())
    if keys:
        columns: list[exp.Expr] = [t.aliased(_text([key(j) for j in keys]), "__k")]
    else:
        columns = [t.aliased(t.agg("count"), "__k")]
    body = t.select(columns, _dated(f, b), where=t.and_(*conds) if conds else None, distinct=bool(keys))
    names = [n for n in b.marks if n.startswith(f"on_{f.name}_")]
    if (same := next((n for n in names if b.marks[n].this == body), None)) is not None:
        return same
    name = f"on_{f.name}_{len(names)}"
    b.marks[name] = t.cte(name, body, materialized=d.once_t)
    return name


@dataclass(slots=True)
class _Days:
    """Days between bounds, each side the tightest of its list (none: no bound)."""
    first: list[exp.Expr] = field(default_factory=list)
    last: list[exp.Expr] = field(default_factory=list)

    def add(self, first: exp.Expr | None, last: exp.Expr | None) -> None:
        self.first += [first] if first is not None else []
        self.last += [last] if last is not None else []

    def start(self) -> exp.Expr | None:
        return most_t("greatest", [t.fresh(x) for x in self.first]) if self.first else None

    def end(self) -> exp.Expr | None:
        return most_t("least", [t.fresh(x) for x in self.last]) if self.last else None


NEVER_OVER = 1_000_000            # the last day of life of a bracket without an end


def _read(b: _Builder, i: Inst, f: Fact) -> tuple[_Days, _Days, _Days]:
    """What the answer row `w` reads of the instance, in the dates of the fact's rows before a shift moves them: the days, its cohort days, and the
    days of life (numbers) from the one to the other. A row that is a life of its own (an event's, the entity's) is read on its cohort day."""
    d, by, life = b.d, b.by, i.life
    alone = b.role(i) != "entity" or b.m.is_anchor_fact(f, i.anchor)
    days, lives = _Days(), _Days()
    cohorts = days if alone else _Days()
    by_life = cohorts if life or b.life_keys(i) else days             # what `period` and a cut read; without a life window a calendar key reads the row's date
    by_date = cohorts if life else days

    def own(first: exp.Expr | None, last: exp.Expr | None) -> tuple[exp.Expr | None, exp.Expr | None]:
        """Days as the answer's rows date them, in the rows' own dates."""
        return None if first is None else b.moved_day_t(first, i, False), None if last is None else b.moved_day_t(last, i, True)

    def key(j: int) -> exp.Expr:
        return t.col(f"k{j}", "w", quoted=False)
    ends = b.window_ends(i) if i.window else []
    for j in _row_keys(b, i):
        k = by[j]
        match k.kind:
            case "date" if j not in ends:
                by_date.add(*own(key(j), d.period_last_t(key(j), k.grain)))
            case "own":
                by_date.add(key(j), d.period_last_t(key(j), k.grain))
            case "clock":
                by_date.add(*own(b.key_day_t(j, key(j)), b.key_day_t(j, key(j))))
            case "cohort":
                cohorts.add(key(j), d.period_last_t(key(j), k.grain))
            case _:
                pass
    if i.window:
        first, last, moved = b.window_days(i)
        by_date.add(*((first, last) if moved else own(first, last)))
    elif span := b.span(i):
        by_life.add(*own(d.date_t(span[0]), d.date_t(span[1])))
    if i.cut:
        by_life.add(*own(d.date_t(i.cut.first) if i.cut.first else None, d.date_t(i.cut.last) if i.cut.last else None))
    if b.q.cohort:
        cohorts.add(d.date_t(b.q.cohort[0]), d.date_t(b.q.cohort[1]))
    if life or b.life_keys(i):                                      # the cohorts old enough
        back = lived_day(life) if life else 0
        old = b.known_t(f, b.as_of - dt.timedelta(days=back), back)
        cohorts.add(None, old if b.later(i) else b.moved_day_t(old, i, True))
    if not f.ahead:
        days.add(None, b.known_t(f))
        if i.shift and i.shift.n < 0 and (life is None or life.last is None):       # moved by as_of too; a closed window is lived through whatever day its last ones move to
            days.add(None, b.moved_day_t(b.known_t(f), i, True))
    if not alone:
        lives.add(t.lit(life.first if life else 0), t.lit(life.last) if life and life.last is not None else None)
        for j in b.life_keys(i):
            match b.m.steps[by[j].name]:
                case str(unit):
                    start, end = cohorts.start(), cohorts.end()
                    days.add(None if start is None else step_days_t(d, unit, start, key(j))[0], None if end is None else step_days_t(d, unit, end, key(j))[1])
                case int(n):
                    lives.add(t.times(key(j), t.lit(n)), t.plus(t.times(key(j), t.lit(n)), t.lit(n - 1)))
                case spans:
                    lives.add(key(j), t.case_of(key(j), [(t.lit(x), t.lit(NEVER_OVER if y is None else y)) for x, y in spans]))
    return days, cohorts, lives


def _row_keys(b: _Builder, i: Inst) -> list[int]:
    """The keys of the answer's row that say which days an instance over a life or a window reads."""
    return [j for j in b.kept(i) if b.by[j].kind in ("date", "clock", "own", "cohort", "life")]


def _covered_elsewhere(b: _Builder, i: Inst, f: Fact, final: str) -> exp.Select:
    """A query of the answer's keys (_text) whose rows read a day the fact has a row on, from the first day they read to the last, or read no day at
    all (a step of life no day of the window is in: nothing is missing there); without such keys, of how many rows it has."""
    d, keys = b.d, _row_keys(b, i)
    days, cohorts, lives = _read(b, i, f)
    own = t.column("__date", "o")
    read: list[exp.Expr] = [t.compare(own.copy(), ">=", t.fresh(x)) for x in days.first] + [t.compare(own.copy(), "<=", t.fresh(x)) for x in days.last]
    none = [t.compare(a, ">", z) for x in (days, cohorts, lives) if (a := x.start()) is not None and (z := x.end()) is not None]
    if cohorts is not days:
        youngest, oldest = lives.start(), lives.end()
        if (c := cohorts.start()) is not None and youngest is not None:
            read.append(t.compare(d.days_t(own.copy(), c), ">=", youngest))
            none += [t.compare(d.days_t(t.fresh(x), t.fresh(c)), "<", t.fresh(youngest)) for x in days.last]
        if (c := cohorts.end()) is not None and oldest is not None:
            read.append(t.compare(d.days_t(own.copy(), c), "<=", oldest))
            none += [t.compare(d.days_t(t.fresh(x), t.fresh(c)), ">", t.fresh(oldest)) for x in days.first]
    where = t.or_(*none, t.and_(*read)) if none else t.and_(*read)
    if not keys:
        return t.select([t.aliased(t.agg("count"), "__k")], _dated(f, b, once=True), where=where)
    if d.inlines and i.window and keys == b.window_ends(i):       # the answer's rows are not read again where the periods can be written out
        rows = b.window_keys(i, keys)
    else:
        rows = t.subquery(t.select([t.column(f"k{j}") for j in keys], t.table(final), distinct=True), "w")
    text = _text([b.key_day_t(j, t.col(f"k{j}", "w", quoted=False)) for j in keys])
    return t.select([t.aliased(text, "__k")], rows, joins=[t.join(_dated(f, b, once=True), how="CROSS")], where=where, distinct=True)


def _there(b: _Builder, i: Inst, final: str, made: dict[str, exp.Select]) -> exp.Expr:
    """Whether a fact of the instance has a row in the periods of the answer's row (a row without a date: it is one). `made`: the CTEs over the rows
    of `final` written so far, by name."""
    away = _elsewhere(b, i)
    keys = _row_keys(b, i) if away else _keys(b, i)
    found: list[exp.Expr] = []
    for f in b.facts_of(i):
        name = _named(f, _covered_elsewhere(b, i, f, final), made) if away else _covered(b, i, f, keys)
        if keys:
            row = _text([b.key_day_t(j, t.col(f"k{j}", quoted=False)) for j in keys])
            found.append(t.in_query(row, t.select([t.column("__k")], t.table(name))))
        else:
            found.append(t.compare(t.scalar(t.select([t.column("__k")], t.table(name))), ">", t.lit(0)))
    return t.or_(*(t.is_null(t.col(f"k{j}", quoted=False)) for j in keys), *found)


def _named(f: Fact, body: exp.Select, made: dict[str, exp.Select]) -> str:
    """The name of the CTE with this query, one written before when it is the same."""
    if (same := next((n for n, x in made.items() if x == body), None)) is None:
        same = f"in_{f.name}_{len(made)}"
        made[same] = body
    return same


def covered_rows(b: _Builder, final: str, carry: Sequence[str], columns: dict[Inst, str]) -> list[exp.CTE]:
    """The rows of `final` with each instance of facts with `gaps: empty` empty where they have no row (the last CTE; those it reads before it); none
    when there is no such instance. `carry`: the columns kept as they are, `columns`: each instance's."""
    judged = [i for i in columns if _judged(b, i)]
    if not judged:
        return []
    made: dict[str, exp.Select] = {}
    values = [t.alias(t.case([(_there(b, i, final, made), t.col(a))]) if i in judged else t.col(a), a) for i, a in columns.items()]
    rows = t.cte(COVERED, t.select([*(t.aliased(t.column(c), c) for c in carry), *values], t.table(final)))
    return [*(t.cte(n, x, materialized=b.d.once_t) for n, x in made.items()), rows]
