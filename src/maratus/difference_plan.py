"""The two requests of a difference compared (difference.py, docs/design/difference.md): their differences, the plan whose steps take
each difference from one side or the other, and the steps made from it, the measure's differences joined into one when
they cannot be taken one at a time."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeVar, assert_never

from .allowed import _allowed
from .compiler import parse
from .define import with_defined
from .difference_pair import Condition, Difference, condition, paired
from .errors import Conflict, QueryError
from .filter_tree import FilterTree, conjuncts, parse_filter_tree
from .formula import parse_reference
from .model import Model, anchor_of, compare_of, cut_words, each_of, is_share, life_window, period_shift, time_shift, time_window
from .notes import Note
from .request import REQUEST_KEYS, Query, request_paths, values_only, with_formulas
from .request_filters import JOINS, joined_filters, plain_filters
from .request_formulas import unused_note

T = TypeVar("T")

MAX_DIFFERENCES = 6                      # 64 steps in one statement; more are refused with the list (docs/design/difference.md)
SAME = ("entity", "by", "totals", "subtotals", "fill", "min_group")       # the rows: equal in both requests
REFUSED = ("sort", "limit", "sort_groups", "candidates", "chart", "others")                       # they choose or order rows by values that change from step to step
OWN = ("measures", "filters", "formulas", "define", "intervals")     # taken apart here (`intervals`: the difference's, difference_noise.py)
KEYED = tuple(k for k in REQUEST_KEYS if k not in (*SAME, *REFUSED, *OWN))    # period, as_of, ...: one difference each
COUNTS = ("count", "count_distinct")
DATED = ("period", "cohort")             # read as dates: a relative one is counted back from its own request's as_of       # 0 over no rows (SEMANTICS section 5)
_ABSENT = object()                       # a key the request does not give


@dataclass(frozen=True, slots=True)
class Plan:
    """What both requests share, and their differences: a step is the plan with each difference from one side."""
    base: dict[str, Any]                      # the start's keys that are not taken apart and do not differ
    name: str | None                          # the measure's name when it is the same on both sides
    mods: tuple[str, ...]                     # its modifiers on both sides
    tail: tuple[str, ...]                     # a share or a comparison that ends both references
    conditions: tuple[Condition, ...]         # on both sides
    params: dict[str, Any]                    # parameters chosen the same way on both sides
    formulas: dict[str, str]
    differences: tuple[Difference, ...]
    define: dict[str, Any] = field(default_factory=dict)     # the definitions of both requests (define.py), as they wrote them
    terms: tuple[str, ...] = ()               # formulas of the request each step computes too, with the measure's modifiers (a split)
    intervals: float | None = None            # the level of the difference's intervals (difference_noise.py); None: none asked
    replicates: int | None = None             # ... by the Poisson bootstrap with this many replicates (difference_boot.py); None: the delta method

    def body(self, on: int) -> dict[str, Any]:
        """The step whose differences in the bits of `on` are taken from the end, the others from the start."""
        body = dict(self.base)
        name, mods, conds, params = self.name, list(self.mods), list(self.conditions), dict(self.params)
        for j, d in enumerate(self.differences):
            side = d.end if on >> j & 1 else d.start
            match d.kind:
                case "measure":
                    name = side
                case "modifier":
                    mods += [side] if side is not None else []
                case "condition":
                    conds += [side] if side is not None else []
                case "pair":
                    conds += side[0]
                    mods += [side[1]] if side[1] is not None else []
                case "key":
                    if d.name.startswith("filters."):
                        params.update({} if side is _ABSENT else {d.name[8:]: side})
                    elif side is not _ABSENT:
                        body[d.name] = side
                case _:
                    assert_never(d.kind)
        filters = {**{c.filter[0]: c.filter[1] for c in conds if c.filter is not None}, **params}
        joined = [c.joined for c in conds if c.filter is None]
        filters |= {} if not joined else joined[0] if len(joined) == 1 and set(joined[0]) <= set(JOINS) else {"and": joined}
        measures = ["@".join([str(name), *mods, *self.tail]), *("@".join([t, *mods]) for t in self.terms)]
        return {**body, "measures": measures, **({"filters": filters} if filters else {}),
                **({"formulas": self.formulas} if self.formulas else {}), **({"define": self.define} if self.define else {})}

    def joined(self) -> Plan:
        """The plan with the measure's differences (its name, its modifiers) as one: steps that take them one at a time
        cannot all be computed."""
        start, end = (self._reference(on) for on in (0, (1 << len(self.differences)) - 1))
        rest = tuple(x for d in self.differences if d.kind not in ("measure", "modifier") for x in _unpaired(d))
        whole = Difference("measure", f"measure: {start} -> {end}", start, end)
        return replace(self, name=None, mods=(), tail=(), differences=(whole, *rest))

    def _reference(self, on: int) -> str:
        return str(self.body(on)["measures"][0])


def prepare(model: Model, start: Any, end: Any) -> tuple[Plan, list[Note], tuple[str, str]]:
    """The two requests compared: the plan of the steps, the notes so far, the start's and the end's measure as written."""
    a, b = _sides(start, end)
    qa, qb = _parsed(model, a, "start"), _parsed(model, b, "end")
    _rows_alike(model, a, b, qa, qb)
    formulas, define = _formulas(qa, qb), _defined(a, b)
    plan, notes = _plan(model, a, b, qa, qb, formulas)
    notes += _unused(qa, qb)
    plan = replace(plan, define=define, intervals=_level(qa, qb), replicates=qa.bootstrap or qb.bootstrap)
    if len(plan.differences) > MAX_DIFFERENCES:
        raise QueryError(f"difference: {len(plan.differences)} differences, at most {MAX_DIFFERENCES} ({2 ** MAX_DIFFERENCES} steps): "
                         + "; ".join(d.label for d in plan.differences) + ". Decomposition through a request in between, a few differences at a time")
    return plan, notes, (qa.measures[0], qb.measures[0])


def _unused(qa: Query, qb: Query) -> list[Note]:
    """UNUSED_NAME of the two requests together: a name that neither names."""
    named = {x for q in (qa, qb) for x in [*(f"formulas.{n}" for n, _ in q.formulas), *(f"define.{d.name}" for d in q.define)] if x not in q.unused}
    unused = tuple(x for x in dict.fromkeys((*qa.unused, *qb.unused)) if x not in named)
    return [unused_note(unused, [f"define.{d.name}" for q in (qa, qb) for d in q.define if d.period is not None])] if unused else []


def computed(model: Model, plan: Plan, notes: list[Note], ons: Callable[[int], Sequence[int]], step: Callable[[Query], T]) -> tuple[Plan, list[tuple[Query, T]]]:
    """The steps `ons(k)` (sets of the k differences, as bits) of the plan, each parsed and made by `step`; when one cannot
    be, the measure's differences joined into one (a note says why) and the steps of that plan."""
    try:
        return plan, _steps(model, plan, ons(len(plan.differences)), step)
    except _StepError as e:
        if len([x for x in plan.differences if x.kind in ("measure", "modifier", "pair")]) < 2:
            raise e.error from e.cause
        joined = plan.joined()
        whole = joined.differences[0]
        pairs = [f"({d.label})" for d in plan.differences if d.kind == "pair"]       # their modifiers now in the whole: not pairs any more
        notes[:] = [n for n in notes if not (n.code == "DIFFERENCE_PAIRED" and any(p in n for p in pairs))]
        notes.append(Note("DIFFERENCE_JOINED", f"difference: the measure's differences are one part, {whole.start} -> {whole.end}: a step taking them "
                                           f"one at a time cannot be computed ({e.cause})"))
        try:
            return joined, _steps(model, joined, ons(len(joined.differences)), step)
        except _StepError as again:
            raise again.error from again.cause


