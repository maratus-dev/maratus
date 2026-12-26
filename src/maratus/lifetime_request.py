"""Engine.lifetime (docs/design/fits.md, SEMANTICS section 17): the one ordinary request that reduces the purchases to a
histogram, and the answer made of the fit on it. The request is of the model with a measure per part of an entity's
history and each of them as a dimension, so the histogram is a count of entities by (days with a purchase, first day,
last day, and with `money` the value of the days after the first)."""
from __future__ import annotations

import datetime as dt
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, assert_never

from .errors import QueryError
from .lifetime import BgNbd, FitError, Money, Pattern, fit_bgnbd, fit_money
from .model import Dimension, Fact, Measure, Model
from .model.load import _measure
from .notes import Note
from .request_filters import filter_names

Unit = Literal["day", "week"]
DAYS, FIRST, LAST, REST, ENTITIES = "lifetime_days", "lifetime_first", "lifetime_last", "lifetime_rest", "lifetime_entities"
UNIT = "lifetime_unit"
EPOCH = dt.date(1970, 1, 1)
FEW = 200            # fewer entities with a repeat purchase than this: the parameters are loose


def unit_days(unit: Unit) -> int:
    match unit:
        case "day":
            return 1
        case "week":
            return 7
        case _:
            assert_never(unit)


def _base(model: Model, name: str, what: str) -> Measure:
    m = model.measures.get(name)
    if m is None or not m.base or m.on is not None:
        raise QueryError(f"lifetime: {what} {name!r}: name a base measure of a fact of events (its rows are the purchases)")
    return m


def _of_the_entity(model: Model, fact: Fact, name: str) -> None:
    """`by` and `filters` say something of an entity, not of one of its rows: the histories are of all its purchases, so a
    condition on a purchase would count the entities that have one such purchase with all of their others."""
    dim = model.dimensions.get(name)
    ent = model.entity
    assert ent is not None
    if dim is None:
        raise QueryError(f"lifetime: unknown dimension {name!r}")
    way = model.route(fact, dim.table) if dim.table else None
    own = dim.table == ent.table or bool(way and way[0].to == ent.table)
    if not own or dim.state or dim.of_facts or dim.pick or dim.over or dim.take or dim.per:
        raise QueryError(f"lifetime: {name} is not a dimension of the entity (a column of {ent.table} or of a table it reaches): "
                         "the histories are of all of an entity's purchases")


def request_of(model: Model, measure: str, by: Sequence[str], filters: dict[str, Any] | None, as_of: Any, money: str | None) -> tuple[Model, dict[str, Any]]:
    """The model with the history's measures and dimensions, and the request that counts the entities by them."""
    ent = model.entity
    if ent is None:
        raise QueryError("lifetime: the model has no `entity`, whose purchases it counts")
    bought = _base(model, measure, "measure")
    fact = model.facts[str(bought.fact)]
    if fact.entity is None:
        raise QueryError(f"lifetime: fact {fact.name} has no entity")
    taken = [n for n in (DAYS, FIRST, LAST, REST, ENTITIES, UNIT) if n in model.dimensions or n in model.measures]
    if taken:
        raise QueryError(f"lifetime: the model has {', '.join(taken)}, names the fit uses")
    for name in [*by, *filter_names(filters)]:
        _of_the_entity(model, fact, name)
    day = f"CAST({fact.start(fact.table)} AS DATE)"
    number = f"date_diff('day', DATE '{EPOCH}', {day})"
    where_of = {"where": bought.where} if bought.where else {}
    entries: dict[str, dict[str, Any]] = {
        DAYS: {"fact": fact.name, "agg": "count_distinct", "expr": day, **where_of},
        FIRST: {"fact": fact.name, "agg": "min", "expr": number, **where_of},
        LAST: {"fact": fact.name, "agg": "max", "expr": number, **where_of},
        ENTITIES: {"fact": fact.name, "agg": "count_distinct", "expr": f"{fact.table}.{fact.entity}", **where_of},
    }
    if money is not None:
        paid = _base(model, money, "money")
        if paid.agg != "sum" or paid.fact != bought.fact:
            raise QueryError(f"lifetime: money {money!r}: a sum over the fact of {measure} ({fact.name})")
        after = " AND ".join(f"({c})" for c in (bought.where, paid.where, f"{number} > {{{FIRST}}}") if c)
        entries[REST] = {"fact": fact.name, "agg": "sum", "expr": paid.expr, "where": after}
    dims = dict(model.dimensions)
    measures = dict(model.measures)
    keys = [n for n in (DAYS, FIRST, LAST, REST) if n in entries]
    for name in (DAYS, FIRST, LAST, ENTITIES):
        measures[name] = _measure(name, entries[name], model.facts, dims)
    unit = Dimension(UNIT, fact.table, str(fact.entity))      # the entity by the fact's own key: one its table does not hold counts too

    def per_entity(name: str) -> Dimension:
        return Dimension(name, fact.table, "", measure=name, per=UNIT, per_sql=unit.sql)

    dims[UNIT] = unit
    for name in (DAYS, FIRST, LAST):
        dims[name] = per_entity(name)
    if REST in entries:
        measures[REST] = _measure(REST, entries[REST], model.facts, dims)
        dims[REST] = per_entity(REST)
    body: dict[str, Any] = {"measures": [ENTITIES], "by": [*by, *keys], "min_group": False}
    if filters:
        body["filters"] = filters
    if as_of is not None:
        body["as_of"] = as_of
    return replace(model, dimensions=dims, measures=measures, min_group=None), body


@dataclass(frozen=True, slots=True)
class History:
    """One cell of the histogram: a group of the request's `by`, the entities alike in it."""
    group: tuple[Any, ...]
    pattern: Pattern
    mean: float | None          # the mean value of a day with a repeat purchase (`money`), above 0


