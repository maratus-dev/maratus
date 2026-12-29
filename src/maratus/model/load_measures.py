"""Loading one measure of `measures:` from its entry, and the check that the dimensions its value reads are reached."""
from __future__ import annotations

from typing import Any

from ..decimals import widened
from ..formula import FormulaError, fill, is_name
from .checks import _condition, _drill, _guard, _nested, _volume
from .counters import refusing
from .durations import check_union, duration_agg
from .joined import through
from .keys import MODEL_KEYS, NO_FILTER, _ident, _mapping
from .kinds import measure_kind
from .objects import Dimension, Fact, Measure, Model, ModelError, value_dims
from .refs import AGGS, known_agg
from .rounding import places_of
from .tables import _day_read, _on, _own_table, _read_at, _read_ended_by
from .units import measure_unit
from .via import pairs_of, reading


def _measure(name: str, v: Any, facts: dict[str, Fact], dimensions: dict[str, Dimension]) -> Measure:
    """A measure of `measures:` from its entry, checked on its own (the checks that need the whole model are
    value_links and _check_nested): the loader's, and a request's `define` (define.py) once written as an entry."""
    v = _mapping(v, f"measure {name}")
    if "fact" in v and "of" in v:
        raise ModelError(f"measure {name}: has both fact (a measure of a fact) and of (a measure over another measure's values): "
                         "it takes one of them")
    kind = "nested measure" if "of" in v or "per" in v else "base measure" if "agg" in v or "fact" in v else "derived measure"
    _mapping(v, f"measure {name}", MODEL_KEYS[kind], NO_FILTER if {"filter", "filters"} & set(v) else "")
    _ident(name, "measure")
    if not is_name(name):
        raise ModelError(f"measure {name}: the name is an SQL keyword and could not be used in formulas; choose another")
    agg: Any = v.get("agg")          # checked below
    fact: Any = v.get("fact")
    if "of" in v or "per" in v:
        return _nested(name, v, dimensions)
    if agg is None:
        if fact is not None:
            raise ModelError(f"measure {name}: `agg` is missing: a measure of a fact says how the values of its rows are put together, e.g. `agg: sum` ({', '.join(AGGS)}); "
                             "a formula over other measures takes `expr` without `fact`")
        if not v.get("expr"):
            raise ModelError(f"measure {name}: a derived measure needs `expr` and no `fact`")
    else:
        if known_agg(agg, AGGS) is None:
            raise ModelError(f"measure {name}: agg must be one of {', '.join(AGGS)} (q from 0 to 1, e.g. quantile(0.9))")
        agg = known_agg(agg, AGGS)
        if fact not in facts:
            raise ModelError(f"measure {name}: unknown fact {fact!r}")
        if (of := facts[fact].of) is not None:
            how = f"date: {fact.removeprefix(of + '__')}" if (via := facts[fact].via) is None else f"via: {{{', '.join(f'{t}: {r}' for t, r in via.tables)}}}"
            raise ModelError(f"measure {name}: fact {fact}: write fact: {of}, {how}")
        fact = reading(name, facts, _follows(name, v.get("date"), facts[fact]), pairs_of(name, v.get("via")))
        if agg != "count" and not v.get("expr") and v.get("read") != "duration":
            raise ModelError(f"measure {name}: agg {agg} needs `expr`")
    life = v.get("life", True)
    if not isinstance(life, bool):
        raise ModelError(f"measure {name}: life is true (its rows follow the entity's life: cohorts, life windows) or false (they are counted by the date of the event)")
    where = None if v.get("where") is None else widened(str(v["where"]))
    _condition(where, dimensions, f"measure {name}: where")
    if agg is not None:
        try:
            dims = value_dims(str(v.get("expr") or ""))      # the value read through a dimension: {rate}, {review_score}
        except FormulaError as e:
            raise ModelError(f"measure {name}: expr: {e}") from e
        for d in dims:
            if d not in dimensions:
                raise ModelError(f"measure {name}: expr: unknown dimension {d}")
        for key, text in (("expr", v.get("expr")), ("where", where)):
            if text is not None:
                try:
                    filled = fill(str(text), lambda d: f'"__d_{d}"')
                except FormulaError as e:
                    raise ModelError(f"measure {name}: {key}: {e}") from e
                _own_table(filled, facts[fact].table, f"measure {name}", "read another table through a {dimension}")
    expr, on = None if v.get("expr") is None else _own_entity(widened(str(v["expr"])), facts.get(fact) if agg is not None else None), _on(name, v, facts.get(fact) if agg is not None else None)
    _day_read(name, expr, on)
    agg = duration_agg(name, v, agg, on)
    kind = measure_kind(name, v, agg, on)
    if on in ("each_day", "average"):      # counted per day: a row's days (or their share of the row's days) are added up
        if agg not in ("sum", "count") and not (on == "each_day" and agg == "count_distinct"):
            raise ModelError(f"measure {name}: read: {on} adds up the days a row holds; agg is sum or count"
                             + (", or count_distinct (the distinct values of each day, added up over the days)" if on == "each_day" else "")
                             + f", not {agg}")
        if agg == "count":
            agg, expr = "sum", "1" if expr is None else f"CASE WHEN ({expr}) IS NOT NULL THEN 1 ELSE 0 END"
    return Measure(name, str(v.get("description", "")), fact, agg, expr,
                   None if where is None else str(where), life, guard=refusing(name, _guard(name, v), facts.get(fact) if agg is not None else None, life, expr, where), on=on, at=_read_at(name, v, on),
                   ended_by=_read_ended_by(name, v, on, facts.get(fact) if agg is not None else None),
                   one_entity_per_value=_one_entity_per_value(name, v, agg, facts.get(fact) if agg is not None else None),
                   never_negative=_never_negative(name, v, agg) or on == "duration", merge_overlaps=v.get("merge_overlaps"), kind=kind, unit=measure_unit(name, v.get("unit")),
                   date=None if agg is None or v.get("date") is None else str(v["date"]), via=() if agg is None else pairs_of(name, v.get("via")), volume=_volume(name, v),
                   drill=_drill(name, v.get("drill"), dimensions), caveat=str(v.get("caveat") or ""), places=places_of(name, v, agg))