def _unpaired(d: Difference) -> tuple[Difference, ...]:
    """A difference, a pair without its modifier (in the measure's whole difference): its conditions, each one difference."""
    if d.kind != "pair":
        return (d,)
    removed = bool(d.start[0])
    return tuple(Difference("condition", f"filters: {c.text} {'removed' if removed else 'added'}", *((c, None) if removed else (None, c)))
                 for c in (d.start[0] or d.end[0]))


class _StepError(Exception):
    def __init__(self, error: QueryError, cause: QueryError):
        super().__init__(str(error))
        self.error, self.cause = error, cause


def _sides(start: Any, end: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The two requests: given, or the two measures of one request."""
    if not isinstance(start, dict) or not (end is None or isinstance(end, dict)):
        raise QueryError("difference: expected two requests (mappings), or one request with two measures")
    if end is not None:
        return start, end
    ms = start.get("measures")
    if not isinstance(ms, list) or len(ms) != 2:
        raise QueryError("difference: one request differences its two measures (\"measures\": [from, to]); else give the end request")
    return {**start, "measures": [ms[0]]}, {**start, "measures": [ms[1]]}


def _parsed(model: Model, body: dict[str, Any], side: str) -> Query:
    if given := [k for k in REFUSED if k in body]:
        raise Conflict(f"difference: the {side} request takes no {', '.join(given)}: a difference is computed for every row of the breakdown, "
                       f"and these choose or order the rows by values that change from step to step")
    try:
        q = parse(model, body)
    except QueryError as e:
        raise type(e)(f"difference, the {side} request: {e}") from e
    if len(q.measures) != 1:
        raise QueryError(f"difference: the {side} request names one measure, the number it gives")
    return q


def _level(qa: Query, qb: Query) -> float | None:
    """The level of the difference's intervals: `intervals` of either request (the same in both when both give it, with the
    same replicates)."""
    if qa.log_scale or qb.log_scale:
        raise Conflict("difference: intervals: `scale: log` is for a measure that cannot be negative; a difference's parts are differences: give a level")
    if qa.intervals is not None and qb.intervals is not None and (qa.intervals, qa.bootstrap) != (qb.intervals, qb.bootstrap):
        said = [f"{q.intervals}" + (f" by {q.bootstrap} replicates" if q.bootstrap else "") for q in (qa, qb)]
        raise Conflict(f"difference: the two requests ask for intervals of two levels ({said[0]} and {said[1]}); the difference's intervals "
                       f"have one: give it in one request, or the same in both")
    return qa.intervals if qa.intervals is not None else qb.intervals


def _rows_alike(model: Model, a: dict[str, Any], b: dict[str, Any], qa: Query, qb: Query) -> None:
    """The rows of both requests are the same breakdown; small groups are not merged."""
    for key in SAME:
        if getattr(qa, key) != getattr(qb, key):
            raise Conflict(f"difference: the two requests differ in `{key}` ({a.get(key)!r} and {b.get(key)!r}); a difference splits the difference "
                           f"of each row of one breakdown, so `{key}` is the same in both")
    if "shown" in (a.get("totals"), b.get("totals")):
        raise Conflict('difference: `"totals": "shown"` counts the rows `having` keeps, which change from step to step; give "totals": true')
    if model.min_group and qa.min_group and qa.by:
        raise Conflict("difference: the model merges the small groups of a breakdown (min_group), and which groups are merged changes from step "
                       "to step; give \"min_group\": false in both requests")


def _formulas(qa: Query, qb: Query) -> dict[str, str]:
    out = dict(qa.formulas)
    for name, text in qb.formulas:
        if out.get(name, text) != text:
            raise Conflict(f"difference: the formula {name} of the requests has two texts ({out[name]!r} and {text!r}); give one of them another name")
        out[name] = text
    return out


def _defined(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """The definitions of both requests (`define`), as they wrote them: one name defined two ways is refused."""
    out = dict(a.get("define") or {})
    for name, spec in (b.get("define") or {}).items():
        if out.get(name, spec) != spec:
            raise Conflict(f"difference: the definition {name} of the requests differs ({out[name]!r} and {spec!r}); give one of them another name")
        out[name] = spec
    return out


def _plan(model: Model, a: dict[str, Any], b: dict[str, Any], qa: Query, qb: Query, formulas: dict[str, str]) -> tuple[Plan, list[Note]]:
    """The two requests compared: what they share, and their differences, in the order measure, conditions, keys."""
    m = with_formulas(with_defined(model, (*qa.define, *(d for d in qb.define if d.name not in {x.name for x in qa.define}))), tuple(formulas.items()))
    _kinds(m, qa.measures[0], qb.measures[0])
    notes: list[Note] = []
    name, mods, tail, measure = _measure(m, qa.measures[0], qb.measures[0], notes)
    fa, fb = _mapping(a.get("filters")), _mapping(b.get("filters"))
    paths = request_paths(m, {"measures": [], "filters": {**plain_filters(fa), **plain_filters(fb), "and": [joined_filters(fa), joined_filters(fb)]}})
    ca, cb = _conditions(paths, a), _conditions(paths, b)
    common, conds = _differ(ca, cb)
    pa, pb = dict(qa.params), dict(qb.params)
    params = {p: v for p, v in pa.items() if p in pb and pb[p] == v}
    keys = [Difference("key", f"filters.{p}: {_shown(pa.get(p, _ABSENT))} -> {_shown(pb.get(p, _ABSENT))}", pa.get(p, _ABSENT),
                       pb.get(p, _ABSENT), f"filters.{p}") for p in dict.fromkeys([*pa, *pb]) if p not in params]
    base = {k: v for k, v in a.items() if k not in OWN}
    base.update({k: v for k in DATED if (v := _given(qa, a, k)) is not _ABSENT})
    for key in KEYED:
        if key == "having":
            same = dict(qa.having) == dict(qb.having)
        else:
            same = getattr(qa, key, a.get(key, _ABSENT)) == getattr(qb, key, b.get(key, _ABSENT))
        if not same:
            ra, rb = _given(qa, a, key), _given(qb, b, key)
            label = _having_label(qa, qb) if key == "having" else f"{key}: {_shown(ra)} -> {_shown(rb)}"
            keys.append(Difference("key", label, ra, rb, key))
            base.pop(key, None)
    plan = Plan(base, name, mods, tail, common, params, formulas, (*measure, *conds, *keys))
    return paired(m, plan, notes, [str(x) for x in a.get("by") or []]), notes


def _given(q: Query, body: dict[str, Any], key: str) -> Any:
    """A key as a step takes it: as the request gives it, a period counted back from as_of ("last 1 month") as its
    dates, so that a step with the other request's as_of keeps them."""
    if key in DATED:
        span = getattr(q, key)
        return _ABSENT if span is None else [span[0].isoformat(), span[1].isoformat()]
    return body.get(key, _ABSENT)


