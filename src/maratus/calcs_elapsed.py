"""elapsed(key), elapsed(x, key): the share of a row's calendar period gone by as_of, the pace of a plan (docs/design/plan-and-pace.md).

Evenly by day, it is the days of the row's period up to as_of over the days of the period: as of 15 March, March's row is
15 / 31, February's 1, April's 0 (Power BI's "% of the month elapsed"). By a profile, it is x a year back over the same
days, as a share of x a year back over the whole period: the days of March 2025 up to the 15th over all of March 2025, so
a month whose sales come late is less gone on the 15th than its days say (DAX Patterns' budget allocated by the previous
year's sales). The plan to date is then `plan * elapsed(...)`, the pace `actual / (plan * elapsed(...))`, the period's
end at the current pace `actual / elapsed(...)`."""
from __future__ import annotations

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .calc_words import CalcCall, _calc
from .dates import _end, _start
from .errors import Conflict
from .formula import PER_YEAR


def elapsed_t(c: CalcCall, b: _Builder, k: str, j: int, plans: list[str]) -> exp.Expr:
    """elapsed(...) in a row whose key at position j of `by` is the column `k`: 0 in a period that starts after
    as_of, 1 in one that ends by it, the share gone in the period of as_of. Refused with the reason where it means
    nothing: a key that is no calendar key, a profile by a key without one, a `period` that cuts the key's periods
    where a measure would count a part of one: at its start, or at its end before as_of, or anywhere when the request
    reads facts dated ahead (`plans`), whose rows after as_of `period` would leave out ("this month" ends on as_of: its
    actual measures read the month's days up to as_of anyway)."""
    assert c.within is not None
    key, d, q, cal = b.by[j], b.d, b.q, b.m.calendar
    word = f"elapsed({'' if _even(c) else 'x, '}{key.name})"
    if key.kind != "date":
        raise Conflict(f"{word}: {key.name} is not a calendar key of `by`; elapsed reads the share of a row's calendar period gone by "
                       f"as_of (elapsed(month) by month)")
    grain = key.grain
    if q.period and (q.period[0] != _start(grain, q.period[0], cal)
                     or (q.period[1] != _end(grain, q.period[1], cal) and (q.period[1] < b.as_of or plans))):
        whole = (_start(grain, q.period[0], cal), _end(grain, q.period[1], cal))
        why = (f"{', '.join(plans)} {'is' if len(plans) == 1 else 'are'} dated ahead, and `period` would leave out {'its' if len(plans) == 1 else 'their'} "
               f"rows after {q.period[1]}" if plans and q.period[0] == whole[0] else f"a measure in the row would count a part of its {grain}")
        raise Conflict(f"{word}: the share is of whole {grain}s, and `period` ({q.period[0]} to {q.period[1]}) cuts one: {why}; give whole "
                       f"{grain}s (\"period\": [\"{whole[0]}\", \"{whole[1]}\"])")
    at = t.col(k, quoted=False)
    asof, last = d.date_t(b.as_of), d.period_last_t(at, grain)
    if _even(c):
        gone = t.div(t.cast(t.plus(d.days_t(asof, at), t.lit(1)), "DOUBLE"), t.paren(t.plus(d.days_t(last, at), t.lit(1))))
    else:
        if c.target is None:
            per = ", ".join(PER_YEAR)
            raise Conflict(f"{word}: " + ("a day is gone or not: elapsed(day) says which" if grain == "day" else
                                          f"a profile a year back is read by {per}, not by {key.name}") + "; elapsed(key) spreads evenly by day")
        if any(_calc(n) for part in (c.x, c.target) for n in part.walk()):
            raise Conflict(f"{word}: x is a measure or a formula of measures, without a calculation over the rows")
        gone = t.div(t.cast(t.fresh(c.x), "DOUBLE"), t.func("nullif", t.fresh(c.target), t.lit(0)))
    return t.case([(t.compare(at, ">", asof), t.cast(t.lit(0), "DOUBLE")), (t.compare(last, "<=", asof), t.cast(t.lit(1), "DOUBLE"))], gone)


def _even(c: CalcCall) -> bool:
    """elapsed(key): the key itself is its only argument."""
    assert c.within is not None
    return c.target is None and isinstance(c.x, exp.Column) and not c.x.table and c.x.name == c.within[0]
