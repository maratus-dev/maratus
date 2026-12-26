"""Loading `modifiers`: filter, trim and cap, and the `per` a trim or a cap ranks by."""
from __future__ import annotations

import difflib
import re
from typing import Any

from ..formula import fill
from .checks import _condition
from .keys import MODEL_KEYS, _allowed, _mapping, _quantile
from .objects import Dimension, Fact, Measure, Model, ModelError, Modifier
from .refs import LIFE, RANKABLE, SHARE, WITH_ARGS, calendar_name
from .tables import _own_table


def _modifiers(raw: dict[str, Any], measures: dict[str, Measure], facts: dict[str, Fact], dimensions: dict[str, Dimension]) -> dict[str, Modifier]:
    """`modifiers`, each checked on its own."""
    modifiers: dict[str, Modifier] = {}
    for name, v in _mapping(raw.get("modifiers"), "modifiers").items():
        kind = next((k for k in ("trim", "cap") if isinstance(v, dict) and k in v), "filter")
        v = _mapping(v, f"modifier {name}", MODEL_KEYS[f"{kind} modifier"])
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
            raise ModelError(f"modifier {name!r}: use letters, digits and underscores")
        if LIFE.fullmatch(name) or name.lower() in (SHARE, *WITH_ARGS):
            raise ModelError(f"modifier {name}: the name is reserved (life windows D<n> / DAY<n> / life(a, b), shift, total, by, "
                             f"ignore, last, to_date, anchor, each, share, delta, relative_change)")
        if name in dimensions or calendar_name(name):          # share(paid) is read either way
            raise ModelError(f"modifier {name}: a dimension has the same name, and @share({name}) would mean two things; rename one of them")
        if kind == "cap":
            spec = _mapping(v["cap"], f"modifier {name}: cap", MODEL_KEYS["cap"])
            ranked = measures.get(spec.get("measure", ""))
            if ranked is None or not ranked.base or ranked.agg not in RANKABLE or (facts[str(ranked.fact)].entity is None and spec.get("per", "entity") == "entity"):
                raise ModelError(f"modifier {name}: cap.measure must be a sum or count measure of a fact with an entity (or with `per`, of a fact "
                                 f"that reaches that dimension)")
            if spec.get("quantile") is None:
                raise ModelError(f"modifier {name}: cap needs quantile, the one each entity's {ranked.name} is capped at (0.99)")
            mod = Modifier(name, "cap", measure=ranked.name, quantile=_quantile(spec["quantile"], f"modifier {name}: cap.quantile"), per=_ranked_per(spec, name, "cap", dimensions),
                           description=str(v.get("description", "")))
        elif kind == "trim":
            spec = _mapping(v["trim"], f"modifier {name}: trim", MODEL_KEYS["trim"])
            ranked = measures.get(spec.get("measure", ""))
            if ranked is None or not ranked.base or ranked.agg not in RANKABLE or (facts[str(ranked.fact)].entity is None and spec.get("per", "entity") == "entity"):
                raise ModelError(f"modifier {name}: trim.measure must be a sum or count measure of a fact with an entity (or with `per`, of a fact "
                                 f"that reaches that dimension)")
            drop_largest = spec.get("drop_largest")
            if drop_largest is not None and (isinstance(drop_largest, bool) or not isinstance(drop_largest, int) or drop_largest < 1):
                raise ModelError(f"modifier {name}: trim.drop_largest must be a positive integer")
            unranked = spec.get("unranked", "keep")
            if unranked not in ("keep", "drop"):
                raise ModelError(f"modifier {name}: trim.unranked: expected keep (the rows without an entity, which no trim ranks, are kept) or drop "
                                 f"(left out), not {unranked!r}")
            mod = Modifier(name, "trim", measure=ranked.name, drop_above=_quantile(spec.get("drop_above"), f"modifier {name}: trim.drop_above"),
                           drop_below=_quantile(spec.get("drop_below"), f"modifier {name}: trim.drop_below"), drop_largest=drop_largest,
                           per=_ranked_per(spec, name, "trim", dimensions), unranked="drop" if unranked == "drop" else "keep", description=str(v.get("description", "")))
            if mod.drop_above is None and mod.drop_below is None and mod.drop_largest is None:
                raise ModelError(f"modifier {name}: trim needs drop_above, drop_below or drop_largest")
            if mod.drop_largest is not None and (mod.drop_above is not None or mod.drop_below is not None):
                raise ModelError(f"modifier {name}: trim takes either drop_largest or quantiles")
        else:
            given = _mapping(v.get("filters"), f"modifier {name}: filters")
            if join := next((k for k in given if k in ("or", "and") and k not in dimensions), None):
                raise ModelError(f"modifier {name}: filters: `{join}` joins conditions in a request; a modifier joins them in its `where` "
                                 "(where: \"{country} = 'DE' OR {channel} = 'paid'\")")
            filters = tuple((d, _allowed(d, vs, f"modifier {name}: filters")) for d, vs in given.items())
            where = v.get("where")
            _condition(where, dimensions, f"modifier {name}: where")
            if where is not None:
                _own_table(fill(str(where), lambda d: f'"__d_{d}"'), None, f"modifier {name}: where",
                           "a modifier applies to every fact: name other tables' columns through {dimension} placeholders")
            mod = Modifier(name, "filter", filters=filters, where=None if where is None else str(where), description=str(v.get("description", "")))
            if not mod.dims:
                raise ModelError(f"modifier {name}: needs `filters`, `where` with a {{dimension}}, `trim` or `cap`")
            for d in mod.dims:
                if d not in dimensions:
                    raise ModelError(f"modifier {name}: unknown dimension {d}")
        modifiers[name] = mod
    return modifiers


def _ranked_per(spec: dict[str, Any], name: str, kind: str, dimensions: dict[str, Dimension]) -> str | None:
    """`per` of a trim or a cap: the dimension whose values are ranked (an order, a seller) instead of the entities."""
    per = spec.get("per")
    if per is None or per == "entity":
        return None
    if not isinstance(per, str) or per not in dimensions:
        close = difflib.get_close_matches(str(per), list(dimensions), n=1)
        raise ModelError(f"modifier {name}: {kind}.per: {per!r} is not a dimension" + (f", did you mean {close[0]}?" if close else "")
                         + " (per: entity, the default, ranks the entities)")
    dim = dimensions[per]
    if dim.measure or dim.state or dim.pick or dim.take or dim.over:
        what = ("a dimension from a measure" if dim.measure else "a first or last value" if dim.take else "a dimension over dimensions" if dim.over
                else "a dimension of a state")
        raise ModelError(f"modifier {name}: {kind}.per: {per} is {what}; a {kind} ranks the values of a dimension of a table (an order, a seller)")
    return per


def _check_ranked_per(model: Model, mod: Modifier) -> None:
    """The measure a trim or a cap ranks by must reach its `per` dimension, once per row (not through a bridge)."""
    if mod.per is None or mod.measure is None:
        return
    f, dim = model.facts[str(model.measures[mod.measure].fact)], model.dimensions[mod.per]
    if not model.reachable(f, dim):
        raise ModelError(f"modifier {mod.name}: {mod.kind}.per: {mod.measure} (fact {f.name}) has no link to {mod.per}, so it cannot rank its values")
    if model.many(f, dim):
        raise ModelError(f"modifier {mod.name}: {mod.kind}.per: {mod.per} has several values per row of {f.name} (through a bridge); "
                         f"a value ranked is one per row")
