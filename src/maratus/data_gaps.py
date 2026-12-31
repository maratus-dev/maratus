"""The days a fact has no row on at all, and what an answer says of them (DATA_GAP).

A sum is 0 in a period without rows, whether nothing happened or nothing was loaded (a service that did not report
November). The database cannot tell the two apart, so the answer names the periods in which a fact it reads has no row
for anybody. They come from the data profile, which reads each fact's days once; an answer costs nothing more.

What is said: by a calendar key up to a month, the periods of the key; by a longer one, or without one, the whole
months inside the days asked for (a quarter without its February is too small, not empty). By day or by week a gap
shorter than a week is said only of a fact with rows on nine days of ten (a shop closed on Sundays has no gap) and of a level (`kind: stock`): a balance is
not 0 on a Sunday.

Rows on regular dates (a level each Monday, a snapshot a quarter, a census a year) have no gaps between them, and end when the next date is overdue (Steps). Parts of a union
that follow one another are one log cut into files: neither the end of the one nor the start of the next is a gap."""
from __future__ import annotations

import datetime as dt
import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from .dates import _next_start, _start, _whole
from .model import ADDITIVE, Calendar, Fact, Model, Unit, with_paths
from .model.refs import UNIT_OF
from .notes import Note
from .request import Compiled
from .request_keys import answer_key

ONE = dt.timedelta(days=1)
SHOWN = 6                   # the periods a note names; the rest are counted
MOST = 10_000               # periods looked at for one note, as many as `fill` adds
SPARSE = 2                  # dates this many days apart or more, and as far from one another, are snapshots
NEAR = 0.2                  # ... each distance within this share of the usual one (28 to 31 days, 90 to 92), for ALIKE of them
ALIKE = 0.8
STANDS: tuple[tuple[str, int], ...] = (("", 5), ("week", 8), ("", 26), ("month", 32), ("", 84), ("quarter", 95), ("", 350), ("year", 380))      # dates up to so many days apart are of one a week, a month ...
LATE = 1.5                  # a distance above so many usual ones is a date that is missing
DENSE = 0.9                 # a fact with rows on this share of its days: any day without one is said


