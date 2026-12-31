"""Walks over a resolved measure (its tree of instances): what it reads, its guards, nested measures, steps of life and cohorts
(SEMANTICS sections 3 and 5)."""
from __future__ import annotations

import datetime as dt
import itertools
import math
import re
from dataclasses import replace
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from maratus.model import Model

from .calendars import last_day, moved, trunc
from .vocabulary import ANCHOR, EACH, FIXED, GRAINS, LIFE, LIFE_RANGE, STATES, STEP, Inst, day_reached, scan_refs


def met(a: frozenset[str] | None, b: frozenset[str] | None) -> frozenset[str] | None:
    return a if b is None else b if a is None else a & b


def cohort_key(per: Any) -> bool:
    """Whether a key of a nested measure's `per` is a cohort key (cohort_month): its groups are cohorts."""
    return isinstance(per, str) and per.startswith("cohort_") and per[7:] in GRAINS


def cohorts_inside(node) -> bool:
    """Whether the groups of a nested measure are cohorts: a cohort key in its `per`, or in that of the nested measure
    straight in its `of`."""
    return node[0] == "nest" and (any(cohort_key(p) for p in node[1][2].split(", ")) or cohorts_inside(node[3]))


def steps_of(model: Model) -> dict[str, Any]:
    """Steps of life -> days in a step, a period of the calendar, or brackets (first day, last day or None) of the entity's own steps."""
    return {**STEP, **(model.entity.steps if model.entity else {})}


def step_of(spec: Any, date: dt.date, anchor: dt.date) -> int | None:
    """The step a date is in of a life that starts on `anchor` (its day 0): from 0 for steps of n days; by the calendar, how
    many periods start after the anchor's own up to it; for brackets, the first day of the bracket that holds its day of life,
    none when none does."""
    if isinstance(spec, str):
        starts = [trunc(spec, anchor)]
        while starts[-1] < trunc(spec, date):
            starts.append(moved(starts[-1], 1, spec))
        return len(starts) - 1
    day = (date - anchor).days
    if isinstance(spec, int):
        return day // spec
    return next((a for a, b in spec if a <= day and (b is None or day <= b)), None)


def last_of(spec: Any, step: int, anchor: dt.date) -> dt.date:
    """The last day of a step of a life that starts on `anchor` (a bracket open at the end: its first day, as DAY30+)."""
    if isinstance(spec, str):
        return last_day(spec, moved(trunc(spec, anchor), step, spec))
    return anchor + dt.timedelta(days=step * spec + spec - 1 if isinstance(spec, int) else next(a if b is None else b for a, b in spec if a == step))


def merged(a: frozenset[str] | None, b: frozenset[str] | None) -> frozenset[str] | None:
    return a if b is None else b if a is None else a | b


def plain(i: Inst, windows: bool, lifted: bool = False) -> Inst:
    """The instance without @total and @ignore, its ranking instance too; without its window either when `windows` is false (the
    model's small groups are merged: a window makes no rows). `lifted`: the rows are those without `period`, so @ignore(period) stays."""
    trim = (i.trim[0], plain(i.trim[1], windows, lifted)) if i.trim else None
    return Inst(i.measure, i.filters, i.life, trim, i.shift, per=i.per, window=i.window if windows else None, cut=i.cut, anchor=i.anchor, version=i.version, parallel=i.parallel,      # no @total, @ignore
                pool=plain(i.pool, windows, lifted) if i.pool else None, ignore=frozenset({"period"} & set(i.ignore)) if lifted else frozenset())


def unguarded(node):
    """A measure as resolved, without the guards around it (a guarded instance is that instance where it is shown)."""
    while node[0] == "guard":
        node = node[2]
    return node


def projects(node) -> bool:
    """Whether a node (a measure as resolved) holds projected(...): the answer has rows of the cells not lived."""
    if node[0] in ("inst", "nest"):
        return False
    if node[0] == "compare":
        return projects(node[2]) or projects(node[3])
    if node[0] in ("share", "guard"):
        return projects(node[1]) or projects(node[2])
    return bool(re.search(r"(?<![\w.])projected(?:_low|_high)?\(", node[1], re.IGNORECASE)) or any(projects(p) for _, _, p in node[2])


def frozen(node) -> Any:
    """A node as a key of a dictionary: every instance it reads, in its own context (its windows, the rankings its trims share a threshold with)."""
    return tuple(frozen(x) for x in node) if isinstance(node, (tuple, list)) else node


def instances(node) -> list[Inst]:
    """The instances of a node, not those inside a nested measure over a formula (an inner answer of its own)."""
    if node[0] == "inst":
        return [node[1]]
    if node[0] == "nest":
        return []
    if node[0] == "compare":
        return instances(node[2]) + instances(node[3])
    if node[0] in ("share", "guard"):
        return instances(node[1]) + instances(node[2])
    return [i for _, _, p in node[2] for i in instances(p)]


def deep(node) -> list[Inst]:
    """The instances of a node, those inside its nested measures over a formula too: the base measures it is counted on."""
    return instances(node) + [i for n in nests(node) for i in deep(n[3])]