def _own_entity(expr: str, fact: Fact | None) -> str:
    """`{person}` alone, the entity its fact names through a join, as the column of the rows that holds it: a distinct count of it is one of the entities."""
    return fact.entity if fact is not None and fact.entity is not None and through(expr) == fact.entity else expr


def _never_negative(name: str, v: dict[str, Any], agg: str | None) -> bool:
    """`never_negative: true`: no value the measure adds up is below 0 (an amount without refunds), so its interval by the
    delta method is kept at 0 or above (noise_range.py). A count and a distinct count are never negative already."""
    given = v.get("never_negative", False)
    if given is False:
        return False
    if given is not True:
        raise ModelError(f"measure {name}: never_negative is true or false")
    if agg in ("count", "count_distinct"):
        raise ModelError(f"measure {name}: never_negative: a {agg} is never negative already: leave it out")
    if agg is None or agg == "stddev":
        raise ModelError(f"measure {name}: never_negative marks the values a sum (an average, a quantile, a minimum, a maximum) reads, not "
                         f"{agg or 'a formula'}: a formula of such measures is never negative by itself when its operations keep the sign")
    return True


def _one_entity_per_value(name: str, v: dict[str, Any], agg: str | None, fact: Fact | None) -> bool:
    """`one_entity_per_value: true`: a distinct count of values each of which belongs to one entity (an order id, a session id),
    so that the count adds up over the entities: a sample scales it as a count, an interval reads each entity's own."""
    given = v.get("one_entity_per_value", False)
    if given is False:
        return False
    if given is not True:
        raise ModelError(f"measure {name}: one_entity_per_value is true or false")
    if agg != "count_distinct" or fact is None:
        raise ModelError(f"measure {name}: one_entity_per_value marks a count_distinct whose values each belong to one entity (orders, sessions), "
                         f"not {agg or 'a formula'}")
    if fact.entity is None:
        raise ModelError(f"measure {name}: one_entity_per_value: {fact.name} has no entity for its values to belong to")
    if str(v.get("expr", "")).strip().replace('"', "").rsplit(".", 1)[-1] == fact.entity:
        raise ModelError(f"measure {name}: one_entity_per_value: a distinct count of the entity itself adds up over the entities already: leave it out")
    return True


def value_links(model: Model, x: Measure) -> None:
    """A base measure's value read through a dimension (`{rate}`) is of a dimension its fact reaches, one value per row;
    a distinct count of a dimension alone takes one with several too (through a bridge: a row brings each of its values)."""
    check_union(model, x)
    for d in value_dims(x.expr) if x.base else ():
        if not model.reachable(model.facts[str(x.fact)], model.dimensions[d]):
            raise ModelError(f"measure {x.name}: expr reads {{{d}}}, and {x.fact} has no link to it")
        values = x.agg == "count_distinct" and str(x.expr).strip() == f"{{{d}}}"
        if model.many(model.facts[str(x.fact)], model.dimensions[d]) and not values:    # a value of a row is one value, not one per row of a bridge
            raise ModelError(f"measure {x.name}: expr reads {{{d}}}, which has several values per row of {x.fact} (through a bridge): only its "
                             f"distinct values are counted (agg: count_distinct, expr: \"{{{d}}}\"), not {x.agg} of them; else it is a breakdown "
                             "or a filter, not a value of a row")


def _follows(name: str, date: Any, fact: Fact) -> str:
    """The fact a base measure reads: its `fact`, or that fact dated by the other date the measure follows (`date`)."""
    if date is None:
        return fact.name
    names = dict(fact.dates)
    if not isinstance(date, str) or date not in names:
        raise ModelError(f"measure {name}: date: " + (f"one of the dates of {fact.name}: {', '.join(names)}" if names else
                                                      f"{fact.name} has no other dates (fact: dates: {{refunded: refunded_at}})"))
    return f"{fact.name}__{date}"
