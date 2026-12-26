"""Which dimensions explain a change: a bounded search over the model's dimensions, each candidate's change split into
mix and rate (change.py) in one statement of its own, ranked by how much of the change its mix and its most different
group explain (docs/design/change.md). A candidate is a dimension or a pair of them (a group of two dimensions)."""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from .change import Outcome, Shape, Split, split_request, split_rows
from .change_math import lift_of
from .errors import QueryError
from .fdr import Family, correct, p_value
from .model import Model
from .notes import Note
from .request import HIGH, LOW

MAX_DIMENSIONS, MAX_GROUPS, MIN_SHARE = 20, 50, 0.1     # the default bounds
DIMENSION, GROUPS, TOP, TOP_LIFT, EXPLAINED, TOP_Q = "dimension", "groups", "top", "top_lift", "explained", "top_q"
ZERO = Fraction(0)
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MODIFIER = re.compile(r"@[^\s+*/(),-]*(\([^)]*\))?")     # @D30, @anchor(first_purchase): what follows a measure's name
Candidate = str | tuple[str, str]                         # a dimension, or a pair of them (a group of two dimensions)


def label(c: Candidate) -> str:
    """A candidate in words: its name, or the pair's names joined (channel, country)."""
    return ", ".join(c) if isinstance(c, tuple) else c


def shown(key: Any) -> str:
    """A group's key as text: a pair's values joined, the empty value as (empty)."""
    if isinstance(key, tuple):
        return ", ".join(shown(k) for k in key)
    return "(empty)" if key is None else str(key)


@dataclass(frozen=True, slots=True)
class Driver:
    """One candidate's score: its parts summed over its groups, its most different group and how much it explains, and
    its split (for the tree)."""
    dimension: Candidate
    groups: int
    parts: tuple[Fraction, ...]                # volume (of a sum), mix, rate
    top: Any
    lift: Fraction
    toward: Fraction                           # the mix and the lift taken the way the change went
    explained: Fraction | None                 # toward / |change|, at most 1; None when the measure did not change
    outcome: Outcome
    plain: Fraction | None = None              # explained by the values alone, beyond the noise or not (with the noise checked)
    halves: tuple[float, ...] | None = None    # with the noise: the half-widths of the parts (the totals row's) and of the top lift (nan: none)
    top_q: float | None = None                 # with the noise: the top group's lift as a q-value of the whole search (BH adjusted p-value)
    regress: bool = False                      # the top group was the furthest against the change at the start (regression to the mean)


@dataclass(frozen=True, slots=True)
class Scan:
    """What a search found: the candidates ranked, named or left out, its statements and notes, the whole's split."""
    ranked: tuple[Driver, ...]
    own: tuple[str, ...]                       # the ranked candidates made of the measure's own parts (DRIVERS_OWN)
    dead: frozenset[str]                       # left out for no link or a refusal (a filter gives them no link either)
    unsearched: tuple[str, ...]                # past the budget of statements
    statements: tuple[str, ...]
    notes: tuple[Note, ...]
    whole: tuple[Split, Outcome] | None        # the first candidate split: the whole's numbers
    factors: int

    @property
    def change(self) -> Fraction | None:
        return None if self.whole is None else self.whole[1].change


@dataclass(frozen=True, slots=True)
class Search:
    """The answer of a search: its columns, rows, notes and statements."""
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    notes: tuple[Note, ...]
    sql: str


def checked(model: Model, body: Any) -> Any:
    """The request of a search with the noise checked by default (95 %) where the model has an entity, unless it says
    `intervals` itself (`false`: not checked)."""
    if isinstance(body, dict) and "intervals" not in body and model.entity is not None:
        return {**body, "intervals": True}
    return body


def search(model: Model, body: Any, compile: Callable[[Candidate], Split], run: Callable[[str], Sequence[Sequence[Any]]], volume: Any = None,
           dimensions: Any = None, max_dimensions: int = MAX_DIMENSIONS, max_groups: int = MAX_GROUPS, min_share: float = MIN_SHARE) -> Search:
    """The candidates (`dimensions`, or every dimension of the model in its order), at most max_dimensions, each split by
    `compile` (a candidate -> its statement, at most max_groups groups a period) and run by `run`; the ones that explain
    at least min_share of the change, the most first."""
    found = scan(model, body, compile, run, volume, dimensions, max_dimensions, max_groups, min_share)
    factor = (("volume",) if found.factors == 3 else ())
    asked = split_request(model, body, volume)[0].intervals is not None
    named = (*factor, "mix", "rate", TOP_LIFT) if asked else ()
    columns = (DIMENSION, GROUPS, *factor, "mix", "rate", TOP, TOP_LIFT, EXPLAINED, *(f"{c}{end}" for c in named for end in (LOW, HIGH)),
               *((TOP_Q,) if asked else ()))
    rows = tuple((label(x.dimension), x.groups, *(float(p) for p in x.parts), None if x.top is None else shown(x.top), float(x.lift),
                  None if x.explained is None else float(x.explained), *(bounds(x) if asked else ()), *((x.top_q,) if asked else ()))
                 for x in found.ranked)
    return Search(columns, rows, found.notes, ";\n".join(found.statements))