def formula_texts(node) -> str:
    """The texts of the formulas a node (a measure as resolved) reads."""
    if node[0] in ("inst", "nest"):
        return ""
    if node[0] == "compare":
        return formula_texts(node[2]) + " " + formula_texts(node[3])
    if node[0] in ("share", "guard"):
        return formula_texts(node[1]) + " " + formula_texts(node[2])
    return " ".join([node[1], *(formula_texts(p) for _, _, p in node[2])])


def projected_parts(node) -> list:
    """The nodes that projected(...) reads in a node (a measure as resolved), in the formulas it reads too."""
    if node[0] in ("inst", "nest"):
        return []
    if node[0] == "compare":
        return projected_parts(node[2]) + projected_parts(node[3])
    if node[0] in ("share", "guard"):
        return projected_parts(node[1]) + projected_parts(node[2])
    out = []
    for s, _, part in node[2]:
        if re.search(r"(?<![\w.])projected(?:_low|_high)?\(\s*$", node[1][:s], re.IGNORECASE):
            out.append(part)
        out += projected_parts(part)
    return out


def nests(node) -> list:
    """The nested measures over a formula in a node."""
    if node[0] == "nest":
        return [node]
    if node[0] == "inst":
        return []
    if node[0] == "compare":
        return nests(node[2]) + nests(node[3])
    if node[0] in ("share", "guard"):
        return nests(node[1]) + nests(node[2])
    return [n for _, _, p in node[2] for n in nests(p)]


def per_grains(node) -> list[str]:
    """The calendar grains among the keys of `per` of a nested measure."""
    return [p for p in node[1][2].split(", ") if p in GRAINS]


def split_by(grain: str, shift: tuple[int, str]) -> bool:
    """Whether a shift may move the days of one period of the grain into two of them, or two periods into one (SEMANTICS section 5): the groups of a
    nested measure are then the periods of the rows' dates before it."""
    n, unit = shift
    if unit in FIXED:
        return not (grain == "day" or (grain in ("week", "retail_week") and (unit != "day" or n % 7 == 0)))
    if grain in ("day", "week") or grain.startswith("retail_") or unit == "retail_year":
        return True
    size = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}
    return n * size[unit] % size[grain] != 0


def reads_states(m: Model, node) -> bool:
    """Whether a measure under a node is read on the days its rows hold."""
    return any(m.measures[i.measure].on in STATES for i in deep(node))


def own_days(m: Model, node) -> bool:
    """Whether a shifted nested measure per day is counted on the days before the shift, each day then shown in the row it moves to: over a state, or a
    window that ends at each day, where the shift merges days."""
    ctx = node[2]
    return bool(ctx.shift and ctx.window is None and "day" in per_grains(node) and split_by("day", ctx.shift) and (over_dates(node) or reads_states(m, node[3])))


def windowed_nest(node) -> bool:
    """Whether a window over dates of a nested measure over a formula ends on the answer row's last day: one on the measure itself, or in
    its formula (of the nested measures there too) with no calendar grain in a `per` between: there it ends at each group's own period
    (SEMANTICS section 5), in the inner answer's rows. Its groups are then those of each answer row's window (Evaluator.frame)."""
    if node[2].window is not None:
        return True
    return not per_grains(node) and (any(i.window for i in instances(node[3])) or any(windowed_nest(n) for n in nests(node[3])))


def over_dates(node) -> bool:
    """Whether a nested measure over a formula has a window over dates anywhere: on it, in its formula, wherever it ends."""
    return node[2].window is not None or any(i.window for i in instances(node[3])) or any(over_dates(n) for n in nests(node[3]))


def plain_nest(node, windows: bool, lifted: bool = False):
    """A nested measure over a formula without @total, @by, @ignore (and windows over dates, unless `windows`): its inner measures too, which
    they went down to (a trim's ranking among them: median_aov@no_top50@total ranks every customer, its rows rank within
    each key, as plain()); the windows written in its formula are left out as well."""
    ctx = node[2]
    trim = (ctx.trim[0], plain(ctx.trim[1], windows, lifted)) if ctx.trim else None
    ignore = frozenset({"period"} & set(ctx.ignore)) if lifted else frozenset()
    return ("nest", node[1], replace(ctx, whole=None, every=False, ignore=ignore, keep=None, trim=trim, window=ctx.window if windows else None), _plain_node(node[3], windows, lifted))


def _plain_node(node, windows: bool, lifted: bool):
    """A node with every instance in it without @total, @by, @ignore (and a window over dates: plain(); `lifted`: with its @ignore(period))."""
    match node[0]:
        case "inst":
            return ("inst", plain(node[1], windows, lifted))
        case "nest":
            return plain_nest(node, windows, lifted)
        case "compare":
            return ("compare", node[1], _plain_node(node[2], windows, lifted), _plain_node(node[3], windows, lifted))
        case "share" | "guard":
            return (node[0], _plain_node(node[1], windows, lifted), _plain_node(node[2], windows, lifted))
    return ("formula", node[1], [(s, e, _plain_node(p, windows, lifted)) for s, e, p in node[2]])


