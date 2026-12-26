"""DATA_ENDS for days of life (docs/design/data-profile.md): a cohort has lived its first 90 days by `as_of`, the day the request (or its default,
yesterday) calls the last complete one. Where the data ends before that day, cohorts are shown as whole that nobody was seen for 90 days of, and a step of
life (`life_month`) is 0 because its days are not loaded. The compiler finds the measures counted so (`lives_read`); the profile knows where their data
ends (`lives_end`). Nothing is said of a fact with a watermark (it is read up to its own last day), of the count of a cohort, nor of cohorts old enough
by the data too."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from .compared import Walked
from .data_profile import Profile
from .dates import _move
from .model import Model
from .model.refs import life_name, lived_day
from .notes import Note
from .request_answer import Compiled, Lived
from .request_query import Query
from .resolve_inst import _show


def lives_read(model: Model, q: Query, walked: Sequence[Walked], as_of: dt.date) -> tuple[Lived, ...]:
    """The instances counted in days of life, each with the last cohort day the request asks for (in the cohorts' own dates); and with no window those of the
    same facts counted without days of life, for which the end of `period` is told of as of any fact."""
    steps = tuple(k for k in q.by if k in model.steps)
    out: dict[Lived, None] = {}
    for w in reversed(walked):          # the walk gives the last asked first
        i, x = w.inst, model.measures[w.inst.measure]
        f = model.facts[x.fact] if x.fact else None
        if f is None or not f.entity or model.is_anchor_fact(f, i.anchor) or f.ahead or f.interval or f.bounded:
            continue
        ends = [span[1] for span in (q.period, q.cohort) if span]
        last = min([*ends, as_of]) if not i.ignore else as_of
        if i.shift is not None:
            last = _move(last, i.shift.n, i.shift.unit, model.calendar)
        by = steps if w.asked and i.life is None else ()
        out[Lived(_show(i), f.name, last, None if i.life is None else (life_name(i.life), lived_day(i.life)), by)] = None
    return tuple(out)


@dataclass(slots=True)
class _Told:
    """What one note says of the facts whose data ends on one day."""
    facts: dict[str, None]
    windows: dict[str, dt.date]        # a window of life -> the last cohort day whose days the data holds
    measures: dict[str, None]
    steps: dict[str, None]
    stepped: dict[str, None]           # the measures broken down by those steps


def lives_end(model: Model, profile: Profile, c: Compiled) -> tuple[list[Note], Collection[str]]:
    """(the notes, the facts they say everything of: read in days of life alone, so that the end of the period adds nothing)."""
    told: dict[dt.date, _Told] = {}
    for x in c.lived:
        src = model.log_of(model.facts[x.fact])
        data = profile.fact(src.name)
        end = None if data is None else data.last_day
        if end is None or src.interval or src.grain is not None or end >= c.as_of or ((days := profile.days_of(src.name)) is not None and not days.overdue(c.as_of)):
            continue
        at = told.get(end, _Told({}, {}, {}, {}, {}))
        if x.window is not None:
            name, reached = x.window
            whole = end - dt.timedelta(days=reached)
            if min(x.last, c.as_of - dt.timedelta(days=reached), _last_cohort(model, profile) or end) <= whole:      # the cohorts asked for are old enough by the data too
                continue
            at.windows[name], at.measures[x.shown] = whole, None
        elif x.steps:
            at.steps |= dict.fromkeys(x.steps)
            at.stepped[x.shown] = None
        else:
            continue
        at.facts[src.name] = None
        told[end] = at
    alone = {x.fact for x in c.lived} - {x.fact for x in c.lived if x.window is None and not x.steps}
    return [n for end, at in told.items() for n in _notes(end, at, c.as_of)], {f for f in alone if any(model.log_of(model.facts[f]).name in at.facts for at in told.values())}


def _last_cohort(model: Model, profile: Profile) -> dt.date | None:
    """The latest day a life starts on, where a fact on the entity's table dates its rows by the anchor and the profile read it."""
    return max((d for f in model.facts.values() if model.is_anchor_fact(f) and (data := profile.fact(f.name)) is not None and (d := data.last_day) is not None), default=None)


def _notes(end: dt.date, at: _Told, as_of: dt.date) -> list[Note]:
    where = f"the data of {', '.join(at.facts)} ends on {end} (the day of its latest row, by the data profile), before as_of ({as_of})"
    out = []
    if at.windows:
        days = dict.fromkeys(at.windows.values())
        cohorts = ", ".join(f"after {day}" + (f" ({', '.join(n for n, d in at.windows.items() if d == day)})" if len(days) > 1 else "") for day in days)
        out.append(Note("DATA_ENDS", f"{', '.join(at.measures)}: {where}: the cohorts {cohorts} are shown as if they had lived the whole window, and the days they lived after {end} are "
                        "not loaded: their values are not final; `as_of: data` leaves such cohorts out"))
    if at.steps:
        out.append(Note("DATA_ENDS", f"{', '.join(at.stepped)} by {', '.join(at.steps)}: {where}: the steps of a cohort that reach past {end} are 0 or not final because their days are not "
                        "loaded, not because nothing happened; `as_of: data` shows only the steps the data holds whole"))
    return out
