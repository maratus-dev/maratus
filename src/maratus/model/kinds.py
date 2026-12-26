"""The kind of a measure's value (Lenz and Shoshani 1997, section 5, figures 7 and 8): a flow (orders, revenue: what
happened over a period, added up over time), a stock (a balance, an inventory, the subscriptions in force: a level on one
day, added up over entities but never over days) or a rate (a price, an exchange rate: a value per unit, never added up).

A base measure says it with `kind:` (flow when absent). A state of a fact of intervals is a stock by its reading
(`read: closing`, `opening`, `average`), a flow when it adds up days or rows (`each_day`, `started`, `ended`, `touching`): the engine reads
it right already, and `kind` may not say otherwise. The checks here refuse what would add a stock up over time or a rate
at all, at load (a nested sum per a month) and when a request is compiled (a window over dates, a running sum, a sum over
a row of several days: `stock_summed`)."""
from __future__ import annotations

from typing import Any

from ..formula import FormulaError, parse_formula, parse_reference
from .checks import _linear, refs_under
from .objects import Measure, Model, ModelError
from .refs import KIND_OF, KINDS, STOCK_READS, Kind, Read, compare_of, is_share

ADDITIVE = ("sum", "count")       # the aggregates that add a stock up over the days of a row; avg, min, max, a quantile, a distinct count do not


def measure_kind(name: str, v: dict[str, Any], agg: str | None, on: Read | None) -> Kind:
    """`kind:` of a base measure, as written (`agg` before `read: each_day` turns a count into a sum), checked: a rate is never
    summed; a state's kind is the one its reading gives. A derived or nested measure has no `kind` key (keys.py)."""
    given = v.get("kind")
    implied: Kind = "stock" if on in STOCK_READS else "flow"
    if given is None:
        return implied
    if not isinstance(given, str) or given not in KIND_OF:
        raise ModelError(f"measure {name}: kind must be one of {', '.join(KINDS)}: flow (added up over time: orders, revenue), stock (a level "
                         f"on a day: a balance, an inventory) or rate (a value per unit: a price, an exchange rate)")
    kind = KIND_OF[given]
    if kind == "rate" and agg == "sum":
        raise ModelError(f"measure {name}: kind: rate with agg: sum: a rate (a price, an exchange rate, a value per unit) does not add up, over "
                         f"time or anything else (Lenz and Shoshani 1997, figures 7 and 8); take avg, min, max or a quantile of it, or sum the "
                         f"amounts it is a rate of and divide (revenue / items)")
    if on is not None and kind != "rate" and kind != implied:
        why = (f"read: {on} reads the rows held on a day (or their average over the days): a level, a stock" if implied == "stock" else
               f"read: {on} adds up {'the days the rows hold' if on == 'each_day' else 'the time the rows hold' if on == 'duration' else 'the rows that start or end in the row' if on in ('started', 'ended') else 'the rows held on any day of the row'}: not a level on one day")
        raise ModelError(f"measure {name}: kind: {kind}, but {why}; leave kind out (a state's reading says it)")
    return kind


def stock_said(x: Measure) -> str:
    """How the model says a base measure is a stock: its `kind`, or its reading."""
    return f"read: {x.on}" if x.on in STOCK_READS else "kind: stock"


def kind_of(model: Model, name: str, mods: tuple[str, ...] = (), seen: tuple[str, ...] = ()) -> Kind | None:
    """The kind of a reference's value; None when the engine cannot tell (a ratio, a product, a mix of kinds). A share
    or a relative change is a ratio; a nested measure's average, minimum, maximum or quantile has the kind of its values,
    its sum too unless the groups are periods of time (a stock summed per day is a flow: stock-days), its count is a flow;
    a formula that adds or subtracts measures of one kind (and numbers) has that kind."""
    if any(is_share(m) or compare_of(m) == "relative_change" for m in mods) or name in seen:
        return None
    x = model.measures[name]
    if x.funnel:
        return "flow"
    if x.base:
        return x.kind
    if x.nested:
        try:
            ref = parse_reference(str(x.of), frozenset(model.measures))
        except FormulaError:
            return None
        inner = None if ref is None else kind_of(model, ref.name, tuple(ref.mods), (*seen, name))
        if x.agg == "count":
            return "flow"
        if x.agg == "sum":
            return "flow" if inner == "stock" and any(model.calendar.unit(p) or p in model.steps or p in model.axes for p in x.pers) else inner
        return None if x.agg == "stddev" else inner
    try:
        f = parse_formula(str(x.expr), frozenset(model.measures))
    except FormulaError:
        return None
    if not f.refs or not all(_linear(n) for n in f.tree.walk()):
        return None
    kinds = {kind_of(model, r.name, tuple(r.mods), (*seen, name)) for r in f.refs}
    return kinds.pop() if len(kinds) == 1 else None


def over_time(model: Model, key: str) -> bool:
    """Whether a key of `per` (of `by`) groups the days of a period longer than one day: a calendar period from a week
    up, a step of life of more than one day, a week of a second time axis. A cohort key groups entities, not days."""
    if (unit := model.calendar.unit(key)) is not None:
        return unit != "day"
    if key in model.steps:
        return model.steps[key] != 1
    if key in model.axes:
        return model.axes[key][1] == "week"
    return False


def check_kinds(model: Model) -> None:
    """A nested sum of a rate is refused, and one of a stock per a period of time longer than a day (2.2 of the review of
    21 Dec 2026: the closing tickets of three months added up for a quarter). Per day it is stock-days (`read: each_day`)."""
    for x in model.measures.values():
        if not x.nested or x.agg != "sum":
            continue
        ref = parse_reference(str(x.of), frozenset(model.measures))
        assert ref is not None          # checked by _check_nested
        kind = kind_of(model, ref.name, tuple(ref.mods))
        if kind == "rate":
            raise ModelError(f"measure {x.name}: a sum of {x.of}, a rate (a value per unit): a rate does not add up (Lenz and Shoshani 1997, "
                             f"figure 8); take avg, min, max or a quantile of it per {', '.join(x.pers)}")
        if kind == "stock" and (long := [p for p in x.pers if over_time(model, p)]):
            raise ModelError(f"measure {x.name}: a sum of {x.of}, a stock ({_said(model, ref.name)}: a level on a day), per {long[0]}: it adds up "
                             f"the level of each {long[0]} over time, which means nothing (Lenz and Shoshani 1997, figure 7); take avg, min or "
                             f"max per {long[0]} (the average level), or per: day (the sum over days: stock-days, as read: each_day)")


def _said(model: Model, name: str) -> str:
    """How the model says a measure is a stock: the first base measure under it that is one."""
    x = model.measures[name]
    if x.base:
        return stock_said(x)
    return next((f"{n}: {stock_said(model.measures[n])}" for n, _ in refs_under(model, name) if model.measures[n].base
                 and model.measures[n].kind == "stock"), "kind: stock")
