"""The invariants of one request: properties every answer must keep, checked without a reference answer, as SQLancer
finds bugs in databases (Rigger and Su, 2020: ternary logic partitioning). Each asks the engine the request and
requests made from it, and compares the answers; a difference is a bug of the engine (or of the database).

- totals = the request without `by`: the totals row is the request asked without `by`, a subtotal row the request
  with `by` cut after its last dimension kept, for every measure but a calculation over the rows of the answer
  (running, rank, ...: they go along the rows, and are empty or 1 there);
- groups = totals: the rows of an additive measure add up to its totals and subtotal rows, where every dimension added
  up is a partition of the measure's rows;
- a filter = its parts: a filter of the request, the rows it leaves out and the rows without a value of its dimension
  (p, NOT p, p IS NULL) add up to the request without the filter, for an additive measure; through a bridge, `in` and
  `not` with `every` (any value in the list, none of them);
- a filter that keeps every row = none: a filter of the request replaced by one that leaves out no row (`not` a value
  no row has; not through a bridge) answers what the request without it does, for every measure: a filter joins the
  table of its dimension, and a join that drops or repeats rows (a key written twice) changes the numbers;
- period = its halves: the request with `period` cut in two adds up to the whole, for an additive measure of events;
- limit = the first rows: a request with `limit` is the first rows of the same request without it (ties of `sort` in
  any order), with the same total rows (but those of `totals: shown`, which count the rows kept);
- alone = together: each measure asked alone has the values it has among the others;
- a comparison = its two columns, a share added = the part over the whole: `m@delta(-1, U)` is
  `m - m@shift(-1, U)` and `m@share(x)` is `m@x / m` in every row, for each measure of the request, whatever `as_of`
  cuts (properties_identities.py);
- and those of properties_more.py: month = sum of its days, a shift = the period before, a share = part over whole,
  having = the rows that hold, NoREC.

An additive measure here is one base measure, a sum, a count, a minimum or a maximum (the parts' values added up, or the
least or the greatest of them, as TLP combines aggregates), with filters, a life window, @before / @after or another
anchor: not trimmed (outliers are ranked in each row), windowed, shifted, under @total, @by or @ignore, guarded, nested,
a funnel's step, a distinct count or another aggregate, whose values over parts of the rows do not give the whole's.
A dimension is a partition of a measure's rows when each row has one value of it: not through a bridge (several values,
by design), not a cohort or a step of life (a row before the anchor has no cohort, a step not lived through is not
shown: the totals count more); a state splits over days only read on days (`read: each_day`), each day under its own
stage and its own value of a dimension of a state; a state read on one day over dimensions only. docs/design/invariants-of-a-request.md.
"""
from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, Literal

from sqlglot import exp

from .allowed import Allowed, _allowed
from .calc_words import _calc
from .errors import QueryError
from .formula import dimensions_of, parse_formula, parse_reference
from .model import STATES, AroundRequest, Measure, Model, ModelError, life_grain
from .model.total_rows import told_apart
from .model.versions import tells_versions
from .properties_ask import Asked, Compile, Keyed, Request, Row, Rows, _Ask, _close, _failed, _num, _plain, _same, _show, _value
from .properties_identities import compared, shares
from .reconcile import Outcome, Reconciliation, chosen
from .request import Compiled, request_paths, with_formulas
from .request_filters import filter_names, joined_filters, plain_filters
from .request_sort import sort_items
from .resolve import Inst, Resolver

COMBINED = ("sum", "count", "min", "max")     # aggregates whose value over parts of the rows gives the whole's (TLP's)
CUT_KEYS = ("sort", "limit", "sort_groups", "candidates", "chart", "others")         # what orders and cuts the rows: kept only by "limit = the first rows"
TOTAL_KEYS = ("totals", "subtotals")