def histories(rows: Sequence[Sequence[Any]], groups: int, as_of: dt.date, unit: Unit, money: bool) -> list[History]:
    """The rows of the request (the keys of `by`, then days, first, last[, rest], entities) as histories: x the days
    with a purchase after the first, t_x from the first to the last, T from the first to as_of."""
    size = unit_days(unit)
    today = (as_of - EPOCH).days
    out: list[History] = []
    for row in rows:
        days, first, last = (row[groups + j] for j in range(3))
        n = int(row[-1])
        if not days or first is None or last is None or n == 0:
            continue
        x = int(days) - 1
        pattern = Pattern(x, (int(last) - int(first)) / size if x else 0.0, (today - int(first)) / size, n)
        mean = None
        if money and x > 0 and (rest := row[groups + 3]) is not None and float(rest) > 0:
            mean = float(rest) / x
        out.append(History(tuple(row[:groups]), pattern, mean))
    return out


@dataclass(frozen=True, slots=True)
class Lifetime:
    """The fit and, per group, what it says of the next `ahead` units."""
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    notes: tuple[Note, ...]
    model: BgNbd
    money: Money | None


def answer(found: Sequence[History], by: Sequence[str], ahead_days: int, unit: Unit, money: bool) -> Lifetime:
    pooled: Counter[tuple[int, float, float]] = Counter()
    values: Counter[tuple[int, float]] = Counter()
    for h in found:
        p = h.pattern
        pooled[(p.x, p.t_x, p.t)] += p.n
        if h.mean is not None:
            values[(p.x, h.mean)] += p.n
    if not pooled:
        raise FitError("no entity has a purchase up to as_of (with these conditions): nothing to fit")
    fit = fit_bgnbd([Pattern(x, t_x, t, n) for (x, t_x, t), n in sorted(pooled.items())])
    paid = fit_money([(x, m, n) for (x, m), n in sorted(values.items()) if m > 0]) if money else None

    ahead = ahead_days / unit_days(unit)
    cache: dict[tuple[int, float, float], tuple[float, float]] = {}
    totals: dict[tuple[Any, ...], list[float]] = {}
    for h in found:
        p = h.pattern
        key = (p.x, p.t_x, p.t)
        if key not in cache:
            cache[key] = (fit.expected(ahead, *key), fit.alive(*key))
        expected, alive = cache[key]
        got = totals.setdefault(h.group, [0.0] * 5)
        got[0] += p.n
        got[1] += p.n if p.x else 0
        got[2] += p.n * expected
        got[3] += p.n * alive
        if paid is not None:
            got[4] += p.n * expected * paid.expected(p.x if h.mean is not None else 0, h.mean or 0.0)

    columns = (*by, "entities", "repeating", "expected_purchases", "probability_alive", *(["expected_value"] if money else []))
    rows = tuple((*group, int(g[0]), int(g[1]), g[2], g[3] / g[0], *([g[4] if math.isfinite(g[4]) else None] if money else []))
                 for group, g in sorted(totals.items(), key=lambda kv: tuple((v is None, str(v)) for v in kv[0])))
    return Lifetime(columns, rows, tuple(_notes(found, fit, paid, ahead_days, unit)), fit, paid)


def _notes(found: Sequence[History], fit: BgNbd, paid: Money | None, ahead_days: int, unit: Unit) -> list[Note]:
    entities = sum(h.pattern.n for h in found)
    repeating = sum(h.pattern.n for h in found if h.pattern.x)
    out = [Note("LIFETIME_FIT", f"BG/NBD fitted to {entities} entities ({repeating} with a repeat purchase), time in {unit}s: "
                                f"r = {fit.r:.4g}, alpha = {fit.alpha:.4g}, a = {fit.a:.4g}, b = {fit.b:.4g}, log-likelihood {fit.log_likelihood:.1f}; "
                                f"expected_purchases are of the next {ahead_days} days; a purchase is a day with one; an entity without "
                                "a repeat purchase is alive with probability 1 (the model)")]
    if paid is not None:
        out.append(Note("LIFETIME_FIT", f"Gamma-Gamma fitted to the value of the days after the first: p = {paid.p:.4g}, q = {paid.q:.4g}, "
                                        f"gamma = {paid.gamma:.4g}; expected_value is purchases times the value of one, taken as independent"))
        if paid.q <= 1:
            out.append(Note("LIFETIME_UNSURE", "the fitted spread of values has no finite mean (q <= 1): expected_value is empty "
                                               "where an entity has no repeat purchase"))
        if (r := _correlation([(h.pattern.x, h.mean, h.pattern.n) for h in found if h.mean is not None])) is not None and abs(r) > 0.3:
            out.append(Note("LIFETIME_UNSURE", f"the value of a purchase goes with how many there are (correlation {r:.2f}): "
                                               "expected_value assumes it does not"))
    if repeating < FEW:
        out.append(Note("LIFETIME_UNSURE", f"only {repeating} entities have a repeat purchase (fewer than {FEW}): the parameters are loose"))
    return out


def _correlation(points: Sequence[tuple[int, float, int]]) -> float | None:
    n = sum(w for _, _, w in points)
    if n < 3:
        return None
    mx = sum(x * w for x, _, w in points) / n
    my = sum(y * w for _, y, w in points) / n
    sxx = sum(w * (x - mx) ** 2 for x, _, w in points)
    syy = sum(w * (y - my) ** 2 for _, y, w in points)
    if sxx <= 0 or syy <= 0:
        return None
    return sum(w * (x - mx) * (y - my) for x, y, w in points) / math.sqrt(sxx * syy)
