"""Notes an answer takes from the engine's data profile (data_profile.py), only for the facts the answer reads:

- DATA_ENDS: the request's `period` runs past the fact's last day with rows (its freshness, dbt's `source freshness`),
  and the fact has no watermark (which would make those days empty, SEMANTICS section 2): its measures there count no
  rows because none are loaded, not because nothing happened. `as_of` is the last complete day by the request's word;
  the profile says what the data holds, so a request as of a day after the data's last day gets the note too. A fact read for a value per
  entity alone (days_read.py) is not read in that period: its values are those known by its last day, or, counted in days of their own
  (a dimension's dates, a window of `define`), the note speaks of those days.
  Of measures in days of life (`arpu@D90`, `life_month`) it names the cohorts the data does not hold whole, in place of the period (lives_end.py).
  Rows of a fact of intervals hold after the last of them starts: the note says then up to which day they are counted.
- DATA_GAP: the fact has no row at all in a period of the answer, inside its data or before it (data_gaps.py).
- ROWS_WITHOUT_DATE: the fact has rows without a date and the request has a `period`, or counts it by cohort or by day of life, which hold none of them; of a fact read by
  another of its dates (`dates`) without that date, of one on a table of groups the groups without it.
- ROWS_WITHOUT_ENTITY: the fact has rows without an entity, or with one the entity's table does not hold, and the answer
  counts it per entity (a cohort, a life window, a trim, a nested measure per entity, a key of the entity's life), or reads
  a dimension from a measure per entity on its rows (a filter on it leaves them out): no entity (no anchor), no such count; and the rows are left out by the measure's own conditions, so no count in the
  statement (ORPHAN_ROWS, which counts the rows a part reads) sees them.
- DATED_BEFORE_ANCHOR: the fact has rows dated before their entity's anchor (what a customer looked at before the first order), and the answer counts it
  by cohort or by days of life from 0 on.
- SNAPSHOT_SUMMED: the fact looks like a daily snapshot (its (entity, day) pairs unique, its entities with rows on
  nearly every day from their first row to their last), and the answer adds up a sum or a count of it (a flow, by its
  `kind`) over rows of several days: a level summed over days, if its rows are levels (a balance); a note, not a
  refusal, since rows of daily activity look the same and add up.
- INTERVALS_ENDED_EARLY, INTERVALS_OVERLAP: a fact of intervals the answer reads has rows that end before they start
  (they hold on no day), or rows of one entity that hold at once and the answer adds the fact's values up (a sum or an
  average: each is added).
- ROWS_REPEATED: the fact has rows that repeat another row whole (read by `profile` only): a sum counts them again.
- ROWS_UNORDERED: rows at one moment that nothing orders, where the answer reads their order (unordered.py).
- PROFILE_NOT_CHECKED: the profile did not read a fact the answer reads (its budget spent, `profile_seconds=0`, the
  table not readable, or written to since it was read), and the answer has a `period` or counts per entity, where the three notes above would speak.
- Of a fact whose rows the engine makes of another's (groups, changes) DATA_ENDS and DATA_GAP speak of that one's rows: the log.
- Of a fact on a union both speak of its parts too: one that skipped a period, or ended, where the others have rows (union_reads.py says which the answer counts).

The keys (KEY_REPEATED, KEYS_NOT_CHECKED) are repeated.py's; a filter value not in a dimension's values (the profile's
list) is probe.py's `listed`."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from .data_gaps import gap_note, part_notes
from .data_profile import FactData, Profile
from .dates import _end
from .gaps_beside import beside_notes
from .lives_end import lives_end
from .model import Fact, Model
from .notes import Note, Unranked
from .repeated_sums import repeated_notes
from .request import Compiled
from .totals_likely import likely_notes
from .unordered import unordered_notes, unordered_unread


def _rows(n: int) -> str:
    return f"{n:,} {'row has' if n == 1 else 'rows have'}"


def _said(model: Model, f: Fact) -> str:
    """A fact as the model writes it: `orders` read by another of its dates is no fact of the model's own."""
    own = model.redated(f)
    return f.name if own is None else f"{own.name}, dated by its {next((d for d, moment in own.dates if moment == f.date), f.date)}"


def _undated(c: Compiled, name: str, said: str, n: int | None, apart: bool) -> list[Note]:
    """ROWS_WITHOUT_DATE where the answer counts the fact by the days of its rows: in its `period` (`apart`: not in it, for a value per entity
    alone, which counted up to as_of has these rows), by cohort or by day of life."""
    where = "period" if c.period and not apart else "cohort or day of life" if name in c.in_lives else None
    return [Note("ROWS_WITHOUT_DATE", f"{said}: {_rows(n)} no date (by the data profile, over the whole history): no "
                 + ("period holds them, so the answer leaves them out" if where == "period" else f"{where} counts them"))] if n and where else []


