"""The notes a statement adds about its instances: no link to a dimension, a state read on one day or over every day,
a window, a state or a life window empty after the last day it can read."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from .builder import _Builder
from .builder.grains import grain_note
from .calcs import _ahead, _first_read, _moved_first, _moved_keys, _read_from, _state_first, _too_young
from .dates import _end, _move, _next_start, _start
from .formula import columns_in
from .model import FIXED, IDENT, Shift, life_name, lived
from .model.experiments import names
from .notes import Note
from .resolve import Inst, _show


def _no_link(b: _Builder, i: Inst, fact: str, dims: list[str]) -> Note:
    """The note of an instance whose fact cannot reach some of the dimensions it reads. When they are all keys of the
    breakdown, it is empty in the rows broken down by them only: a total or subtotal row that adds them up has a value.
    A dimension of a filter, a modifier or the value makes it empty in every row."""
    if (said := grain_note(b, i, fact, dims)) is not None:
        return said
    keys, alone = {b.by[j].name for j in b.kept(i)}, set(b.dims(i, keys=False))
    def name(d: str) -> str:                   # "life_week (counted by the date of the event)"
        return d.split(" (")[0]
    if all(d == "the entity" or (name(d) in keys and name(d) not in alone) for d in dims):
        by = ", ".join(dict.fromkeys(name(d) for d in dims))
        return Note("NO_LINK", f"{_show(i)}: empty in the rows broken down by {by}: {fact} has no link to {', '.join(dims)}")
    return Note("NO_LINK", f"{_show(i)}: empty, because {fact} has no link to {', '.join(dims)}")


def _young_cohorts(b: _Builder, live: list[Inst]) -> None:
    """The notes of a statement whose groups are cohorts (a nested measure per a cohort key: the average cohort): which
    cohorts a life window leaves out (those a day of which is too young for it: no group yet, where a row by the cohort
    shows the part old enough), and that a step of life of the answer's rows counts the cohorts that have lived it."""
    q, said = b.q, dict[str, list[Inst]]()
    for i in live:
        if not any(b.by[j].name in q.mature for j in b.kept(i)):
            continue
        steps = [b.by[j].name for j in b.life_keys(i) if b.by[j].name not in q.per]
        if i.life and (old := b.old_enough(i)) is not None:
            span = None if i.window else b.span(i)
            end = min([s[1] for s in (span, q.cohort) if s] + [b.as_of])
            if b.later(i):         # shifted forward: the cohorts' own days
                old, end = b.own_last(i), min([*([b.own_day(i, span[1])] if span else []), *([q.cohort[1]] if q.cohort else []), b.as_of])
            if b.knows(i):
                said.setdefault(f"has lived {life_name(i.life)} by as_of ({b.as_of}) or by the last day of data of {b.fact(i).name}, the earlier: "
                                f"a younger cohort is left out, not counted by the part old enough", []).append(i)
            elif old < end:
                said.setdefault(f"has lived {life_name(i.life)} by as_of ({b.as_of}): the cohorts with a day after {old} are left out, "
                                f"not counted by the part old enough", []).append(i)
        elif steps:
            said.setdefault(f"has lived the row's step of life ({', '.join(steps)}) by as_of ({b.as_of}): a later step counts fewer cohorts", []).append(i)
    for what, insts in said.items():
        b.notes.append(Note("YOUNG_COHORTS", f"{', '.join(dict.fromkeys(_show(i) for i in insts))} per {', '.join(q.mature)}: a cohort is a group "
                            f"once the whole of it {what}"))


def _size_notes(b: _Builder, live: list[Inst]) -> None:
    """The note of a fact on the entity's table that looks like the size of the cohorts and is not: its date is SQL over the anchor, which the
    engine does not take for the anchor itself, so by steps of life its rows are events of the first step."""
    ent = b.m.entity
    read: dict[str, list[Inst]] = {}
    for i in live:
        f = b.fact(i)
        if (ent and ent.anchor and f.table == ent.table and f.date and not f.interval and not IDENT.fullmatch(f.date) and ent.anchor in columns_in(f.date)
                and (b.life_keys(i) or (i.life and i.life.hours is None and i.life.first > 0))):
            read.setdefault(f.name, []).append(i)
    for fact, insts in read.items():
        assert ent is not None
        b.notes.append(Note("NOT_COHORT_SIZE", f"{', '.join(dict.fromkeys(_show(i) for i in insts))}: {fact} is dated by SQL over {ent.anchor}, not by that column, so its rows are in "
                            f"the step of life of that date, the first, and it is no size of the cohort: a measure divided by it is empty in the later steps; date a fact on "
                            f"{ent.table} by the anchor itself (date: {ent.anchor}) to divide by"))


