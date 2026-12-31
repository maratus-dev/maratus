"""The JSON Schema of a request to one model, whole: for a program that checks or generates requests (a form, TypeScript types), every key and every name.
An assistant reads the short one, the rest by topic (topics.py). A list of names stands here once and is referred to: they were repeated in every pattern."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .candidates import candidates_schema
from .catalog_entities import calendar_keys
from .chart import CHART_SCHEMA
from .cube import MAX_SETS
from .fill_values import fill_schema
from .formula_words import FUNCTIONS, SCALARS
from .limits import MAX_LIMIT
from .model import AGGS, DATE_PARTS, PART_RANGE, Model, Parameter, roles
from .model.lives import has_events, reads_lives
from .model.refs import SPLITS
from .model_schema import MEASURED_BINS, PEERS, WINDOW
from .request_filters import JOINS
from .sample_spec import sample_schema
from .sketches import APPROXIMATE_SCHEMA

NAME = "[A-Za-z_][A-Za-z0-9_]*"
MEASURE = rf"{NAME}(?:\.{NAME})?"                   # a step of a funnel: purchase.bought
SORT_PAIR = {"type": "array", "prefixItems": [{"type": "string"}, {"enum": ["asc", "desc"]}], "minItems": 2, "maxItems": 2}
KEY = {"$ref": "#/properties/by/items/anyOf/0"}     # a key of `by`: the names stand there, once
VALUES = {"$ref": "#/$defs/values"}
DATE = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
SPAN = {"type": "array", "items": DATE, "minItems": 2, "maxItems": 2, "description": "from and to, both included"}


def request_schema(model: Model) -> dict[str, Any]:
    """JSON Schema (2020-12) of a request to this model: an agent or a form can only name measures, modifiers and
    dimensions that exist. It checks the shape and the names; whether a combination makes sense (two life windows on
    one measure, a share and a comparison together) is the engine's answer,
    with a QueryError that says why."""
    paths = [p for d in model.dimensions for p in roles(model, d)]       # a dimension through another role of its table
    chosen = [p for p, x in model.parameters.items() if x.values]
    dims = [*model.dimensions, *paths, *calendar_keys(model), *chosen]
    units = [u for u in model.calendar.units if u not in model.dimensions]
    relative = relative_period(model)
    ent = model.entity
    filterable = [*model.dimensions, *paths, *model.axes, *DATE_PARTS, *units, *model.parameters, *JOINS]
    picked = {"entity": {"enum": [ent.name, *model.entities], "description": f"whose lives, cohorts, stages, trims and values per entity the request "
                         f"counts ({ent.name} when absent); a fact's rows are counted whichever is picked"}} if ent and model.entities else {}
    anchor = {"anchor": {"enum": anchors(model), "description": f"the day each entity's life starts, for the whole request: cohorts, `cohort`, "
                         f"life windows, steps of life, stages and trims follow it ({ent.anchor_name or ent.anchor} when absent)"}} if ent and anchors(model) else {}
    joins, joins_defined = ({j: {"type": "array", "minItems": 1, "items": {"$ref": f"#/$defs/{of}"}} for j in JOINS} for of in ("conditions", "conditions of define"))
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Request",                 # the name of the type that json-schema-to-typescript and others generate
        "description": f"A request to the model {model.name}",
        "type": "object",
        "additionalProperties": False,
        "required": ["measures"],
        "$defs": {
            "conditions": {"type": "object", "minProperties": 1, "propertyNames": {"anyOf": [{"$ref": "#/$defs/dimension"}, {"enum": list(JOINS)}]},
                           "additionalProperties": VALUES, "properties": joins},
            # with `define`, which may name dimensions of its own: any name (the engine says which one is unknown)
            "conditions of define": {"type": "object", "additionalProperties": VALUES, "minProperties": 1, "properties": joins_defined},
            "dimension": {"enum": [*model.dimensions, *paths]},
            "values": value_forms(), "texts": text_forms(), "units": _on_axis(), "period": _on_period(),      # what `filters` say of a dimension, once: a model has dozens
            "definition": definition(model)},
        # without `formulas` and `define`, only the model's measures; with them, any name (the engine says which one is unknown);
        "if": {"not": {"anyOf": [{"required": ["formulas"]}, {"required": ["define"]}]}},
        "then": {"properties": {"measures": {"items": {"pattern": rf"^(?:{_alt(model.measures)})(?:@|$)"}}}},
        # a name of `define` with a `period` or a `measure` is a dimension too: without `define`, the model's dimensions only, in modifiers too
        "allOf": [{"if": {"not": {"required": ["define"]}}, "then": {"properties": {
            "measures": {"items": {"pattern": _scoped(model, dims), **({} if "period" in dims else {"not": {"pattern": PERIOD_IN_SCOPE}})}}, "by": {"items": KEY},
            "filters": {"propertyNames": {"anyOf": [{"$ref": "#/$defs/dimension"}, {"enum": [n for n in filterable if n not in model.dimensions and n not in paths]}]}, "properties": joins}}}}],
        "properties": {
            "measures": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "pattern": rf"^{MEASURE}(?:@(?:{_modifiers(model)}))*$"},
                         "description": f"MEASURE@modifier@... (a measure of the model or a name of `formulas` or `define`); {modifier_words(model)}; measures: {', '.join(model.measures)}"},
            "by": {"type": "array", "uniqueItems": True, "items": {"anyOf": [{"enum": dims}, {"type": "string", "pattern": f"^{NAME}$",
                                                                                               "description": "a value per entity of `define`"}]}},
            "period": {"anyOf": [SPAN, relative], "description": "dates of the facts (for life windows and steps of life: the cohort days)"},
            "cohort": {"anyOf": [SPAN, relative], "description": "anchor dates of the entities: which cohorts to count"},
            **picked,
            **anchor,
            "experiment": {**({"enum": list(model.experiments)} if model.experiments else {"not": {}}),
                           "description": "an experiment of the model: a row per variant, each measure per unit exposed from its exposure, its lift against "
                                          "the control with an interval, the sample ratio checked (answered by run; period, totals, sort and limit refused)"},
            "filters": {"type": "object", "additionalProperties": VALUES, "properties": {
                **{d: VALUES for d in [*model.dimensions, *paths]},
                **{k: {"$ref": "#/$defs/units"} for k in model.axes},
                **{p: _on_part(*PART_RANGE[p]) for p in DATE_PARTS},
                **{u: {"$ref": "#/$defs/period"} for u in units},
                **{p: _parameter_schema(x) for p, x in model.parameters.items()}, **joins_defined},
                "description": "dimension -> values: every entry must hold. For conditions over several dimensions, `or` and `and`, each a list of mappings of "
                               "dimension -> values, `or` and `and` again: {\"country\": [\"DE\"], \"or\": [{\"status\": \"new\"}, {\"channel\": \"paid\"}]}. A measure with @ignore(d) "
                               "reads them without their parts on d"},
            "sort": {"anyOf": [{"type": "string"}, SORT_PAIR, {"type": "array", "minItems": 1, "items": SORT_PAIR}],
                     "description": "a requested measure or dimension, and asc or desc (desc by default); or a list of [column, asc | desc], "
                                    "the first deciding first: [[\"revenue\", \"desc\"], [\"country\", \"asc\"]]"},
            "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT},
            "others": {"type": "boolean", "description": "with `limit`: true for one more row over everything it leaves out, its measures counted again "
                                                         "over those rows (never added up), flagged in is_other; with a date in `by` one per period, "
                                                         "`limit` then counting the groups, chosen over the whole request"},
            "as_of": {"anyOf": [DATE, {"const": "data"}],
                      "description": "the last complete day: no row dated after it is read, and it decides which cohorts are old enough (today minus "
                                     f"{model.as_of_lag} day(s) by default); `data`: the last complete day of the data the request reads, "
                                     "which relative periods then count back from"
                                    + (f"; days are those of {model.timezone}" if model.timezone else "")},
            "timezone": {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}$",
                         "description": "an IANA time zone (America/New_York): the days, hours and today of the request are those of its wall clock "
                                        f"({model.timezone or 'UTC'} when absent); the model's columns that hold instants are read there"},
            "guards": {"type": "boolean", "description": "false: the measures without the model's guards"},
            "totals": {"enum": [True, False, "shown"], "description": "one more row, the request without `by`, flagged in is_total: every row, also those `having` "
                                                                      "and `limit` leave out; `shown`: over the rows they keep alone, computed again from their rows"},
            "subtotals": {"anyOf": [{"type": "boolean"}, {"type": "array", "uniqueItems": True, "items": KEY}, {"const": "cube"},
                                    {"type": "array", "uniqueItems": True, "maxItems": MAX_SETS,
                                     "items": {"type": "array", "uniqueItems": True, "minItems": 1, "items": KEY}}],
                          "description": "a subtotal row for each value of these dimensions of `by` (not the last), adding up the dimensions "
                                         "after them, computed again, flagged in is_total_<dimension>; true: every dimension of `by` but the last; "
                                         "\"cube\": a level of subtotal rows for every subset of `by` (SQL's CUBE: totals by rows and by columns), "
                                         f"or a list of subsets ([[\"channel\"]]: a row per channel adding up the other keys), at most {MAX_SETS}; "
                                         "`limit` counts the rows of the breakdown, each with its subtotals"},
            "sort_groups": {"type": "boolean", "description": "with subtotals and `sort` on a measure: the groups of every subtotal ordered by "
                                                             "their subtotal's value (Power BI's matrix), the rows within each by their own"},
            "fill": fill_schema(model),
            "min_group": {"type": "boolean", "description": "false: the small rows as they are, not merged into the row with is_other"},
            "snapshot": {"type": "integer", "minimum": 0,
                         "description": "read the tables as of this snapshot of the data (DuckLake time travel): the same snapshot, the same answer"},
            "known_as_of": {"type": "string",
                            "description": "a moment (2026-04-02T09:30, an offset or the request's time zone; a date alone: the end of that day): "
                                           "each fact's rows loaded by then (its load time), what a report sent then showed; `as_of` is "
                                           "that day less the model's lag when absent"},
            "approximate": APPROXIMATE_SCHEMA,
            "candidates": candidates_schema(model),
            "chart": CHART_SCHEMA,
            "sample": sample_schema(model),
            "intervals": {"oneOf": [{"type": "boolean"}, {"type": "number", "minimum": 0.5, "maximum": 0.999},
                                    {"type": "object", "additionalProperties": False,
                                     "properties": {"level": {"type": "number", "minimum": 0.5, "maximum": 0.999},
                                                    "bootstrap": {"type": "integer", "minimum": 20, "maximum": 1000},
                                                    "scale": {"enum": ["value", "log"]}}}],
                          "description": "true (95 %) or a level (0.9): each measure's interval from the entities' own totals, each entity one draw, in the "
                                         "columns <measure>__low and <measure>__high (of a survey's weighted sums and their ratios, from its replicate weights); a ratio, an average or a comparison (@delta, @relative_change) by the delta "
                                         "method with the covariance of its parts; a comparison whose interval holds 0 is within the noise (note WITHIN_NOISE); "
                                         "{\"bootstrap\": 200}: by the Poisson bootstrap instead (any formula, percentile intervals); "
                                         "{\"scale\": \"log\"}: on the logarithm, for a total or a ratio of a few skewed values"},
            "formulas": {"type": "object", "propertyNames": {"pattern": f"^{NAME}$"}, "additionalProperties": {"type": "string"},
                         "description": "measures of this request: a new name -> arithmetic and comparisons over measures (with modifiers) and numbers (a division by 0 is empty), "
                                        f"with {', '.join(SCALARS)} (empty outside their domain), CASE (its branches may be words: a column of text), BETWEEN, and over the rows of the "
                                        "answer " + "; ".join(f"{f.written}: {f.words}" for f in FUNCTIONS) + "; named in `measures` like a measure"},
            "define": {"type": "object", "propertyNames": {"pattern": f"^{NAME}$"}, "additionalProperties": {"$ref": "#/$defs/definition"},
                       "description": "measures of this request made from the model's parts, no SQL: a new name -> {of, agg, fact, filters, per, description}; "
                                      "of a base measure: its values on the rows `filters` leave, or aggregated another way (agg: max of revenue, "
                                      "the largest order); of a dimension: agg of its value on each row of fact (count_distinct of brand over purchases); "
                                      "fact alone: its rows counted; with per: a nested measure (agg over of per entity, a dimension, a grain). "
                                      "Named in `measures`, formulas and having like a measure, with modifiers; the answer's note DEFINED says it is in no model. "
                                      "Or a value per entity in a window, read in `filters` and `by` like a dimension: {measure, period, bins} (did it in "
                                      "the first quarter and not in the second: {q1: {measure: orders, period: [2026-01-01, 2026-03-31]}, q2: ...}, "
                                      "filters {q1: {gt: 0}, q2: 0}), or {of, period}: a first or last value of the model in that window"},
            "having": {"type": "object", "additionalProperties": having_forms(), "minProperties": 1,
                       "description": "a measure (requested or not: computed, not shown) -> a condition on its value in a row of the answer; "
                                      "a flag (a formula that compares) takes true or false, a payback along a date or a cohort dates (before sort and limit; "
                                      "the totals row is not filtered)"},
        },
    }


def relative_period(model: Model) -> dict[str, Any]:
    """`last 3 months`, `this month`: the words of a period counted back from as_of."""
    units = model.calendar.units
    return {"type": "string", "pattern": rf"(?i)^\s*(?:last\s+(?:[1-9]\d{{0,3}}\s+)?(?:{_spoken(units)})s?|this\s+(?:{_spoken(units[1:])}))\s*$",
            "description": "counted back from as_of: 'last 7 days', 'last 3 months' (complete months), 'this month' (to date)"}


def anchors(model: Model) -> list[str]:
    """The anchors a request may name, of every entity."""
    return list(dict.fromkeys(a for m in (model, *model.entities.values()) if m.entity for a in m.entity.anchors))


def lives(model: Model) -> bool:
    """Whether a measure may take a life window (D7): of an entity's life, or, in a model without an entity, the days old enough."""
    return any(map(reads_lives, (model, *model.entities.values()))) or not model.entity