def _early(model: Model, profile: Profile, c: Compiled) -> list[Note]:
    """DATED_BEFORE_ANCHOR of the facts the answer counts from the anchor's day on; of the model's own entity only, whose anchors the profile looks at."""
    if c.entity or model.entity is None:
        return []
    of = f"of their row of {model.entity.table}, or it has none (by the data profile, over the whole history): no cohort or day of life from 0 on counts"
    return [Note("DATED_BEFORE_ANCHOR", f"{_said(model, f)}: {n:,} " + (f"{'row ends' if n == 1 else 'rows end'} before the {anchor} {of} {'its' if n == 1 else 'their'} end" if f.interval else
                                                                          f"{'row is' if n == 1 else 'rows are'} dated before the {anchor} {of} {'it' if n == 1 else 'them'}"))
            for name, anchor, n in profile.early if n and (name, anchor) in c.from_anchor and (f := model.facts.get(name)) is not None]


def _nobodys(model: Model, profile: Profile, c: Compiled, name: str, data: FactData, each: bool) -> tuple[list[Note], list[str]]:
    """ROWS_WITHOUT_ENTITY for a fact counted per entity (`each`) or read by a value per entity, and what the profile did not count of it."""
    values = dict(c.entity_values).get(name, ())
    own = model.entities.get(c.entity or "", model)
    key = own.facts[name].entity if name in own.facts else None       # the column of the entity the request picks
    if not key or not (each or values):
        return [], []
    unread = []
    if own is not model and profile.owned(c.entity or "", name) is None:
        unread.append(f"{name} (its {key})")
    elif own is model and data.unknown is None and (u := profile.skipped("entities", name)) is not None:
        unread.append(f"{name} (its {key}: {u.why})")
    unowned, unknown = (data.unowned, data.unknown) if own is model else profile.owned(c.entity or "", name) or (0, 0)
    if not unowned and not unknown:
        return [], unread
    said = " and ".join([*([f"{_rows(unowned)} no {key}"] if unowned else []),
                         *([f"{_rows(unknown)} a {key} that {own.entity.table if own.entity else 'the entity table'} does not hold"] if unknown else [])])
    ways = [*(["no cohort, life window, trim or value per entity counts them"] if each else []),
            *([f"they have no {', '.join(values)}: a filter or a condition on it leaves them out, a breakdown has them in its empty group"] if values else [])]
    return [Note("ROWS_WITHOUT_ENTITY", f"{_said(model, model.facts[name])}: {said} (by the data profile, over the whole history): {'; '.join(ways)}")], unread


def _due(profile: Profile, src: Fact, end: dt.date) -> bool:
    """Whether rows of the fact are missing by `end`: not before the next of its regular dates."""
    return (days := profile.days_of(src.name)) is None or days.overdue(end)


def _ends(model: Model, profile: Profile, c: Compiled, f: Fact, said: str, src: Fact, data: FactData) -> list[Note]:
    """DATA_ENDS for the fact `f`, called `said`, whose rows are those of `src`."""
    end = data.last_day if data.last_day is None or src.grain is None else _end(src.grain, data.last_day, model.calendar)     # a row stands for its whole month
    if not c.period or end is None or f.watermark is not None or c.period[1] <= end or not _due(profile, src, c.period[1]):
        return []
    if data.last_held is not None and data.last_held > end:         # src is a fact of intervals
        return [_holds_on(said, end, data.last_held if f.interval else None, c.period[1], "row" if src is f else f"row of {src.name}")]
    late = ("its measures count no rows because none are loaded" if src is f else f"no row of {src.name} is loaded, so its measures there count too few rows or none")
    return [Note("DATA_ENDS", f"{said}: its data ends on {end} (the {'day' if src.grain is None else 'end of the ' + src.grain} of its latest row, by the data profile), and the period "
                 f"runs to {c.period[1]}: after {end} {late}, not because "
                 "nothing happened (a watermark on the fact, `watermark: true`, makes them empty there)")]


def _holds_on(said: str, end: dt.date, held: dt.date | None, last: dt.date, row: str) -> Note:
    """DATA_ENDS of a fact of intervals whose rows hold after the last of them starts: the days after it count those, not none. `held` None: of a
    fact on the groups of such rows that counts them on a date (the start of an episode, its end)."""
    after = "none are loaded, not because nothing started (a watermark on the fact, `watermark: true`, makes its measures empty there)"
    said = f"{said}: the latest {row} starts on {end} (by the data profile), and the period runs to {last}: "
    if held is None:
        return Note("DATA_ENDS", f"{said}none that starts after {end} is loaded, so its measures there may count too few rows, not because nothing happened")
    if held >= last:
        return Note("DATA_ENDS", f"{said}after {end} the answer counts the rows that still hold and none that start later, because {after}")
    return Note("DATA_ENDS", f"{said}after {end} the answer counts the rows that still hold, up to {held}, the last day one does, and after it none, because {after}")


