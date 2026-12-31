"""The candidates for a measure that is empty in every row of its breakdown: another dimension or cohorts, a shorter life
window, or the request without what empties it."""
from __future__ import annotations

import calendar
import copy
import datetime as dt
from typing import Any

from .model import Life, Model, life_name, life_window
from .nearest_near import substitutes
from .nearest_rewrite import (
    Block,
    Candidate,
    _refs,
    _rename_sort,
    _rename_subtotals,
    _with_measure,
    _without_filter,
    _without_joined,
    _without_key,
    _without_measure,
)
from .request import request_paths
from .request_filters import filter_names, joined_filters, plain_filters


def for_blocks(model: Model, body: dict[str, Any], blocks: list[Block], as_of: dt.date) -> list[Candidate]:
    out: list[Candidate] = []
    for b in blocks:
        out += _for_link(model, body, b) if b.kind == "link" else _for_life(model, body, b, as_of)
    return out


def _for_link(model: Model, body: dict[str, Any], b: Block) -> list[Candidate]:
    """A measure whose facts cannot reach a dimension: another dimension they reach, the closest first; the measure not
    broken down by it (or not cut by its filter); the request without the measure; without the dimension."""
    m = request_paths(model, body)
    by, filters, joined = list(body.get("by") or []), plain_filters(body.get("filters")), joined_filters(body.get("filters"))
    n = body["measures"].index(b.measure)
    many = len(body["measures"]) > 1
    out = []
    if many:
        out.append(Candidate(3, _without_measure(body, n), f"without {b.measure}: {', '.join(b.facts)} has no link to {', '.join(b.dims)}; the other "
                             "measures as asked", "without_measure"))
    for d in b.dims:
        dim = m.dimensions.get(d)
        if d in by:
            if dim is not None:
                for cost, c, said in substitutes(m, d, b.facts):
                    edited = copy.deepcopy(body)
                    edited["by"] = [c if x == d else x for x in by]
                    _rename_subtotals(edited, d, c)
                    _rename_sort(edited, d, c)
                    out.append(Candidate(cost, edited, f"by {c} instead of {d}: {said}", "dimension"))
                if many:
                    text = f"{b.measure}@total({d})"
                    out.append(Candidate(4, _with_measure(body, n, text), f"{text} instead of {b.measure}: not broken down by {d}, its value over every "
                                         f"{d} in each row ({', '.join(b.facts)} has no link to it)", "whole"))
            out.append(Candidate(6 if many else 4, _without_key(body, d), f"without the breakdown by {d}: {', '.join(b.facts)} has no link to it",
                                 "without_dimension"))
        elif d in filters:
            if dim is not None:
                for cost, c, said in substitutes(m, d, b.facts):
                    if cost == 1 and c not in filters:          # the same column: the same values mean the same
                        edited = copy.deepcopy(body)
                        edited["filters"] = {(c if x == d else x): v for x, v in (filters | joined).items()}
                        out.append(Candidate(1, edited, f"filtered on {c} instead of {d}, with the same values: {said}", "dimension"))
                if many:             # alone, the measure not cut by the filter is the request without it
                    text = f"{b.measure}@ignore({d})"
                    out.append(Candidate(4, _with_measure(body, n, text), f"{text} instead of {b.measure}: {b.measure} not cut by the filter on {d}, "
                                         f"which {', '.join(b.facts)} has no link to; the other measures are cut by it", "unfiltered"))
            out.append(Candidate(6 if many else 4, _without_filter(body, d), f"without the filter on {d}: {', '.join(b.facts)} has no link to it", "without_filter"))
        elif d in filter_names(joined):
            if many:
                text = f"{b.measure}@ignore({d})"
                out.append(Candidate(4, _with_measure(body, n, text), f"{text} instead of {b.measure}: {b.measure} not cut by the conditions on {d} "
                                     f"under `or` and `and` of `filters`, which {', '.join(b.facts)} has no link to; the other measures are cut by them", "unfiltered"))
            out.append(Candidate(6, _without_joined(body), f"without `or` and `and` of `filters`: their conditions on {d}, which {', '.join(b.facts)} has no link to, are not there", "without_filter"))
        else:          # a modifier's dimension: the measure without that modifier
            refs = [r for i, r in _refs(model, body) if i == n]
            for r in refs:
                for j, mod in enumerate(r.mods):
                    if mod in model.modifiers and d in model.modifiers[mod].dims:
                        text = "@".join([r.name, *(x for k, x in enumerate(r.mods) if k != j)])
                        out.append(Candidate(3, _with_measure(body, n, text), f"{text} instead of {b.measure}: without @{mod}, whose {d} "
                                             f"{', '.join(b.facts)} has no link to", "without_modifier"))
    if sum((d in by) + (d in filters) + (d in filter_names(joined)) for d in b.dims) > 1 or len(b.dims) > 1:
        out.append(_without_all(body, b))
    return out


