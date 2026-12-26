"""Invariants: checks generated from the model itself, with no SQL written by hand.

- total = groups: an additive measure (sum, count) broken down by a dimension, a date or a stage adds up to the same
  measure asked without the breakdown, and to the totals row of the breakdown (not by a cohort or a step of life: a
  row before the anchor has no cohort, a step not lived through is not shown);
- share of all = 1: the same measures' shares of all (`m / m@total(d)`) by each of those dimensions add up to 1;
- D7 <= D30: a count (of distinct values) in the first 7 days of life is at most the same in the first 30, by cohort month,
  in the months whose cohorts have all lived 30 days;
- coarse = fine: by month it is the sum of its days, by week, quarter and year too; by cohort month the sum of its
  cohort days; by cohort month and week of life the sum of the seven days of life of every week lived through; the
  cohort and life ones again for every other anchor of the entity (`entity.anchors`);
- window = calendar: a measure (sum, count, count of distinct) with `last(1, month)` by month is the measure by month,
  in every month inside `period` and up to as_of; weeks, quarters and years too;
- a state = its day: a measure of a fact of intervals read on the last (first) day of each row, by month, is the same
  measure by day on the month's last (first) day; weeks, quarters and years too. A state adds up over dimensions, not
  over days: total = groups takes it for the model's dimensions only, coarse = fine not at all; a dimension reached
  through a bridge (several values per row) is no partition, and total = groups leaves it out;
- opening + starts - ends = closing: the rows of a fact of intervals held at the end of the day before a row of the
  answer (read: opening), plus those that start in it, minus those that end in it, are those held at the end of its last
  day (read: closing), by day and by month, in the rows whose whole period is up to as_of; counted over all the fact's rows
  with four measures the check adds itself;
- formula: a derived measure equals its formula computed over its measures asked on their own, as is and with each
  modifier of the model put in front of theirs (it goes down to the measures of the formula, before their @share;
  the guard is counted in the same context); a modifier of the model that no measure can be asked with is a problem.

Each check asks the engine two different requests and compares the answers; a difference is a bug of the engine or a
model whose measure is not what its aggregate says. The two sides go through different parts of the compiler (the
totals statement, another group key, the formula built as a syntax tree), so one mistake rarely shows on both.
"""
from __future__ import annotations

import datetime as dt
import math
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from functools import partial
from typing import Any

from sqlglot import exp

from .calc_words import _calc
from .dates import _next_start, _start
from .errors import QueryError, UnknownMeasure
from .formula import Formula, build, parse_formula
from .model import GRAINS, PLAIN, STATES, UNIT_OF, UNSHIFTED, Calendar, Grain, Measure, Model, Read, Unit, step_last
from .model.total_rows import told_apart
from .model.versions import tells_versions
from .properties import properties
from .reconcile import Outcome, Reconciliation, _timed, chosen, compare
from .request import Compiled, with_anchor

ADDITIVE = ("sum", "count")         # aggregates whose groups add up to the whole
WINDOWED = (*ADDITIVE, "count_distinct")   # aggregates checked with a window of one calendar period
TOLERANCE = 1e-7                    # sums of the same doubles in another order
FORMULA_BY = "month"                # the breakdown a formula is checked in: several rows, every fact has a date
GROWING = ("count", "count_distinct")   # aggregates a longer life window never makes smaller
SHORT, LONG = "D7", "D30"           # the two life windows compared

Request = dict[str, Any]
Compile = Callable[[Request], Compiled]                 # a request -> its statement, on this database
CompileModel = Callable[[Model, Request], Compiled]     # ... over another model (this one with measures a check adds)
Rows = Callable[[str], Sequence[Any]]                   # runs a statement of this database
Valued = Callable[[Request, list[str]], list[tuple[Any, ...]] | None]


def invariants(model: Model, compile_: Compile, rows: Rows, finish: Callable[[str], str],
               request: dict[str, Any] | None = None, only: str | Sequence[str] | None = None,
               compile_model: CompileModel | None = None, measures: Sequence[str] | None = None,
               sample: int | None = None) -> Reconciliation:
    """`compile_` turns a request into a Compiled statement, `rows` runs a statement of this database, `finish` puts a
    statement in DuckDB's SQL into this database's. `request`: keys added to every request (period, as_of, filters).
    `only`: the checks whose name contains this text (or one of these texts). `compile_model` compiles a request over
    another model (this one with measures a check adds): without it, the checks that need one are left out.
    `measures`: the measures checked (all without it). `sample`: "total = groups" by at most this many of the model's
    dimensions, taken evenly along them (the same ones every run), and by every calendar grain: on a big model the
    whole run asks every additive measure by every dimension. A `request` with `measures` is one request: the checks are
    its own properties (properties.py: totals, groups, a filter's parts, a filter keeping every row, period's halves,
    limit, each measure alone)."""
    if request and request.get("measures"):
        return properties(model, compile_, rows, request, only)
    done = (run() for name, run in checks(model, compile_, rows, finish, request, compile_model, measures, sample) if chosen(name, only))
    return Reconciliation(tuple(o for o in done if o is not None), kind="invariants")


