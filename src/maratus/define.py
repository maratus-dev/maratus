"""A request's `define`: measures of one request, made from the model's parts only (docs/design/define.md), and groups of entities by what
they did in a window (define_dimensions.py).

    "define": {"brands_bought": {"agg": "count_distinct", "of": "brand", "fact": "purchases"},
               "revenue_b2b": {"of": "revenue", "filters": {"segment": ["b2b"]}}}

A definition names a base measure of the model (its values, its own `where` kept, the definition's filters added), a dimension
(its value on each row of `fact`) or nothing (the rows of `fact`), an aggregation from a list and conditions written as
the request's `filters`; with `per`, it is a nested measure. It never takes SQL: names are checked against the
model, values reach SQL as escaped literals. Each definition is written as an entry of the model's `measures:` (entry)
and built by the loader's own code for an entry (model/load_measures.py `_measure`), so it passes every check a model's measure
passes; the request's model then holds it as any other measure (request_paths adds it), and the answer says so (note).
"""
from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Any, TypeVar

import yaml

from .define_dimensions import among_names, built, dimension_parts, entry_of, is_dimension, known_measure, words
from .errors import Conflict, QueryError, UnknownKey, UnknownMeasure, _dimension_words, _measure_words, _suggest
from .filter_tree import FilterTree, parse_filter_tree
from .formula import REF, WORDS, FormulaError, dimensions_of, is_name, parse_formula
from .misread import rows_first
from .model import (
    AGGS,
    IDENT,
    NESTED_AGGS,
    Bins,
    Counting,
    Measure,
    Model,
    ModelError,
    Peers,
    _check_nested,
    check_formulas,
    check_kinds,
    check_units,
    known_agg,
)
from .model.checks import _measure_dimension
from .model.durations import written_agg
from .model.lives import check_lives
from .model.load import _measure, value_links
from .model.private import COUNTS, counts_private
from .model.rounding import COUNTED
from .notes import Note
from .renamed import key_now, sql_refused
from .request_filters import filter_names
from .sqltree import duckdb_text

T = TypeVar("T")

DEFINE_KEYS = ("of", "agg", "fact", "filters", "per", "measure", "period", "bins", "peers", "description")
DATE_AGGS = ("count", "count_distinct", "min", "max")       # what a dimension whose values are dates takes
RESERVED = ("is_total", "is_other", "is_forecast", "is_estimate", "is_few_sampled")   # columns an answer adds (request.TOTAL ...)


@dataclass(frozen=True, slots=True)
class Defined:
    """A definition of a request, its names checked against the model: what it aggregates (`of`), how (`agg`, as
    written), over which rows (`fact`, `filters`), per what (`per`: a nested measure). With a `period` it is a dimension, a value per
    entity: of `measure` (in `bins`), or the model's dimension `of` read in that window."""
    name: str
    of: str | None = None
    agg: str | None = None
    fact: str | None = None
    filters: FilterTree | None = None
    per: tuple[str, ...] = ()
    description: str = ""
    measure: str | None = None
    period: Counting | None = None
    bins: Bins = ()
    peers: Peers | None = None

    def text(self, measures: Collection[str] = (), whose: str = "entity") -> str:
        """In words, for the note: `count_distinct of brand over purchases`, `revenue where segment in (b2b)`, `max of the
        values of revenue`; `measures`: the names `of` may give that are measures (else a dimension)."""
        if self.period is not None:
            what = words(self, whose)
        elif self.per:
            what = f"{self.agg} of {self.of} per {', '.join(self.per)}"
        elif self.of is None:
            what = f"count of {self.fact}"
        elif self.of in measures:
            what = f"{self.agg} of the values of {self.of}" if self.agg else self.of
        else:
            what = f"{self.agg} of {self.of} over {self.fact}"
        return what + (f" where {self.filters.text()}" if self.filters else "")


def parse_define(model: Model, spec: Any, day: dt.date | None = None) -> tuple[Defined, ...]:
    """The request's `define`, its shape and names checked (what a definition makes is checked by with_defined); `day`: the request's as_of,
    what a relative period of a definition counts back from (the model's default when None)."""
    if spec is None:
        return ()
    if not isinstance(spec, dict) or not all(isinstance(d, dict) for d in spec.values()):
        raise QueryError('define: expected a mapping of name -> definition ({"brands_bought": {"agg": "count_distinct", "of": "brand", '
                         '"fact": "purchases"}})')
    groups = {name: _parsed(model, name, d, day) for name, d in spec.items() if is_dimension(d)}
    if groups:                  # the measures' conditions may read them
        own = {n: x for n, x in model.dimensions.items() if n not in model.defined}
        model = replace(model, dimensions={**own, **built(replace(model, dimensions=own), groups.values())}, defined=(*model.defined, *groups))
    return tuple(groups[name] if name in groups else _parsed(model, name, d, day) for name, d in spec.items())


