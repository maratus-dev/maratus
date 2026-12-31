"""The reference's own reading of a request's `define` (docs/design/define.md), sharing no code with the engine's
define.py: each definition becomes a measure of the reference's model, as a person would write it in the model's YAML.

- `{of: M, filters: W, agg: A}` with M a base measure: M itself, its own condition AND the definition's, its aggregation
  A when given; its guard read for the definition (the guard's M is the definition).
- `{of: D, fact: F, agg: A, filters: W}` with D a dimension: the value of D on each row of F, aggregated by A.
- `{fact: F, filters: W}`: the rows of F, counted.
- `{of: R, agg: A, per: P}`: the nested measure A of R per P; with A `mix` or `rate`, the sum over P of that part of the change R.
- `{measure: R, period: W, bins: B}`: a dimension, the value of R per entity in the days W; `{of: D, period: W}`: the model's dimension D read
  in the days W. W is as a dimension of the model writes it (two dates, `request`, whole units around the request's period).

The condition W is written here from the request's JSON as SQL with {dimension} placeholders, the way the reference
reads a model's conditions: `in` a listed value, `not` none of them (an empty value passes), `between` closed and open
on a side, `gt`, `lt` strict, `gte`, `lte` not, `starts_with`, `ends_with`, `contains` letters of the text (in small letters both with
`case_sensitive: false`, `in` and `not` too), `empty` a missing value or a present one;
`every` as `every(part)`.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from typing import Any

from maratus.allowed import Allowed
from maratus.model import AroundRequest, Dimension, FixedDates, Measure, Model, QuantileBins


def lit(v: Any) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def leaf(d: str, spec: Any) -> str:
    """One dimension's filter as SQL."""
    spec = spec if isinstance(spec, dict) else {"in": spec}
    listed = lambda key: spec[key] if isinstance(spec[key], list) else [spec[key]]
    v, parts = "{" + d + "}", []
    cased = spec.get("case_sensitive", True)
    text = lambda x: x if cased else f"lower({x})"
    if "in" in spec:
        parts.append(f"{text(v)} IN ({', '.join(text(lit(x)) for x in listed('in'))})")
    if "not" in spec:
        parts.append(f"({v} IS NULL OR {text(v)} NOT IN ({', '.join(text(lit(x)) for x in listed('not'))}))")
    if "between" in spec:
        lo, hi = spec["between"]
        parts += [f"{v} IS NOT NULL"] + ([f"{v} >= {lit(lo)}"] if lo is not None else []) + ([f"{v} <= {lit(hi)}"] if hi is not None else [])
    if "gt" in spec:
        parts.append(f"{v} > {lit(spec['gt'])}")
    if "lt" in spec:
        parts.append(f"{v} < {lit(spec['lt'])}")
    if "gte" in spec:
        parts.append(f"{v} >= {lit(spec['gte'])}")
    if "lte" in spec:
        parts.append(f"{v} <= {lit(spec['lte'])}")
    for word, test in (("starts_with", "starts_with({}, {})"), ("ends_with", "ends_with({}, {})"), ("contains", "strpos({}, {}) > 0")):
        if word in spec:
            parts.append("(" + " OR ".join(test.format(text(f"CAST({v} AS VARCHAR)"), text(lit(t))) for t in listed(word)) + ")")
    if "empty" in spec:
        parts.append(f"{v} IS NULL" if spec["empty"] else f"{v} IS NOT NULL")
    return " AND ".join(f"({p})" for p in parts) or "TRUE"


def condition(node: dict) -> str:
    """The `filters` of a definition (every entry must hold; `and` / `or` of such) as SQL."""
    if set(node) in ({"and"}, {"or"}):
        join = next(iter(node))
        return f" {join.upper()} ".join(f"({condition(p)})" for p in node[join])
    return " AND ".join(every(f"({leaf(d, spec)})", spec) for d, spec in node.items())


def every(text: str, spec: Any) -> str:
    """A part with `every: true` is `every(part)`, as a model's condition writes it (SEMANTICS section 2)."""
    return f"every({text})" if isinstance(spec, dict) and spec.get("every") else text


def defined(model: Model, define: dict[str, dict]) -> Model:
    """The model with the request's definitions as measures and as dimensions (a definition may name another, in any order)."""
    out = dict(model.measures)
    values = {n: dimension(model, n, s) for n, s in define.items() if "period" in s or "measure" in s}
    todo = {n: s for n, s in define.items() if n not in values}
    model = replace(model, dimensions={**model.dimensions, **values}, defined=tuple(define))
    while todo:
        ready = {n: s for n, s in todo.items() if s.get("of") not in todo or s.get("of") == n}
        if not ready:
            raise ValueError(f"definitions in a circle: {sorted(todo)}")
        for n, s in ready.items():
            out[n] = measure(replace(model, measures=out), n, s)
            del todo[n]
    return replace(model, measures=out)


def dimension(model: Model, name: str, s: dict) -> Dimension:
    """A value per entity of the model's, in the days of the definition."""
    w = s.get("period", "as_of")
    if isinstance(w, list):
        w = FixedDates(*(dt.date.fromisoformat(d) for d in w))
    elif isinstance(w, dict):
        w = AroundRequest(w["unit"], w["from"], w["to"])
    if "of" in s:
        return replace(model.dimensions[s["of"]], name=name, period=w)
    assert model.entity is not None
    b = s.get("bins", ())
    bins = QuantileBins(b["quantiles"], tuple((d, Allowed(one_of=tuple(vs))) for d, vs in b.get("among", {}).items())) if isinstance(b, dict) else tuple(b)
    return Dimension(name, model.entity.table, "", measure=s["measure"], period=w, bins=bins)


def measure(model: Model, name: str, s: dict) -> Measure:
    w = condition(s["filters"]) if s.get("filters") else None
    if s.get("per"):
        per = [s["per"]] if isinstance(s["per"], str) else list(s["per"])
        split = s["agg"] if s["agg"] in ("mix", "rate") else None      # a part of a change, added up over the groups
        return Measure(name, agg="sum" if split else s["agg"], of=s["of"], per=per[0], also=tuple(per[1:]), split=split)
    of = s.get("of")
    if of is None:
        return Measure(name, fact=s["fact"], agg="count", where=w)
    if of in model.measures:
        x = model.measures[of]
        where = f"({x.where}) AND ({w})" if x.where and w else x.where or w
        guard = re.sub(rf"\b{re.escape(of)}\b", name, x.guard) if x.guard else None
        return replace(x, name=name, description="", agg=s.get("agg") or x.agg, where=where, guard=guard, synonyms=(), questions=())
    return Measure(name, fact=s["fact"], agg=s["agg"], expr="{" + of + "}", where=w)