def _periods(b: _Builder, read: Sequence[Inst]) -> str:
    """The keys that tell a state's levels apart: from the period its rows stand for up, where its table is also read as a fact with a `grain`
    (a snapshot each quarter: by day and by week the levels are the same)."""
    tables = {f.table for i in read for f in b.facts_of(i)}
    grain = next((f.grain for f in b.m.facts.values() if f.grain is not None and f.table in tables), None)
    return "day, week, month..." if grain is None or grain == "day" else f"{grain} or a longer period"


def _state_notes(b: _Builder, live: list[Inst], whole: str) -> None:
    """The notes of states read on one day (no calendar key) or over every day from the start of the data (no `period`)."""
    model, q = b.m, b.q
    days: dict[str, list[Inst]] = {}   # a state without a calendar key: the day it is read on, once for all states read then
    for i in live:
        if not b.state(i) or b.calendar(i) or b.on(i) not in ("closing", "opening") or b.in_life(i) or b.axis_state(i):
            continue
        n, unit = (i.shift.n, i.shift.unit) if i.shift else (0, "day")
        period = b.span(i)              # none with @ignore(period)
        if b.on(i) == "opening":               # the eve of the first day read, moved as a shift reads
            day = None if not period else (_state_first(b, i.shift, period[0]) if i.shift else period[0]) - dt.timedelta(days=1)
        elif i.shift and i.shift.whole:      # the whole periods the days move to: the last day of the last
            cal = b.m.calendar
            day = _end(unit, _move(b.cap_day(i), n, unit, cal), cal)
        else:
            cap = b.cap_day(i)
            cal = b.m.calendar
            day = (max(_move(cap, n, unit, cal), _move(cap + dt.timedelta(days=1), n, unit, cal) - dt.timedelta(days=1)) if unit not in FIXED
                   else _move(cap, n, unit, cal))
        if day and n > 0:                    # shifted forward: read up to as_of at the latest (read_day_t)
            day = min(day, b.as_of)
        if q.period and q.period[0] == q.period[1] == day:     # the day asked for: nothing to say
            continue
        at = model.measures[i.measure].at
        when = "at the end of" if at is None else f"at {at // 60:02d}:{at % 60:02d} on"
        said = (f"{when} {day}" + (", the day before `period`" if b.on(i) == "opening" else "") if day else
                f"{when} the day before the data starts: nothing is known then, so it has no value; give `period`")
        days.setdefault(said, []).append(i)
    inner = "as a dimension from a measure (a value per entity or per value)"      # an inner statement per entity or per value
    for said, read in days.items():
        where = f"in {whole}" if whole else inner if q.per else "without a calendar key"
        hint = "" if whole or q.per else f"; break it down by {_periods(b, read)} to read it in each"
        b.notes.append(Note("STATE_DAY", f"{', '.join(dict.fromkeys(_show(i) for i in read))}: a state {where}, read on one day, {said}{hint}"))
    over: dict[str, list[Inst]] = {}   # a state read over days without a calendar key or period: from the data start to as_of
    for i in live:
        if (b.state(i) and b.on(i) not in ("closing", "opening") and not i.window and not b.calendar(i) and not b.span(i) and not b.missing(i)[1]
                and not b.in_life(i) and not b.axis_state(i)):
            over.setdefault(b.fact(i).name, []).append(i)
    for fact, read in over.items():
        where = f"in {whole}" if whole else inner if q.per else "without a calendar key"
        hint = "" if whole or q.per else f"; give `period`, or break it down by {_periods(b, read)}, to choose the days"
        b.notes.append(Note("STATE_DAYS", f"{', '.join(dict.fromkeys(_show(i) for i in read))}: a state {where} read over days, over every "
                            f"day from the first day of the data of {fact} to {b.as_of}{hint}"))
    _axis_notes(b, live)
    _arrival_notes(b, live)
    _whole_notes(b, live, whole)


