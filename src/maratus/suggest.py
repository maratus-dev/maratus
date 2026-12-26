"""Rollups suggested from a log of requests: for every measure a rollup can hold, the smallest rollup that answers it
(the engine's own matching rules), the same ones merged, the heaviest first; with a limit, the narrower ones folded into
wider ones first.

A request weighs the time it took when the log says so (`ms` or `seconds` next to `request`), else it weighs the mean of
those that do (every request 1 when none does).

Prior art: Cube suggests a pre-aggregation for a query that was not accelerated (Playground, Query History); Looker
writes the aggregate tables of a dashboard's tiles (Get LookML). Here the requests come from a log, so the
suggestions cover what people really ask; `docs/design/rollups.md` has the comparison.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .builder import _Builder
from .compiler import compile_query
from .dialect import dialect as get_dialect
from .errors import QueryError
from .model import GRAINS, Grain, Model, ModelError, Rollup, _rollups
from .request import parse, with_anchor, with_entity, with_formulas
from .request_periods import undated
from .resolve import Inst, Resolver, _show

TRIED: tuple[Grain, ...] = ("year", "quarter", "month", "day")      # the coarsest that answers is the smallest rollup
FOREVER = dt.date(9999, 12, 31)                                   # built as of a day no request reads past: every suggestion is fresh


@dataclass(frozen=True, slots=True)
class Shape:
    """What a rollup must be to answer a measure of a request: its fact, dimensions, grain and anchor day."""
    fact: str
    dimensions: tuple[str, ...]
    grain: Grain
    cohort: bool


@dataclass(slots=True)
class Suggestion:
    """A rollup to declare: its shape, the measures it holds, the logged requests that read it, what they weigh together
    (the time they took, when the log says it) and the narrower suggestions folded into it."""
    name: str
    shape: Shape
    measures: list[str] = field(default_factory=list)
    requests: set[int] = field(default_factory=set)
    weight: float = 0.0
    folded: list[str] = field(default_factory=list)
    uses: list[tuple[int, Inst]] = field(default_factory=list)       # (request, instance) that reads it

    def raw(self) -> dict[str, Any]:
        """As the model declares it (`rollups:`)."""
        s = self.shape
        return {"measures": self.measures, **({"dimensions": list(s.dimensions)} if s.dimensions else {}),
                **({"grain": s.grain} if s.grain != "day" else {}), **({"cohort": True} if s.cohort else {})}


@dataclass(frozen=True, slots=True)
class Suggested:
    """The rollups suggested from a log, and how many of its requests they answer."""
    rollups: tuple[Suggestion, ...]
    requests: int                       # requests in the log
    refused: int                        # requests the model refuses (not counted further)
    answered: int                       # requests that read every measure a rollup can hold from the rollups suggested
    rows: int                           # requests with a measure that only the rows answer (a distinct count, a trim)
    timed: int = 0                      # requests whose time the log says
    share: float = 0.0                  # of the time of the requests that a rollup can serve, the part the suggestions answer
    dropped: tuple[str, ...] = ()       # suggestions left out by the limit (no wider rollup of their fact to fold them into)

    def __str__(self) -> str:
        head = [f"# rollups suggested from {self.requests} logged requests" + (f" ({self.refused} refused by the model)" if self.refused else ""),
                (f"# {self.answered} of them read every measure a rollup can hold from these; {self.rows} read a measure from the rows "
                 f"(a distinct count, a median, a trim, a nested measure)")]
        if self.timed:
            head.append(f"# weighed by their time: {self.timed} of {self.requests} say it, the others weigh the mean of those; "
                        f"these answer {self.share:.0%} of the time of the requests a rollup can serve")
        if self.dropped:
            head.append(f"# left out by the limit, no rollup of their fact to fold them into: {', '.join(self.dropped)}")
        if not self.rollups:
            return "\n".join([*head, "rollups: {}"]) + "\n"
        lines = [*head, "rollups:"]
        for s in self.rollups:
            lines.append(f"  {s.name}:" + f"{'':<{max(1, 40 - len(s.name))}}# {len(s.requests)} request{'s' if len(s.requests) != 1 else ''}"
                         + (f", {s.weight:.3g} s" if self.timed else "") + (f"; folded in: {', '.join(s.folded)}" if s.folded else ""))
            lines += [f"    {k}: {_yaml(v)}" for k, v in s.raw().items()]
        return "\n".join(lines) + "\n"


def read_log(path: str | Path) -> list[Any]:
    """The requests of a log: JSON Lines, each a request or an object with the request under `request` (a log of the
    calls of a service, the MCP server's refused requests), maybe with the time it took (`ms` or `seconds`); or one JSON
    array of them."""
    text = Path(path).read_text(encoding="utf-8")
    items: list[Any] = json.loads(text) if text.lstrip().startswith("[") else [json.loads(line) for line in text.splitlines() if line.strip()]
    return items


def _entry(item: Any) -> tuple[Any, float | None]:
    """(the request, the seconds it took or None) of a line of the log."""
    if not (isinstance(item, dict) and isinstance(item.get("request"), dict)):
        return item, None
    for key, per in (("seconds", 1.0), ("ms", 1000.0)):
        took = item.get(key)
        if isinstance(took, (int, float)) and not isinstance(took, bool) and math.isfinite(took) and took >= 0:
            return item["request"], took / per
    return item["request"], None


def suggest_rollups(model: Model, requests: Iterable[Any], limit: int | None = None) -> Suggested:
    """The rollups that answer the logged requests' measures, the heaviest first. With `limit` (at most this many tables):
    narrower rollups are first folded into wider ones of the same fact (fewer tables, slower reads), the pair that costs
    the least weighted widening first; only what no wider one can take is left out."""
    entries = [_entry(x) for x in requests]
    log = [body for body, _ in entries]
    said = [s for _, s in entries if s is not None]
    mean = sum(said) / len(said) if said else 1.0
    weights = [mean if s is None else s for _, s in entries]
    found: dict[Shape, Suggestion] = {}
    refused = 0
    builders: dict[int, _Builder] = {}
    for n, body in enumerate(log):
        try:
            needs, _, b = _shapes(model, body)
        except (QueryError, TypeError, ValueError):
            refused += 1
            continue
        builders[n] = b
        for inst, shape in needs:
            s = found.setdefault(shape, Suggestion(_name(shape, found.values()), shape))
            if inst.measure not in s.measures:
                s.measures.append(inst.measure)
            s.requests.add(n)
            s.uses.append((n, inst))
    for s in found.values():
        s.weight = sum(weights[n] for n in s.requests)
    tables = list(found.values())
    if limit is not None:
        while len(tables) > limit and (best := _cheapest_fold(model, tables, builders, weights)) is not None:
            one, other, merged = best
            tables = [s for s in tables if s is not one and s is not other] + [merged]
    tables.sort(key=lambda s: (-s.weight, s.name))
    chosen = tables[:limit]
    answered, rows, share = _coverage(model, log, chosen, weights)
    return Suggested(tuple(chosen), len(log), refused, answered, rows, len(said), share, tuple(s.name for s in tables[len(chosen):]))


def _shapes(model: Model, body: Any) -> tuple[list[tuple[Inst, Shape]], int, _Builder]:
    """(the instance, the smallest shape of rollup that answers it) for every base measure of the request a rollup can
    hold; how many read the rows; and the request's builder."""
    if not isinstance(body, dict):
        raise QueryError("a request is a JSON object")
    q = parse(model, undated(body))
    m = with_anchor(with_formulas(with_entity(model, q.entity), q.formulas), q.anchor)
    q = replace(q, as_of=q.as_of or m.default_as_of())
    r = Resolver(m, q.guards, q.period)
    for name in q.measures:
        r.ref(name)
    b = _Builder(m, q, {}, get_dialect(None))
    if m.other:                         # another entity than the model's own: a rollup holds that one's anchors, so its rows are read
        return [], len(r.insts), b
    out, rows = [], 0
    for i in r.insts:
        if b.missing(i)[1]:
            continue                    # empty: its fact has no link to a dimension of the request
        shape = None if b.nest(i) else _shape(model, b, i)
        if shape is None:
            rows += 1
        else:
            out.append((i, shape))
    return out, rows, b


def _shape(model: Model, b: _Builder, i: Inst) -> Shape | None:
    """The coarsest rollup of the instance's measure and the dimensions it reads that the engine would read it from;
    None when no rollup can answer it (the model refuses such a rollup, or it reads the rows: a trim, a nested measure)."""
    fact = b.fact(i)
    dims = tuple(sorted(b.needs(i)))
    cohort = b.uses_anchor(i)
    shape = Shape(fact.name, dims, "day", cohort)
    if _declared(model, shape, [i.measure]) is None:
        return None
    for grain in ("day",) if cohort or fact.interval else TRIED:
        shape = Shape(fact.name, dims, grain, cohort)
        if b.misfit(i, _rollup_of(model, shape, [i.measure])) is None:
            return shape
    return None


def _rollup_of(model: Model, shape: Shape, measures: list[str]) -> Rollup:
    """A rollup of this shape as the routing sees it."""
    measured = any(model.dimensions[d].measure for d in shape.dimensions)
    anchor = (model.entity.anchor or "") if model.entity and (shape.cohort or measured) else ""
    return Rollup("suggested", shape.fact, tuple(measures), shape.dimensions, shape.grain, shape.cohort, "suggested", "", anchor)


def _declared(model: Model, shape: Shape, measures: list[str]) -> dict[str, Rollup] | None:
    """The rollup of this shape as the model would load it; None when it refuses it."""
    raw = {"measures": measures, "dimensions": list(shape.dimensions), "grain": shape.grain, "cohort": shape.cohort}
    try:
        return _rollups({"suggested": raw}, model)
    except ModelError:
        return None


def _joined_grain(a: Grain, b: Grain) -> Grain:
    """The coarsest grain both are made of: the finer of the two; a week and a month only of days."""
    if a == b:
        return a
    if "week" in (a, b):
        return "day"
    return min(a, b, key=GRAINS.index)


def _widening(narrow: Shape, wide: Shape) -> int:
    """How much wider a table a request of `narrow` reads in `wide`: a step for each added dimension, each finer grain and
    the anchor day (the engine cannot count rows when it suggests, so size is told by the keys, as routing does)."""
    return (len(wide.dimensions) - len(narrow.dimensions) + GRAINS.index(narrow.grain) - GRAINS.index(wide.grain)
            + 4 * (wide.cohort and not narrow.cohort))


def _cheapest_fold(model: Model, tables: list[Suggestion], builders: dict[int, _Builder],
                   weights: list[float]) -> tuple[Suggestion, Suggestion, Suggestion] | None:
    """(the two folded, the one they make): of the pairs of one fact whose union answers every request of both, the one
    whose requests read the least more, weighed; None when there is none."""
    ordered = sorted(tables, key=lambda s: s.name)
    found: list[tuple[float, int, str, str, Suggestion, Suggestion, Suggestion]] = []
    for x, a in enumerate(ordered):
        for b in ordered[x + 1:]:
            if a.shape.fact != b.shape.fact:
                continue
            cohort = a.shape.cohort or b.shape.cohort
            shape = Shape(a.shape.fact, tuple(sorted({*a.shape.dimensions, *b.shape.dimensions})),
                          "day" if cohort else _joined_grain(a.shape.grain, b.shape.grain), cohort)
            measures = list(dict.fromkeys([*a.measures, *b.measures]))
            if _declared(model, shape, measures) is None:
                continue
            wide = _rollup_of(model, shape, measures)
            if any(builders[n].misfit(i, wide) is not None for n, i in [*a.uses, *b.uses]):
                continue
            cost = sum(weights[n] * _widening(a.shape, shape) for n in a.requests) + sum(weights[n] * _widening(b.shape, shape) for n in b.requests)
            keep = [s for s in tables if s is not a and s is not b]
            merged = Suggestion(_name(shape, keep), shape, measures, a.requests | b.requests,
                                sum(weights[n] for n in a.requests | b.requests), [*a.folded, *b.folded, a.name, b.name], [*a.uses, *b.uses])
            found.append((cost, len(shape.dimensions), a.name, b.name, a, b, merged))
    if not found:
        return None
    best = min(found, key=lambda c: c[:4])
    return best[4], best[5], best[6]


def _name(shape: Shape, taken: Iterable[Suggestion]) -> str:
    """fact_by_grain[_cohorts][_dimension...]: a plain name, unique among the suggestions."""
    base = f"{shape.fact}_by_{shape.grain}" + ("_cohorts" if shape.cohort else "") + "".join(f"_{d}" for d in shape.dimensions)
    base = base if len(base) <= 60 else f"{shape.fact}_by_{shape.grain}" + ("_cohorts" if shape.cohort else "") + f"_{len(shape.dimensions)}_dims"
    names = {s.name for s in taken}
    name, n = base, 2
    while name in names:
        name, n = f"{base}_{n}", n + 1
    return name


def _coverage(model: Model, log: list[Any], chosen: list[Suggestion], weights: list[float]) -> tuple[int, int, float]:
    """(requests that read every measure a rollup can hold from the suggested rollups, requests with a measure that
    reads the rows, the share of the weight of the former among the requests with a measure a rollup can hold), each
    request compiled with them built."""
    with_them = replace(model, rollups={**model.rollups, **_rollups({s.name: s.raw() for s in chosen}, model)}) if chosen else model
    every: dict[str, dt.date | None] = {s.name: FOREVER for s in chosen}
    answered = rows = 0
    took = served = 0.0
    for n, body in enumerate(log):
        try:
            shaped, plain, _ = _shapes(model, body)
            c = compile_query(with_them, undated(body), rollups=every)
        except (QueryError, TypeError, ValueError):
            continue
        read = {u.measure for u in c.rollups if u.verdict == "read" and u.rollup in every}
        whole = bool(shaped) and {_show(i) for i, _ in shaped} <= read
        answered += whole
        rows += plain > 0
        if shaped:
            served += weights[n]
            took += weights[n] if whole else 0.0
    return answered, rows, took / served if served else 0.0


def _yaml(v: Any) -> str:
    """A value of a rollup's key as YAML: a list of names in brackets, true, a name."""
    return "[" + ", ".join(v) + "]" if isinstance(v, list) else "true" if v is True else str(v)