def _kinds(model: Model, ra: str, rb: str) -> None:
    """Refuse a count against a value (a sum, an average of an expression): two quantities, not two definitions of one."""
    names = frozenset(model.measures)
    ka, kb = (_kind(model, r.name) if (r := parse_reference(x, names)) else None for x in (ra, rb))
    if ka and kb and ka != kb:
        count, value = (ra, rb) if ka == "count" else (rb, ra)
        raise Conflict(f"difference: {count} is a count and {value} a value of an expression: two quantities, not two definitions of one "
                       f"number; a difference splits the difference of one quantity counted two ways")


def _kind(model: Model, name: str, depth: int = 0) -> Literal["count", "value"] | None:
    """What a measure counts: rows or values ("count"), or the values of an expression ("value"); None for a formula."""
    x = model.measures[name]
    if x.funnel:
        return "count"
    if x.nested:
        if x.agg in COUNTS:
            return "count"
        of = parse_reference(str(x.of), frozenset(model.measures))
        return _kind(model, of.name, depth + 1) if of is not None and depth < 8 else None
    if x.base:
        return "count" if x.agg in COUNTS else "value"
    return None


def _measure(model: Model, ra: str, rb: str, notes: list[Note]) -> tuple[str | None, tuple[str, ...], tuple[str, ...], list[Difference]]:
    """The measure's name and modifiers shared, its tail (a share, a comparison), and its differences."""
    names = frozenset(model.measures)
    fa, fb = parse_reference(ra, names), parse_reference(rb, names)
    if fa is None or fb is None:
        return None, (), (), ([Difference("measure", f"measure: {ra} -> {rb}", ra, rb)] if ra != rb else [])
    ma, mb = list(fa.mods), list(fb.mods)
    ta, tb = _tail(ma), _tail(mb)
    if ta != tb:
        notes.append(Note("DIFFERENCE_JOINED", f"difference: the measure's differences are one part, {ra} -> {rb}: its share or comparison "
                                           f"(@share, @delta, @relative_change) differs, so the steps in between have none to take"))
        return None, (), (), [Difference("measure", f"measure: {ra} -> {rb}", ra, rb)]
    ma, mb = _without(ma, ta), _without(mb, tb)
    out = []
    if fa.name != fb.name:
        out.append(Difference("measure", f"measure: {fa.name} -> {fb.name} ({_described(model, fa.name, fb.name)})", fa.name, fb.name))
    common = tuple(x for x in ma if x in mb)
    gone, came = [x for x in ma if x not in mb], [x for x in mb if x not in ma]
    for x in gone:
        slot = _slot(model, x)
        pair = next((y for y in came if slot is not None and _slot(model, y) == slot), None)
        if pair is not None:
            came.remove(pair)
            out.append(Difference("modifier", f"measure: @{x} -> @{pair}", x, pair))
        else:
            out.append(Difference("modifier", f"measure: @{x} removed", x, None))
    out += [Difference("modifier", f"measure: @{y} added", None, y) for y in came]
    return (fa.name if fa.name == fb.name else None), common, tuple(ta), out


