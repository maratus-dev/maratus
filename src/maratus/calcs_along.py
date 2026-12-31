"""The key of `by` the calculations over the answer's rows go along, and the keys that are only its names (docs/design/calculations-over-rows.md,
"Along which key"; SEMANTICS section 5).

One rule for all of them: the finest key of the date, and a key it tells (by month its quarter, its year, its number in the year) is a label of the
row, no series of its own: `running(x)` by [year, month] is `running(x)` by month, in whichever order the keys stand. So with the steps of one life and
the keys of one axis (by the month of life its quarter). A calculation restarts on a label only when it names it (`running(x, year)`). Two keys may tell the finest period together (year and month_of_year the month, month and
day_of_month the day): it is the one they go along, computed from the two (`together`)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlglot import exp

from . import sqltree as t
from .dialect import DuckDB
from .model import Calendar, Unit
from .notes import Note
from .request_keys import Key, KeyKind, tells

if TYPE_CHECKING:
    from .builder import _Builder

NAMED = "__on"          # the prefix of the columns that stand for the periods two keys tell together, until named_columns writes them out
KINDS: tuple[tuple[KeyKind, ...], ...] = (("life", "axis"), ("date", "clock"), ("own",), ("cohort",))      # a cohort's life, the rows' date, the date of its cohort


FINER: dict[tuple[str, str], Key] = {       # a period and the number that tells one finer period inside it: 2026 and 3 are March 2026
    **{(g, "month_of_year"): Key("month", "date", "month") for g in ("year", "quarter", "fiscal_year", "fiscal_quarter")},
    **{(g, "day_of_month"): Key("day", "date", "day") for g in ("month", "week", "retail_week")},
    **{(g, "day_of_week"): Key("day", "date", "day") for g in ("week", "retail_week")},
    ("day", "hour_of_day"): Key("hour", "clock")}


@dataclass(frozen=True, slots=True)
class Together:
    """A period two keys of `by` tell together, that no key of it is: the month of a year and a number of a month. `coarse` and `part`: their positions
    in `by` and the periods told so before this one (a day of a month told so itself); `of`: the positions in `by` it is told by."""
    key: Key
    coarse: int
    part: int
    of: frozenset[int]


def together(by: Sequence[Key], cal: Calendar) -> tuple[Together, ...]:
    """The periods the keys of `by` tell together, each once, a finer one after those it is told by."""
    keys, out = list(by), list[Together]()
    while True:
        found = next(((c, p, finer) for c, k in enumerate(keys) if k.kind == "date" for p, part in enumerate(keys) if part.kind == "part"
                      and (finer := FINER.get((k.grain, part.name))) is not None and not any(tells(x, finer, cal) for x in keys if x.kind in ("date", "clock"))), None)
        if found is None:
            return tuple(out)
        c, p, finer = found
        of = [out[j - len(by)].of if j >= len(by) else frozenset({j}) for j in (c, p)]
        out.append(Together(finer, c, p, of[0] | of[1]))
        keys.append(finer)


def laid_out(by: Sequence[Key], cal: Calendar) -> list[Key]:
    """The keys of `by`, then the periods they tell together: what a calculation goes along is one of them."""
    return [*by, *(x.key for x in together(by, cal))]


def start_t(x: Together, at: Callable[[int], exp.Expr], by: Sequence[Key], d: DuckDB, cal: Calendar) -> exp.Expr:
    """The first day of the period two keys tell together, over their columns (`at`: the column, or this again, of a position); an hour as a whole number
    that orders the hours."""
    keys = laid_out(by, cal)
    c, p, grain = at(x.coarse), at(x.part), keys[x.coarse].grain
    if keys[x.part].name == "month_of_year":        # so many months after the start of the year, 31 days each: a day of that month
        first, n = cal.fiscal_start or 1 if grain.startswith("fiscal") else 1, 12 if grain.endswith("year") else 3
        months = t.mod(t.paren(t.plus(p, t.lit(12 - first))), t.lit(n))
        return d.trunc_t("month", d.plus_t(c, t.times(t.lit(31), t.paren(months))))
    if keys[x.part].name == "hour_of_day":
        return t.plus(t.times(t.paren(d.days_t(c, d.date_t(dt.date(2000, 1, 1)))), t.lit(24)), p)
    if keys[x.part].name == "day_of_week":
        first = cal.retail.week_start if grain == "retail_week" and cal.retail is not None else cal.week_start      # 0 Monday; the part's Monday is 1
        return d.plus_t(c, t.mod(t.paren(t.plus(p, t.lit(6 - first))), t.lit(7)))
    if grain == "month":
        return d.plus_t(c, t.minus(p, t.lit(1)))
    month = d.trunc_t("month", c)            # a week lies in two months: the number is of the first when it is not before the week's first day
    of_first = t.plus(d.days_t(t.fresh(c), month), t.lit(1))
    return t.case([(t.compare(t.fresh(p), ">=", of_first), d.plus_t(t.fresh(c), t.minus(t.fresh(p), t.paren(t.fresh(of_first)))))],
                  d.plus_t(d.trunc_t("month", d.shift_t(t.fresh(c), 6, "day")), t.minus(p, t.lit(1))))


def finest(by: Sequence[Key], among: Sequence[int], cal: Calendar) -> list[int]:
    """Of the keys at the positions `among`, those that no other of them tells; of two that tell each other (the same periods under two names) the first."""
    beside = cohorts(by)

    def told(i: int, j: int) -> bool:
        return tells(by[i], by[j], cal, beside)
    return [j for j in among if not any(i != j and told(i, j) and (i < j or not told(j, i)) for i in among)]


def cohorts(by: Sequence[Key]) -> list[Unit]:
    """The periods of the cohort keys of `by`: where the lives of a row start."""
    return [k.grain for k in by if k.kind == "cohort"]


def dated(by: Sequence[Key], cal: Calendar) -> list[int]:
    """The positions of the keys a row's place in time is read from: the steps of life, or the keys of the axis, whichever stands first, else the
    calendar keys of the rows' date, else the cohort keys: of them those that no other one tells. One, or none, or several that cut each other (week and month)."""
    for kinds in KINDS:
        found = [j for j, k in enumerate(by) if k.kind in kinds]
        if found and kinds[0] == "life":        # another axis counts from another date: its keys are series
            one = by[found[0]]
            found = [j for j in found if by[j].kind == one.kind and (one.axis is None or (by[j].axis or ("",))[0] == one.axis[0])]
        if found:
            return finest(by, found, cal)
    return []