def bounds(x: Driver) -> tuple[float | None, ...]:
    """A driver's parts and top lift, each as low and high (empty where the noise has no interval)."""
    values = (*x.parts, x.lift)
    if x.halves is None:
        return (None,) * (2 * len(values))
    return tuple(b for v, h in zip(values, x.halves) for b in ((None, None) if math.isnan(h) else (float(v) - h, float(v) + h)))


def scan(model: Model, body: Any, compile: Callable[[Candidate], Split], run: Callable[[str], Sequence[Sequence[Any]]], volume: Any = None,
         dimensions: Any = None, max_dimensions: int = MAX_DIMENSIONS, max_groups: int = MAX_GROUPS, min_share: float = MIN_SHARE,
         exclude: frozenset[str] = frozenset(), budget: int | None = None) -> Scan:
    """search() without its rows: the candidates less `exclude` (by name), at most max_dimensions and `budget`
    statements, each split and scored."""
    _, shape = split_request(model, body, volume)
    names = [c for c in _candidates(model, dimensions, max_dimensions, max_groups, min_share) if label(c) not in exclude]
    notes: list[Note] = []
    if len(names) > max_dimensions:
        notes.append(Note("DRIVERS_CUT", f"drivers: the first {max_dimensions} dimensions of {len(names)} were searched; left out: "
                                         f"{', '.join(label(c) for c in names[max_dimensions:])} (give `dimensions`, or a larger max_dimensions)"))
    names = names[:max_dimensions]
    unsearched = names[budget:] if budget is not None else []
    found: list[Driver] = []
    skipped: list[str] = []
    nothing: list[str] = []
    within: list[str] = []
    dead: set[str] = set()
    statements: list[str] = []
    seen: list[Note] = []
    scored: list[tuple[Candidate, Outcome]] = []
    whole: tuple[Split, Outcome] | None = None
    for d in names[:budget] if budget is not None else names:
        try:
            s = compile(d)
        except QueryError as e:
            skipped.append(f"{label(d)} (refused: {e})")
            dead.add(label(d))
            continue
        sql, got = _read(s, run)
        statements.append(sql)
        o = split_rows(s, got)
        seen += [n for n in o.notes if not n.code.startswith("SPLIT_") and n.code not in ("NO_LINK", "NOISE", "WITHIN_NOISE") and n not in seen]
        if o.parts is None or o.change is None:
            skipped.append(f"{label(d)} ({o.why})")
            if o.why is not None and o.why.startswith("no link"):
                dead.add(label(d))
            continue
        whole = whole or (s, o)
        seen += [Note(n.code, f"by {label(d)}: {n}") for n in o.notes if n.code == "SPLIT_SIMPSON"]
        scored.append((d, o))
    family = _family([o for _, o in scored], shape.factors)
    for d, o in scored:
        driver = _score(d, o, shape.factors, family)
        if driver.groups < 2:
            nothing.append(f"{label(d)} (one group)")
        elif driver.explained is not None and driver.explained < Fraction(min_share):
            if driver.plain is not None and driver.plain >= Fraction(min_share):
                within.append(f"{label(d)} ({float(driver.plain):.2f} by its values, {float(driver.explained):.2f} beyond the noise)")
            else:
                nothing.append(f"{label(d)} ({float(driver.explained):.2f})")
        else:
            found.append(driver)
    own = _own_pairs(model, shape, [x.dimension for x in found])
    found.sort(key=lambda x: (-(x.explained or ZERO), -x.toward, label(x.dimension)))
    if whole is not None:
        notes.insert(0, _change(*whole))
    notes += _noise(body, whole, within, min_share)
    notes += _fdr(family, found, len(scored))
    if own:
        built = ", ".join(f"{n} ({', '.join(c)})" for n, c in own)
        notes.append(Note("DRIVERS_OWN", f"drivers: built from what the measure itself is made of, so their groups follow the measure by construction: "
                                         f"{built}"))
    if nothing:
        notes.append(Note("DRIVERS_NOTHING", f"drivers: explain nothing (less than {min_share} of the change, or one group): {', '.join(nothing)}"))
    if skipped:
        notes.append(Note("DRIVERS_SKIPPED", f"drivers: left out: {'; '.join(skipped)}"))
    return Scan(tuple(found), tuple(n for n, _ in own), frozenset(dead), tuple(label(c) for c in unsearched), tuple(statements), (*seen, *notes),
                whole, shape.factors)