def text_forms() -> dict[str, Any]:
    """`texts` of the schema's `$defs`: what `starts_with`, `ends_with` and `contains` take, said once."""
    return {"anyOf": [{"type": "string", "minLength": 1}, {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1}],
            "description": "case as written; % and _ are letters"}


def value_forms() -> dict[str, Any]:
    """What `filters` say of a dimension: a value, a list, or a condition (beside `texts`, text_forms)."""
    scalar = {"type": ["string", "number", "boolean"]}
    values = {"anyOf": [scalar, {"type": "array", "items": scalar, "minItems": 1}]}
    text = {"$ref": "#/$defs/texts"}
    return {"anyOf": [values, {"type": "object", "additionalProperties": False, "minProperties": 1, "properties": {
        "in": values, "not": values, "between": {"type": "array", "items": {"type": ["number", "string", "null"]}, "minItems": 2, "maxItems": 2},
        "gt": {"type": ["number", "string"], "description": "strictly above"},
        "gte": {"type": ["number", "string"]},
        "lt": {"type": ["number", "string"], "description": "strictly below"},
        "lte": {"type": ["number", "string"]},
        "starts_with": text, "ends_with": text, "contains": text, "case_sensitive": {"type": "boolean", "description": "false: texts match in any case"},
        "empty": {"type": "boolean"},
        "every": {"type": "boolean", "description": "true: each value of a row passes (a bridge gives several), not one"}}}]}