def along(by: Sequence[Key], cal: Calendar) -> int | None:
    """The position of the key a calculation goes along; None without one, the first of several that cut each other (refused by `cut`)."""
    return next(iter(dated(by, cal)), None)


def series(by: Sequence[Key], at: int, cal: Calendar) -> list[int]:
    """The positions of the keys whose values are series of their own along the key at `at`: every other key but its labels."""
    return [i for i, k in enumerate(by) if i != at and not tells(by[at], k, cal, cohorts(by))]


def cut(by: Sequence[Key], cal: Calendar, word: str) -> str | None:
    """Why a calculation has no one key to go along: two periods that cut each other, or a time of the day for a payback."""
    at = dated(by, cal)
    if len(at) > 1:
        names = " and ".join(by[j].name for j in at)
        if any(isinstance(by[j].step, str) for j in at) and not any(isinstance(by[j].step, (int, tuple)) for j in at):
            return (f"{word}(...) goes along one step of life, and {names} cut each other: which quarter a month of life is in depends on the month the life "
                    f"starts in; leave one of them in `by`, or add cohort_month to it")
        return f"{word}(...) goes along one period, and {names} cut each other: leave one of them in `by`"
    if word == "payback" and at and by[at[0]].kind == "clock":
        return f"payback(...) along {by[at[0]].name} is not built: it gives the first period of a date (day, week, month)"
    return None


def inside(b: _Builder, word: str) -> str | None:
    """Why a calculation is not built in the groups of a nested measure: their periods are cut by a window, a shift, or a step of life in `by`."""
    by, per = b.by, set(b.q.per)
    if b.q.frame is not None:
        return (f"{word}(...) under a measure with a window over dates (@last, @to_date) is not built: the window would cut the rows it goes along; ask for the "
                f"days with `period`, or put the window on the measure inside {word}(...)")
    if any(k.kind == "own" for k in by):
        return f"{word}(...) under a shift that cuts or merges the periods it goes along is not built: shift by whole periods of `per`"
    step = next((k.name for k in by if k.kind in ("life", "axis")), None)
    if step is not None and step not in per and (date := next((k.name for k in by if k.name in per and k.calendar), None)) is not None:
        return (f"{word}(...) goes along {date} in the groups of the nested measure, and by {step} each of its periods is cut into steps: leave {step} "
                f"out of `by`")
    return None


def part_note(by: Sequence[Key], at: int, cal: Calendar, word: str) -> Note | None:
    """The note that a part of a date in `by` (day_of_month beside month) makes a series of each of its values."""
    if by[at].kind not in ("date", "clock"):
        return None
    parts = [by[j].name for j in series(by, at, cal) if by[j].kind == "part"]
    if not parts:
        return None
    a = by[at].name
    return Note("SERIES_PER_PART", f"{word}(...) goes along {a}, for each {' and '.join(parts)} by itself (one value of it with the same value of the next {a}), not from one "
                f"{parts[0]} to the next: for that break down by the period itself (day, month, hour) instead of its number")