Check = tuple[str, Callable[[], Outcome | None]]      # a check's name, and what runs it (None: nothing to compare)


def checks(model: Model, compile_: Compile, rows: Rows, finish: Callable[[str], str], request: dict[str, Any] | None = None,
           compile_model: CompileModel | None = None, measures: Sequence[str] | None = None, sample: int | None = None) -> list[Check]:
    """The model-wide checks, each by its name, not run yet (invariants() runs them; contracts run them one at a time,
    within a time budget). The arguments are invariants()'s."""
    base = {k: v for k, v in (request or {}).items() if k not in ("measures", "by", "totals", "sort", "limit", "having", "formulas", "candidates", "others")}
    unknown = [m for m in measures or () if m not in model.measures]
    if unknown:
        raise UnknownMeasure(f"invariants: unknown measure {unknown[0]!r}")
    if sample is not None and sample < 1:
        raise QueryError("invariants: sample is a whole number of dimensions, 1 or more")
    asked = set(measures) if measures else set(model.measures)
    picked = [m for m in model.measures.values() if m.name in asked]
    additive = [m.name for m in picked if m.base and m.agg in ADDITIVE and m.funnel is None]
    timeless = [m for m in additive if model.measures[m].on in STATES and model.measures[m].on not in ("each_day", "duration")]   # a state: not over days
    over_time = [m for m in additive if m not in timeless]
    out: list[Check] = []
    if additive:
        everything = list(additive)
        whole = _once(partial(_asked, compile_, rows, {**base, "measures": everything}))   # the same for every breakdown
        for by in [*_sample(list(model.dimensions), sample), *_calendar(model)]:
            ms = additive if by in model.dimensions else [m for m in over_time if not (by.startswith("stage_") and model.measures[m].on in STATES)
                                                         and not (by.startswith("lifecycle_") and model.facts[str(model.measures[m].fact)].interval)]
            if by in model.dimensions and model.dimensions[by].state:      # read on one day: not a state read on several
                ms = [m for m in ms if model.measures[m].on not in ("touching", "each_day", "average", "duration")]
            if by in model.dimensions:     # through a bridge a row is in several groups: they add up to more, by design
                ms = [m for m in ms if not model.many(model.facts[str(model.measures[m].fact)], model.dimensions[by])
                      and not tells_versions(model, model.facts[str(model.measures[m].fact)], by)      # nor by the version of a record
                      and not told_apart(model, model.facts[str(model.measures[m].fact)], by)]       # nor where the total is read from a row of its own
                # a fact with `unlinked: whole` is whole in every group of a dimension it cannot reach, by design
                ms = [m for m in ms if not ((f := model.facts[str(model.measures[m].fact)]).unlinked == "whole" and not model.reachable(f, model.dimensions[by]))]
            if ms:
                every = whole if ms == additive else _once(partial(_asked, compile_, rows, {**base, "measures": ms}))
                out.append((f"total = groups by {by}", partial(_total, compile_, rows, base, ms, by, every)))
                if by in model.dimensions:
                    out.append((f"share of all = 1 by {by}", partial(_shares, compile_, rows, base, ms, by)))
        additive = over_time
        for anchor, at in _anchors(model, base):      # the request's anchor (the default), then every other one of the model's
            anchored, name = _anchored(model, anchor), f" (anchor {anchor})" if at else ""
            for fine, coarse in [r for r in _rollups(model) if not at or r[0] != "day"]:   # the calendar of dates follows no anchor
                life = fine == "life_day"
                measures = [m for m in additive if not (life and (anchored.is_anchor_fact(model.facts[str(model.measures[m].fact)]) or model.measures[m].on in STATES))]
                along = ["cohort_month"] if life else []          # cells lived through per cohort month, not only the first step
                if measures:
                    out.append((f"{coarse} = sum of {fine}{name}",
                                   partial(_rollup, compile_, rows, {**base, **at}, measures, fine, coarse, along, model.steps.get(coarse), name,
                                           _counter(model, compile_model, rows), model.calendar)))
    grows = [m.name for m in picked if m.base and m.agg in GROWING and m.funnel is None and m.on is None] if _lives(model) else []
    if grows:
        out.append((f"{SHORT} <= {LONG}", partial(_grows, compile_, rows, base, grows)))
    for read in ("closing", "opening"):
        states = [m.name for m in picked if m.base and m.on == read]
        for grain in model.calendar.units[1:] if states else ():
            out.append((f"{grain} = day at its {'end' if read == 'closing' else 'start'}", partial(_state, compile_, rows, base, states, grain, read, model.calendar)))
    for f in [f for f in model.facts.values() if f.interval] if compile_model else ():
        for grain in FLOW_GRAINS:
            assert compile_model is not None
            out.append((f"opening + starts - ends = closing of {f.name} by {grain}", partial(_flows, model, compile_model, rows, base, f.name, grain)))
    windowed = [m.name for m in picked if m.base and m.agg in WINDOWED and m.funnel is None and m.on not in STATES]
    for grain in [u for u in model.calendar.units[1:] if u not in UNSHIFTED] if windowed else ():
        out.append((f"{grain} = last(1, {grain}) by {grain}", partial(_window, compile_, rows, base, windowed, grain, model.calendar)))
    derived = [m for m in picked if m.agg is None and m.expr and not _has_calc(m, model)]
    if derived:
        for mod in [None, *model.modifiers, *(["D7"] if _lives(model) else [])]:
            out.append((f"formula{f' @{mod}' if mod else 's'}", partial(_formulas, model, compile_, rows, finish, base, derived, mod)))
    return out