def properties(model: Model, compile_: Compile, rows: Rows, request: Request, only: str | Sequence[str] | None = None) -> Reconciliation:
    """The invariants of one request (module docstring) on the database of `compile_` and `rows`; `only`: the checks
    whose name contains this text (or one of these texts). A request the engine refuses raises its QueryError."""
    from .properties_more import more  # the further properties, written over this module's helpers
    first = compile_(request)
    m = request_paths(model, request)
    m = with_formulas(m, tuple((request.get("formulas") or {}).items()))
    plain = {k: v for k, v in request.items() if k not in CUT_KEYS}
    kinds = {r: _kind(m, r, first) for r in request["measures"]}
    makers = {r for r in request["measures"] if _makes_rows(m, request, r, first)}
    # `having` on a calculation over the rows (next, rank...) keeps other rows when other measures make other rows: the
    # measures alone and together are compared without it then
    kept = plain if not any(_kind(m, h, first) == "calc" for h in plain.get("having") or {}) else {k: v for k, v in plain.items() if k != "having"}
    checks: list[tuple[str, Callable[[_Ask], Outcome | None]]] = [
        ("totals = the request without by", lambda ask: _totals(ask, plain, [r for r in kinds if kinds[r] != "calc"])),
        ("groups = totals", lambda ask: _groups(ask, m, plain, kinds)),
        *((f"filter on {d} = its parts", _filter_check(m, plain, kinds, d)) for d in plain_filters(request.get("filters"))),
        *((f"filter on {d} keeping every row = none", _keeps_check(m, plain, d)) for d in plain_filters(request.get("filters"))),
        ("period = its halves", lambda ask: _halves(ask, m, plain, kinds, first)),
        ("limit = the first rows", lambda ask: _limit(ask, request)),
        ("alone = together", lambda ask: _alone(ask, m, kept, kinds, makers)),
        ("a comparison = its two columns", lambda ask: compared(ask, m, plain, [r for r in kinds if kinds[r] != "calc"])),
        ("a share added = the part over the whole", lambda ask: shares(ask, m, plain, [r for r in kinds if kinds[r] != "calc"])),
        *more(m, request, plain, kinds, first),
    ]
    out = []
    for name, check in checks:
        if not chosen(name, only):
            continue
        ask = _Ask(compile_, rows)
        o = check(ask)
        if o is not None:
            out.append(Outcome(name, o.rows, o.problems, o.notes, ask.seconds, 0.0))
    return Reconciliation(tuple(out), kind="invariants")


# -- what a measure is ---------------------------------------------------------------------------------------------

# calc: a calculation over the rows of the answer; additive: a sum, a count, a minimum or a maximum, whose values over
# parts of its rows give the whole's; plain: another aggregate of one base measure, counted in its own rows only; other:
# anything else (a trim, a window, a shift, a scope, a guard, a formula)
Kind = Literal["calc", "additive", "plain", "other"]


def _kind(model: Model, ref: str, c: Compiled) -> Kind:
    if _calcs(model, ref):
        return "calc"
    base = _base(model, ref, c)
    if base is None:
        return "other"
    x, inst = base
    if inst.trim or inst.shift or inst.whole or inst.ignore or inst.window or inst.keep is not None or (x.on in STATES and inst.life):
        return "other"          # a state in a life window is read on days of each entity's life
    return "additive" if x.agg in COMBINED and x.funnel is None else "plain"


def _calcs(model: Model, ref: str) -> bool:
    """Does the reference go along the rows of the answer: running, first, previous, next, rank, payback, average, complete?"""
    r = parse_reference(ref, frozenset(model.measures))
    x = model.measures.get(r.name) if r else None
    if x is None or x.agg is not None or not x.expr:
        return False
    f = parse_formula(x.expr, frozenset(model.measures))
    return any(_calc(n) for n in f.tree.walk()) or any(_calcs(model, s.name) for s in f.refs)


def _base(model: Model, ref: str, c: Compiled) -> tuple[Measure, Inst] | None:
    """(measure, instance) of a reference that is one base measure in a context, with no guard or share around it."""
    r = Resolver(model, period=c.period)
    try:
        e = r.ref(ref)
    except (QueryError, ModelError):
        return None
    if not isinstance(e, exp.Column) or len(r.insts) != 1:
        return None
    inst = next(iter(r.insts))
    x = model.measures[inst.measure]
    return (x, inst) if x.base and inst.per is None else None