def _read(s: Split, run: Callable[[str], Sequence[Sequence[Any]]]) -> tuple[str, Sequence[Sequence[Any]]]:
    """A candidate's statement as run, and its rows. With the noise checked, the answers are read first and the noise
    in a statement of its own, only for a candidate that can be split: one left out for its number of groups, or whose
    groups do not add up, is not read per entity (the database would read the entities' rows before looking at the
    answers)."""
    if s.apart is None:
        return s.sql, run(s.sql)
    answers, noise = s.apart
    got = run(answers)
    if split_rows(replace(s, noise=None), got).parts is None:
        return answers, got
    return f"{answers};\n{noise}", [*got, *run(noise)]


def _own(model: Model, shape: Shape, candidates: Sequence[Candidate]) -> list[str]:
    """The ranked candidates made of the measure's own parts, each with the base measures they share, in words."""
    return [f"{n} ({', '.join(c)})" for n, c in _own_pairs(model, shape, candidates)]


def _own_pairs(model: Model, shape: Shape, candidates: Sequence[Candidate]) -> list[tuple[str, list[str]]]:
    """The ranked candidates whose value is a measure that shares a base measure with the measure searched (a count of
    purchases per visit against the purchases over views): named, as they explain the change by construction; a pair
    when either of its dimensions is one."""
    made = _bases(model, " ".join(f for _, f in shape.formulas))
    out = []
    for c in candidates:
        common: set[str] = set()
        for d in (c if isinstance(c, tuple) else (c,)):
            dim = model.dimensions.get(d)      # none: a part of a date (day_of_week), a key of the engine's own, of no measure
            of = dim.measure if dim else None
            common |= (_bases(model, of) & made) if of else set()
        if common:
            out.append((label(c), sorted(common)))
    return out


def _bases(model: Model, text: str) -> set[str]:
    """The base measures a measure reference or formula is made of, through derived measures; a reference's modifiers
    (after @) do not change which base measure it counts."""
    seen: set[str] = set()
    todo = _names(text)
    while todo:
        name = todo.pop()
        m = model.measures.get(name)
        if m is None or name in seen:
            continue
        seen.add(name)
        if m.fact is None and m.expr:
            todo += _names(m.expr)
    return {n for n in seen if model.measures[n].fact is not None}


def _names(text: str) -> list[str]:
    return NAME.findall(MODIFIER.sub("", text))


def _candidates(model: Model, dimensions: Any, max_dimensions: Any, max_groups: Any, min_share: Any) -> list[Candidate]:
    for name, value, low, high in (("max_dimensions", max_dimensions, 1, 200), ("max_groups", max_groups, 2, 10_000)):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise QueryError(f"drivers: {name} is a whole number from {low} to {high:,}")
    if isinstance(min_share, bool) or not isinstance(min_share, (int, float)) or not 0 <= min_share <= 1:
        raise QueryError("drivers: min_share is a number from 0 to 1, the least share of the change a dimension explains")
    if dimensions is None:
        return list(model.dimensions)
    if not isinstance(dimensions, (list, tuple)) or not dimensions:
        raise QueryError("drivers: dimensions is a list of names (a pair of names in it: a group of two dimensions, [\"channel\", \"country\"])")
    out: list[Candidate] = []
    for d in dimensions:
        if isinstance(d, (list, tuple)) and len(d) == 2 and all(isinstance(x, str) for x in d) and d[0] != d[1]:
            out.append((d[0], d[1]))
        elif isinstance(d, str):
            out.append(d)
        else:
            raise QueryError(f"drivers: {d!r} is not a dimension's name nor a pair of two names (a group of two dimensions)")
    return list(dict.fromkeys(out))