def longest_life(node) -> int:
    """The day of life the longest life window of a node needs reached (0 without one), inside nested measures too."""
    days = [day_reached(i.life) for i in instances(node) if i.life]
    days += [day_reached(n[2].life) for n in nests(node) if n[2].life]
    return max([0, *days, *(longest_life(n[3]) for n in nests(node))])


def adds(m: Model, ref: str, seen: frozenset[str] = frozenset()) -> bool:
    """Whether a measure's value may come from adding floats (SEMANTICS section 1): a sum, an average, a standard
    deviation, a capped measure, a formula or nested measure over one; not a count of a state's days (a sum of 1s). Such
    a dimension's value is rounded to 6 places."""
    name, *mods = ref.split("@")
    x = m.measures.get(name)
    if x is None or name in seen:
        return False
    if any(k in m.modifiers and m.modifiers[k].kind == "cap" for k in mods):
        return True
    if x.base:
        return x.agg in ("sum", "avg", "stddev") and not (x.agg == "sum" and x.expr == "1" and x.on != "average")
    if x.nested:
        return x.agg == "stddev" or adds(m, str(x.of), seen | {name})
    return any(adds(m, "@".join([n, *ms]), seen | {name}) for _, _, n, ms in scan_refs(str(x.expr), m.measures))


def steady(m: Model, ref: str, v: Any) -> Any:
    """A dimension's value from the measure `ref`: rounded to 6 places when the measure may add floats."""
    return round(v, 6) if v is not None and not isinstance(v, int) and adds(m, ref) else v


def binned(edges: Any, v: Any) -> Any:
    """The lower edge of the bin a value falls in; below the first edge, minus infinity; empty, none. Bins of one width
    (EvenBins): first + width * floor((v - first) / width), every multiple of the width without a first edge. Worked out in decimals, on the digits the
    value is written with; one that lies less than half a millionth (of bins narrower than 1, of the narrowest) below an edge is on it."""
    if not edges or v is None:
        return v
    exact = lambda x: Decimal(repr(x)) if isinstance(x, float) else Decimal(x)
    if isinstance(v, float) and not math.isfinite(v):
        return v if isinstance(edges, tuple) and v < 0 else edges[-1] if isinstance(edges, tuple) else v
    at, half = exact(v), Decimal("0.0000005")
    if isinstance(edges, tuple):
        steps = [exact(b) - exact(a) for a, b in itertools.pairwise(edges)] or [abs(exact(edges[0])) or Decimal(1)]
        return next((b for b in reversed(edges) if at >= exact(b) - half * min(Decimal(1), *steps)), float("-inf"))
    first, width = exact(edges.first or 0), exact(edges.width)
    at += half * min(Decimal(1), width)
    if edges.first is not None and at < first:
        return float("-inf")
    edge = first + width * ((at - first) / width).to_integral_value(ROUND_FLOOR)
    return int(edge) if isinstance(v, int) and edge == int(edge) else float(edge)


def simple(m: Model, ref: str) -> bool:
    """A base measure with filters and a life window only (and an @anchor naming the anchor in use): the direct way of a
    dimension from a measure."""
    name, *mods = ref.split("@")      # a state: read on as_of by an inner answer, as a request without `period` reads it
    in_use = lambda t: (a := ANCHOR.fullmatch(t)) is not None and m.entity is not None and m.entity.anchors.get(a[1]) == m.entity.anchor
    return m.measures[name].agg is not None and m.measures[name].of is None and m.measures[name].on not in STATES and m.measures[name].guard is None and all(
        (t in m.modifiers and m.modifiers[t].kind == "filter") or LIFE.fullmatch(t) or LIFE_RANGE.fullmatch(t) or in_use(t) for t in mods)


def lives_by(m: Model, node, anchor: str | None = None) -> dict[str, int]:
    """Anchor column -> the day of life from it an entity must have reached by as_of to have a value of the node: the
    last one of the longest life window counted from it (0 without one), from the anchor in use and those @anchor names, inside nested
    measures too. None for an entity without an anchor: it has a value on any day."""
    ent = m.entity
    out: dict[str, int] = {}
    if ent.anchor is None:
        return out

    def add(col: str, life: tuple | None) -> None:
        out[col] = max(out.get(col, 0), day_reached(life) if life else 0)
    for i in instances(node):
        a = i.anchor or anchor
        if a and EACH.fullmatch(a):            # a window around each event: an entity of any age has a value
            continue
        add(ent.anchors[a] if a else ent.anchor, i.life)
    for n in nests(node):
        a = n[2].anchor or anchor
        if a and EACH.fullmatch(a):
            continue
        add(ent.anchors[a] if a else ent.anchor, n[2].life)
        for col, d in lives_by(m, n[3], a).items():
            out[col] = max(out.get(col, 0), d)
    return out or {ent.anchor: 0}


class SmallGroups:
    """The small groups of an answer, told in the rows of an inner answer broken down by `per` as well: by their first keys."""

    def __init__(self, small, width: int) -> None:
        self.small, self.width = small, width

    def __contains__(self, key: tuple) -> bool:
        return key[:self.width] in self.small