def _tail(mods: list[str]) -> list[str]:
    """The share or the comparison of a reference (`@share(paid)`, `@relative_change(-1, month)`), wherever it stands."""
    return [m for m in mods if is_share(m) or compare_of(m)]


def _without(mods: list[str], tail: list[str]) -> list[str]:
    """The modifiers without the tail's occurrences."""
    rest = list(mods)
    for x in tail:
        if x in rest:
            rest.remove(x)
    return rest


def _slot(model: Model, mod: str) -> str | None:
    """Modifiers of one slot cannot stand together in a reference (two life windows): one replacing the other is one
    difference. None: it goes with any other (a filter, @total, @ignore, @by)."""
    try:
        if life_window(mod):
            return "life"
        cut = cut_words(mod)
    except ValueError:
        return None
    if cut is not None:
        return cut.side
    if anchor_of(mod) is not None or each_of(mod) is not None:
        return "anchor"
    if time_window(mod):
        return "window"
    if time_shift(mod) or period_shift(mod) is not None:
        return "shift"
    x = model.modifiers.get(mod)
    return "trim" if x is not None and x.kind in ("trim", "cap") else None


def _described(model: Model, a: str, b: str) -> str:
    """Two measures in words, and, for a sum per a dimension of the other measure, the rows it leaves out."""
    text = f"{_words(model, a)} -> {_words(model, b)}"
    for nested, plain in ((a, b), (b, a)):
        x = model.measures[nested]
        if x.nested and x.agg in ("sum", "count") and x.of == plain and not x.also and model.measures[plain].base:
            text += f": rows with no {x.per} are left out of {nested}"
    return text