def partly_like_notes(b: _Builder, live: Sequence[Inst]) -> None:
    """The note of an answer where one measure is like-for-like and another, of a fact with entities too, counts all of its entities: two columns
    of one row that look comparable and are of different customers. Two measures of one fact are left alone: a level beside its like-for-like
    change, or the two subtracted to find who is missing, is the comparison asked for."""
    alike = [i for i in live if i.like]
    facts = {f.name for i in alike for f in b.facts_of(i)}
    others = [i for i in live if not i.like and any(f.entity for f in b.facts_of(i)) and not any(f.name in facts for f in b.facts_of(i))]
    if not alike or not others:
        return
    ent = b.m.entity
    one = ("" if ent is not None and ent.present else "; each fact finds who was present in its own rows, so for one set of them name the fact that says it (`present` of the entity)")
    b.notes.append(Note("SAME_ENTITIES_PARTLY", f"{_names(others)}: counts all its entities, while {_names(alike)} beside it counts only those present in the periods compared: the two "
                        f"are of different entities, and one is no part or rate of the other; write @same_entities on {_names(others)} too where it has rows on dates{one}"))


def _names(insts: Sequence[Inst]) -> str:
    return ", ".join(dict.fromkeys(_show(i) for i in insts))


def _whole_notes(b: _Builder, live: list[Inst], whole: str) -> None:
    """The note of a table taken whole (`unlinked: whole`, a calendar) that nothing cuts to days: every row of it up to
    as_of is counted, so a daily average divides by the calendar's days before the data starts too."""
    read: dict[str, list[Inst]] = {}
    log = None if b.m.trial is None else names(b.m.trial.name)["log"]        # an experiment's own table of units is no calendar
    for i in live:
        if (not b.nest(i) and (f := b.fact(i)).name != log and f.unlinked == "whole" and f.date and not b.span(i) and not b.calendar(i) and not i.window and not i.life
                and not i.cut and not b.q.cohort and not b.missing(i)[1]):
            read.setdefault(f.name, []).append(i)
    for fact, insts in read.items():
        where = f"in {whole}" if whole else "without `period` and without a calendar key"
        b.notes.append(Note("WHOLE_TABLE", f"{', '.join(dict.fromkeys(_show(i) for i in insts))}: {where}, every row of {fact} up to {b.as_of} is counted, "
                            f"also on the days the other measures have no rows on; give `period` for an average per day"))


def _arrival_notes(b: _Builder, live: list[Inst]) -> None:
    """The note of starts counted by a cohort: they count the rows that arrive in it on the anchor day too."""
    if arriving := [i for i in live if b.arrives(i) and not b.missing(i)[1]]:
        b.notes.append(Note("ARRIVALS", f"{', '.join(dict.fromkeys(_show(i) for i in arriving))}: by a cohort, a row that started before its "
                            f"entity's anchor day and is still held when that day comes is a start on that day, as an arrival: the opening "
                            f"(the close of the day before, of the entities already in the cohort then) plus the starts less the ends is the "
                            f"closing in every row"))


def _axis_notes(b: _Builder, live: list[Inst]) -> None:
    """The note of states by a key of an axis: each entity is read on its own days of each step, a step it has not lived
    by as_of is not counted for it (nor the eve of a step before the data starts, for `first`)."""
    read: dict[tuple[str, str], list[Inst]] = {}
    for i in live:
        if b.axis_state(i) and not b.missing(i)[1]:
            (j,) = b.axis_keys(i)
            read.setdefault((b.by[j].name, b.fact(i).name), []).append(i)
    for (key, fact), insts in read.items():
        axis = b.m.axes[key][0]
        first = any(b.on(i) == "opening" for i in insts)
        b.notes.append(Note("STATE_AXIS", f"{', '.join(dict.fromkeys(_show(i) for i in insts))}: a state by {key} is read on each entity's own days "
                            f"of each step since {axis.since}, and counted for an entity once it has lived the whole step by {b.as_of}"
                            + (f" (or by the last day of data of {fact})" if b.knows(insts[0]) else "")
                            + (f"; the close of the day before a step only from the first day of data of {fact} on" if first else "")
                            + f"; an entity without {axis.since} is in the empty row of {key}, read on the days the request reads without it"))