def having_forms() -> dict[str, Any]:
    """What `having` says of a measure. true, false: a flag; a date (YYYY-MM-DD): a payback along a date or a cohort, whose value is the period's first day."""
    day = {"type": "string", "format": "date"}
    one = {"anyOf": [{"type": ["number", "boolean"]}, day]}
    nums = {"anyOf": [one, {"type": "array", "items": one, "minItems": 1}]}
    return {"anyOf": [nums, {"type": "object", "additionalProperties": False, "minProperties": 1, "properties": {
        "in": nums, "not": nums, "between": {"type": "array", "items": {"anyOf": [{"type": ["number", "null"]}, day]}, "minItems": 2, "maxItems": 2},
        **{k: {"anyOf": [{"type": "number"}, day]} for k in ("gt", "gte", "lt", "lte")}, "empty": {"type": "boolean"}}}]}


def modifier_words(model: Model) -> str:
    """The model's modifiers and the built-in ones, as written after a measure."""
    return (f"modifiers: {', '.join(model.modifiers)} "
            "and the built-in " + ("D7 (the first 7 days, 0 to 6), DAY7 (7 days after the anchor day), DAY30+, life(7, 13), life(-24, -1, hour), " if lives(model) else "") +
            "shift(-1, month), last(7, day), to_date(month), before(2000-03-11), after(2000-03-11), "
            + ("anchor(name) (an anchor of the entity), " if anchors(model) else "")
            + ("each(count measure) (the life window around each of its rows, not one anchor per entity), " if has_events(model) else "") +
            "shift(-1, period), parallel(-1, month), total(d, ...), by(d, ...), ignore(d, ...), "
            "share(X) (X the one modifier whose share it is, in any order: revenue@D7@share(paid); or dimensions: revenue@share(country), the row's part of the total), "
            "delta(n, unit) and relative_change(n, unit) (in any order: revenue@relative_change(-1, month))")


