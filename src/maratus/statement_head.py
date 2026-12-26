"""The checks and notes that come before the statement's CTEs are written: facts read only for a period, outlier trims and their notes."""
from __future__ import annotations

from .builder import _Builder
from .builder.samples import _bases
from .builder.trims import other_side
from .errors import Conflict, NeedsPeriod
from .model import PERIOD, Model
from .notes import Note
from .request import Query
from .resolve import Inst, Resolver, _show
from .statement_types import Trims


def check_ahead(b: _Builder, q: Query, r: Resolver) -> None:
    """What a measure of a fact dated ahead (`ahead: true`, a plan) is not read with: what counts the entity's life or
    cohorts (its rows are no one's life, and nothing of a life is known after as_of), a funnel, a window over dates
    without `period` (it ends at the end of `period`, not at as_of). Refused with the reason."""
    for i in r.insts:
        if b.nest(i):
            _check_nested(b, q, i)
            continue
        if not b.ahead(i):
            continue
        f = b.fact(i).name
        keys = [b.by[j].name for j in b.kept(i) if b.by[j].kind in ("cohort", "life", "stage", "axis")]
        why = ("a life window counts an entity's days of life" if i.life else f"{keys[0]} reads the entity's cohorts or life" if keys
               else "`cohort` picks the entity's cohorts" if q.cohort else "a funnel's steps are read up to as_of" if b.funnel_of(i)
               else "a window over dates ends at the end of `period` for it, and the request has none" if i.window and b.span(i) is None else None)
        if why:
            raise Conflict(f"{_show(i)}: {f} is dated ahead (`ahead: true`, its rows known before their day) and {why}: not built; "
                           f"break it down by calendar keys and dimensions, over a `period`")


def _check_nested(b: _Builder, q: Query, i: Inst) -> None:
    """A nested measure over facts dated ahead goes over the groups their rows make after as_of too (what its base measures are refused with
    is refused in its inner statement). Not built: one from another anchor or in windows over dates; and a sum or a count over a formula that
    reads a fact known up to as_of as well, where the answer goes past as_of: with nothing known in any group it would say 0."""
    facts = list({str(x.fact): b.m.facts[str(x.fact)] for x in _bases(b.m, i.measure) if x.fact}.values())
    if not (ahead := [f.name for f in facts if f.ahead]):
        return
    if i.anchor is not None or i.over_dates:
        why = "lives from another anchor are counted up to as_of" if i.anchor is not None else "a window over dates under it"
        raise Conflict(f"{_show(i)}: {ahead[0]} is dated ahead (`ahead: true`) and {why}: not built; ask its measure by the keys it would group by")
    known = [f.name for f in facts if not f.ahead]
    agg = str(b.m.measures[i.measure].agg)
    if known and agg in ("sum", "count") and ((span := b.span(i)) is None or span[1] > b.as_of):
        raise Conflict(f"{_show(i)}: {ahead[0]} is dated ahead (`ahead: true`) and {known[0]} is known up to {b.as_of}: after that day no group has a value, "
                       f"and a {agg} of them would say 0; end `period` by {b.as_of}, or take avg, min, max or median, which are empty there")


def check_periods(b: _Builder, q: Query, r: Resolver) -> None:
    check_ahead(b, q, r)
    for i in r.insts:
        b.kinds_read(i)             # refuses rows of several kinds added up, before anything is written
    for f in {b.fact(i).name: b.fact(i) for i in r.insts if not b.nest(i)}.values():     # a huge table is read only for a period, as the model says
        if f.needs_period and q.period is None:
            raise NeedsPeriod(f"{f.name} is read only for a `period` (the model's needs_period): give one, e.g. \"period\": \"last 7 days\"")
        if f.needs_period and (lifted := [_show(i) for i in r.insts if PERIOD in i.ignore and b.fact(i) is f]):
            raise NeedsPeriod(f"{lifted[0]}: {f.name} is read only for a `period` (the model's needs_period), and @ignore({PERIOD}) would read all of it")
        if f.max_period and q.period and (q.period[1] - q.period[0]).days + 1 > f.max_period:
            raise NeedsPeriod(f"period: {f.name} is read for at most {f.max_period} days (the model's needs_period), "
                             f"the period has {(q.period[1] - q.period[0]).days + 1}")


def rank_refused(b: _Builder, i: Inst) -> str | None:
    """Why the instance's trim cannot be ranked (a state ranking by a dimension with several values per row: not built); None when it can."""
    if not i.trim or not b.fact(i.trim[1]).interval:
        return None
    by = b.ranking(i.trim)
    if b.missing(by)[1] or not (many := [x for x in b.dims(by) if b.m.many(b.fact(by), b.m.dimensions[x])]):
        return None
    return (f"{i.trim[0]} ranks by {by.measure}, a state, and {', '.join(many)} has several values per row of "
            f"{b.fact(by).name} (through a bridge); a state by such a dimension is not built yet")


def trims_of(b: _Builder, model: Model, live: list[Inst]) -> Trims:
    """The outlier trims of the instances; notes on them."""
    trims: dict[tuple[str, Inst], str] = {}
    ranks: dict[tuple[str, Inst], Inst] = {}               # the ranking instance as it ranks: not by a step of life
    for i in live:
        if i.trim:
            trims.setdefault(i.trim, f"x{len(trims)}")
            ranks[i.trim] = b.ranking(i.trim)
            if why := rank_refused(b, i):
                raise Conflict(f"{_show(i)}: {why}")
            mine, theirs = tuple(k for k in b.key_dates(i) if k != "the day of life"), b.key_dates(ranks[i.trim])
            if mine != theirs:
                b.notes.append(Note("TRIM_KEYS_DIFFER", f"{_show(i)}: its rows fall in the breakdown by {' and '.join(dict.fromkeys(mine))}, while {i.trim[0]} "
                               f"ranks entities by {' and '.join(dict.fromkeys(theirs))}; an outlier is left out only where both fall "
                               f"in the same row"))

    pools = {trim: other for trim in trims if (other := other_side(trim)) is not None}
    partners = {other: f"x{len(trims) + n}" for n, other in enumerate(dict.fromkeys(o for o in pools.values() if o not in trims))}
    for other in partners:       # a nested measure's side is counted by its own inner statement: the other side only ranked there
        ranks[other] = b.ranking(other)
    for mod in dict.fromkeys(trim[0] for trim in pools):
        b.notes.append(Note("TRIM_POOLED", f"{mod}: in a comparison (@delta, @relative_change) its threshold is read over the scores of both sides "
                                           f"compared, in each group, so that both are cut at one value; a side's value can differ from the "
                                           f"measure asked alone, which is cut at its own row's threshold"))
    return Trims({**trims, **partners}, ranks, pools, frozenset(partners))