def _sample(names: list[str], n: int | None) -> list[str]:
    """At most n of the names, spread evenly along them: the first, then every len / n-th."""
    if n is None or n >= len(names):
        return names
    return [names[k * len(names) // n] for k in range(n)]


Timed = tuple[list[tuple[Any, ...]] | None, float, str | None]     # rows (None when it failed), seconds, the error


def _asked(compile_: Compile, rows: Rows, request: Request) -> Timed:
    return _timed(rows, compile_(request).sql)


def _once(f: Callable[[], Timed]) -> Callable[[], Timed]:
    """f, called the first time only."""
    done: list[Timed] = []

    def once() -> Timed:
        if not done:
            done.append(f())
        return done[0]
    return once


def _lives(model: Model) -> bool:
    """Whether the model's entity has a day its life starts on: cohorts, stages and life windows to check."""
    return model.entity is not None and model.entity.anchor is not None


def _calendar(model: Model) -> list[str]:
    units = model.calendar.units
    return [*units, *((f"stage_{g}" for g in units) if _lives(model) else ()), *((f"lifecycle_{g}" for g in GRAINS) if _lives(model) else ())]


def _anchors(model: Model, base: dict[str, Any]) -> list[tuple[str | None, dict[str, Any]]]:
    """(anchor, what to add to the request): the request's own first, then every other anchor of the model's entity."""
    ent = model.entity
    used = _anchored(model, base.get("anchor")).entity
    others = [n for n, c in ent.anchors.items() if used is None or c != used.anchor] if ent else []
    return [(base.get("anchor"), {}), *((n, {"anchor": n}) for n in others)]


def _anchored(model: Model, anchor: str | None) -> Model:
    try:
        return with_anchor(model, anchor)
    except QueryError:
        return model                    # the requests say why


def _rollups(model: Model) -> list[tuple[str, str]]:
    units = model.calendar.units[1:]
    out: list[tuple[str, str]] = [("day", g) for g in units]
    if _lives(model):
        # steps of life of more than a day, and brackets closed at the end (an open one, 30+, reads days not lived through); a
        # month of the calendar starts on another day of life for each customer: no sum of days of life
        out += [("cohort_day", f"cohort_{g}") for g in units] + [("life_day", s) for s, spec in model.steps.items()
                                                                       if s != "life_day" and (isinstance(spec, int) or isinstance(spec, tuple) and spec[-1][1] is not None)]
    return out


def _total(compile_: Compile, rows: Rows, base: dict[str, Any], measures: list[str], by: str, whole_rows: Callable[[], Timed]) -> Outcome:
    name = f"total = groups by {by}"
    try:
        groups_c = compile_({**base, "measures": measures, "by": [by], "totals": True, "min_group": False})
        whole, t2, e2 = whole_rows()
    except QueryError as e:
        return Outcome(name, 0, (f"cannot ask: {e}",), (), 0.0, 0.0)
    groups, t1, e1 = _timed(rows, groups_c.sql)
    problems = [f"the request failed: {e}" for e in (e1, e2) if e]
    if problems:
        return Outcome(name, 0, tuple(problems), (), t1, t2)
    assert groups is not None and whole is not None
    unlinked = {n.split(":")[0] for n in groups_c.notes if getattr(n, "code", "") == "NO_LINK"}
    parts = [r for r in groups if not r[-1]]
    totals = [r for r in groups if r[-1]]
    for j, m in enumerate(measures, start=1):
        values = [r[j] for r in parts if r[j] is not None]
        if m in unlinked and not values:
            continue
        total = sum(_num(v) for v in values)
        w = _num(whole[0][j - 1]) if whole else 0.0
        if not _close(total, w):
            problems.append(f"{m}: the groups add up to {_fmt(total)}, the measure without a breakdown is {_fmt(w)}")
        t = _num(totals[0][j]) if totals else 0.0
        if not _close(t, w):
            problems.append(f"{m}: the totals row is {_fmt(t)}, the measure without a breakdown is {_fmt(w)}")
    return Outcome(name, len(parts), tuple(problems), (), t1, t2)


def _shares(compile_: Compile, rows: Rows, base: dict[str, Any], measures: list[str], by: str) -> Outcome:
    """Each measure's share of all (`m / m@total(by)`) by the dimension adds up to 1 over its groups: the groups against
    the measure not broken down, written as a formula, through @total."""
    name = f"share of all = 1 by {by}"
    shares = {f"__share_{j}": f"{m} / nullif({m}@total({by}), 0)" for j, m in enumerate(measures)}
    try:
        c = compile_({**base, "measures": list(shares), "formulas": shares, "by": [by], "min_group": False})
    except QueryError as e:
        return Outcome(name, 0, (f"cannot ask: {e}",), (), 0.0, 0.0)
    got, t, err = _timed(rows, c.sql)
    if err or got is None:
        return Outcome(name, 0, (f"the request failed: {err}",), (), t, 0.0)
    problems = []
    for j, m in enumerate(measures, start=1):
        values = [_num(r[j]) for r in got if r[j] is not None]
        if values and not _close(sum(values), 1.0):
            problems.append(f"{m}: the shares of all by {by} add up to {_fmt(sum(values))}, not 1")
    return Outcome(name, len(got), tuple(problems), (), t, 0.0)


def _grows(compile_: Compile, rows: Rows, base: dict[str, Any], measures: list[str]) -> Outcome:
    """A count (of distinct values) in the first 7 days of life is at most the same count in the first 30, in every
    cohort month whose cohorts have all lived 30 days (a longer window holds the shorter one). A month that has lived
    only in part is left out: its @D30 counts the part old enough for 30 days, its @D7 a larger part (PARTLY_LIVED)."""
    name = f"{SHORT} <= {LONG}"
    asked = []
    for m in measures:
        try:
            compile_({**base, "measures": [f"{m}@{SHORT}", f"{m}@{LONG}"], "by": ["cohort_month"], "min_group": False})
            asked.append(m)
        except QueryError:
            continue                # a measure that takes no life window: nothing to compare
    if not asked:
        return Outcome(name, 0, (), (), 0.0, 0.0)
    whole = {f"__whole_{j}": f"complete({m}@{LONG})" for j, m in enumerate(asked)}
    c = compile_({**base, "measures": [*(f"{m}@{w}" for m in asked for w in (SHORT, LONG)), *whole], "by": ["cohort_month"], "min_group": False,
                  "formulas": {**base.get("formulas", {}), **whole}})
    got, t, err = _timed(rows, c.sql)
    if err or got is None:
        return Outcome(name, 0, (f"the request failed: {err}",), (), t, 0.0)
    n = len(asked)
    lived = [(r, j) for r in got for j in range(n) if r[1 + 2 * n + j] and r[1 + 2 * j] is not None and r[2 + 2 * j] is not None]
    problems = [f"{asked[j]}: row ({_day(r[0])}): @{SHORT} {_fmt(_num(r[1 + 2 * j]))} > @{LONG} {_fmt(_num(r[2 + 2 * j]))}"
                for r, j in lived if _num(r[1 + 2 * j]) > _num(r[2 + 2 * j])]
    return Outcome(name, len({r[0] for r, _ in lived}), tuple(problems), (), t, 0.0)


def _rollup(compile_: Compile, rows: Rows, base: dict[str, Any], measures: list[str], fine: str, coarse: str, along: list[str], step: Any = None,
            label: str = "", valued: Valued | None = None, cal: Calendar = PLAIN) -> Outcome:
    """The coarse answer against the fine one added up. A sum is empty when its rows have no value and 0 when it has no
    rows, so a coarse cell is empty when some fine cell is empty and no fine row has a value: a fine 0 may be a true 0
    (a row of 0.00) or no rows. `valued(request, measures)` gives the fine answer's rows with value counts (count of the
    measure's expr) to tell the two apart; without it a sum of 0 under an empty cell is taken for "no value".
    A fine cell after as_of is empty without rows too (nothing is known there yet): that makes no coarse cell empty
    whose period starts on or before as_of, which knows its first days, where nothing happened: 0."""
    name = f"{coarse} = sum of {fine}{label}"
    try:
        fine_c = compile_({**base, "measures": measures, "by": [*along, fine], "min_group": False})
        coarse_c = compile_({**base, "measures": measures, "by": [*along, coarse], "min_group": False})
    except QueryError as e:
        return Outcome(name, 0, (f"cannot ask: {e}",), (), 0.0, 0.0)
    got, t1, e1 = _timed(rows, coarse_c.sql)
    small, t2, e2 = _timed(rows, fine_c.sql)
    problems = [f"the request failed: {e}" for e in (e1, e2) if e]
    if problems:
        return Outcome(name, 0, tuple(problems), (), t1, t2)
    assert got is not None and small is not None
    n, up = len(along), _up(fine, coarse, step, cal)

    def late(keys: Iterable[Any]) -> bool:                  # a row whose date or cohort key starts after as_of
        return any(isinstance(d := _day(v), dt.date) and d > fine_c.as_of for v in keys)
    rolled: dict[tuple[Any, ...], list[Any]] = {}
    blank: dict[tuple[Any, ...], set[int]] = {}             # measures with an empty fine value under the key: a sum of only empty values
    held: dict[tuple[Any, ...], set[int]] = {}              # ... of them, those with rows there (after as_of a cell is empty without rows too)
    for r in small:
        k = (*(_day(v) for v in r[:n]), None if r[n] is None else up(r[n]))
        acc = rolled.setdefault(k, [None] * len(measures))
        for j, v in enumerate(r[n + 1:]):
            acc[j] = acc[j] if v is None else _num(acc[j] or 0) + _num(v)
            if v is None:
                blank.setdefault(k, set()).add(j)
                if not late(r[:n + 1]):
                    held.setdefault(k, set()).add(j)
    if blank:                                # some fine cells are empty: the coarse one is empty if no fine row has a value
        sums = sorted({j for js in blank.values() for j in js})
        counted = valued({**base, "by": [*along, fine], "min_group": False}, [measures[j] for j in sums]) if valued else None
        with_value: dict[tuple[Any, ...], set[int]] = {}
        for r in counted or ():
            k = (*(_day(v) for v in r[:n]), None if r[n] is None else up(r[n]))
            with_value.setdefault(k, set()).update(sums[i] for i, v in enumerate(r[n + 1:]) if v)
            if late(r[:n + 1]):              # a count of no values there: rows without a value (no rows: empty)
                held.setdefault(k, set()).update(sums[i] for i, v in enumerate(r[n + 1:]) if v is not None)
        for k, js in blank.items():
            for j in js:
                if (j not in with_value.get(k, ())) if counted is not None else not rolled[k][j]:
                    rolled[k][j] = None if j in held.get(k, ()) or late(k) else 0
    if fine == "life_day":
        rolled = _lived(rolled, small, n, step, fine_c)
    want = [(*k, *vs) for k, vs in rolled.items()]
    have = [(*(_day(v) for v in r[:n + 1]), *r[n + 1:]) for r in got]
    # a coarse row after as_of that `fill` adds, empty in every measure, has no fine rows under it: nothing is known there
    have = [r for r in have if r[:n + 1] in rolled or not late(r[:n + 1]) or any(v is not None for v in r[n + 1:])]
    return Outcome(name, len(want), tuple(compare(have, want, list(range(n + 1)), n + 1 + len(measures), TOLERANCE)), (), t1, t2)


def _counter(model: Model, compile_model: CompileModel | None, rows: Rows) -> Valued | None:
    """The rows of a request whose measures are counts of the given ones' values: the same fact, expr, where and reading,
    with `count` (a count of an expression leaves its empty values out). None when it cannot be asked."""
    if compile_model is None:
        return None

    def counted(request: Request, measures: list[str]) -> list[tuple[Any, ...]] | None:
        names = {m: f"__valued_{m}" for m in measures}
        extended = replace(model, measures={**model.measures, **{c: replace(model.measures[m], name=c, agg="count") for m, c in names.items()}})
        try:
            got, _, err = _timed(rows, compile_model(extended, {**request, "measures": list(names.values())}).sql)
        except QueryError:
            return None
        return None if err else got
    return counted


def _window(compile_: Compile, rows: Rows, base: dict[str, Any], measures: list[str], grain: Unit, cal: Calendar) -> Outcome:
    """`m@last(1, grain)` by grain against m by grain, in the rows whose whole period is inside `period` and up to as_of
    (a window reaches back before `period`, and one ending on as_of is shorter than its row)."""
    name = f"{grain} = last(1, {grain}) by {grain}"
    window = f"last(1, {grain})"
    asked = []
    for m in measures:
        try:
            compile_({**base, "measures": [f"{m}@{window}"], "by": [grain], "min_group": False})
            asked.append(m)
        except QueryError:
            continue                # a measure that takes no window (counted on its anchor, say): nothing to compare
    if not asked:
        return Outcome(name, 0, (), (), 0.0, 0.0)
    c = compile_({**base, "measures": [*asked, *(f"{m}@{window}" for m in asked)], "by": [grain], "min_group": False})
    got, t, e = _timed(rows, c.sql)
    if e:
        return Outcome(name, 0, (f"the request failed: {e}",), (), t, 0.0)
    assert got is not None
    lo, hi = (c.period[0], min(c.period[1], c.as_of)) if c.period else (None, c.as_of)
    whole = [r for r in got if r[0] is not None and (lo is None or _day(r[0]) >= lo)
             and _next_start(_day(r[0]), grain, cal) - dt.timedelta(days=1) <= hi]
    n = len(asked)
    plain = [(_day(r[0]), *r[1:1 + n]) for r in whole]
    windowed = [(_day(r[0]), *r[1 + n:1 + 2 * n]) for r in whole]
    return Outcome(name, len(whole), tuple(compare(windowed, plain, [0], 1 + n, TOLERANCE)), (), t, 0.0)


def _state(compile_: Compile, rows: Rows, base: dict[str, Any], measures: list[str], grain: Unit, read: str, cal: Calendar) -> Outcome:
    """A state by grain against the same state by day, on the day each row of the grain is read: its last day (not after
    the end of `period` or as_of) or its first (not before the start of `period`). A day without a row is 0 or empty."""
    name = f"{grain} = day at its {'end' if read == 'closing' else 'start'}"
    try:
        coarse_c = compile_({**base, "measures": measures, "by": [grain], "min_group": False})
        fine_c = compile_({**base, "measures": measures, "by": ["day"], "min_group": False})
    except QueryError as e:
        return Outcome(name, 0, (f"cannot ask: {e}",), (), 0.0, 0.0)
    got, t1, e1 = _timed(rows, coarse_c.sql)
    days, t2, e2 = _timed(rows, fine_c.sql)
    problems = [f"the request failed: {e}" for e in (e1, e2) if e]
    if problems:
        return Outcome(name, 0, tuple(problems), (), t1, t2)
    assert got is not None and days is not None
    on = {_day(r[0]): r[1:] for r in days}
    c = coarse_c
    cap = min(c.period[1], c.as_of) if c.period else c.as_of
    want: list[tuple[Any, ...]] = []
    have: list[tuple[Any, ...]] = []
    for r in got:
        k = _day(r[0])
        if k is None or k > cap:
            continue
        day = min(_next_start(k, grain, cal) - dt.timedelta(days=1), cap) if read == "closing" else max(k, c.period[0]) if c.period else k
        if day not in on:
            continue
        want.append((k, *on[day]))
        have.append((k, *r[1:]))
    return Outcome(name, len(want), tuple(compare(have, want, [0], 1 + len(measures), TOLERANCE)), (), t1, t2)


FLOW_GRAINS: tuple[Grain, ...] = ("day", "month")     # the grains the flows of an interval fact are checked by
FLOWS: dict[Read, str] = {"opening": "opening", "started": "starts", "ended": "ends", "closing": "closing"}


def _flows(model: Model, compile_model: CompileModel, rows: Rows, base: dict[str, Any], fact: str, grain: Grain) -> Outcome:
    """The rows held at the end of the day before (opening), plus those that start, minus those that end = those held at the
    end of the last day (closing), in every row of the grain, the one as_of cuts too (the starts and the ends are read up to
    as_of, as the states). An empty opening (before the data starts) is 0; a row with an empty closing has no day read."""
    name = f"opening + starts - ends = closing of {fact} by {grain}"
    names = {read: f"__{word}_{fact}" for read, word in FLOWS.items()}
    extended = replace(model, measures={**model.measures, **{n: Measure(n, fact=fact, agg="count", on=read) for read, n in names.items()}})
    try:
        c = compile_model(extended, {**base, "measures": list(names.values()), "by": [grain], "min_group": False})
    except QueryError as e:
        return Outcome(name, 0, (f"cannot ask: {e}",), (), 0.0, 0.0)
    got, t, err = _timed(rows, c.sql)
    if err or got is None:
        return Outcome(name, 0, (f"the request failed: {err}",), (), t, 0.0)
    problems: list[str] = []
    n = 0
    for k, opening, starts, ends, closing in got:
        if k is None or closing is None:
            continue
        n += 1
        if not _close(_num(opening or 0) + _num(starts or 0) - _num(ends or 0), _num(closing)):
            problems.append(f"row ({_day(k)}): opening {_fmt(_num(opening or 0))} + starts {_fmt(_num(starts or 0))} - ends "
                            f"{_fmt(_num(ends or 0))} = {_fmt(_num(opening or 0) + _num(starts or 0) - _num(ends or 0))}, closing {_fmt(_num(closing))}")
    return Outcome(name, n, tuple(problems), (), t, 0.0)


def _lived(rolled: dict[tuple[Any, ...], list[Any]], small: list[tuple[Any, ...]], n: int, step_of: Any, c: Compiled) -> dict[tuple[Any, ...], list[Any]]:
    """The cells of cohort month and step of life the coarse answer shows: every cohort, every step up to the largest found
    in the answer (a step some lived cell has rows in; brackets up to it), once the cohort has lived through it by as_of;
    a lived cell without rows is 0.
    Counted here from the dates, not by the engine's rule: the last cohort day is the end of the month, of `period`,
    of `cohort` or as_of, whichever comes first, and the cell is lived when that day + the step's last day of life ≤ as_of
    (step × size + size − 1; a bracket's last day)."""
    linked = [any(r[n + 1 + j] is not None for r in small) for j in range(len(small[0]) - n - 1)] if small else []

    def lived(cohort: tuple[Any, ...], step: Any) -> bool:
        start = cohort[-1]
        if start is None or step is None:
            return False
        last = min([_start("month", start + dt.timedelta(days=31), PLAIN) - dt.timedelta(days=1), c.as_of,
                    *(span[1] for span in (c.period, c.cohort) if span)])
        return last + dt.timedelta(days=step_last(step_of, step)) <= c.as_of

    cohorts = {k[:-1] for k in rolled}
    # a step some lived cell has rows in, as the engine finds them (a day filled in with 0 is no row)
    top = max((k[-1] for k, vs in rolled.items() if lived(k[:-1], k[-1]) and any(v not in (None, 0) for v in vs)), default=-1)
    steps = range(top + 1) if isinstance(step_of, int) else [a for a, _ in step_of if a <= top]
    return {(*cohort, step): rolled.get((*cohort, step)) or [0.0 if x else None for x in linked]
            for cohort in cohorts for step in steps if lived(cohort, step)}


def _up(fine: str, coarse: str, step: Any = None, cal: Calendar = PLAIN) -> Callable[[Any], Any]:
    """The coarse key of a fine one: the month of a day, the week of life (the bracket: its first day, none when no
    bracket holds it) of a day of life."""
    if fine == "life_day" and isinstance(step, int):
        return lambda n: int(n) // step
    if fine == "life_day":
        return lambda n: next((a for a, b in step if a <= int(n) <= b), None)
    unit = UNIT_OF[coarse.removeprefix("cohort_")]
    return lambda d: _start(unit, _day(d), cal)


def _day(v: Any) -> Any:
    return v.date() if isinstance(v, dt.datetime) else v


def _formulas(model: Model, compile_: Compile, rows: Rows, finish: Callable[[str], str], base: dict[str, Any], derived: list[Measure],
              mod: str | None) -> Outcome | None:
    """Every derived measure (with the modifier) against its formula over its measures, asked in one other request."""
    name = f"formula{f' @{mod}' if mod else 's'}"
    names = frozenset(model.measures)
    extra = (mod,) if mod else ()
    trim = mod in model.modifiers and model.modifiers[mod].kind in ("trim", "cap")
    asked: list[tuple[str, Formula, Formula | None, list[str]]] = []
    refused: list[str] = []                             # a difference too, found before running anything
    parts: dict[str, int] = {}
    skipped: list[QueryError] = []
    for m in derived:
        f = parse_formula(str(m.expr), names)
        g = parse_formula(m.guard, names) if m.guard else None
        if trim and any(r.mods for r in (*f.refs, *(g.refs if g else ()))):
            continue                # an outer trim keeps its ranking: written on a reference with filters it would rank in them
        # `revenue@share(paid)` under an outer @paid is the paid part of paid revenue: named twice, as one of them is the part's, taken out of the whole
        refs = [_text(r.name, (*extra, *(extra if f"share({mod})" in r.mods else ()), *r.mods)) for r in (*f.refs, *(g.refs if g else ()))]
        text = _text(m.name, extra)
        try:
            compile_({**base, "measures": [text], "by": [FORMULA_BY], "min_group": False})
        except QueryError as e:
            skipped.append(e)
            continue                # the model does not take this modifier on this measure: nothing to compare
        try:
            compile_({**base, "measures": list(dict.fromkeys(refs)), "by": [FORMULA_BY], "min_group": False})
        except QueryError as e:
            refused.append(f"{text} can be asked, its measures in the same context cannot: {e}")
            continue
        asked.append((text, f, g, refs))
        for r in refs:
            parts.setdefault(r, len(parts))
    if not asked and mod in model.modifiers and skipped and not _takes(model, compile_, base, mod):
        refused.append(f"no measure of the model can be asked with @{mod}: {skipped[0]}")
    if not asked:
        return Outcome(name, 0, tuple(refused), (), 0.0, 0.0) if refused else None
    left_c = compile_({**base, "measures": [t for t, *_ in asked], "by": [FORMULA_BY], "min_group": False})
    right_c = compile_({**base, "measures": list(parts), "by": [FORMULA_BY], "min_group": False})
    left, t1, e1 = _timed(rows, left_c.sql)
    right, t2, e2 = _timed(rows, right_c.sql)
    problems = [f"the request failed: {e}" for e in (e1, e2) if e]
    if problems or not right or left is None:
        return Outcome(name, len(right or []), tuple(refused + problems), (), t1, t2)
    selects = []
    for i, row in enumerate(right):
        values = [_literal(row[1 + parts[ref]]) for ref in parts]
        cols = [exp.Literal.number(i).as_("i")]
        for k, (_, f, g, refs) in enumerate(asked):
            value = build(f, [values[parts[ref]] for ref in refs[:len(f.refs)]])
            if g is not None:
                value = exp.Case(ifs=[exp.If(this=build(g, [values[parts[ref]] for ref in refs[len(f.refs):]]), true=value)])
            cols.append(value.as_(f"c{k}"))
        selects.append(exp.select(*cols).sql(dialect="duckdb"))
    t = time.perf_counter()
    try:
        computed = {int(x[0]): x[1:] for x in rows(finish(" UNION ALL ".join(selects)))}
    except Exception as e:  # noqa: BLE001 — whatever the database says is the answer
        return Outcome(name, len(right), (*refused, f"the formulas could not be computed: {str(e).strip().splitlines()[0]}"), (), t1, t2)
    t2 += time.perf_counter() - t
    want = [(_day(r[0]), *computed[i]) for i, r in enumerate(right)]
    got = [(_day(r[0]), *r[1:]) for r in left]
    return Outcome(name, len(want), (*refused, *compare(got, want, [0], 1 + len(asked), TOLERANCE)), (), t1, t2)


def _takes(model: Model, compile_: Compile, base: dict[str, Any], mod: str) -> bool:
    """Some measure of the model can be asked with the modifier (a filter written wrong refuses every one)."""
    for m in model.measures:
        try:
            compile_({**base, "measures": [f"{m}@{mod}"], "by": [FORMULA_BY], "min_group": False})
            return True
        except QueryError:
            continue
    return False


def _text(measure: str, mods: tuple[str, ...]) -> str:
    return "@".join([measure, *mods])


def _literal(v: Any) -> exp.Expr:
    if v is None:
        return exp.cast(exp.null(), "DOUBLE")
    return exp.cast(exp.Literal.number(repr(float(v))), "DOUBLE")


def _has_calc(m: Measure, model: Model) -> bool:
    """A formula with running, first or rank goes along the rows of an answer: one row cannot compute it."""
    return any(_calc(n) for n in parse_formula(str(m.expr), frozenset(model.measures)).tree.walk())


def _num(v: Any) -> float:
    return 0.0 if v is None else float(v)


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=TOLERANCE, abs_tol=1e-9)


def _fmt(v: float) -> str:
    return f"{v:.10g}"