def _makes_rows(model: Model, request: Request, ref: str, c: Compiled) -> bool:
    """Does one of the reference's base measures make rows of the answer: one whose @total, @by and @ignore change nothing in
    this request, and without a window where the model merges small groups (the builder's makes_rows)? The others only give values to the rows the
    others make (the rows of the same measures without them when none makes any)."""
    r = Resolver(model, period=c.period)
    try:
        r.ref(ref)
    except (QueryError, ModelError):
        return False
    by, filters = request.get("by") or [], plain_filters(request.get("filters"))
    joined = json.dumps(joined_filters(request.get("filters")))

    # every measure of the request lifts `period`: the rows are those without it (statement.lifts_period; told by the text)
    lifted = model.min_group is None and all(k in model.dimensions for k in by) and all("ignore(period)" in m for m in request["measures"])

    def makes(i: Inst) -> bool:
        x = model.measures[i.measure]
        anchored = not x.nested and (f := model.facts.get(str(x.fact))) is not None and model.is_anchor_fact(f, i.anchor)
        kept = all("*" not in i.whole and k not in i.whole and (i.keep is None or k in i.keep)
                   and not (anchored and (life_grain(k) or k in model.steps)) for k in by)
        cut = ("period" in request and "period" in i.ignore and not lifted or any(d in i.ignore for d in filters)
               or any(f'"{d}"' in joined for d in i.ignore))     # an `or` or `and` naming an ignored dimension: not sure
        return kept and not cut and not (i.over_dates and model.min_group is not None and request.get("min_group", True))
    return any(makes(i) for i in r.insts)


def _measure(model: Model, ref: str) -> Measure:
    r = parse_reference(ref, frozenset(model.measures))
    assert r is not None
    return model.measures[r.name]


def _linked(model: Model, key: str, x: Measure) -> bool:
    """Can the measure's rows be told apart by the key of `by` (or a filter's dimension)? Without a link the measure is
    empty in every row broken down by it (filtered by it), and the totals have its value (note NO_LINK)."""
    fact = model.facts[str(x.fact)]
    dim = model.dimensions.get(key)
    if dim is not None:
        return model.reachable(fact, dim)
    return fact.entity is not None or not (key.startswith(("cohort_", "stage_", "lifecycle_")) or key in model.steps or key in model.axes)


def _splits(model: Model, key: str, x: Measure) -> bool:
    """Is the key of `by` (or a filter's dimension) a partition of the measure's rows: one value per row?"""
    fact = model.facts[str(x.fact)]
    dim = model.dimensions.get(key)
    if dim is not None:
        return not model.many(fact, dim) and not tells_versions(model, fact, key) and not told_apart(model, fact, key) and not (dim.state and x.on in ("touching", "average"))     # read on days: each day's own value
    if x.on in STATES and x.on not in ("each_day", "duration"):         # a state read on one day: over dimensions only
        return False                # read on days: each day under its own key, a stage's too (16 Dec 2026)
    if key.startswith("cohort_") or key in model.steps:
        return False                            # a row before the anchor has no cohort; a step not lived is not shown
    return not (key.startswith("lifecycle_") and fact.interval)


# -- totals ------------------------------------------------------------------------------------------------------------

def _levels(asked: Asked) -> list[tuple[Row, tuple[int, ...]]]:
    """(key, positions of the `by` keys it keeps) of every total row: those whose flag is false (none in the totals row)."""
    c = asked.compiled
    assert c is not None
    by, flags = list(c.keys), list(c.flags)
    out = []
    for k in asked.keyed():
        on = [f for f, v in zip(flags, k[len(by):]) if v]
        if not on:
            continue
        kept = () if "is_total" in on else tuple(j for j, d in enumerate(by) if f"is_total_{d}" not in on)
        out.append((k, kept))
    return out


def _cut(k: Row, kept: tuple[int, ...]) -> Row:
    """The values of the keys a total row keeps."""
    return tuple(k[j] for j in kept)


def _totals(ask: _Ask, request: Request, measures: list[str]) -> Outcome | None:
    by = request.get("by") or []
    if not by or not measures:
        return None
    body = {k: v for k, v in request.items() if k not in ("having", *TOTAL_KEYS)} | {"measures": measures}
    full = ask({**body, "totals": True, **({"subtotals": request["subtotals"]} if request.get("subtotals") else {})})
    if full.error:
        return _failed(full)
    problems: list[str] = []
    levels = _levels(full)
    have = full.keyed()
    for kept in sorted({n for _, n in levels}):
        keys = [by[j] for j in kept]
        cut = ask({**body, "by": keys})
        if cut.error:
            return _failed(cut)
        want = {k[:len(kept)]: v for k, v in cut.keyed().items()}
        for k, n in levels:
            if n == kept:
                problems += _differ(have[k], want.get(_cut(k, kept), {}), measures, f"{_show(_cut(k, kept)) if kept else 'totals'} by {keys or 'nothing'}")
    return Outcome("", len(levels), tuple(problems), (), 0.0, 0.0)