def _alt(names: Iterable[str]) -> str:
    return "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n)))


def _spoken(names: Iterable[str]) -> str:          # a unit of a relative period: fiscal_quarter or fiscal quarter
    return "|".join(n.replace("_", "[ _]") for n in names)


def _modifiers(model: Model) -> str:
    """The modifiers a measure takes, as a pattern of their shape: a name in total(...), by(...), ignore(...), share(...) is any name here (_scoped)."""
    units = model.calendar.units
    num, unit = r"\s*[1-9]\d{0,3}\s*", rf"\s*(?:{'|'.join(units)})\s*"
    life_day = r"\s*(?:0|-?[1-9]\d{0,3})\s*"     # a day of life: 0 the anchor day, below it the days before
    names = rf"\s*(?:{NAME})\s*(?:,\s*(?:{NAME})\s*)*"                               # ignore(period): the whole history
    ordinary = [*([r"D[1-9]\d{0,3}", r"DAY(?:0|[1-9]\d{0,3})\+?", rf"life\({life_day},{life_day}(?:,\s*hour\s*)?\)"] if lives(model) else []),
                rf"shift\(\s*-?[1-9]\d{{0,3}}\s*,(?:{unit}|\s*period\s*)\)",
                rf"parallel\(\s*-?[1-9]\d{{0,3}}\s*,{unit}\)",
                rf"last\({num},{unit}\)", rf"to_date(?:\(\s*(?:{'|'.join(units[1:])})\s*\))?", rf"total(?:\({names}\))?", rf"by\({names}\)",
                rf"ignore\({names}\)", rf"(?:before|after)\(\s*(?:\d{{4}}-\d{{2}}-\d{{2}}|last\s+(?:[1-9]\d{{0,3}}\s+)?(?:{_spoken(units)})s?|this\s+(?:{_spoken(units[1:])}))\s*\)",
                rf"same_entities(?:\(\s*(?:-?[1-9]\d{{0,3}}\s*,(?:{unit}|\s*period\s*)|all)\s*\))?"]
    if any(f.versions for f in model.facts.values()):
        ordinary.append(r"version\(\s*(?:last|first|previous)\s*\)")
    if named := anchors(model):                            # @anchor(name): the measure's lives start on that anchor of the entity
        ordinary.append(rf"anchor\((?:{_alt(named)})\)")
    if has_events(model):                                  # @each(measure): a window around each row it counts
        ordinary.append(rf"each\({NAME}\)")
    own = [re.escape(m) for m in sorted(model.modifiers)]
    share_args = "|".join([*(f"(?:{p})" for p in ordinary), *own])
    return "|".join([*ordinary, rf"share\((?:\s*(?:{share_args})\s*|{names})\)", rf"(?:delta|relative_change)\(\s*-?[1-9]\d{{0,3}}\s*,(?:{unit}|\s*period\s*)\)", *own])


