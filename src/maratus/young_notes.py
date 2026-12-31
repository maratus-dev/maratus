"""YOUNG_COHORTS of a life window: the cohorts too young for it that the answer leaves out where no row and no other note says so. `spend@D30` by cohort_month
ends with the last month old enough, and without a cohort key it is a number of the older customers alone (docs/design/young-cohorts.md, decision 5).

The compiler writes the note as a rule. Where the data profile knows the last day a life starts on, it is kept only when there are such cohorts (`there`):
with the default as_of, yesterday, every `@D30` of a table that ended in May has nobody to leave out."""
from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Mapping, Sequence

from sqlglot import expressions as exp

from .builder import _Builder
from .data_profile import Profile
from .dates import _next_start
from .model import life_name
from .model.refs import each_of
from .notes import LeftOut, Note, Partly
from .resolve import Inst, _show


def left_out(b: _Builder, exprs: Sequence[tuple[str, exp.Expr]], insts: Mapping[Inst, str], partly: Mapping[Note, Sequence[Inst]], said: Collection[Inst],
             mixed: Mapping[str, Sequence[Inst]]) -> None:
    """The notes of the life windows of an answer (none of an experiment, whose own note says it of its units), one for each last day old enough, but for
    the instances of which another note says it: `said`, those LIFE_MIXED names of a measure (`mixed`), and those of `partly`, whose notes learn what to
    give place to where the answer has none of the rows they name."""
    if b.m.trial is not None:
        return
    read = {name: [i for i, alias in insts.items() if any(c.name == alias for c in e.find_all(exp.Column))] for name, e in exprs}

    def told(among: Collection[Inst]) -> list[LeftOut]:
        found: dict[dt.date, list[tuple[str, Inst]]] = {}
        for name, used in read.items():
            for i in used:
                if i in among and i not in mixed.get(name, ()) and (after := _left_after(b, i)) is not None:
                    found.setdefault(after, []).append((name, i))
        out = []
        for after, young in found.items():
            whole = {name for name, used in read.items() if all((name, i) in young for i in used)}
            out.append(_note(b, after, [i for _, i in young], [name if name in whole else _show(i) for name, i in young]))
        return out
    for note, of in partly.items():
        if isinstance(note, Partly):
            note.instead = tuple(told(of))
            note.later = _later(b, [i for i in of if i not in said])
    b.notes.extend(told({i for i in insts if i not in said and not any(i in of for of in partly.values())}))


def _left_after(b: _Builder, i: Inst) -> dt.date | None:
    """The last cohort day old enough for the instance's life window, where the request asks for later ones. None too of a window over dates and of a
    shifted one (their notes speak of the rows' days), of a fact with a watermark (PARTLY_LIVED says it of its last day) and of an average cohort."""
    old = b.old_enough(i)
    if old is None or i.windowed or i.shift is not None or b.marked(i) or (not b.nest(i) and b.missing(i)[1]):
        return None
    if (b.m.measures[i.measure].per or "").startswith("cohort_"):
        return None
    return old if old < _asked_until(b, i) else None


def _asked_until(b: _Builder, i: Inst) -> dt.date:
    """The last cohort day the request asks the instance for."""
    ends = [s[1] for s in (b.span(i), b.q.cohort) if s] + ([i.cut.last] if i.cut and i.cut.last else [])
    return min([*ends, b.as_of])


def _later(b: _Builder, insts: Sequence[Inst]) -> tuple[LeftOut, ...]:
    """The notes of the cohorts after the row PARTLY_LIVED names, all of them too young: retention@life(1, 30) as of 20 April ends with the row of March, whose part up to
    the 21st it counts, and April has no row. By one key of cohorts; the instances another note says it of (AFTER_AS_OF: other measures make their rows) are not given."""
    found: dict[dt.date, list[Inst]] = {}
    for i in insts:
        keys, old = b.cohort_keys(i), _left_after(b, i)
        if old is None or len(keys) != 1:
            continue
        last = _next_start(old, b.by[keys[0]].grain, b.m.calendar) - dt.timedelta(days=1)       # the last day of the row's own cohort period
        if last < _asked_until(b, i):
            found.setdefault(last, []).append(i)
    return tuple(_note(b, last, of, [_show(i) for i in of], row=False) for last, of in found.items())


def _note(b: _Builder, after: dt.date, insts: Sequence[Inst], names: Sequence[str], row: bool = True) -> LeftOut:
    who = dict(x for i in insts for x in _lives(b, i, after))
    windows = ", ".join(dict.fromkeys(life_name(i.life) for i in insts if i.life))
    note = LeftOut("YOUNG_COHORTS", f"{', '.join(dict.fromkeys(names))}: {' and '.join(who)} {'are not counted' if row else 'have no row'}: they have not lived {windows} by as_of ({b.as_of}), "
                                    "so there is no value for them yet")
    note.after, note.starts = after, tuple(who.values())
    return note


def _lives(b: _Builder, i: Inst, after: dt.date) -> list[tuple[str, tuple[str, ...]]]:
    """(whose lives, in words, the facts that tell the last day one starts on) of an instance: the entity's, or the rows' own where they have none."""
    ent, facts = b.m.entity, b.facts_of(i)
    owned = [f for f in facts if ent is not None and f.entity and b.m.measures[i.measure].life]
    out: list[tuple[str, tuple[str, ...]]] = []
    if ent is not None and owned:
        each = ent.each if i.anchor is None else each_of(i.anchor)
        start = ent.anchor if i.anchor is None else ent.anchors.get(i.anchor)
        out.append((f"the rows of {each} dated after {after}", ()) if each is not None else
                   (f"{ent.name or ent.table} whose {start} is after {after}", tuple(f.name for f in b.m.facts.values() if b.m.is_anchor_fact(f, i.anchor))))
    return [*out, *((f"rows of {f.name} dated after {after}", (f.name,)) for f in facts if f not in owned)]


def there(profile: Profile | None, notes: Sequence[str]) -> tuple[str, ...]:
    """The notes without a LeftOut of cohorts the data does not have: by the profile no life starts after the last day old enough."""
    def last(facts: tuple[str, ...]) -> dt.date | None:
        return max((d.last_day for f in facts if profile is not None and (d := profile.fact(f)) is not None and d.last_day is not None), default=None)

    def none(note: LeftOut) -> bool:
        days = [last(facts) for facts in note.starts]
        return bool(days) and all(d is not None and d <= note.after for d in days)
    return tuple(n for n in notes if not (isinstance(n, LeftOut) and none(n)))