def _lifts(o: Outcome, k: int) -> list[tuple[Any, Fraction, float | None]]:
    """Each group's lift with its half-width (None: no interval), the groups with a rate in both periods."""
    assert o.parts is not None
    noise = o.noise if o.noise is not None and o.noise.why is None and o.noise.lifts else None
    halves = noise.lifts if noise is not None else (None,) * len(o.parts)
    both = [(key, p.parts, p.weight, h) for key, p, h in zip(o.keys, o.parts, halves) if p.both and p.parts is not None]
    weight = sum((w for _, _, w, _ in both), ZERO)
    rate = sum((p[k - 1] for _, p, _, _ in both), ZERO)
    return [(key, lift, h) for key, p, w, h in both if (lift := lift_of(p[k - 1], w, weight, rate)) is not None]


def _pvalues(o: Outcome, k: int) -> list[float | None]:
    """The tests a candidate adds to the search: each group's lift and the dimension's mix, as p-values from their intervals."""
    if o.parts is None or o.noise is None or o.noise.why is not None or not o.noise.lifts:
        return []
    level = o.noise.level
    mix = sum((p.parts[k - 2] for p in o.parts if p.parts is not None), ZERO)
    return [*(p_value(float(lift), h, level) for _, lift, h in _lifts(o, k)), p_value(float(mix), o.noise.total[k - 2], level)]


def _family(outcomes: Sequence[Outcome], k: int) -> Family | None:
    """Every test of the search under one Benjamini-Hochberg correction, at the false discovery rate the noise's level
    leaves (1 - level); None when the noise is not checked."""
    levels = [o.noise.level for o in outcomes if o.noise is not None and o.noise.why is None and o.noise.lifts]
    if not levels:
        return None
    return correct([p for o in outcomes for p in _pvalues(o, k)], 1 - levels[0])


def _regress(o: Outcome, top: Any, sign: int, moved: bool) -> bool:
    """Whether the top group, which moved the way of the change, was at the start the furthest of the groups against it
    (the lowest of three or more when the change is a rise): a group picked for being extreme moves back toward the
    average by chance alone (Galton's regression to the mean; Barnett, van der Pols and Dobson 2005)."""
    if not moved or not sign or o.total is None or not o.total.b[0] or top not in o.keys:
        return False
    start = o.total.a[0] / o.total.b[0]
    away = [(-sign * (g.a[0] / g.b[0] - start), key) for key, g in zip(o.keys, o.sides) if g.b[0] and g.b[1]]
    best = max(away, key=lambda x: x[0]) if away else None
    if len(away) < 3 or best is None or best[1] != top or best[0] <= 0:
        return False
    g = o.sides[o.keys.index(top)]
    return sign * (g.a[1] / g.b[1] - g.a[0] / g.b[0]) > 0


def _score(dimension: Candidate, o: Outcome, k: int, family: Family | None = None) -> Driver:
    """The dimension's parts, and each group's lift: how much of the rate part comes from the group moving otherwise than
    the rest, (rate_g - u_g * rate) / (1 - u_g) with u_g its weight in the rate part (had it moved as the rest did, the
    change would be that much smaller). The top group is the one whose lift goes furthest the way the change went;
    explained is the mix and that lift taken the way the change went, over the change, at most 1. With the noise
    checked, the top group is taken among the lifts beyond the noise (the top by value when none is), and explained
    counts the mix and the lift only where they are beyond it. With a family of tests (the whole search's), beyond the
    noise means passing its false discovery rate correction."""
    assert o.parts is not None and o.change is not None
    sign = (o.change > 0) - (o.change < 0)
    split = [p.parts for p in o.parts if p.parts is not None]
    parts = tuple(sum((p[j] for p in split), ZERO) for j in range(k))
    noise = o.noise if o.noise is not None and o.noise.why is None and o.noise.lifts else None
    lifts = _lifts(o, k)

    def real(x: tuple[Any, Fraction, float | None]) -> bool:
        if family is not None and noise is not None:
            return family.passes(p_value(float(x[1]), x[2], noise.level))
        return x[2] is not None and abs(x[1]) > x[2]
    beyond = [x for x in lifts if real(x)] if noise is not None else lifts
    top, lift, half = max(beyond or lifts, key=lambda x: sign * x[1]) if lifts and sign else (None, ZERO, None)
    mix, gain = max(ZERO, sign * parts[k - 2]), max(ZERO, sign * lift)
    plain = mix + gain
    if noise is not None:
        mix_real = family.passes(p_value(float(parts[k - 2]), noise.total[k - 2], noise.level)) if family is not None else abs(parts[k - 2]) > noise.total[k - 2]
        mix = mix if mix_real else ZERO
        gain = gain if top is not None and real((top, lift, half)) else ZERO
    top_q = family.q(p_value(float(lift), half, noise.level)) if family is not None and noise is not None and top is not None else None

    def share(x: Fraction) -> Fraction | None:
        return min(Fraction(1), x / abs(o.change)) if o.change else None
    return Driver(dimension, len(o.keys), parts, top, lift, mix + gain, share(mix + gain), o, share(plain) if noise is not None else None,
                  (*noise.total[:k], half if half is not None else float("nan")) if noise is not None else None, top_q,
                  _regress(o, top, sign, gain > 0))


