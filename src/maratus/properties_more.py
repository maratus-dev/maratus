"""More invariants of one request (properties.py has the first six and the helpers): each asks the engine the request
and requests made from it, and compares the answers. Each says which measures and requests it holds for; the others
are left out by a rule written next to it, with the reason, never by trial.

- coarse = fine: a request by a calendar key (month, week, quarter, year, a fiscal or retail period) is the same
  request by `day` with the days added up into their period; by a cohort key, by `cohort_day`. The model-wide
  "coarse = fine" of invariants.py, for one request with its filters, period and keys;
- shift = the period before: `m@shift(-1, month)` in March is `m` in February, asked over `period` moved back a month;
- share = part over whole: `m@share(A)` is `m@A` over `m`, both asked as measures of the request;
- @ignore(period) = no period: a nested measure over a window (its groups follow the window) all of whose measures lift the
  period has the values of the request without `period`;
- having = the rows that hold: the request with `having` is the request without it, cut in Python to the rows whose
  values pass every condition;
- NoREC (Rigger and Su, ESEC/FSE 2020): a filter (or the `or` and `and` of `filters`) is the request without it broken down by the filter's
  dimensions, with the rows whose values pass the filter (read in Python, not by the database's WHERE) added up.
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from typing import Any

from .allowed import Allowed, _allowed
from .dates import _move, _next_start, _start
from .errors import QueryError
from .filter_tree import FilterTree, parse_filter_tree
from .formula import parse_reference
from .model import STATES, UNIT_OF, Model, ModelError, Unit, is_share, share_arg
from .model.refs import share_dims
from .properties import (
    CUT_KEYS,
    TOTAL_KEYS,
    Kind,
    _base,
    _calcs,
    _linked,
    _measure,
    _reads_period,
    _splits,
    _sums,
)
from .properties_ask import Keyed, Request, Row, _Ask, _failed, _plain, _same, _show, _value
from .reconcile import Outcome
from .request import Compiled
from .request_filters import joined_filters, plain_filters
from .resolve import Inst, Resolver

Check = tuple[str, Callable[[_Ask], Outcome | None]]
JOINED = "or, and"           # the name of the check of a request's `or` and `and`, which are one condition
SHIFT = re.compile(r"(shift|parallel)\(", re.IGNORECASE)


def more(model: Model, request: Request, plain: Request, kinds: dict[str, Kind], c: Compiled) -> list[Check]:
    """The checks of this module for the request (`plain`: without sort and limit), each by its name."""
    by = list(plain.get("by") or [])
    out: list[Check] = [(f"{k} = sum of its {fine}s", _rollup_check(model, plain, kinds, k, fine, u)) for k, fine, u in _coarse(model, by)]
    shifts = {s for r in request["measures"] if (s := _shifted(model, r, c)) is not None}
    out += [(f"shift({n}, {u}) = the period {'before' if n < 0 else 'after'}", _shift_check(model, plain, c, n, u)) for n, u in sorted(shifts)]
    if any(_share_of(model, r) for r in request["measures"]):
        out.append(("share = part over whole", lambda ask: _shares(ask, model, plain)))
    if plain.get("period") is not None and (lifted := [r for r in request["measures"] if _lifts_period(model, r, c)]):
        out.append(("@ignore(period) = no period", lambda ask: _no_period(ask, model, plain, lifted)))
    if plain.get("having"):
        out.append(("having = the rows that hold", lambda ask: _having(ask, model, plain, c)))
    conds = [(d, FilterTree(match=(d, _allowed(d, spec, dates=_dated(model, d))))) for d, spec in plain_filters(plain.get("filters")).items() if d in model.dimensions]
    if joined := joined_filters(plain.get("filters")):
        conds.append((JOINED, parse_filter_tree(model, joined)))
    out += [(f"NoREC on {name}", _norec_check(model, plain, kinds, name, w)) for name, w in conds]
    return out


def _dated(model: Model, d: str) -> bool:
    return model.dimensions[d].value_type == "date"


def _body(request: Request) -> Request:
    """The request without what orders, cuts or totals its rows, without `having`, merging no small groups."""
    return {k: v for k, v in request.items() if k not in (*CUT_KEYS, *TOTAL_KEYS, "having", "formulas")} | {"min_group": False}


# -- coarse = fine -----------------------------------------------------------------------------------------------------

def _coarse(model: Model, by: list[str]) -> list[tuple[str, str, Unit]]:
    """(key, its fine key, the key's unit) of every calendar or cohort key of `by` coarser than a day whose fine key is not
    in `by` too. Not a step of life (below)."""
    out: list[tuple[str, str, Unit]] = []
    for k in by:
        cohort = k.startswith("cohort_")
        u = UNIT_OF.get(k.removeprefix("cohort_"))
        fine = "cohort_day" if cohort else "day"
        if u is not None and u != "day" and u in model.calendar.units and fine not in by:
            out.append((k, fine, u))
    return out


def _rollup_check(model: Model, request: Request, kinds: dict[str, Kind], key: str, fine: str, unit: Unit) -> Callable[[_Ask], Outcome | None]:
    return lambda ask: _rollup(ask, model, request, kinds, key, fine, unit)


def _rolls(model: Model, ref: str) -> bool:
    """Does the measure's value by a period add up from its days? A sum, a count, a minimum or a maximum of events (or of
    the starts or ends of intervals); a state only as the sum or count of its days (`read: each_day`), each day under its
    own stage and its own value of a dimension of a state (a stage labelled a piece of several days by its
    last day, so by month the same days fell in other rows than by day)."""
    x = _measure(model, ref)
    return x.on is None or x.on in ("started", "ended") or (x.on in ("each_day", "duration") and x.agg in ("sum", "count"))


def _rollup(ask: _Ask, model: Model, request: Request, kinds: dict[str, Kind], key: str, fine: str, unit: Unit) -> Outcome | None:
    by = list(request.get("by") or [])
    # A step of life is shown once its cohort has lived it: by cohort day the young days of a month have cells their
    # month has not yet, so the days add up to more than the month's cell (invariants.py counts the cells lived through).
    if any(d in model.steps for d in by):
        return None
    measures = [r for r, k in kinds.items() if k == "additive" and _rolls(model, r)]
    if not measures:
        return None
    at = by.index(key)
    body = _body(request) | {"measures": measures}
    coarse = ask(body)
    small = ask({**body, "by": [*by[:at], fine, *by[at + 1:]]})
    bad = [a for a in (coarse, small) if a.error]
    if bad:
        return _failed(bad[0])
    cal = model.calendar
    rolled: dict[Row, list[dict[str, Any]]] = {}
    for k, v in small.keyed().items():
        day = k[at]
        up = (*k[:at], None if day is None else _start(unit, day.date() if isinstance(day, dt.datetime) else day, cal), *k[at + 1:])
        rolled.setdefault(up, []).append(v)
    parts = [{k: vs[j] for k, vs in rolled.items() if j < len(vs)} for j in range(max((len(vs) for vs in rolled.values()), default=0))]
    problems = _sums(coarse.keyed(), parts, {r: str(_measure(model, r).agg) for r in measures}, f"the {fine}s")
    return Outcome("", len(coarse.rows), tuple(problems), (), 0.0, 0.0)


# -- @ignore(period) ---------------------------------------------------------------------------------------------------

def _lifts_period(model: Model, ref: str, c: Compiled) -> bool:
    """Is it a nested measure over a window, or a formula of such and of plain measures, that reads nothing in `period`? A nested
    measure without a window finds its groups in the period whatever it reads there (SEMANTICS section 5): not such a one."""
    if _calcs(model, ref):
        return False
    r = Resolver(model, period=c.period)
    try:
        r.ref(ref)
    except (QueryError, ModelError):
        return False

    def lifts(r: Resolver, i: Inst) -> bool:
        if not model.measures[i.measure].nested:
            return "period" in i.ignore
        return i.windowed and all(lifts(under, j) for under in [r.inner(i)[1]] for j in under.insts)
    return any(model.measures[i.measure].nested for i in r.insts) and all(lifts(r, i) for i in r.insts)


def _no_period(ask: _Ask, model: Model, request: Request, refs: list[str]) -> Outcome | None:
    """The measures with `period` and without, in the rows both answers have. Not with a key or a filter counted in the
    period, nor by a step of life (the steps shown follow the period's last day)."""
    refs = [r for r in refs if r.split("@")[0] not in (request.get("formulas") or {})]
    if not refs or _reads_period(model, request) or any(k in model.steps for k in request.get("by") or []):
        return None
    body = _body(request) | {"measures": refs}
    cut, whole = ask(body), ask({k: v for k, v in body.items() if k != "period"})
    if bad := [a for a in (cut, whole) if a.error]:
        return _failed(bad[0])
    there = whole.keyed()
    problems = [f"{r}: row {_show(k)}: {_value(v[r])}, without the period {_value(there[k][r])}"
                for k, v in cut.keyed().items() if k in there for r in refs if not _same(v[r], there[k][r])]
    return Outcome("", len(cut.rows), tuple(problems), (), 0.0, 0.0)


# -- a shift -----------------------------------------------------------------------------------------------------------

def _shifted(model: Model, ref: str, c: Compiled) -> tuple[int, Unit] | None:
    """(n, unit) of a reference that is one base measure of events in a context of filters and a shift (or parallel) only:
    its rows are the same measure's rows of the period n units away, read as they are. Not with a life window, a cut, a
    window, a trim, a scope or another anchor (each reads the moved dates or the cohorts on its own), not a state (its
    days read move, cut by as_of), not a funnel's step."""
    base = _base(model, ref, c)
    if base is None:
        return None
    x, i = base
    if i.shift is None or x.on in STATES or x.funnel is not None:
        return None
    if i.life or i.cut or i.window or i.trim or i.whole or i.ignore or i.keep is not None or i.anchor or i.per:
        return None
    return i.shift.n, i.shift.unit


def _unshifted(model: Model, ref: str) -> str:
    """The reference without its shift: `orders@paid@shift(-1, month)` -> `orders@paid`."""
    r = parse_reference(ref, frozenset(model.measures))
    assert r is not None
    return "@".join([r.name, *(m for m in r.mods if not SHIFT.match(m))])


def _shift_check(model: Model, request: Request, c: Compiled, n: int, unit: Unit) -> Callable[[_Ask], Outcome | None]:
    return lambda ask: _shift(ask, model, request, c, n, unit)


def _shift(ask: _Ask, model: Model, request: Request, c: Compiled, n: int, unit: Unit) -> Outcome | None:
    """The shifted measures by the key of the shift's unit against the measures without the shift, by the same keys, over
    `period` moved by the shift, in the row n units away. Only the rows whose period and the one it reads are whole in
    `period` (each in its own) and end by as_of: a shifted measure keeps only the moved rows up to as_of, the period cut
    by it is compared with the same days of the period it moves from. The other keys of `by` must be the model's
    dimensions, not of a state and not counted in `period` (`_reads_period`), and there is no `cohort`: a cohort, a
    stage, a step of life, a lifecycle and a part of a date read the moved dates, a dimension the row as it is."""
    by = list(request.get("by") or [])
    calendar = [k for k in by if k not in model.dimensions]
    if calendar != [unit] or any(model.dimensions[k].state for k in by if k in model.dimensions):
        return None
    if "cohort" in request or _reads_period(model, request):
        return None
    refs = [r for r in request["measures"] if _shifted(model, r, c) == (n, unit)]
    cal, at = model.calendar, by.index(unit)
    period = c.period
    moved = None if period is None else (_move(period[0], n, unit, cal), _move(period[1], n, unit, cal))
    body = _body(request)
    shifted = ask(body | {"measures": refs})
    plain = ask(body | {"measures": list(dict.fromkeys(_unshifted(model, r) for r in refs)), **({"period": [str(d) for d in moved]} if moved else {})})
    bad = [a for a in (shifted, plain) if a.error]
    if bad:
        return _failed(bad[0])

    def whole(start: dt.date, span: tuple[dt.date, dt.date] | None) -> bool:
        end = _next_start(start, unit, cal) - dt.timedelta(days=1)
        return end <= c.as_of and (span is None or (span[0] <= start and end <= span[1]))
    there = plain.keyed()
    problems: list[str] = []
    checked = 0
    for k, v in shifted.keyed().items():
        day = k[at]
        if not isinstance(day, dt.date) or not whole(day, period) or not whole(back := _move(day, n, unit, cal), moved):
            continue
        checked += 1
        w = there.get((*k[:at], back, *k[at + 1:]), {})
        for r in refs:
            if not _same(_zero(v[r]), _zero(w.get(_unshifted(model, r)))):
                problems.append(f"{r}: row {_show(k)} {_value(v[r])}, {_unshifted(model, r)} in {back} {_value(w.get(_unshifted(model, r)))}")
    return Outcome("", checked, tuple(problems), (), 0.0, 0.0)


def _zero(v: Any) -> Any:
    """An empty value and 0 are one value here (a sum of no rows is 0, of empty values empty: properties.py)."""
    return 0 if v is None else v


# -- share -------------------------------------------------------------------------------------------------------------

def _share_of(model: Model, ref: str) -> tuple[str, str] | None:
    """(part, whole) of a reference with a share: `m@A@share(B)` is `m@A@B` over `m@A`, `m@A@share(d)` of a dimension d is `m@A` over
    `m@A@total(d)`. Not over a calculation along the rows of the answer (its value depends on the other rows the answer has)."""
    r = parse_reference(ref, frozenset(model.measures))
    mark = next((m for m in r.mods if is_share(m)), None) if r is not None else None
    if r is None or mark is None or _calcs(model, ref) or not (arg := share_arg(mark)):
        return None
    part = list(r.mods)
    part.remove(mark)
    if (dims := share_dims(arg, model.modifiers)) is not None:
        whole = [*part, f"total({', '.join(dims)})"]
    elif arg in part:
        whole = list(part)
        whole.remove(arg)
    else:
        part, whole = [*part, arg], part
    return "@".join([r.name, *part]), "@".join([r.name, *whole])


def _shares(ask: _Ask, model: Model, request: Request) -> Outcome | None:
    refs = {r: p for r in request["measures"] if (p := _share_of(model, r)) is not None}
    body = {k: v for k, v in request.items() if k not in (*CUT_KEYS, "having")}
    together = ask(body | {"measures": list(refs)})
    apart = ask(body | {"measures": list(dict.fromkeys(x for p in refs.values() for x in p))})
    bad = [a for a in (together, apart) if a.error]
    if bad:
        return _failed(bad[0])
    there = apart.keyed()
    problems = []
    for k, v in together.keyed().items():
        w = there.get(k, {})
        for r, (part, whole) in refs.items():
            a, b = w.get(part), w.get(whole)
            want = None if a is None or b is None or float(b) == 0 else float(a) / float(b)
            if not _same(v[r], want):
                problems.append(f"{r}: row {_show(k)} {_value(v[r])}, {part} {_value(a)} over {whole} {_value(b)} is {_value(want)}")
    return Outcome("", len(together.rows), tuple(problems), (), 0.0, 0.0)


# -- having ------------------------------------------------------------------------------------------------------------

def _having(ask: _Ask, model: Model, request: Request, c: Compiled) -> Outcome | None:
    """The rows of the breakdown with `having` against the request without it, its measures with those of `having`, cut
    in Python. The total and subtotal rows count every row (the request without `having`): their values are compared,
    not which of them are kept; the total of the rows shown (`totals: shown`) is one of other rows with `having` than without. Not on a rank over every level (`all_levels`): it keeps or drops total rows too."""
    having = request["having"]
    if any(_all_levels(model, h) for h in having):
        return None
    body = {k: v for k, v in request.items() if k not in CUT_KEYS}
    cut = ask(body)
    wide = ask({k: v for k, v in body.items() if k != "having"} | {"measures": list(dict.fromkeys([*request["measures"], *having]))})
    bad = [a for a in (cut, wide) if a.error]
    if bad:
        return _failed(bad[0])
    conds = {h: _allowed(h, spec, "having") for h, spec in having.items()}
    problems: list[str] = []
    every = wide.keyed()
    kept = cut.keyed()
    for k, v in every.items():
        passes = all(_passes(a, v[h]) for h, a in conds.items())
        if any(k[len(c.keys):]):            # a total row: as without `having`, when kept
            if request.get("totals") == "shown":
                continue
            if k in kept and not all(_same(kept[k][m], v[m]) for m in kept[k]):
                problems.append(f"total row {_show(k)}: {_show(tuple(kept[k].values()))}, without having {_show(tuple(v[m] for m in kept[k]))}")
            continue
        if passes and k not in kept:
            problems.append(f"row {_show(k)} passes {_show(tuple(v[h] for h in conds))}, not in the answer")
        elif not passes and k in kept:
            problems.append(f"row {_show(k)} is in the answer, its values {_show(tuple(v[h] for h in conds))} do not pass")
        elif passes and not all(_same(kept[k][m], v[m]) for m in kept[k]):
            problems.append(f"row {_show(k)}: {_show(tuple(kept[k].values()))}, without having {_show(tuple(v[m] for m in kept[k]))}")
    return Outcome("", len(cut.rows), tuple(problems), (), 0.0, 0.0)


def _all_levels(model: Model, ref: str) -> bool:
    """Is the reference a rank over the rows of every level (`rank(x, ..., all_levels)`)?"""
    r = parse_reference(ref, frozenset(model.measures))
    x = model.measures.get(r.name) if r is not None else None
    return x is not None and x.agg is None and "all_levels" in (x.expr or "")


def _passes(a: Allowed, v: Any) -> bool:
    """A filter (of `having`, of a dimension) on one value, as its SQL holds it: `in` needs the value among them, `not`
    lets an empty value through, `between` is closed, `gt` and `lt` strict, `starts_with` a text starting with one of
    them, `empty` an empty value or any value. A date compared with a text: the text read as a date."""
    v = _plain(v)

    def same(x: Any) -> Any:
        return dt.date.fromisoformat(x) if isinstance(v, dt.date) and isinstance(x, str) else x
    if a.one_of is not None and (v is None or not any(_equal(v, same(x)) for x in a.one_of)):
        return False
    if a.none_of is not None and v is not None and any(_equal(v, same(x)) for x in a.none_of):
        return False
    if a.between is not None:
        lo, hi = (same(x) for x in a.between)
        if v is None or (lo is not None and v < lo) or (hi is not None and v > hi):
            return False
    if (a.above is not None and (v is None or not v > same(a.above))) or (a.below is not None and (v is None or not v < same(a.below))):
        return False
    if a.prefix is not None and (v is None or not any(str(v).startswith(t) for t in a.prefix)):
        return False
    return a.empty is None or (v is None) == a.empty


def _equal(a: Any, b: Any) -> bool:
    """SQL's `=`: true and 1 are one value in a flag (ClickHouse's comparison is a number)."""
    return bool(a == b)


# -- NoREC -------------------------------------------------------------------------------------------------------------

def _norec_check(model: Model, request: Request, kinds: dict[str, Kind], name: str, w: FilterTree) -> Callable[[_Ask], Outcome | None]:
    return lambda ask: _norec(ask, model, request, kinds, name, w)


def _norec(ask: _Ask, model: Model, request: Request, kinds: dict[str, Kind], name: str, w: FilterTree) -> Outcome | None:
    """A filter, or the `or` and `and` of `filters`, as a flag of each row counted, not a WHERE: the request without it, broken down by its
    dimensions too, with the rows whose keys pass it added up, against the request. For an additive measure each of the
    dimensions is a partition of (`_splits`) and linked to. Not through a bridge (a row is under each of its values, so
    it would be added up once per value that passes), nor a text compared by order (`between`, `gt`, `lt`: the order of
    texts is each database's collation, Python's is by code points)."""
    dims = list(w.dims())
    if any(any(model.many(f, model.dimensions[d]) for f in model.facts.values()) for d in dims):
        return None
    if _texts_by_order(w):
        return None
    measures = [r for r, k in kinds.items() if k == "additive" and all(_splits(model, d, _measure(model, r)) and _linked(model, d, _measure(model, r)) for d in dims)]
    if not measures:
        return None
    body = _body(request) | {"measures": measures}
    by = list(body.get("by") or [])
    without = {**body, "by": [*by, *(d for d in dims if d not in by)]}
    without["filters"] = plain_filters(body["filters"]) if name == JOINED else {k: v for k, v in body["filters"].items() if k != name}
    if not without["filters"]:
        without.pop("filters")
    filtered = ask(body)
    grouped = ask(without)
    bad = [a for a in (filtered, grouped) if a.error]
    if bad:
        return _failed(bad[0])
    assert grouped.compiled is not None
    keys = list(grouped.compiled.keys)
    n = len(by)
    summed: dict[Row, list[dict[str, Any]]] = {}
    for k, v in grouped.keyed().items():
        if _holds(w, dict(zip(keys, k))):
            summed.setdefault((*k[:n], *k[len(keys):]), []).append(v)
    parts: list[Keyed] = [{k: vs[j] for k, vs in summed.items() if j < len(vs)} for j in range(max((len(vs) for vs in summed.values()), default=0))]
    problems = _sums(filtered.keyed(), parts, {r: str(_measure(model, r).agg) for r in measures}, "the rows that pass")
    return Outcome("", len(filtered.rows), tuple(problems), (), 0.0, 0.0)


def _holds(w: FilterTree, values: dict[str, Any]) -> bool:
    """Does the condition hold on a row whose dimensions have these values?"""
    return w.holds(lambda d, a: _passes(a, values[d]))


def _texts_by_order(w: FilterTree) -> bool:
    if w.match is not None:
        a = w.match[1]
        return a.ranged and any(isinstance(v, str) for v in a.values())
    return any(_texts_by_order(p) for p in w.parts)