def _groups(ask: _Ask, model: Model, request: Request, kinds: dict[str, Kind]) -> Outcome | None:
    by = request.get("by") or []
    measures = [r for r, k in kinds.items() if k == "additive" and any(_splits(model, d, _measure(model, r)) for d in by)]
    if not by or not measures:
        return None
    body = {k: v for k, v in request.items() if k not in ("having", "formulas")} | {"measures": measures, "totals": True, "min_group": False}
    full = ask(body)
    if full.error:
        return _failed(full)
    have = full.keyed()
    rows = [(k, v) for k, v in have.items() if not any(k[len(by):])]
    assert full.compiled is not None
    unlinked = {str(n).split(":")[0] for n in full.compiled.notes if getattr(n, "code", "") == "NO_LINK"}  # the engine's word (a window by the event's date)
    problems: list[str] = []
    for k, kept in _levels(full):
        for r in measures:
            x = _measure(model, r)
            if r in unlinked or not all(_linked(model, d, x) for d in by) or not all(_splits(model, d, x) for j, d in enumerate(by) if j not in kept):
                continue
            total = _combine(str(x.agg), [v[r] for g, v in rows if _cut(g, kept) == _cut(k, kept)])
            if not _agree(str(x.agg), total, have[k][r]):
                problems.append(f"{r}: the rows of {_show(_cut(k, kept)) if kept else 'the totals'} give {_value(total)}, the row says {_value(have[k][r])}")
    return Outcome("", len(rows), tuple(problems), (), 0.0, 0.0)


# -- a filter and its parts --------------------------------------------------------------------------------------------

def _filter_check(model: Model, request: Request, kinds: dict[str, Kind], d: str) -> Callable[[_Ask], Outcome | None]:
    return lambda ask: _filter(ask, model, request, kinds, d)


def _filter(ask: _Ask, model: Model, request: Request, kinds: dict[str, Kind], d: str) -> Outcome | None:
    dim = model.dimensions.get(d)
    if dim is None and d not in model.axes:      # a parameter chooses a value, it keeps no rows
        return None
    bridged = dim is not None and any(model.many(f, dim) for f in model.facts.values())     # a key of an axis: one value per row
    parts = _parts(_allowed(d, request["filters"][d]), bridged)
    measures = [r for r, k in kinds.items() if k == "additive" and (bridged or _splits(model, d, _measure(model, r)))]
    if parts is None or not measures:      # a part of a text, or several parts at once: no filter of the request is its negation
        return None
    body = {k: v for k, v in request.items() if k not in ("having", "formulas")} | {"measures": measures, "min_group": False}
    rest = {k: v for k, v in request["filters"].items() if k != d}
    whole = ask({**body, "filters": rest})
    pieces = [ask({**body, "filters": {**rest, d: p}}) for p in parts]
    bad = [a for a in (whole, *pieces) if a.error]
    if bad:
        return _failed(bad[0])
    shown = [m for m in measures if _linked(model, d, _measure(model, m))]
    problems = _sums(whole.keyed(), [p.keyed() for p in pieces], {r: str(_measure(model, r).agg) for r in shown}, " + ".join(json.dumps(p) for p in parts))
    return Outcome("", len(whole.rows), tuple(problems), (), 0.0, 0.0)


def _keeps_check(model: Model, request: Request, d: str) -> Callable[[_Ask], Outcome | None]:
    return lambda ask: _keeps(ask, model, request, d)