def _noise(body: Any, whole: tuple[Split, Outcome] | None, within: Sequence[str], min_share: float) -> list[Note]:
    """NOISE: whether the ranking checked the noise; WITHIN_NOISE: the change within it, the dimensions it left out."""
    if isinstance(body, dict) and body.get("intervals") is False:
        return [Note("NOISE", "drivers: `intervals: false`: the ranking is by the values alone, a lift within the noise of the entities' totals ranked as any")]
    noise = whole[1].noise if whole is not None else None
    if noise is None:
        return []
    if noise.why is not None:
        return [Note("NOISE", f"drivers: the noise is not checked ({noise.why}): the ranking is by the values alone")]
    pct = f"{noise.level * 100:g} %"
    out = [Note("NOISE", f"drivers: the noise checked at {pct}, from the entities' own totals (each one draw) by the delta method: the columns `__low`, "
                         f"`__high` are the intervals of the parts and of the top lift; the top group is the one with the largest lift beyond the "
                         f"noise, and explained counts the mix and the top lift only where their interval does not hold 0")]
    said = []
    change = whole[1].change if whole is not None else None
    if change is not None and noise.total and abs(float(change)) <= noise.total[-1]:
        said.append(f"the change itself ({float(change):,.6g} -+ {noise.total[-1]:,.6g}) holds 0: no dimension is likely to explain it")
    if within:
        said.append(f"explain at least {min_share} of the change by their values, not beyond the noise, so not ranked: {', '.join(within)}")
    if said:
        out.append(Note("WITHIN_NOISE", f"drivers, within the noise at {pct}: {'; '.join(said)}"))
    return out


def _fdr(family: Family | None, found: Sequence[Driver], dimensions: int) -> list[Note]:
    """FDR: how many tests the search tried, how many would pass by chance, how many pass the correction; REGRESSION_TO_MEAN:
    the ranked tops that were the furthest against the change at the start."""
    if family is None or not family.tried:
        return []
    pct = f"{family.alpha * 100:g} %"
    out = [Note("FDR", f"drivers: {family.tried} tests tried (the lift of every group and the mix of each of {dimensions} dimensions); at {pct} about "
                       f"{family.chance:.1f} would look real by chance alone, {family.plain} do unadjusted; the Benjamini-Hochberg correction (false "
                       f"discovery rate {pct}) leaves {family.passing}: only those count as explaining, the others stay in the rows with their q-value "
                       f"(`top_q`), not named as a cause")]
    again = [f"{label(x.dimension)} = {shown(x.top)}" for x in found if x.regress]
    if again:
        out.append(Note("REGRESSION_TO_MEAN", f"drivers: regression to the mean: {', '.join(again)} moved the way of the change and had been the furthest "
                                               f"against it at the start (the lowest of its dimension's groups when the change is a rise): a group picked "
                                               f"for being extreme moves back toward the average by chance alone (Galton; Barnett et al. 2005), so part of "
                                               f"its lift is expected, not a result; the size is not estimated here"))
    return out


def _change(s: Split, o: Outcome) -> Note:
    (start, end), (p0, p1) = o.whole, s.periods
    assert o.change is not None
    return Note("DRIVERS_CHANGE", f"drivers: {s.shape.measure} {_value(start)} over {p0[0]} to {p0[1]} (start) -> {_value(end)} over {p1[0]} to {p1[1]} "
                                  f"(end), a change of {float(o.change):,.6g}; per dimension: "
                                  f"mix, the groups' shares moving; rate, the groups' own values moving; top, the group whose rate moved most against "
                                  f"the rest's the way the change went, top_lift how much less the change would be had it moved as the rest did; explained: "
                                  f"the mix and top_lift taken the way the change went, over the change, at most 1")


def _value(v: float | None) -> str:
    return "empty" if v is None else f"{v:,.6g}"