PERIOD_IN_SCOPE = r"@(?:share\(\s*)?(?:total|by|share)\((?:[^()@]*,)?\s*period\s*[,)]"      # `period` is a name of ignore(...) alone


def _scoped(model: Model, dims: list[str]) -> str:
    """A measure whose names in total(...), by(...), ignore(...) and share(...) are the model's: beside the pattern of the shape, which has checked the commas
    and the parentheses, so that the names stand in it once."""
    windows = [r"(?:DAY|D)\d+\+?", r"life\([^()]*\)"] if lives(model) else []
    called = r"(?:shift|parallel|last|to_date|before|after|same_entities|version|anchor|each|delta|relative_change)\([^()]*\)"
    plain = "|".join([*windows, "total", "to_date", "same_entities", called, *map(re.escape, sorted(model.modifiers))])
    names = rf"(?:total|by|ignore|share)\((?:\s*(?:{_alt([*dims, 'period'])})\s*[,)])+"
    return rf"^{MEASURE}(?:@(?:share\(\s*)?(?:{plain}|{names})\s*\)?)*$"


def _condition(one: dict[str, Any], bound: dict[str, Any], words: str) -> dict[str, Any]:
    """The conditions on a key whose value is `one`, with `bound` an end of `between`."""
    some = {"anyOf": [one, {"type": "array", "items": one, "minItems": 1}]}
    return {"anyOf": [some, {"type": "object", "additionalProperties": False, "minProperties": 1, "properties": {
        "in": some, "not": some, "between": {"type": "array", "items": bound, "minItems": 2, "maxItems": 2}, "gt": one, "gte": one, "lt": one, "lte": one, "empty": {"type": "boolean"}}}], "description": words}