def _parsed(model: Model, name: Any, d: dict[str, Any], day: dt.date | None) -> Defined:
    _name(model, name)
    at = f"define.{name}"
    if unknown := [k for k in d if k not in DEFINE_KEYS]:
        if now := key_now("definition", str(unknown[0])):
            raise UnknownKey(f"{at}: {sql_refused(d.get('where')) or now}")
        raise UnknownKey(f"{at}: unknown key {str(unknown[0])!r}: {', '.join(DEFINE_KEYS)} (a definition takes no SQL)",
                         _suggest(str(unknown[0]), {k: k for k in DEFINE_KEYS}))
    of, agg, fact, description = d.get("of"), d.get("agg"), d.get("fact"), d.get("description", "")
    if is_dimension(d):
        measure, of, period, bins, peers = dimension_parts(model, at, d, day)
        if not isinstance(description, str):
            raise QueryError(f"{at}.description: expected a text")
        return Defined(name, of, description=description, measure=measure, period=period, bins=bins, peers=peers)
    if "bins" in d:
        raise QueryError(f"{at}.bins: the bins of a measure's value per entity: beside `measure`")
    if "peers" in d:
        raise QueryError(f"{at}.peers: the entities whose values of a measure are put together: beside `measure`")
    for key, v in (("of", of), ("agg", agg), ("fact", fact)):
        if v is not None and (not isinstance(v, str) or not v.strip()):
            raise QueryError(f"{at}.{key}: expected a name, not {v!r}")
    if not isinstance(description, str):
        raise QueryError(f"{at}.description: expected a text")
    if fact is not None and (fact not in model.facts or model.facts[fact].of is not None):
        raise QueryError(f"{at}.fact: unknown fact {fact!r}", _suggest(fact, {f: f for f, x in model.facts.items() if x.of is None}))
    per = d.get("per")
    pers = tuple(per) if isinstance(per, list) else (per,) if per is not None else ()
    if per is not None and (not pers or not all(isinstance(p, str) and IDENT.fullmatch(p) for p in pers)):
        raise QueryError(f"{at}.per: entity, a dimension, a calendar grain, a cohort key or a step of life, or a list of them (as a nested measure's)")
    filters = None if d.get("filters") is None else parse_filter_tree(model, d["filters"], f"{at}.filters")
    return Defined(name, of, agg, fact, filters, pers, description)


def _name(model: Model, name: Any) -> None:
    """A definition's name: a name, not a word of SQL or of the calculations, not a name of the model."""
    if not isinstance(name, str) or not IDENT.fullmatch(name):
        raise QueryError(f"define: {name!r} must be a name: letters, digits and _")
    if not is_name(name) or name.lower() in WORDS:
        raise QueryError(f"define: {name!r} is a word of SQL or of the calculations over the rows: give the definition another name")
    kinds = (("measure", [n for n in model.measures if n not in model.defined]), ("dimension", [n for n in model.dimensions if n not in model.defined]), ("modifier", model.modifiers),
             ("parameter", model.parameters), ("key of an axis", model.axes), ("column of an answer", RESERVED))
    if kind := next((k for k, names in kinds if name in names), None):
        raise QueryError(f"define.{name}: {name} is already a {kind} of the model: give the definition a new name (a request does not "
                         f"redefine the model's names)")


def names(spec: Any) -> list[str]:
    """The names a raw `define` reads (its `of`, its `measure`, the dimensions of its `filters`), for the paths of a request; a malformed
    one gives what it can, parse_define refuses it."""
    if not isinstance(spec, dict):
        return []
    return [n for d in spec.values() if isinstance(d, dict) for n in [*(d[k] for k in ("of", "measure") if isinstance(d.get(k), str)), *filter_names(d.get("filters")), *among_names(d)]]