def _words(model: Model, name: str) -> str:
    x = model.measures[name]
    if x.funnel:
        return f"step {x.funnel[1]} of the funnel {x.funnel[0]}"
    if x.nested:
        return f"{x.over} per {', '.join(x.pers)} of {x.of}"
    if x.base:
        what = f"{x.agg} of {x.expr}" if x.expr else f"{x.agg} of rows"
        return f"{what} of {x.fact}" + (f" where {x.where}" if x.where else "")
    return str(x.expr)


def _conditions(model: Model, body: dict[str, Any]) -> list[Condition]:
    """The conditions a request puts on its rows: each filter of one dimension, each part of the top AND of its `or` and `and`."""
    out = []
    for d, vs in plain_filters(body.get("filters")).items():
        if d in model.parameters:
            continue
        dim = model.dimensions.get(d)                       # None: a key of an axis (whole numbers), which filters take now
        allowed = _allowed(d, vs, dates=dim is not None and dim.value_type == "date")
        out.append(condition(FilterTree(match=(d, allowed)), (d, vs)))
    if joined := joined_filters(body.get("filters")):
        out += [condition(w, None) for w in conjuncts(parse_filter_tree(model, joined))]
    return out


def _differ(ca: list[Condition], cb: list[Condition]) -> tuple[tuple[Condition, ...], list[Difference]]:
    """Conditions on both sides, and the differences: one per condition on one side only, one per dimension whose only
    condition on each side changes (`country in (DE)` -> `country in (DE, FR)`)."""
    ka, kb = {c.key for c in ca}, {c.key for c in cb}
    common = tuple(c for c in ca if c.key in kb)
    gone, came = [c for c in ca if c.key not in kb], [c for c in cb if c.key not in ka]

    def leaves(cs: list[Condition], dims: tuple[str, ...]) -> list[Condition]:
        return [c for c in cs if c.leaf and c.dims == dims]
    out = []
    for c in gone:
        pair = leaves(came, c.dims) if c.leaf and len(leaves(gone, c.dims)) == 1 else []
        if len(pair) == 1:
            came.remove(pair[0])
            out.append(Difference("condition", f"filters: {c.text} -> {pair[0].text}", c, pair[0]))
        else:
            out.append(Difference("condition", f"filters: {c.text} removed", c, None))
    out += [Difference("condition", f"filters: {c.text} added", None, c) for c in came]
    return common, out