@dataclass(frozen=True, slots=True)
class FactDays:
    """The days of a fact's rows, or of those of one part of the union it is on: the first, the last, and the runs of days between them on which it has no row."""
    fact: str
    first: dt.date
    last: dt.date
    gaps: tuple[tuple[dt.date, dt.date], ...] = ()
    part: str = ""

    @property
    def share(self) -> float:
        """The share of the days from the first to the last that have a row."""
        return 1 - sum((b - a).days + 1 for a, b in self.gaps) / ((self.last - self.first).days + 1)

    def step(self) -> int | None:
        """The usual distance in days between the dates with rows, when they are a few regular ones (SPARSE); None for any other data."""
        apart = sorted((b - a).days + 2 for a, b in self.gaps)
        beside = (self.last - self.first).days + 1 - sum((b - a).days + 1 for a, b in self.gaps) - 1 - len(apart)       # the days with rows that follow another
        if len(apart) < 2 or beside >= len(apart):
            return None
        usual = [*[1] * beside, *apart][(beside + len(apart)) // 2]
        near = sum(abs(n - usual) <= NEAR * usual for n in apart)
        return usual if usual >= SPARSE and near >= ALIKE * (beside + len(apart)) else None

    def overdue(self, day: dt.date) -> bool:
        """Whether rows are missing by `day` after the last: of regular dates, once the next one is due."""
        return day > self.last if (step := self.step()) is None else (day - self.last).days >= step

    def unusual(self) -> FactDays:
        """The same days without the gaps between regular dates; those over a missing date are kept."""
        step = self.step()
        return self if step is None else replace(self, gaps=tuple((a, b) for a, b in self.gaps if (b - a).days + 2 > LATE * step))

    def meets(self, after: FactDays) -> bool:
        """Whether `after` goes on where this ends: its first day at most a week, or a step of their regular dates, from the last one here."""
        near = max(6, self.step() or 0, after.step() or 0)
        return after.last > self.last and after.first > self.first and abs((after.first - self.last).days - 1) <= near

    def empty(self, a: dt.date, b: dt.date) -> bool:
        """Whether the fact has no row on any of the days a..b, which end by its last day."""
        return b < self.first or any(lo <= a and b <= hi for lo, hi in self.gaps)

    def told(self, a: dt.date, b: dt.date) -> bool:
        """Whether a period of days or of a week without rows is worth a note: not the closed Sundays of a shop."""
        return b < self.first or self.share >= DENSE or any(lo <= a and b <= hi and (hi - lo).days >= 6 for lo, hi in self.gaps)


def days_sql(f: Fact, rel: str, part: str | None = None) -> str:
    """Every day a fact has a row on; with `part`, the column of a union that names a row's part, every (day, part)."""
    day = f.start(f.table)
    if part is not None:
        name = f"{f.table}.{part}"
        return (f"SELECT d, p FROM (SELECT CAST({day} AS DATE) AS d, {name} AS p FROM {rel} AS {f.table} WHERE {day} IS NOT NULL "
                f"GROUP BY CAST({day} AS DATE), {name}) g ORDER BY d, p")
    return f"SELECT d FROM (SELECT CAST({day} AS DATE) AS d FROM {rel} AS {f.table} WHERE {day} IS NOT NULL GROUP BY CAST({day} AS DATE)) g ORDER BY d"


def fact_days(fact: str, days: Iterable[dt.date], part: str = "") -> FactDays | None:
    """The gaps between the days of a fact's rows; None for a fact without a dated row."""
    known = sorted(set(days))
    if not known:
        return None
    gaps = tuple((a + ONE, b - ONE) for a, b in itertools.pairwise(known) if (b - a).days > 1)
    return FactDays(fact, known[0], known[-1], gaps, part)


def _grain(model: Model, c: Compiled) -> tuple[Unit, bool] | None:
    """The periods to look at, and whether they are the rows of the answer: the finest calendar key's, else months; None
    for an answer that asks for no dates."""
    model = with_paths(model, c.keys)          # a key read through another role of its table (role__dimension)
    keys = [k for n in c.keys if n not in model.experiments and n not in model.parameters and (k := answer_key(model, n)).kind in ("date", "clock")]      # an experiment: its variant
    if not keys and c.period is None:
        return None
    if any(k.kind == "clock" or k.grain == "day" for k in keys):
        return "day", True
    for g in ("week", "retail_week", "month"):
        if any(k.grain == g for k in keys):
            return UNIT_OF[g], True
    return "month", False


def _empty_periods(d: FactDays, grain: Unit, rows: bool, span: tuple[dt.date, dt.date], cal: Calendar, short: bool = False) -> list[dt.date]:
    """The first day of each period of the grain inside the span, up to the last day of the data, without a row; `short`: those of a gap too short to be told too."""
    lo, hi = span[0], min(span[1], d.last)
    out: list[dt.date] = []
    start, n = _start(grain, lo, cal), 0
    while start <= hi and n < MOST:
        after = _next_start(start, grain, cal)
        a, b = max(start, lo), min(after - ONE, hi)
        whole = a == start and b == after - ONE
        if (rows or whole) and d.empty(a, b) and (short or grain not in ("day", "week", "retail_week") or d.told(a, b)):
            out.append(start)
        start, n = after, n + 1
    return out


def _missing(d: FactDays, grain: Unit, rows: bool, span: tuple[dt.date, dt.date], cal: Calendar, short: bool = False) -> list[dt.date]:
    """The periods without a row where one is missing: all of them, but of regular dates only those a step or more before the first and those over a missing one."""
    step = d.step()
    return [x for x in _empty_periods(d.unusual(), grain, rows, span, cal, short) if step is None or not d.first - dt.timedelta(days=step) < x < d.first]


def _names(starts: list[dt.date], grain: Unit, cal: Calendar) -> str:
    """The periods in words, neighbours as one: `2025-11, 2026-02 to 2026-04`; the rest counted."""
    runs: list[list[dt.date]] = []
    for s in starts:
        if runs and _next_start(runs[-1][-1], grain, cal) == s:
            runs[-1].append(s)
        else:
            runs.append([s])

    def name(s: dt.date) -> str:
        return s.strftime("%Y-%m") if grain == "month" else str(s)
    said = [name(r[0]) if len(r) == 1 else f"{name(r[0])} to {name(r[-1])}" for r in runs]
    left = sum(len(r) for r in runs[SHOWN:])
    return ", ".join(said[:SHOWN]) + (f" and {left:,} more" if left else "")


def _periods(model: Model, c: Compiled, d: FactDays) -> tuple[Unit, bool] | None:
    """_grain(), not finer than the periods the fact's own rows stand for."""
    read, own = _grain(model, c), model.facts[d.fact].grain
    return read if read is None or own is None or _whole(own, read[0], model.calendar) else (own, False)       # a quarterly statement has no months


def _span(c: Compiled, d: FactDays) -> tuple[dt.date, dt.date]:
    """The days asked for, those of the data when the request names none; not after as_of."""
    first, last = c.period or (d.first, d.last)
    return first, min(last, c.as_of)


def part_notes(model: Model, c: Compiled, whole: FactDays, parts: Sequence[FactDays], read: Sequence[str], said: str) -> list[Note]:
    """DATA_GAP and DATA_ENDS of the parts of a union the answer counts (`read`), where other parts have rows (`whole`: the days of all of them):
    a number too small, not a 0. A pause or an end is told as a fact's gap is: seven days, or any day of a part with rows on nine days of ten."""
    if (asked := _periods(model, c, whole)) is None:
        return []
    grain, rows = asked
    span = _span(c, whole)
    both = _empty_periods(whole, grain, rows, span, model.calendar)
    end = min(span[1], whole.last)
    gaps, ends = [], []
    for name in read:
        d = next((x for x in parts if x.part == name), None)
        if d is None:
            gaps.append(f"{name} at any time")
            continue
        since = max(span[0], d.first) if any(x.meets(d) for x in parts) else span[0]       # before it the part it follows has the rows
        empty = [x for x in _missing(d, grain, rows, (since, span[1]), model.calendar) if x not in both]
        if empty:
            before = f" (its data starts on {d.first})" if empty[0] < d.first else ""
            gaps.append(f"{name} in the {grain}{'s' if len(empty) > 1 else ''} {_names(empty, grain, model.calendar)}{before}")
        if d.last < end and span[0] <= end and not any(d.meets(x) for x in parts) and d.overdue(end) and ((end - d.last).days >= 7 or d.share >= DENSE):
            ends.append(f"{name} on {d.last}")

    def listed(xs: list[str]) -> str:
        return "; ".join(xs[:SHOWN]) + (f"; and {len(xs) - SHOWN} more" if len(xs) > SHOWN else "")
    out = []
    if gaps:
        out.append(Note("DATA_GAP", f"{said}: a part of its table has no row at all, for anybody, where other parts have (by the data profile): {listed(gaps)}; the answer counts "
                        "the other parts there without it, whether nothing happened or nothing was loaded"))
    if ends:
        out.append(Note("DATA_ENDS", f"{said}: a part of its table ends before the others (by the data profile): {listed(ends)}; from the day after it to {end} the answer counts "
                        "the other parts only, whether nothing happened or nothing was loaded"))
    return out


def missing_there(model: Model, c: Compiled, d: FactDays, span: tuple[dt.date, dt.date]) -> list[dt.date]:
    """The first days of the periods without a row among the days of `span`, whole ones only; the first day alone where no day of it has one."""
    if (read := _periods(model, c, d)) is None or span[1] > d.last and span[0] > d.last:
        return []
    grain, step = read[0], d.step()
    if d.unusual().empty(*span) and (step is None or span[1] < d.first - dt.timedelta(days=step)) and ((span[1] - span[0]).days >= 6 or span[0] > d.first and d.told(*span)):
        return [span[0]]
    return _missing(d, grain, False, span, model.calendar)


def periods_said(model: Model, c: Compiled, d: FactDays, empty: list[dt.date], span: tuple[dt.date, dt.date]) -> str:
    """The periods of missing_there() in words; "" when there is none."""
    if not empty:
        return ""
    grain = (_periods(model, c, d) or ("day", True))[0]
    if d.empty(*span) and (span[0] != _start(grain, span[0], model.calendar) or span[1] != _next_start(span[1], grain, model.calendar) - ONE):
        return f"the days {span[0]} to {span[1]}" if span[0] != span[1] else f"the day {span[0]}"
    starts = _empty_periods(d, grain, False, span, model.calendar, short=True) if d.empty(*span) else empty
    return f"the {grain}{'s' if len(starts) > 1 else ''} {_names(starts, grain, model.calendar)}"


def _between(d: FactDays, f: Fact, grain: Unit, span: tuple[dt.date, dt.date], cal: Calendar) -> str:
    """What the rows of the answer show between the regular dates of a fact's rows, and after the last until the next is due; nothing where none lies there."""
    if (step := d.step()) is None:
        return ""
    until = min(span[1], d.last + dt.timedelta(days=step - 1))
    here = replace(d, last=until, gaps=(*d.gaps, (d.last + ONE, until))) if until > d.last else d
    if not any(x >= d.first for x in _empty_periods(here, grain, True, span, cal, short=True)):
        return ""
    told = f"its rows lie on regular dates, about {step} days apart (by the data profile): "
    if f.gaps == "empty":
        return f"{told}its measures are empty in the {grain}s between them (gaps: empty)"
    stands = next((g for g, most in STANDS if step <= most), "")
    return (f"{told}a sum or a count is 0 in the {grain}s between them, where there is nothing to read, not because the value was 0; "
            + (f"say what a row stands for (`grain: {stands}`) and break it down by that, or say" if stands else "say") + " `gaps: empty` on the fact for no value there")


def gap_note(model: Model, c: Compiled, d: FactDays, f: Fact | None = None, said: str = "") -> Note | None:
    """DATA_GAP for a fact the answer reads, or None when it has rows in every period; of a fact `f`, called `said`, made of the rows whose days `d` are."""
    f = f or model.facts[d.fact]
    if (read := _periods(model, c, d)) is None:
        return None
    grain, rows = read
    # a level on each day (kind: stock) that is 0 on a closed Sunday is no level: the shortest gap of one is told
    levels = f.gaps != "empty" and any(fact == d.fact and (x := model.measures.get(m)) is not None and x.kind == "stock" and x.agg in ADDITIVE for fact, m, _ in c.told)
    empty = _missing(d, grain, rows, _span(c, d), model.calendar, short=rows and levels)
    steps = _between(d, f, grain, _span(c, d), model.calendar) if rows else ""
    if not empty:
        return Note("DATA_GAP", f"{said or d.fact}: {steps}") if steps else None
    before = f" (its data starts on {d.first})" if empty[0] < d.first else ""
    where = f"the {grain}{'s' if len(empty) > 1 else ''} {_names(empty, grain, model.calendar)}"
    return Note("DATA_GAP", f"{said or d.fact}: no row at all, for anybody, in {where}{before} (by the data profile): "
                + ("its measures are empty there (gaps: empty)" if f.gaps == "empty" else
                   "a sum or a count of it is 0 there whether nothing happened or nothing was loaded")
                + ("" if rows else "; the answer adds up the other months only") + (f"; {steps}" if steps else ""))