def with_defined(model: Model, defined: tuple[Defined, ...]) -> Model:
    """The model with the request's definitions as measures, and as dimensions those with a `period` (those of an earlier call replaced): each
    measure written as a model entry and built by the loader's code, then checked against the whole model, as a dimension of the model is."""
    if not defined and not model.defined:
        return model
    base = replace(model, measures={n: x for n, x in model.measures.items() if n not in model.defined},
                   dimensions={n: x for n, x in model.dimensions.items() if n not in model.defined}, defined=())
    if not defined:
        return base
    groups = built(base, defined)
    base = replace(base, dimensions={**base.dimensions, **groups})
    made = {name: _checked(name, _measure, name, e, base.facts, base.dimensions) for name, e in entries(base, defined).items()}
    out = replace(base, measures={**base.measures, **made}, defined=(*made, *groups))
    for d in defined:
        if d.measure is not None:
            known_measure(out, d)
    out = replace(out, dimensions={**out.dimensions, **{name: _checked(name, _measure_dimension, out, x) for name, x in groups.items() if x.measure}})
    for name, x in made.items():
        if known_agg(written_agg(x), AGGS) not in COUNTS and counts_private(base, x):
            raise Conflict(f"define.{name}.agg: the values {next(d.of for d in defined if d.name == name)} counts are private (`private` in the model): they are counted "
                           f"({', '.join(COUNTS)}), and {x.agg} would show one")
        _checked(name, _check_nested if x.nested else value_links, out, x)
        f = out.facts[str(x.fact)] if x.base else None
        if f is not None and (far := [d for d in dimensions_of(x.where) if d in out.dimensions and not out.reachable(f, out.dimensions[d])]):
            raise Conflict(f"define.{name}.filters: {f.of or f.name} has no link to {far[0]}")
    try:
        check_formulas(out.measures, out.modifiers, out.dimensions, [*out.own_keys, *out.calendar.keys], tuple(out.entity.anchors) if out.entity else (),
                       out.axes)
        check_units(out.measures, list(made))
        check_kinds(out)
        if groups:
            check_lives(out)
    except ModelError as e:
        raise QueryError(f"define: {str(e).removeprefix('measure ')}") from e
    return out


def _checked(name: str, step: Callable[..., T], *args: Any) -> T:
    """A step of the loader's on a definition, its ModelError as the request's error on that definition."""
    try:
        return step(*args)
    except ModelError as e:
        raise QueryError(f"define.{name}: {str(e).removeprefix(f'measure {name}: ').removeprefix(f'dimension {name}: ')}") from e


def entries(model: Model, defined: tuple[Defined, ...]) -> dict[str, dict[str, Any]]:
    """Each definition of a measure as an entry of the model's `measures:` (docs/design/define.md, "How a definition becomes a model
    entry"): the draft a person adds, and what the loader's code builds."""
    defined = tuple(d for d in defined if d.period is None)
    by = {d.name: d for d in defined}
    out: dict[str, dict[str, Any]] = {}

    def entry(d: Defined, path: tuple[str, ...]) -> dict[str, Any]:
        if d.name in path:
            raise QueryError(f"define.{path[0]}.of: names itself ({' -> '.join([*path, d.name])})")
        if d.name not in out:
            out[d.name] = _entry(model, d, by, lambda o: entry(by[o], (*path, d.name)))
        return out[d.name]
    for d in defined:
        entry(d, ())
    return {d.name: out[d.name] for d in defined}


def _entry(model: Model, d: Defined, by: dict[str, Defined], defined_entry: Any) -> dict[str, Any]:
    at = f"define.{d.name}"
    description = {"description": d.description} if d.description else {}
    if d.per:
        if d.fact is not None or d.filters is not None:
            if d.filters is None:
                raise QueryError(f"{at}: a nested measure counts `of` per group, over the rows of `of`: leave `fact` out")
            raise QueryError(f"{at}: a nested measure counts `of` per group: put the condition on the measure under it, whose fact it has: "
                             f"{rows_first(d.name, d.of, d.agg, d.per)}")
        if d.of is None or d.agg is None:
            raise QueryError(f"{at}: a nested measure takes `of` (a measure, with modifiers: revenue@D30) and `agg` ({', '.join(NESTED_AGGS)})")
        if known_agg(d.agg, NESTED_AGGS) is None:
            raise QueryError(f"{at}.agg: a nested measure's agg is one of {', '.join(NESTED_AGGS)} (q from 0 to 1, e.g. quantile(0.9)), not {d.agg!r}")
        return {"agg": d.agg, "of": d.of, "per": list(d.per) if len(d.per) > 1 else d.per[0], **description}
    where = None if d.filters is None else condition(d.filters)
    if d.agg is not None and known_agg(d.agg, AGGS) is None:
        raise QueryError(f"{at}.agg: one of {', '.join(AGGS)} (q from 0 to 1, e.g. quantile(0.9)), not {d.agg!r}")
    if d.of is None:
        if d.fact is None:
            raise QueryError(f"{at}: give `of` (a measure or a dimension to aggregate), or `fact` (its rows counted)")
        if d.agg not in (None, "count"):
            raise QueryError(f"{at}.agg: {d.agg} aggregates values: name in `of` a measure or a dimension whose values they are (without `of`, "
                             f"count counts the rows of {d.fact})")
        return {"fact": d.fact, "agg": "count", **({"where": where} if where else {}), **description}
    if d.of in model.measures or (d.of in by and not by[d.of].per):
        x = model.measures.get(d.of)
        if x is not None and (not x.base or x.funnel):
            raise QueryError(f"{at}.of: {d.of} is {_not_base(x)}")
        return {**_of_measure(model, d, defined_entry(d.of) if x is None else measure_entry(model, x), where), **description}
    if d.of in model.dimensions:
        return {**_of_dimension(model, d, where), **description}
    if d.of in by:
        raise QueryError(f"{at}.of: {d.of} is a nested measure of the request; its values are no rows of a fact (name it in a nested definition's of)")
    raise UnknownMeasure(f"{at}.of: unknown measure or dimension {d.of!r} (a definition's of names a base measure or a dimension, without modifiers; "
                         f"with per, a reference)", _suggest(d.of, {**_measure_words(model), **_dimension_words(model, calendar=False)}))