def _unknown_notes(b: _Builder, insts: list[Inst]) -> list[Inst]:
    """The notes of the instances of which nothing is known (SEMANTICS section 2): `period` or `cohort` starts after
    as_of, or a shift forward asks for the days after it. Returns those empty in every row."""
    q = b.q

    def plain(i: Inst) -> bool:            # judged by calcs._known; a window, a state and a young life window by their own last day
        return not (i.windowed or (b.state(i) and not b.in_life(i)) or _too_young(b, i))
    linked = [i for i in insts if (b.nest(i) or not b.missing(i)[1]) and not b.ahead(i)]     # a fact dated ahead is known after as_of

    def asked(i: Inst) -> list[dt.date]:   # of a window, a state, a young life window: `cohort` and its own cut (`@after`)
        cut = [i.cut.first] if i.cut and i.cut.first else []
        return [*(s[0] for s in (q.cohort,) if s), *(_moved_first(b, later, day) if (later := b.later(i)) else day for day in cut)]

    def ahead(i: Inst) -> Shift | None:    # a state shifted forward: it reads the days of its rows moved n units later
        return i.shift if b.state(i) and not b.in_life(i) and i.shift and i.shift.n > 0 else None

    def moved(i: Inst) -> list[dt.date]:   # ... the first day of `period`, moved
        shift = ahead(i)
        return [_state_first(b, shift, span[0])] if shift and (span := b.span(i)) else []
    starts = {i: _read_from(b, i) if plain(i) else [*asked(i), *moved(i)] for i in linked}
    none = [i for i in linked if any(day > b.as_of for day in starts[i])]
    if none:
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in none))}: empty, the days asked for start after as_of, "
                            f"{b.as_of}: nothing is known of them yet"))

    def last_moved(i: Inst, shift: Shift) -> bool:     # a state's last row (its piece holds the last day read) moves past as_of
        cap, span = b.cap_day(i), b.span(i)
        return any(_state_first(b, shift, max([_start(b.by[j].grain, cap, b.m.calendar), *([span[0]] if span else [])])) > b.as_of
                   for j in b.calendar(i))
    partly = [i for i in linked if i not in none and plain(i) and _ahead(b, i) and _moved_keys(b, i)
              and ((span := b.span(i)) is None or _first_read(b, i, span[1]) > b.as_of)]
    partly += [i for i in linked if i not in none and (shift := ahead(i)) and last_moved(i, shift)]
    if partly:
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in partly))}: empty in the rows whose days, moved forward, "
                            f"start after as_of, {b.as_of}: no row after it is read"))
    return none


def _after_as_of_notes(b: _Builder, live: list[Inst], nests: list[Inst], asked: set[Inst]) -> set[Inst]:
    """The notes of windows, states and life windows empty in the rows after the last day they can read; `asked`: the
    instances of the request, without those that only stand in for its rows. Returns the instances the notes speak of."""
    q = b.q
    # after as_of nothing is known: a window or a state is empty there, not 0 (SQLBI hides such "future" periods, and a
    # MetricFlow metric has no value without rows); the note says so, as the rows of other measures may still be there
    # a window over a life window reads cohort days, and none younger than the last one old enough: empty after that day
    def late(i: Inst) -> bool:
        windowed = i.windowed and (q.frame is None or bool(i.life))    # among the groups of a nested measure: the statement around says it of that one
        if not (windowed or (b.state(i) and not b.in_life(i))) or (not b.nest(i) and b.missing(i)[1]):     # a state in a life window: as any life window
            return False
        cap, span = b.window_cap(i), b.span(i)
        if not span:      # the rows of other measures may come after the last cohort day old enough
            return bool(i.life and b.calendar(i))
        return span[0] > cap or any(_next_start(cap, b.by[j].grain, b.m.calendar) <= span[1] for j in b.calendar(i))
    # a life window without one over dates: empty in the rows whose cohorts are all younger than it (Amplitude and
    # Mixpanel leave an incomplete cohort's cell out), when the rows of other measures or of `period` may be there
    def own_cap(i: Inst) -> dt.date:       # by `cohort_` keys only: the day in the rows' own cohorts (cohorts.old_by)
        keys = b.cohort_keys(i)
        return b.old_by(i, keys[0], b.window_cap(i)) if keys and all(b.by[j].kind == "cohort" for j in keys) else b.window_cap(i)

    def young(i: Inst) -> bool:
        if not _too_young(b, i) or (not b.nest(i) and b.missing(i)[1]):
            return False
        assert i.life
        cap, keys, span = b.window_cap(i), b.cohort_keys(i), b.span(i)
        if (span and span[0] > cap) or (q.cohort and q.cohort[0] > b.own_old(i, cap)):     # `cohort`: the rows' own cohorts
            return True
        ends = [s[1] for s in (b.span(i), q.cohort) if s]
        if not any(not ends or _next_start(b.old_by(i, j, cap), b.by[j].grain, b.m.calendar) <= min(ends) for j in keys):
            return False
        return bool(q.fill and ends) or any(j is not i and b.makes_rows(j) and (not j.life or lived(j.life) < lived(i.life) or own_cap(j) > own_cap(i))
                                         for j in [*live, *nests])
    read = [*live, *(i for i in nests if i.windowed and b.m.measures[i.measure].nested)]     # a nested measure with a window: as a windowed one
    none = _unknown_notes(b, [i for i in [*live, *nests] if i in asked])
    _ahead_rows(b, [i for i in [*live, *nests] if i in asked and i not in none])
    ends = [i for i in read if late(i) and not i.life and i not in none]
    if ahead := [i for i in ends if b.later(i)]:
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in ahead))}: empty in the rows whose days, moved forward, "
                            f"start after as_of, {b.as_of}: no row after it is read"))
    after = [i for i in ends if not b.later(i)]
    if after:
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in after))}: empty in the rows after as_of, {b.as_of}: "
                            "a window or a state reads no day past it"))
    for i in (i for i in read if late(i) and i.life):
        assert i.life
        b.notes.append(Note("AFTER_AS_OF", f"{_show(i)}: empty in the rows after {b.window_cap(i)}{_forward(b, i)}, the last cohort day old enough for "
                            f"{life_name(i.life)} by as_of ({b.as_of}): a window over a life window reads no younger cohort"))
    # by a step of life, shifted forward: the later cohorts judge the cell, which `period` or a calendar key names by the earlier
    steps = [i for i in [*live, *nests] if b.later(i) and b.life_keys(i) and i not in none and (b.nest(i) or not b.missing(i)[1])
             and (b.span(i) or any(b.by[j].kind in ("date", "clock") for j in b.kept(i)) and any(b.m.is_anchor_fact(f) for f in b.facts_of(i)))]
    if steps:
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in steps))}: empty in a step of life that the cohorts it reads, "
                            f"moved forward, have not all lived by as_of ({b.as_of})"))
    unripe: dict[tuple[dt.date, str], list[Inst]] = {}
    for i in (i for i in [*live, *nests] if young(i)):
        unripe.setdefault((own_cap(i), _forward(b, i)), []).append(i)
    for (cap, forward), insts in unripe.items():
        windows = ", ".join(dict.fromkeys(life_name(i.life) for i in insts if i.life))
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in insts))}: empty in the rows after {cap}{forward}, the last cohort day "
                            f"old enough for {windows} by as_of ({b.as_of}): a cohort too young for the window has no value yet, not 0"))
    return {*none, *(i for i in read if late(i)), *steps, *(i for insts in unripe.values() for i in insts)}