def _keeps(ask: _Ask, model: Model, request: Request, d: str) -> Outcome | None:
    """The request with `{"not": [a value no row has]}` on d answers what it does without a filter on d: every row,
    every measure (a trim, a distinct count, a formula too). Not through a bridge (`not` keeps a row with one value
    outside the list there), nor on a closed list of values (another value is refused), nor when a measure has no link
    to d (empty under any filter on it: NO_LINK)."""
    dim = model.dimensions.get(d)
    if dim is None or dim.values or any(model.many(f, dim) for f in model.facts.values()):
        return None
    absent = _absent(dim.value_type == "date", _allowed(d, request["filters"][d]))
    if absent is None:
        return None
    rest = {k: v for k, v in request["filters"].items() if k != d}
    whole = ask({**request, "filters": rest})
    kept = ask({**request, "filters": {**rest, d: {"not": [absent]}}})
    bad = [a for a in (whole, kept) if a.error]
    if bad:
        return _failed(bad[0])
    if _unlinked(kept) - _unlinked(whole):          # a measure the filter's dimension does not reach: empty with it (NO_LINK)
        return Outcome("", len(whole.rows), (), (f"not checked: a measure has no link to {d}",), 0.0, 0.0)
    want, have = whole.keyed(), kept.keyed()
    problems = [f"row {_show(k)} is {'only in the request with the filter' if k not in want else 'not in the request with the filter'}"
                for k in dict.fromkeys([*want, *have]) if (k in want) != (k in have)]
    problems += [f"{m}: row {_show(k)}: with the filter {_value(v[m])}, without it {_value(want[k][m])}"
                 for k, v in have.items() if k in want for m in v if not _same(v[m], want[k][m])]
    return Outcome("", len(whole.rows), tuple(problems), (), 0.0, 0.0)


def _unlinked(a: Asked) -> set[str]:
    return {str(n) for n in (a.compiled.notes if a.compiled else ()) if getattr(n, "code", "") == "NO_LINK"}


NO_TEXT = "~ a value no row has ~"
NO_NUMBER = -987654321
NO_DAY = "1901-02-03"


def _absent(dated: bool, a: Allowed) -> Any:
    """A value of the type the filter's values are that no row has; None when the filter names no value (`empty`)."""
    given = [v for v in (*(a.one_of or ()), *(a.none_of or ()), *(a.between or ()), a.above, a.below, *(w for m in a.texts for w in m.texts)) if v is not None]
    if not given or isinstance(given[0], bool):
        return None
    if dated or isinstance(given[0], (dt.date, dt.datetime)) or (isinstance(given[0], str) and _iso_day(given[0])):
        return NO_DAY
    return NO_TEXT if isinstance(given[0], str) else NO_NUMBER if isinstance(given[0], (int, float, Decimal)) else None


def _iso_day(v: str) -> bool:
    try:
        dt.date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _parts(a: Allowed, bridged: bool) -> list[Any] | None:
    """Filters that keep every row once together, the first of them the filter itself; None when the filter's negation
    cannot be written as a filter (a part of a text, or several parts at once)."""
    given = {k for k, v in (("in", a.one_of), ("not", a.none_of), ("between", a.between), ("gt", a.above), ("lt", a.below),
                            ("a text", a.texts or None), ("empty", a.empty)) if v is not None}
    if bridged:                 # one value of a row in the list, or none of them: each with `every`, the other without
        if given == {"in"}:
            return [a.spec(), {"not": list(a.one_of or ()), "every": not a.every}]
        if given == {"not"}:
            return [a.spec(), {"in": list(a.none_of or ()), "every": not a.every}]
        return None
    if given == {"in"}:
        return [{"in": list(a.one_of or ())}, {"not": list(a.one_of or ()), "empty": False}, {"empty": True}]
    if given == {"not"}:
        return [{"not": list(a.none_of or ())}, {"in": list(a.none_of or ())}]
    if given == {"not", "empty"} and a.empty is False:
        return [{"not": list(a.none_of or ()), "empty": False}, {"in": list(a.none_of or ())}, {"empty": True}]
    if given == {"empty"}:
        return [{"empty": a.empty}, {"empty": not a.empty}]
    if given == {"between"} and a.between is not None:
        lo, hi = a.between
        return [{"between": [lo, hi]}, *([{"lt": lo}] if lo is not None else []), *([{"gt": hi}] if hi is not None else []), {"empty": True}]
    if given == {"gt"}:
        return [{"gt": a.above}, {"between": [None, a.above]}, {"empty": True}]
    if given == {"lt"}:
        return [{"lt": a.below}, {"between": [a.below, None]}, {"empty": True}]
    return None


# -- period cut in two -------------------------------------------------------------------------------------------------