def _without_all(body: dict[str, Any], b: Block) -> Candidate:
    """The request without every key of `by`, filter and `or` or `and` of filters naming a dimension the measure cannot reach (one
    may stand in both): each edit alone leaves it empty."""
    out, gone = copy.deepcopy(body), []
    for d in b.dims:
        if d in (out.get("by") or []):
            out = _without_key(out, d)
            gone.append(f"the breakdown by {d}")
        if d in plain_filters(out.get("filters")):
            out = _without_filter(out, d)
            gone.append(f"the filter on {d}")
    if set(b.dims) & set(filter_names(joined_filters(out.get("filters")))):
        out = _without_joined(out)
        gone.append("`or` and `and` of `filters`")
    return Candidate(6.5, out, f"without {', '.join(gone)}: {', '.join(b.facts)} has no link to {', '.join(b.dims)}", "without_dimension")


def _for_life(model: Model, body: dict[str, Any], b: Block, as_of: dt.date) -> list[Candidate]:
    """A life window no cohort of the request has lived: the latest cohorts that have; the longest window every cohort
    of the request has lived. Both carry as_of: their dates are counted from it."""
    assert b.life is not None and b.cap is not None and b.span is not None
    out = []
    moved = _moved(b.span, b.cap)
    edited = {**copy.deepcopy(body), "as_of": as_of.isoformat()}
    for k in b.keys:
        edited[k] = [moved[0].isoformat(), moved[1].isoformat()]
    out.append(Candidate(2, edited, f"{' and '.join(b.keys)} {moved[0]} to {moved[1]} instead of {b.span[0]} to {b.span[1]}: the latest cohorts that have "
                         f"lived {life_name(b.life)} by as_of ({as_of}); the last cohort day old enough is {b.cap}", "cohorts"))
    end = min(b.span[1], as_of)
    days = (as_of - end).days + 1
    shorter = _shorter(b.life, days)
    n = body["measures"].index(b.measure)
    r = next((r for i, r in _refs(model, body) if i == n), None)
    mods = list(r.mods) if r is not None else []
    at = next((j for j, x in enumerate(mods) if _life_of(x) == b.life), None)
    if shorter is not None and r is not None and at is not None:
        text = "@".join([r.name, *(shorter if j == at else x for j, x in enumerate(mods))])
        out.append(Candidate(2.5, {**_with_measure(body, n, text), "as_of": as_of.isoformat()},
                             f"{text} instead of {b.measure}: {shorter} is the longest window every cohort of the request (up to {end}) has lived by as_of "
                             f"({as_of})", "window"))
    return out


def _life_of(mod: str) -> Life | None:
    try:
        return life_window(mod)
    except ValueError:
        return None


def _shorter(life: Life, days: int) -> str | None:
    """The window of the same kind that a cohort of `days` days of life holds: with 10 days D30 -> D10, DAY30 -> DAY9,
    life(7, 13) -> life(7, 9); None when none does."""
    first, last, hours = life
    if hours is not None:           # an anchor at any time of its day has lived the hours up to the midnight before
        upto = (days - 1) * 24 - 1
        return f"life({hours[0]}, {upto}, hour)" if hours[0] <= upto < hours[1] else None
    upto = days - 1
    if upto < first or last is None or upto >= last:      # an open window is lived from its first day: not too young then
        return None
    if first == 0:
        return f"D{days}"
    return f"DAY{upto}" if first == last else f"life({first}, {upto})"


def _moved(span: tuple[dt.date, dt.date], cap: dt.date) -> tuple[dt.date, dt.date]:
    """The span moved back until its last day is old enough: by whole months when it is whole months, else by its length."""
    a, b = span
    if a.day == 1 and b == _month_end(b, 0):
        k = 1
        while _month_end(b, -k) > cap:
            k += 1
        return _month_end(a, -k - 1) + dt.timedelta(days=1), _month_end(b, -k)
    return cap - (b - a), cap


def _month_end(d: dt.date, n: int) -> dt.date:
    """The last day of the month n months from d's."""
    months = d.year * 12 + d.month - 1 + n
    y, mo = divmod(months, 12)
    return dt.date(y, mo + 1, calendar.monthrange(y, mo + 1)[1])