def _windows_end(model: Model, profile: Profile, c: Compiled) -> list[Note]:
    """DATA_ENDS of the values per entity counted in days of their own (a window the request defined, dates in the model): a fact whose data ends inside them, so that an entity with nothing in it may only be not loaded."""
    out = []
    for name, last, facts in c.windows:
        for f in (model.facts[n] for n in facts if n in model.facts):
            src = model.log_of(f)
            data = profile.fact(src.name)
            end = None if data is None or data.last_day is None else data.last_day if src.grain is None else _end(src.grain, data.last_day, model.calendar)
            if end is not None and end < last and f.watermark is None and not src.interval and _due(profile, src, last):
                out.append(Note("DATA_ENDS", f"{name}: the data of {src.name} ends on {end} (the day of its latest row, by the data profile), and the days it counts run to {last}: "
                                             "an entity with nothing in them may only have no row loaded yet"))
    return out


def _values_end(model: Model, profile: Profile, c: Compiled, f: Fact) -> list[Note]:
    """DATA_ENDS for a fact only looked up: the values read of it are those known by its last day. Not for intervals of a table of the
    database: a row holds after the day it starts, so the latest start is no end of the data."""
    src = model.log_of(f)
    data = profile.fact(src.name)
    end = None if data is None or data.last_day is None else data.last_day if src.grain is None else _end(src.grain, data.last_day, model.calendar)
    if not c.period or end is None or c.period[1] <= end or f.watermark is not None or src.interval or not _due(profile, src, c.period[1]):
        return []
    made = f", made of the rows of {src.name}" if src is not f else ""
    return [Note("DATA_ENDS", f"{f.name}{made}: its data ends on {end} (the day of its latest row, by the data profile), and the period runs to {c.period[1]}: "
                 "the values the answer reads of it are those known by that day")]


def _log_notes(model: Model, profile: Profile, c: Compiled, f: Fact, src: Fact) -> list[Note]:
    """Of a fact made of another's rows: where the data of that one ends, and the periods it has no row in. A period in which the log has rows
    and nothing of the fact began is a true 0, so the fact's own days say nothing."""
    said, data = f"{_said(model, f)}, made of the rows of {src.name}" if model.redated(f) is not src else _said(model, f), profile.fact(src.name)
    out = _ends(model, profile, c, f, said, src, data) if data is not None else []
    if not f.interval and (days := profile.days_of(src.name)) is not None and (gap := gap_note(model, c, days, f, said)) is not None:
        out.append(gap)
    return out if f.interval else [*out, *_parts(model, profile, c, f.name, src.name, said)]


def _parts(model: Model, profile: Profile, c: Compiled, name: str, log: str, said: str) -> list[Note]:
    """Of the parts of the union a fact is on, or the fact `log` it is made of: those that skipped a period or ended before the others."""
    whole, parts, read = profile.days_of(log), profile.parts_of(log), dict(c.parts).get(name)
    return part_notes(model, c, whole, parts, read, said) if whole is not None and parts and read else []


def guests_there(profile: Profile, c: Compiled, notes: Sequence[str]) -> tuple[str, ...]:
    """The notes without a NOT_RANKED of rows without an entity where the profile counted none in the fact."""
    def none(note: Unranked) -> bool:
        data = profile.fact(note.fact)
        counted = data.unowned if c.entity is None and data is not None else owned[0] if c.entity is not None and (owned := profile.owned(c.entity, note.fact)) is not None else None
        return note.guests and counted == 0
    return tuple(n for n in notes if not (isinstance(n, Unranked) and none(n)))