def _not_base(x: Measure) -> str:
    """Why a measure is no base measure a definition can copy: in words, with what to do instead."""
    if x.funnel:
        return "a funnel's step: its rows are journeys, not rows of a fact"
    if x.nested:
        return "a nested measure: its values are those of its groups, no rows of a fact; define a nested measure with per instead"
    return "a formula over measures: define its base measures (filtered) and write the formula in formulas, or name it with a @modifier"


COUNTED_DAYS = re.compile(r"CASE WHEN \((.*)\) IS NOT NULL THEN 1 ELSE 0 END", re.DOTALL)   # a count read by days, as the loader writes it


def measure_entry(model: Model, x: Measure) -> dict[str, Any]:
    """A base measure of the model written back as its entry (the keys the loader reads; a count read by days as written,
    not as the sum the loader makes of it)."""
    f = model.facts[str(x.fact)]
    agg, expr = written_agg(x), x.expr
    if x.on in ("each_day", "average") and agg == "sum" and expr is not None and (expr == "1" or COUNTED_DAYS.fullmatch(expr)):
        agg, expr = "count", None if expr == "1" else COUNTED_DAYS.fullmatch(expr)[1]   # type: ignore[index]
    out: dict[str, Any] = {"fact": f.of or f.name, **({"date": x.date} if x.date else {}), **({"via": dict(x.via)} if x.via else {}), "agg": agg, **({"expr": expr} if expr is not None else {})}
    out.update({k: v for k, v in (("where", x.where),
                                  ("read", None if x.on in (None, "closing") else x.on), ("guard", x.guard)) if v})
    if not x.life:
        out["life"] = False
    if x.at is not None:
        out["at"] = f"{x.at // 60:02d}:{x.at % 60:02d}"
    if x.on == "duration":
        out |= {"unit": x.unit, **({"merge_overlaps": x.merge_overlaps} if x.merge_overlaps else {})}
    if x.ended_by is not None:
        out["ended_by"] = x.ended_by
    if x.one_entity_per_value:
        out["one_entity_per_value"] = True
    if x.places is not None:
        out["round"] = x.places
    if x.caveat:
        out["caveat"] = x.caveat
    return out


def _of_measure(model: Model, d: Defined, e: dict[str, Any], where: str | None) -> dict[str, Any]:
    """A definition of a base measure: its entry with `agg` and the condition added."""
    at, of = f"define.{d.name}", str(d.of)
    if d.fact is not None and d.fact != e["fact"]:
        raise Conflict(f"{at}.fact: {of} counts {e['fact']}, not {d.fact}")
    out = dict(e)
    if d.agg is not None and known_agg(d.agg, AGGS) != e["agg"]:
        if "expr" not in e:
            raise Conflict(f"{at}.agg: {of} counts rows and has no value to {d.agg}; name a dimension in of (with fact {e['fact']})")
        out["agg"] = d.agg
        if known_agg(d.agg, AGGS) in COUNTED:      # a whole number: nothing of the measure's `round` is left
            out.pop("round", None)
    elif where is None:
        raise QueryError(f"{at}: the same as {of}: name {of} itself (a definition adds `filters` or another `agg`)")
    if where is not None:
        out["where"] = f"({e['where']}) AND ({where})" if e.get("where") else where
    if out.get("guard"):
        out["guard"] = _guard(str(out["guard"]), of, d.name, model, out)
    return out