def _halves(ask: _Ask, model: Model, request: Request, kinds: dict[str, Kind], c: Compiled) -> Outcome | None:
    if c.period is None or c.period[0] >= c.period[1] or _reads_period(model, request):
        return None
    by = request.get("by") or []
    # a state read on days: its days add up, by a stage too (each day under its own)
    measures = [r for r, k in kinds.items() if k == "additive" and (_measure(model, r).on in (None, "started", "ended")
                                                                     or (_measure(model, r).on in ("each_day", "duration") and _measure(model, r).agg in ("sum", "count")))]
    if not measures or any(d in model.steps for d in by):     # the steps a cohort lived through follow the period's last day
        return None
    lo, hi = c.period
    mid = lo + (hi - lo) // 2
    body = {k: v for k, v in request.items() if k not in ("having", "formulas")} | {"measures": measures, "min_group": False}
    spans = [[str(lo), str(mid)], [str(mid + dt.timedelta(days=1)), str(hi)]]
    whole = ask({**body, "period": [str(lo), str(hi)]})
    pieces = [ask({**body, "period": s}) for s in spans]
    bad = [a for a in (whole, *pieces) if a.error]
    if bad:
        return _failed(bad[0])
    problems = _sums(whole.keyed(), [p.keyed() for p in pieces], {r: str(_measure(model, r).agg) for r in measures}, " + ".join(map(str, spans)))
    return Outcome("", len(whole.rows), tuple(problems), (), 0.0, 0.0)


def _reads_period(model: Model, request: Request) -> bool:
    """Does the request read a dimension counted in the request's period (or around it), anywhere: its keys, filters,
    measures, their modifiers, formulas and dimensions from measures? Its values change with the period."""
    seen: set[str] = set()

    def dim(d: str) -> bool:
        if d in seen or d not in model.dimensions:
            return False
        seen.add(d)
        x = model.dimensions[d]
        return x.period == "request" or isinstance(x.period, AroundRequest) or (x.measure is not None and ref(x.measure)) or text(x.expr)

    def text(t: str | None) -> bool:
        return any(dim(d) for d in dimensions_of(t))

    def ref(r: str) -> bool:
        if r in seen:
            return False
        seen.add(r)
        p = parse_reference(r, frozenset(model.measures))
        if p is None:
            return False
        x = model.measures[p.name]
        mods = [model.modifiers[t] for t in p.mods if t in model.modifiers]
        return (any(text(t.where) or any(dim(d) for d, _ in t.filters) or (t.measure is not None and ref(t.measure)) for t in mods)
                or text(x.where) or (x.base and text(x.expr)) or (x.of is not None and ref(x.of))
                or (x.agg is None and x.expr is not None and any(ref(_text(s.name, s.mods)) for s in parse_formula(x.expr, frozenset(model.measures)).refs)))

    keys = [*(request.get("by") or []), *filter_names(request.get("filters"))]
    return any(dim(d) for d in keys) or any(ref(r) for r in request["measures"])


def _text(name: str, mods: tuple[str, ...]) -> str:
    return "@".join([name, *mods])



# -- limit -------------------------------------------------------------------------------------------------------------

def _limit(ask: _Ask, request: Request) -> Outcome | None:
    if request.get("limit") is None or request.get("candidates") is not None or request.get("others"):     # candidates: the first rows among those counted
        return None
    cut = ask(request)
    whole = ask({k: v for k, v in request.items() if k != "limit"})
    bad = [a for a in (cut, whole) if a.error]
    if bad:
        return _failed(bad[0])
    assert cut.compiled is not None
    c = cut.compiled
    n, f = len(c.keys), len(c.flags)
    sort = request.get("sort")
    cols = [c.columns.index(item[0]) for item in sort_items(sort)] if sort else []
    part = [r for r in cut.rows if not any(r[len(r) - f:])]
    first = [r for r in whole.rows if not any(r[len(r) - f:])][:len(part)]
    problems = []
    if len(part) != min(int(request["limit"]), len([r for r in whole.rows if not any(r[len(r) - f:])])):
        problems.append(f"{len(part)} rows of the breakdown, the limit is {request['limit']} and the request without it has {len(first)} or more")

    def order(r: Row) -> tuple[Any, ...]:
        return tuple(_plain(r[j]) for j in cols or range(n))
    if len(part) != len(first) or not all(all(map(_same, a, b)) if cols else a == b for a, b in zip(map(order, part), map(order, first))):
        problems.append(f"the rows are not the first ones of the request without the limit: {[order(r) for r in part][:5]} against {[order(r) for r in first][:5]}")
    every = whole.keyed()
    for k, v in cut.keyed().items():
        if request.get("totals") == "shown" and any(k[len(k) - f:]):       # the total of the rows shown is another one, by its meaning
            continue
        w = every.get(k)
        if w is None:
            problems.append(f"row {_show(k)} is not in the request without the limit")
        elif not all(_same(v[m], w[m]) for m in v):
            problems.append(f"row {_show(k)}: {_show(tuple(v.values()))}, without the limit {_show(tuple(w.values()))}")
    return Outcome("", len(cut.rows), tuple(problems), (), 0.0, 0.0)