def _on_axis() -> dict[str, Any]:
    return _condition({"type": "integer"}, {"type": ["integer", "null"]}, "a key of an axis of the entity: whole units since its date, negative before it ({\"between\": [-3, 0]})")


def _on_part(low: int, high: int) -> dict[str, Any]:     # a part of a date: whole numbers of its range
    return _condition({"type": "integer", "minimum": low, "maximum": high}, {"type": ["integer", "null"]},
                      f"a part of the row's date: {low} .. {high}" + (" (1 Monday .. 7 Sunday)" if (low, high) == (1, 7) else ""))


def _on_period() -> dict[str, Any]:
    return _condition({"type": ["string", "integer"]}, {"type": ["string", "integer", "null"]},
                      "a period of the row's date: its first day (YYYY-MM-DD), 2026-03 for a month, 2026-Q1 for a quarter, 2026 for a year, "
                      "or in a list, `in`, `not` a period counted back from as_of ('last 3 months')")


def definition(model: Model) -> dict[str, Any]:
    """The JSON Schema of a definition of `define` (define.py): the model's parts only."""
    aggs = [*(a for a in AGGS if a != "quantile(q)"), *SPLITS]
    agg = {"anyOf": [{"enum": aggs}, {"type": "string", "pattern": r"^quantile\(\s*0?\.\d+\s*\)$"}],
           "description": "how: needed with a dimension and with per; of a measure, its own when absent; fact alone: count; mix, rate: of a change of a ratio "
                          "(of: pay@delta(-1, year), per: grade), the part from the groups' shares moving and the part from each group's own ratio moving, "
                          "whose sum is the change in every row and in the total"}
    facts = [f for f, x in model.facts.items() if x.of is None]
    who = f"a row of {model.entity.name}" if model.entity else "the model has none"
    return {"type": "object", "additionalProperties": False, "minProperties": 1, "properties": {
        "of": {"type": "string", "minLength": 1, "description": "a base measure (its values), a dimension (its value on each row of fact); "
                                                                 "with per, a measure reference with modifiers; with period, a first or last value or a "
                                                                 "dimension from a measure of the model"},
        "measure": {"type": "string", "minLength": 1, "description": f"a measure reference counted per entity ({who}), not per row or order: the definition is a dimension (with period, bins); "
                                                                      "an entity without rows has 0 for a count or a sum, empty for an average"},
        "period": {**WINDOW, "anyOf": [*WINDOW["anyOf"], relative_period(model)], "description": "the days the value per entity reads: two dates, 'last 3 months' (from as_of), "
                                                                                   "request (the request's period), {unit, from, to} (whole units around it), "
                                                                                   "as_of (every day up to it; when absent)"},
        "bins": {**MEASURED_BINS, "description": "beside measure: the value is the lower edge of its bin; {quantiles: 4} (or [0.8, 0.95]): the number of its group between the quantiles of every entity with rows of the measure, 1 the lowest (quarters, deciles, the top 5 %); among: only the entities that pass these filters are ranked"},
        "peers": {**PEERS, "description": "beside measure and agg: not the entity's own value but its peers' put together (agg: avg of their spending): the `nearest` others "
                                          "by the number `alike_in` (a dimension; every one as near as the last), or those `within` a distance; `same`: dimensions they share; "
                                          "`among`: filters the peers pass. A rate of all of them together: the sum of its parts, divided in a formula"},
        "agg": agg,
        "fact": {"enum": facts, "description": "the rows: needed with a dimension and without of"},
        "filters": {"$ref": "#/$defs/conditions of define", "description": "only the rows that pass (and a measure's own where); as the request's filters, of dimensions only"},
        "per": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "minItems": 1}],
                "description": "a nested measure: agg over the values of of per entity, a dimension, a calendar grain, a cohort key or a step of life"},
        "description": {"type": "string", "description": "what it means, carried into the draft for the model"}}}


def _parameter_schema(x: Parameter) -> dict[str, Any]:
    """A parameter in `filters` of a request's schema: one value, one of its `values` (an enum) when the model lists them."""
    what = "one of its values" if x.values else f"one value of {x.of}" if x.of else "one value"
    one: dict[str, Any] = {"enum": list(x.values)} if x.values else {"type": ["string", "number", "boolean"]}
    label = f"; {x.description}" if x.description else ""
    if x.values:                       # a key of `by`: a list of its values too
        some = {"type": "array", "minItems": 1, "uniqueItems": True, "items": one}
        return {"anyOf": [one, some], "description": f"a parameter: {what}, chosen for the whole request ({x.default} when absent); as a key of `by`, a row "
                                                     f"per value, a list names the values to show{label}"}
    return one | {"description": f"a parameter: {what}, chosen for the whole request ({x.default} when absent){label}"}
