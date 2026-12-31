"""A parameter read in the model's SQL (Looker's `{% parameter %}`, written `{report_currency}`): in a dimension's expr, a
base measure's expr and where, and a filter modifier's where it is the request's value of the parameter, the default
when the request gives none, as an escaped literal. The value never becomes a name: a dimension that picks a column
picks it with a CASE over the literal, among the columns the model writes (docs/design/parameters.md).

It is read too where no literal of SQL stands: as a number of a formula over measures and of the modifiers written in it
(`revenue@D{window}`), in the `of` of a nested measure, as a funnel's `within` (`"{window} days"`), and as the `drop_above`, `drop_below`
or `drop_largest` of a trim or the `quantile` of a cap. Such a parameter lists its `values`: the model is checked with each of them when it is loaded,
and read again with the request's (`placed`, `again`).

The model is read once with a marker literal where each `{parameter}` is; `bind` writes the values over the markers
(the defaults when the model is built, the request's values for a request), so every place that reads the SQL of a
dimension, a measure or a modifier reads a plain literal."""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass, replace
from typing import Any

from .objects import Model, ModelError, Placed

Scalar = str | int | float | bool

MARK = "__maratus_parameter_{}__"
MARKED = re.compile(r"'__maratus_parameter_([A-Za-z_][A-Za-z0-9_]*)__'")
PLACES = (("measures", ("expr", "where")), ("modifiers", ("where",)))


