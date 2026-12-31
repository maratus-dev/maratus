"""COMPARE_SAME of a shift that brings no other period into a row (docs/design/comparisons.md, section 6): `revenue@relative_change(-1, month)` by country, which
names no days for the shift to move, is every row up to as_of against every row up to as_of; by the month column of a joined table of dates February is compared
with itself, since a dimension is read from the row's own date. The compiler finds the shifted measures and what they are broken down by (`shifts_read`); the data
profile (the day of a fact's latest row) and the rows of the answer say whether it is so (`idle_notes`): where as_of cuts days off the shifted side the
number is right (the revenue up to today against the revenue up to a month ago) and nothing is said."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlglot import exp

from .allowed import Allowed
from .builder.samples import _bases
from .data_profile import Profile
from .dates import _end, _move, _start
from .formula import columns_in
from .model import EVERY, Fact, Model
from .model.refs import PERIOD, STATES, lived_day
from .model.total_rows import tells
from .notes import Note
from .request_answer import Compiled, DatedFilter, Shifted, ShiftedFact
from .request_keys import Key, answer_key
from .request_query import Query
from .resolve import Inst, Resolver, _show

YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)|^(?:19|20)\d{4}(?:\d\d)?$")      # 2026-03, FY2026, 202603, 20260301: a value of one time, not one that comes back
MOVED = ("date", "clock", "part", "own")       # the keys read on the day a shift moves a row to


def shifts_read(model: Model, q: Query, r: Resolver, as_of: dt.date) -> tuple[Shifted, ...]:
    """The request's measures (resolved in `r`) shifted, but for those read on days of their own (a state, a window over dates, a cut), which a shift moves whatever the request."""
    keys = [answer_key(model, k) for k in q.by if k not in model.parameters]
    out = []
    for i, column in r.insts.items():
        facts = [(model.facts[str(x.fact)], x.on) for x in _bases(model, i.measure) if x.fact]
        if i.shift is None or i.over_dates or i.cut is not None or not facts or any(on in STATES or on == "ended" or f.ahead or not f.date for f, on in facts):
            continue
        kept = [k for k in keys if EVERY not in i.whole and k.name not in i.whole and (i.keep is None or k.name in i.keep)]
        words = tuple(w for w, then in r.compares.items() if any(c.name == column for c in then.find_all(exp.Column)))
        free = (q.period is None or PERIOD in i.ignore) and not q.on_parts
        dated = tuple(k.name for k in kept if _own(model, i, k, [f for f, _ in facts]))
        out.append(Shifted(_show(i), _show(replace(i, shift=None)), i.shift, words, tuple(dict.fromkeys(_read(model, i, f) for f, _ in facts)),
                           free, tuple(k.name for k in kept if k.kind in MOVED), dated, _of_cohorts(q, i, keys), () if i.life else _filtered(model, q, i, [f for f, _ in facts], as_of)))
    return tuple(out)


def _of_cohorts(q: Query, i: Inst, keys: Sequence[Key]) -> bool:
    """Whether the days are given as cohorts, which a shift does not move."""
    return i.life is not None and (q.cohort is not None or any(k.kind == "cohort" for k in keys))


def _read(model: Model, i: Inst, f: Fact) -> ShiftedFact:
    """What says that the shift leaves out no row of the fact: the latest row's day, over a life window the latest day a life starts on and the days it must have lived."""
    own = f.name if f.watermark is None else None        # read up to its own last day of data: the shift always leaves out the last rows
    if i.life is None:
        return ShiftedFact(own, None, 0)
    if not (f.entity and model.measures[i.measure].life):
        return ShiftedFact(own, None, lived_day(i.life))
    starts = tuple(x.name for x in model.facts.values() if model.is_anchor_fact(x, i.anchor))
    return ShiftedFact(own if i.life.last is None else "", starts, lived_day(i.life))


def _own(model: Model, i: Inst, k: Key, facts: Sequence[Fact]) -> bool:
    """Whether the key is read from the date of the row itself, before the shift: a column of a table joined on it, an expression over it; over a life window, the cohort."""
    return k.kind == "cohort" if i.life else k.kind == "dimension" and all(_of_date(model, f, k.name) for f in facts)


def _of_date(model: Model, f: Fact, d: str) -> bool:
    return d in model.dimensions and tells(model, f, d, {c.lower() for c in columns_in(f.date)})