def _guard(text: str, of: str, name: str, model: Model, e: dict[str, Any]) -> str:
    """The guard of the measure a definition copies, the measure itself named as the definition: a guard reads the measure's
    own value, and the definition's is its own."""
    try:
        f = parse_formula(text, frozenset([*model.measures, name]))
    except FormulaError:
        return text
    if not any(r.name == of for r in f.refs):
        return text
    refs = ["@".join([name if r.name == of else r.name, *r.mods]) for r in f.refs]
    return re.sub(rf"{REF}(\d+)", lambda m: refs[int(m[1])], f.tree.sql())


def _of_dimension(model: Model, d: Defined, where: str | None) -> dict[str, Any]:
    """A definition of a dimension: its value on each row of `fact`, aggregated."""
    at, of = f"define.{d.name}", str(d.of)
    if d.fact is None:
        raise QueryError(f"{at}.fact: the fact whose rows give {of} its values ({', '.join(f for f, x in model.facts.items() if x.of is None)})")
    if d.agg is None:
        raise QueryError(f"{at}.agg: how to aggregate {of}: {', '.join(AGGS)}")
    dim, fact = model.dimensions[of], model.facts[d.fact]
    if not model.reachable(fact, dim):
        raise Conflict(f"{at}.of: {d.fact} has no link to {of}")
    if model.many(fact, dim) and known_agg(d.agg, AGGS) != "count_distinct":
        raise Conflict(f"{at}.agg: {of} has several values per row of {d.fact} (through a bridge): count_distinct counts them, {d.agg} is not "
                       f"taken; else it is a breakdown or a filter, not a value of a row")
    if dim.value_type == "date" and d.agg not in DATE_AGGS:
        raise QueryError(f"{at}.agg: {of}'s values are dates: {', '.join(DATE_AGGS)}, not {d.agg}")
    return {"fact": d.fact, "agg": d.agg, "expr": f"{{{of}}}", **({"where": where} if where else {})}


def condition(w: FilterTree) -> str:
    """The condition as a model writes one: SQL over `{dimension}` placeholders, the values as literals (allowed.py)."""
    from .dialect import dialect
    if w.match is not None:
        d, allowed = w.match
        text = duckdb_text(allowed.sql_t(f"{{{d}}}", dialect(None)))
        return f"every({text})" if allowed.every else text
    return f" {w.join.upper()} ".join(f"({condition(p)})" for p in w.parts)


def note(model: Model, defined: tuple[Defined, ...]) -> Note:
    """The note of an answer with definitions: each in words, in no model."""
    whose = f"{model.entity.key} of {model.entity.name}" if model.entity else "entity"
    return Note("DEFINED", ", ".join(f"{d.name} ({d.text(model.measures, whose)})" for d in defined) + (": defined by the request, in no model; no one owns "
                + ("this definition" if len(defined) == 1 else "these definitions") + " yet (the command `define` writes them for the model)"))


def draft(model: Model, body: dict[str, Any]) -> str:
    """The request's definitions as entries of the model's `measures:` and `dimensions:`, in YAML, in the model's own text (its expressions
    as written, not as read in a request's time zone): for a person to add to the model."""
    from .request import entity_of, request_paths, with_entity
    from .request_model import asked_on
    if not isinstance(body, dict) or not body.get("define"):
        raise QueryError("define: the request defines no measure")
    model = with_entity(model, entity_of(body))
    request_paths(model, body)              # refused as the request would be
    base = request_paths(model.unzoned or model, {k: v for k, v in body.items() if k not in ("define", "timezone")})
    defined = parse_define(base, body["define"], asked_on(base, body))
    made = with_defined(base, defined)
    dimensions = {d.name: entry_of(made.dimensions[d.name]) for d in defined if d.period is not None}
    lines = ["# Defined by a request: add them to the model, each with a description that says what it means."]
    for section, found in (("measures", entries(replace(base, dimensions=made.dimensions), defined)), ("dimensions", dimensions)):
        if found:
            lines += [f"{section}:", *(f"  {name}: {{" + ", ".join(f"{k}: {_scalar(v)}" for k, v in e.items()) + "}" for name, e in found.items())]
    return "\n".join(lines) + "\n"


PLAIN = re.compile(r"[A-Za-z_][\w.@()]*(?: [\w.@()]+)*")     # a text YAML reads back as written inside a flow mapping


def _scalar(v: Any) -> str:
    """A value of an entry in YAML's flow style: plain where YAML reads it back as written, else as JSON (double quotes)."""
    if isinstance(v, str) and PLAIN.fullmatch(v) and yaml.safe_load(f"{{k: {v}}}") == {"k": v}:
        return v
    return json.dumps(v, ensure_ascii=False)


__all__ = ["DEFINE_KEYS", "Defined", "condition", "draft", "entries", "names", "note", "parse_define", "with_defined"]