def marked(raw: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """The raw model with `{parameter}` in the places that read one replaced by its marker literal: the expr of a
    dimension of a table, the expr and where of a base measure, the where of a filter modifier."""
    if not names:
        return raw
    pattern = re.compile(r"\{(" + "|".join(map(re.escape, names)) + r")\}")

    def mark(text: Any) -> Any:
        return pattern.sub(lambda m: "'" + MARK.format(m[1]) + "'", text) if isinstance(text, str) else text
    out = dict(raw)
    dims = raw.get("dimensions")
    if isinstance(dims, dict):
        out["dimensions"] = {n: {**v, "expr": mark(v["expr"])} if isinstance(v, dict) and "expr" in v and "table" in v
                             and not {"measure", "fact", "facts"} & set(v) else v for n, v in dims.items()}
    for section, keys in PLACES:
        items = raw.get(section)
        if isinstance(items, dict):
            out[section] = {n: {**v, **{k: mark(v[k]) for k in keys if k in v}}
                            if isinstance(v, dict) and (section != "measures" or "fact" in v) else v for n, v in items.items()}
    return out


def placed(raw: dict[str, Any], values: Mapping[str, Scalar]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The raw model with the values given (else the defaults) of its parameters where no marker can stand, and the parameters read there: the
    formula of a derived measure, the `of` of a nested one, a funnel's `within`, the numbers of a trim or a cap."""
    params = raw.get("parameters")
    known = {p: values.get(p, x["default"]) for p, x in params.items() if isinstance(p, str) and isinstance(x, dict)
             and isinstance(x.get("default"), (str, int, float, bool))} if isinstance(params, dict) else {}
    if not known:
        return raw, ()
    pattern, read = re.compile(r"\{(" + "|".join(map(re.escape, known)) + r")\}"), dict[str, None]()

    def write(text: Any) -> Any:
        def value(m: re.Match[str]) -> str:
            read[m[1]] = None
            return _after(m.string[:m.start()], literal(known[m[1]]))
        return pattern.sub(value, text) if isinstance(text, str) else text

    def number(text: Any) -> Any:                       # `drop_above: "{quantile}"`: the number itself, not a text
        if isinstance(text, str) and (m := pattern.fullmatch(text.strip())):
            read[m[1]] = None
            return known[m[1]]
        return text

    def entries(section: str, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        if isinstance(items := raw.get(section), dict):
            out[section] = {n: {**v, **change(v)} if isinstance(v, dict) else v for n, v in items.items()}
    out = dict(raw)
    entries("measures", lambda v: {"of": write(v["of"])} if "of" in v else {"expr": write(v["expr"])} if "expr" in v and not {"fact", "agg"} & set(v) else {})
    entries("funnels", lambda v: {"within": write(v["within"])} if "within" in v else {})
    entries("modifiers", lambda v: {k: {**v[k], **{n: number(v[k][n]) for n in ("drop_above", "drop_below", "drop_largest", "quantile") if n in v[k]}}
                                    for k in ("trim", "cap") if isinstance(v.get(k), dict)})
    return (out, tuple(read)) if read else (raw, ())


def _after(before: str, text: str) -> str:
    """A literal after the text before it: a negative number after a minus is kept apart (`x -{p}`: two minus signs side by side begin a comment)."""
    return f" {text}" if text.startswith("-") and before.endswith("-") else text


def literal(v: Scalar) -> str:
    """The SQL literal of a value (checked by the request, or a model's default)."""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + v.replace("'", "''") + "'"


def reads(text: str | None) -> tuple[str, ...]:
    """The parameters a text of the model (as built, before the values are written) reads."""
    return tuple(dict.fromkeys(MARKED.findall(text or "")))


def _write(obj: Any, values: dict[str, str]) -> Any:
    if isinstance(obj, str):
        return MARKED.sub(lambda m: _after(obj[:m.start()], values[m[1]]), obj) if "__maratus_parameter_" in obj else obj
    if isinstance(obj, Model):
        changed = {f.name: _write(getattr(obj, f.name), values) for f in fields(obj) if f.name not in ("unzoned", "unbound", "entities", "placed")}
        return replace(obj, **changed)
    if is_dataclass(obj) and not isinstance(obj, type):
        changed = {f.name: v for f in fields(obj) if f.init and (v := _write(getattr(obj, f.name), values)) is not getattr(obj, f.name)}
        return replace(obj, **changed) if changed else obj
    if isinstance(obj, dict):
        new = {k: _write(v, values) for k, v in obj.items()}
        return obj if all(new[k] is v for k, v in obj.items()) else new
    if isinstance(obj, tuple) and not hasattr(obj, "_fields"):
        items = tuple(_write(v, values) for v in obj)
        return obj if all(a is b for a, b in zip(items, obj, strict=True)) else items
    return obj


def bind(written: Model, values: dict[str, Scalar]) -> Model:
    """The model as written (with the markers) with each parameter's value in their place: the given one, else the
    default. `unbound` keeps the model as written, for a request that chooses another value."""
    lits = {p: literal(values.get(p, x.default)) for p, x in written.parameters.items()}
    out: Model = _write(written, lits)
    return replace(out, unbound=written)


def check_default(name: str, default: Any) -> None:
    if isinstance(default, float) and not math.isfinite(default):
        raise ModelError(f"parameter {name}: `default` is a finite number, not {default!r}")


def at_values(model: Model, values: dict[str, Any]) -> Model:
    """The model with the request's values of its parameters where it reads them (`{report_currency}`): as it is when it
    reads none or the request chooses the defaults. In the model's zone (or the request's: the written model is read
    in it again)."""
    from .zones import with_zones
    chosen = {p: v for p, v in values.items() if p in model.parameters and isinstance(v, (str, int, float, bool))
              and v != model.parameters[p].default}
    if model.placed is not None and any(p in model.placed.names for p in chosen):
        base = again(model, model.placed, chosen)
    elif model.unbound is not None and chosen:
        base = bind(model.unbound, chosen)
    else:
        return model
    signs = {n: replace(x, never_negative=True) for n, x in base.measures.items() if not x.never_negative and n in model.measures
             and model.measures[n].never_negative}          # what the data profile found of the sums (noise_range.signed)
    base = replace(base, measures={**base.measures, **signs}) if signs else base
    if not base.zoned and not base.row_zones:
        return base
    return replace(with_zones(replace(base, timezone=model.timezone)), unzoned=base)


def again(model: Model, at: Placed, chosen: dict[str, Scalar]) -> Model:
    """The model read again with the values chosen where no marker can stand, then written over its markers: what a request
    does not read of it (its saved requests, controls, experiments) is the model's own."""
    found = _read(at, chosen)
    found = found.unzoned or found
    if found.unbound is not None:
        found = bind(found.unbound, chosen)
    return replace(found, entities=model.entities, saved=model.saved, controls=model.controls, experiments=model.experiments, trials=model.trials, trial=model.trial,
                   repeats=model.repeats, rewritten=model.rewritten, numbers=model.numbers)


def check_placed(model: Model, at: Placed) -> Model:
    """The model with its parameters read where no marker can stand, each value they list tried: a value the model cannot be read with (a window
    of 0 days) is refused when the model is loaded, not when a request chooses it."""
    for p in at.names:
        x = model.parameters[p]
        if not x.values:
            raise ModelError(f"parameter {p}: a formula, a funnel's within or a trim reads {{{p}}}, so it lists its `values` "
                             f"(values: [{x.default!r}, ...]): the model is checked with each of them")
        for v in x.values:
            if v != x.default:
                try:
                    _read(at, {p: v})
                except ModelError as e:
                    raise ModelError(f"{e} (with the parameter {p} = {v!r}, one of its `values`)") from e
    return replace(model, placed=at)


def _read(at: Placed, values: dict[str, Scalar]) -> Model:
    """The model's text read with these values, for the entity it was read for, without what no request reads: its saved requests, controls and
    experiments, each compiled when the model is loaded."""
    from .load import _build  # it imports this module
    return _build({k: v for k, v in at.raw.items() if k not in ("saved", "controls", "experiments")}, at.chosen, alone=True, lost=at.lost, values=values)