def _filtered(model: Model, q: Query, i: Inst, facts: Sequence[Fact], as_of: dt.date) -> tuple[DatedFilter, ...]:
    """The filters on what the row's own date says, and whether they keep out rows the shift reads: `{"cal_month": "2026-03-01"}` keeps March's rows, and a month
    back are February's. Without `period`, only a filter that starts after all of them does."""
    assert i.shift is not None
    span = None if PERIOD in i.ignore else q.period
    n, unit, cal = i.shift.n, i.shift.unit, model.calendar
    first = None if span is None else _move(span[0], n, unit, cal)
    last = min(as_of, _move(as_of if span is None else min(span[1], as_of), n, unit, cal))
    if i.shift.whole:
        first, last = first and _start(unit, first, cal), min(as_of, _end(unit, last, cal))
    asked = [(d, a) for d, a in q.filters if d not in i.ignore] + [x for name in i.filters for x in model.modifiers[name].filters]
    out = []
    for d, a in asked:
        if (since := _since(a)) is not None and all(_of_date(model, f, d) for f in facts):
            out.append(DatedFilter(d, since, first, last, since > (first or last)))
    return tuple(out)


def _since(a: Allowed) -> dt.date | None:
    """The first day the filter's values name, where each of them names one: a date, a year, a month (2026-03)."""
    days = [_day(v) for v in (a.one_of if a.one_of is not None else [a.between[0]] if a.between is not None else [a.above])]
    return min((d for d in days if d is not None), default=None) if None not in days else None


def _day(v: Any) -> dt.date | None:
    if isinstance(v, dt.date):
        return v.date() if isinstance(v, dt.datetime) else v
    m = None if isinstance(v, bool) or v is None else re.fullmatch(r"((?:19|20)\d\d)(?:-(\d\d)(?:-(\d\d))?(?:[ T].*)?)?", str(v))
    try:
        return None if m is None else dt.date(int(m[1]), int(m[2] or 1), int(m[3] or 1))
    except ValueError:
        return None


@dataclass(slots=True)
class _Still:
    """What one note says of the shifts that leave out no row: whose, and the latest row of each fact."""
    names: dict[str, None]
    ends: dict[str, dt.date]


def idle_notes(model: Model, profile: Profile | None, c: Compiled, columns: Sequence[str], rows: Sequence[Sequence[Any]] | None) -> list[Note]:
    """COMPARE_SAME of the shifted measures. `rows`: the answer's, None where nothing was run (a saved view)."""
    if rows is not None and not rows:
        return []
    shown = rows or ()
    total = [r for r in shown if r[columns.index(c.flags[-1])]] if c.flags and c.flags[-1] in columns else []
    ends = {s: found for s in c.shifted if s.free and (found := _ends(model, profile, c.as_of, s)) is not None}
    apart = {s: keys for s in c.shifted if (keys := _spread(s.dated, columns, shown))}
    still = {s for s in ends if not s.moved and s not in apart}
    said: dict[str, dict[str, None]] = {}
    same: dict[tuple[str, str], _Still] = {}
    for s in c.shifted:
        words = [w for w in s.words if not _changes(w, columns, shown)]
        if s in apart:
            said.setdefault(_apart(s, apart[s]), {}).update(dict.fromkeys(s.words or (s.shown,)))
        elif s in ends:
            if s in still:
                whole = [w for w in words if all(x in still for x in c.shifted if w in x.words)]      # every measure of the formula wholly the same
                told = ("always 0", whole) if whole else (f"{s.plain} itself", [s.shown] if words or not s.words else [])
            else:
                told = ("0 in the total row", [w for w in s.words if "@relative_change(" in w and total and not _changes(w, columns, total)])
            if told[1]:
                at = same.setdefault((told[0], _add(c, s)), _Still({}, {}))
                at.names.update(dict.fromkeys(told[1]))
                at.ends.update(ends[s])
        elif s.free and not s.moved and not _known(profile, s) and (zero := [w for w in words if any(True for _ in _column(w, columns, shown))]):
            said.setdefault(f"0 in every row: no days are chosen, so it compares every row up to as_of, {c.as_of}, with every row up to "
                            f"{_move(c.as_of, s.shift.n, s.shift.unit, model.calendar)}, not one {s.shift.unit} with another; {_add(c, s)}", {}).update(dict.fromkeys(zero))
        for x in s.filtered:
            if x.cuts:
                said.setdefault(_cut(x), {}).update(dict.fromkeys(s.words or (s.shown,)))
    return [*(Note("COMPARE_SAME", f"{', '.join(at.names)}: {what}: {_same(c.as_of, at.ends)}; {add}") for (what, add), at in same.items()),
            *(Note("COMPARE_SAME", f"{', '.join(names)}: {text}") for text, names in said.items())]


