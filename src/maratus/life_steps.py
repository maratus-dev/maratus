"""Two steps of one life beside each other in `by` (life_quarter and life_month): whether one tells the other, and which pairs of them a day of a
life has (SEMANTICS section 5, "Filling" and "Calculations over the answer"; docs/design/calculations-over-rows.md, "Two steps of one life").

Steps counted in days (30 days a step, brackets of days) are spans of days of life, compared as such. Steps by the calendar are counted from the
period the life starts in: the month 1 of a life that starts in January is in its quarter 0, of one that starts in March in its quarter 1, so a month
tells the quarter only where a cohort key says in which month the lives start. The two kinds say nothing of each other."""
from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

from sqlglot import exp

from . import sqltree as t

if TYPE_CHECKING:
    from .model.refs import AgeUnit, Step
    from .sqltree import Piece

MONTHS_IN: dict[AgeUnit, int] = {"month": 1, "quarter": 3, "year": 12}


def step_tells(a: Step, k: Step, start_known: bool) -> bool:
    """Whether every step of `a` lies in one step of `k`; `start_known`: the lives of a row start in one period of `a`."""
    if isinstance(a, str) or isinstance(k, str):
        return isinstance(a, str) and isinstance(k, str) and (a == k or (start_known and MONTHS_IN[k] > MONTHS_IN[a]))
    if isinstance(k, int):
        return k % a == 0 if isinstance(a, int) else all(last is not None and first // k == last // k for first, last in a)
    if isinstance(a, int):          # days in no bracket have no row: a step may hold them beside one bracket
        return all(last is not None and last // a < first // a for (_, last), (first, _) in pairwise(k))
    return all(sum(first <= (end if end is not None else first) and (last is None or start <= last) for start, end in k) <= 1 for first, last in a)


def _days_t(spec: int | tuple[tuple[int, int | None], ...], k: Piece) -> tuple[exp.Expr, exp.Expr]:
    """SQL: the first and the last day of life of the step k (an open bracket's last: a day no life reaches)."""
    if isinstance(spec, int):
        return t.times(t.paren(t.fresh(k)), t.lit(spec)), t.plus(t.times(t.paren(t.fresh(k)), t.lit(spec)), t.lit(spec - 1))
    return t.fresh(k), t.case_of(t.fresh(k), [(t.lit(a), t.lit(10 ** 8 if b is None else b)) for a, b in spec])


def meet_t(a: Step, x: Piece, b: Step, y: Piece, start: Piece | None) -> list[exp.Expr]:
    """SQL: the conditions under which some day of a life is in the step x of `a` and in the step y of `b`; none for a step by days beside one by the
    calendar. `start`: a date in the month (quarter) the row's lives start in, as the finer of two steps by the calendar needs it; without it, any life."""
    if isinstance(a, str) and isinstance(b, str):
        if MONTHS_IN[a] > MONTHS_IN[b]:
            a, x, b, y = b, y, a, x
        n = MONTHS_IN[b] // MONTHS_IN[a]
        low: exp.Expr = t.lit(0)
        high: exp.Expr = t.lit(n - 1)          # where in the longer period the life starts: 0 .. n - 1
        if start is not None:
            month = t.paren(t.minus(t.extract("MONTH", t.fresh(start)), t.lit(1)))
            low = t.mod(month, t.lit(n)) if a == "month" else t.func("floor", t.div(month, t.lit(3.0)))
            high = t.fresh(low)
        longer = t.times(t.lit(n), t.paren(t.fresh(y)))
        return [t.compare(longer, "<=", t.plus(t.fresh(x), high)), t.compare(t.plus(t.fresh(x), low), "<=", t.plus(t.fresh(longer), t.lit(n - 1)))]
    if isinstance(a, str) or isinstance(b, str):
        return []
    (first, last), (start_b, end_b) = _days_t(a, x), _days_t(b, y)
    return [t.compare(first, "<=", end_b), t.compare(start_b, "<=", last)]