def _mapping(x: Any) -> dict[str, Any]:
    return dict(x) if isinstance(x, dict) else {}


def _steps(model: Model, plan: Plan, ons: Sequence[int], step: Callable[[Query], T]) -> list[tuple[Query, T]]:
    """The steps `ons` parsed and made, in that order."""
    out = []
    for on in ons:
        body = plan.body(on)
        try:
            q = replace(values_only(parse(model, body)), unused=())      # a step computes one side: the sides' own note is made once
            out.append((q, step(q)))
        except QueryError as e:
            took = [d.label for j, d in enumerate(plan.differences) if on >> j & 1]
            error = Conflict(f"difference: the step from the start request with {'; '.join(took) or 'no difference'} cannot be computed: {e}")
            raise _StepError(error, e) from e
    return out


def _having_words(q: Query) -> str:
    return " and ".join(FilterTree(match=(m, allowed)).text() for m, allowed in q.having)


def _having_label(a: Query, b: Query) -> str:
    """A HAVING difference in words: the condition removed, added, or replaced."""
    ta, tb = _having_words(a), _having_words(b)
    if not ta:
        return f"having: {tb} added"
    if not tb:
        return f"having: {ta} removed"
    return f"having: {ta} -> {tb}"


def _shown(v: Any) -> str:
    if v is _ABSENT:
        return "none"
    if isinstance(v, (list, tuple)):
        return " to ".join(map(str, v)) if len(v) == 2 else ", ".join(map(str, v))
    return str(v)