def _apart(s: Shifted, keys: Sequence[str]) -> str:
    names = " and ".join(keys)
    what = "the cohort, which a shift keeps" if s.cohorts else "read from the date of the row itself, which a shift does not move"
    return (f"{names} {'is' if len(keys) == 1 else 'are'} {what}: each row holds its own {names} on both sides, not the one {_away(s)}; "
            f"use the calendar key `{s.shift.unit}` in `by` in place of {names}")


def _cut(x: DatedFilter) -> str:
    read = f"{x.first} to {x.last}" if x.first else f"up to {x.last}"
    return (f"{x.dimension} is read from the date of the row itself, which a shift does not move, and the filter keeps the rows from {x.since} on: of the days the shift reads "
            f"({read}) it leaves out those before; give the days as `period`, in place of the filter on {x.dimension}")


def _same(as_of: dt.date, ends: dict[str, dt.date]) -> str:
    latest = f" (the latest row of {', '.join(f'{n} is of {d}' for n, d in ends.items())})" if ends else ""
    return f"no days are chosen, so both sides count every row up to as_of, {as_of}, and the shift leaves none out{latest}"


def _add(c: Compiled, s: Shifted) -> str:
    """What to add to the request, so that there are days to move."""
    if c.period is not None:
        return "leave out @ignore(period), which lifts the days of `period`"
    if s.cohorts:
        return "give the days as `period`, not as `cohort` or a cohort key: a shift moves a period and keeps a cohort"
    if s.filtered:
        return f"give the days as `period`, in place of the filter on {s.filtered[0].dimension}"
    return "give `period`" if s.shift.unit in c.keys else f"give `period`, or add the calendar key `{s.shift.unit}` to `by`"


def _away(s: Shifted) -> str:
    n, unit = abs(s.shift.n), s.shift.unit
    return f"{n} {unit}{'s' if n > 1 else ''} {'back' if s.shift.n < 0 else 'ahead'}"


def _ends(model: Model, profile: Profile | None, as_of: dt.date, s: Shifted) -> dict[str, dt.date] | None:
    """The latest row of each fact where no row is moved past as_of (over a life window, no cohort is too young on the moved dates); none of a shift ahead, which
    moves no row later. None where the shift leaves out rows, or the profile does not know."""
    if s.shift.n > 0:
        return {}
    ends: dict[str, dt.date] = {}

    def kept(names: Collection[str], days: int) -> bool:
        lasts = {n: d.last_day for n in names if profile is not None and (d := profile.fact(n)) is not None and d.last_day is not None}
        if not lasts:
            return False
        ends.update(lasts)
        at = _move(max(lasts.values()), -s.shift.n, s.shift.unit, model.calendar)
        return (_start(s.shift.unit, at, model.calendar) if s.shift.whole else at) + dt.timedelta(days=days) <= as_of
    for f in s.facts:
        if f.name is None or (f.name and not kept([f.name], 0 if f.starts is not None else f.lived)) or (f.starts is not None and not kept(f.starts, f.lived)):
            return None
    return ends


def _known(profile: Profile | None, s: Shifted) -> bool:
    """Whether the profile read the facts' latest rows (or nothing is said without it: over a life window, of a fact that ends at its own last day of data)."""
    return all(f.name is None or f.starts is not None or f.lived or (profile is not None and (d := profile.fact(f.name)) is not None and d.last_day is not None) for f in s.facts)


def _column(name: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> Iterator[Any]:
    if name in columns:
        j = columns.index(name)
        yield from (r[j] for r in rows if r[j] is not None)


def _spread(keys: Sequence[str], columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    """The keys whose values in the answer are times that do not come back (2026-03, not Monday), two of them or more: the shifted rows are in another row than the
    one they are compared in. A holiday or a season has both sides in its row."""
    out = []
    for k in keys:
        values = set(_column(k, columns, rows))
        times = [v for v in values if isinstance(v, dt.date) or (not isinstance(v, bool) and YEAR.search(str(v)))]
        if len(times) > 1 and 2 * len(times) > len(values):
            out.append(k)
    return out


def _changes(word: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> bool:
    """Whether the comparison's own column says otherwise: rows loaded since the profile was read. Sums of floats in another order differ in the last bits."""
    return any(abs(float(v)) > 1e-6 for v in _column(word, columns, rows))