# -- alone and together ------------------------------------------------------------------------------------------------

def _alone(ask: _Ask, model: Model, request: Request, kinds: dict[str, Kind], makers: set[str]) -> Outcome | None:
    measures = list(request["measures"])
    if len(measures) < 2:
        return None
    together = ask(request)
    if together.error:
        return _failed(together)
    every = together.keyed()
    problems: list[str] = []
    notes: list[str] = []
    for r in measures:
        alone = ask({**request, "measures": [r]})
        if alone.error:     # refused alone: its rows are its own (no other measure makes them), by a key it is not built for
            (notes if alone.refused else problems).append(f"{r}: {'not checked, ' if alone.refused else ''}{alone.error}")
            continue
        own = alone.keyed()
        if kinds[r] == "calc" and set(own) != set(every):
            continue            # running, rank, previous...: other rows next to its own change what it reads
        for k, v in own.items():
            if k not in every:
                # not when its rows alone are those of its measures without a window or a scope, or it is empty there (a
                # measure with no link to a key of `by` has no rows: the answer's are those of the other measures it reads)
                if (r in makers or not makers) and v[r] not in (None, 0):
                    problems.append(f"{r}: row {_show(k)} alone ({_value(v[r])}), not among the others")
            elif not _same(v[r], every[k][r]):
                problems.append(f"{r}: row {_show(k)}: alone {_value(v[r])}, among the others {_value(every[k][r])}")
        if kinds[r] in ("plain", "additive") and _measure(model, r).on not in STATES:     # a row only the others make: nothing of it there
            problems += [f"{r}: row {_show(k)} among the others has {_value(every[k][r])}, it has no row alone" for k in every
                         if k not in own and every[k][r] not in (None, 0)]
    return Outcome("", len(together.rows), tuple(problems), tuple(notes), 0.0, 0.0)


# -- helpers -----------------------------------------------------------------------------------------------------------

def _sums(whole: Keyed, parts: list[Keyed], aggs: dict[str, str], what: str) -> list[str]:
    """Problems where the parts' rows combined (added up; the least, the greatest) differ from the whole's."""
    problems = []
    for k in dict.fromkeys([*whole, *(k for p in parts for k in p)]):
        for m, agg in aggs.items():
            total = _combine(agg, [p.get(k, {}).get(m) for p in parts])
            w = whole.get(k, {}).get(m)
            if not _agree(agg, total, w):
                problems.append(f"{m}: row {_show(k)}: {what} give {_value(total)}, the whole is {_value(w)}")
    return problems


def _combine(agg: str, values: list[Any]) -> Any:
    """The value over all the rows from the values over parts of them: a sum (an empty value or a missing row is 0), the
    least or the greatest value (empty when every part is)."""
    if agg in ("min", "max"):
        found = [v for v in values if v is not None]
        return (min(found) if agg == "min" else max(found)) if found else None
    return sum(_num(v) for v in values)


def _agree(agg: str, a: Any, b: Any) -> bool:
    """A sum or a count of no rows is 0 or empty (a sum of empty values is empty): the same here."""
    return _same(a, b) if agg in ("min", "max") else _close(_num(a), _num(b))


def _differ(have: dict[str, Any], want: dict[str, Any], measures: list[str], where: str) -> list[str]:
    return [f"{m}: {where}: the total row {_value(have.get(m))}, asked so {_value(want.get(m))}" for m in measures if not _same(have.get(m), want.get(m))]