def profile_notes(model: Model, profile: Profile, c: Compiled) -> list[Note]:
    """The notes of an answer from the profile (the module's docstring)."""
    out, in_life = lives_end(model, profile, c)
    unread: list[str] = []
    added = {fact for fact, _ in c.summed}      # facts whose values the answer adds up
    apart = dict(c.apart)                       # facts read for a value per entity alone: not in the period, so where the period runs says nothing of them
    for name, by_entity in c.reads:
        f = model.facts.get(name)
        if f is None:
            continue
        data = profile.fact(name)
        if data is None:
            src = model.log_of(f)
            if (c.period or by_entity) and (u := profile.skipped("rows", src.name)) is not None:
                unread.append(f"{src.name} ({u.why})")
            if src is not f and name not in apart:
                out += _log_notes(model, profile, c, f, src)
            if c.period and profile.skipped("rows", src.name) is None and (u := profile.skipped("dates", name)) is not None:
                unread.append(f"{_said(model, f)} ({u.why})")
            out += _undated(c, name, _said(model, f), profile.without_date(name), apart.get(name, False))
            if f.of and (data := profile.fact(f.of)) is not None:       # the same rows by another date
                said, missed = _nobodys(model, profile, c, name, data, by_entity)
                out, unread = [*out, *said], [*unread, *missed]
            continue
        ended, over, again = dict(profile.intervals).get(name), dict(profile.overlaps).get(name), dict(profile.repeated).get(name)
        if ended:
            out.append(Note("INTERVALS_ENDED_EARLY", f"{name}: {_rows(ended)} an end before the start (by the data profile): "
                            f"{'it holds' if ended == 1 else 'they hold'} on no day"))
        if over and name in added:     # several rows of one entity held at once are meant in many facts (tickets): a sum of values is where they matter
            out.append(Note("INTERVALS_OVERLAP", f"{name}: {over:,} {'row starts' if over == 1 else 'rows start'} while an earlier row of the same "
                            f"{f.entity} still holds (by the data profile): a sum or a count over the rows held at a time adds each"))
        if again:
            out.append(Note("ROWS_REPEATED", f"{name}: {again:,} {'row repeats' if again == 1 else 'rows repeat'} another row in every column "
                            "(by the data profile): a sum or a count counts each of them"))
        if name not in apart:
            out += _ends(model, profile, c, f, name, f, data) if name not in in_life else []
            if (days := profile.days_of(name)) is not None:
                out += [gap] if (gap := gap_note(model, c, days)) is not None else []
                out += beside_notes(model, c, days)
            out += _parts(model, profile, c, name, name, name)
        out += _undated(c, name, name, data.undated, apart.get(name, False))
        said, missed = _nobodys(model, profile, c, name, data, by_entity)
        out, unread = [*out, *said], [*unread, *missed]
    counted = {f for f, _ in c.reads}
    for name in (n for n, whole in apart.items() if whole and n in counted and n in model.facts):      # known by the data's end, as a value looked up is
        out += _values_end(model, profile, c, model.facts[name])
    for name in (n for n in c.lookups if n not in counted):      # a state or a first or last value
        out += _values_end(model, profile, c, model.facts[name]) if apart.get(name, True) else []
        if ended := dict(profile.intervals).get(name):       # a row that ends before it starts gives none
            out.append(Note("INTERVALS_ENDED_EARLY", f"{name}: {_rows(ended)} an end before the start (by the data profile): "
                            f"{'it holds' if ended == 1 else 'they hold'} on no day"))
    out += _windows_end(model, profile, c)
    out += _early(model, profile, c)
    out += likely_notes(model, profile.totals, c.told)
    out += repeated_notes(model, profile.repeated_sums, c.told)
    out += unordered_notes(model, profile.unordered, c)
    snapshots: dict[str, list[str]] = {}
    for fact, measure in c.summed:
        if profile.snapshot(fact) is not None:
            snapshots.setdefault(fact, []).append(measure)
    for fact, measures in snapshots.items():
        f = model.facts[fact]
        out.append(Note("SNAPSHOT_SUMMED", f"{', '.join(measures)}: {fact} looks like a daily snapshot (one row per {f.entity} and day, rows on "
                        f"{profile.snapshot(fact):.0%} of each {f.entity}'s days from its first to its last, by the data profile), and a row of the "
                        f"answer adds its rows up over several days. If they are levels (a balance, stock on hand), that sum means nothing: say "
                        f"kind: stock on the measure, or make {fact} a fact of intervals (from: its date, until_next: the one column that says whose level a "
                        f"row is, {f.entity} or one that joins it with what else tells levels apart) with read: closing; if they are "
                        f"the day's own events, nothing is wrong"))
    if unread:
        out.append(Note("PROFILE_NOT_CHECKED", f"the data profile did not read {', '.join(unread)}: whether the period runs past its data and whether it has rows "
                        "without a date or an entity is not known; engine.read_profile(con, seconds=...) reads it with a larger budget"))
    if unsure := unordered_unread(model, [(u.subject, u.why) for u in profile.unchecked if u.kind == "order"], c):
        out.append(Note("PROFILE_NOT_CHECKED", f"the data profile did not count the rows at one moment of {', '.join(unsure)}: whether two of them stand in no order is not known; "
                        "`ties` on the fact orders them, engine.read_profile(con, seconds=...) counts them with a larger budget"))
    return out