def _forward(b: _Builder, i: Inst) -> str:
    """What the last day of a shift forward is in the cohorts' own days, by calendar keys (moved back in the answer's rows)."""
    if not b.later(i) or all(b.by[j].kind == "cohort" for j in b.cohort_keys(i)):
        return ""
    return f" (moved forward: {min(b.own_last(i), b.own_day(i, b.window_cap(i)))})"


def _said_after(notes: list[Note], inner: Note, name: str) -> bool:
    """Whether an inner statement's note that its measures are empty after as_of says again, for the same cause, what a
    note of the statement around says of the measure `name` it counts (one note per cause: `median_customer@after(d)`
    noted as asking for days after as_of, its inner `revenue@after(d)` not again)."""
    if inner.code != "AFTER_AS_OF":
        return False
    cause = inner.split(": ", 1)[-1]
    return any(n.code == "AFTER_AS_OF" and n.split(": ", 1)[-1] == cause and f", {name}, " in f", {n.split(': ', 1)[0]}, " for n in notes)


def _ahead_rows(b: _Builder, insts: list[Inst]) -> None:
    """The note of the measures empty in the rows after as_of that a fact dated ahead (a plan) makes, where `fill` adds
    none (its own note says it there): nothing is known of them yet, as in a row `fill` adds."""
    q = b.q
    if not any(b.ahead(i) and b.makes_rows(i) for i in insts) or not any(k.kind in ("date", "cohort", "clock") for k in b.by):
        return
    if (q.period and q.period[1] <= b.as_of) or (q.fill and q.period and any(k.calendar for k in b.by)):     # hours after as_of are not filled
        return
    empty = [i for i in insts if not b.ahead(i) and not i.windowed and not b.state(i) and (b.nest(i) or not b.missing(i)[1])]
    if empty:
        b.notes.append(Note("AFTER_AS_OF", f"{', '.join(dict.fromkeys(_show(i) for i in empty))}: empty, not 0, in the rows after as_of, "
                            f"{b.as_of}, that a fact dated ahead has: nothing is known about them yet"))
