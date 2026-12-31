"""The JSON Schema of a model file, for editors: keys completed and checked while the YAML is written.

    # yaml-language-server: $schema=model.schema.json          (the first line of model.yaml, VS Code's YAML extension)
    python -m maratus model-schema > model.schema.json

The schema ships with the package (`model.schema.json` next to this module). It is built from the types below and the
meanings of docs/reference.md, so the two cannot drift: `python -m maratus.model_schema docs/reference.md`
writes it again, and a test fails while the shipped file differs from what that would write. Loading a model checks
far more than any schema can (names, SQL, links between facts and dimensions); the schema only catches the shape early.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, get_args

from .extend import SECTIONS
from .model import ENDED_BY, GROUP_AGGS, KINDS, MODEL_KEYS, MONTHS, ON, PATTERNS, WEEKDAYS
from .model.facts import SURVEY_METHODS
from .model.pair import PairAgg
from .model.refs import UNIT_OF
from .model.rounding import MOST

FILE = Path(__file__).with_name("model.schema.json")

TEXT = {"type": "string"}
TEXTS = {"type": "array", "items": TEXT}
PLACES = {"type": "integer", "minimum": 0, "maximum": MOST}      # `round`
CODES = {"type": ["number", "string", "array"], "items": {"type": ["number", "string"]}, "minItems": 1}      # the values that mean no answer
WITHIN_TEXT = {"type": "string", "pattern": r"^\s*[1-9]\d*\s+(minute|hour|day)s?\s*$"}      # 30 minutes, 2 hours
PAUSE_TEXT = {"type": "string", "pattern": r"^\s*(0|[1-9]\d*)\s+(minute|hour|day)s?\s*$"}      # ... and 0 days, of intervals that touch
NAMES = {"type": "object", "additionalProperties": TEXT}               # name -> column, name -> SQL condition
WEEKDAY = {"enum": [*WEEKDAYS, *(d.capitalize() for d in WEEKDAYS)]}
MONTH = {"anyOf": [{"enum": [*MONTHS, *(m.capitalize() for m in MONTHS)]}, {"type": "integer", "minimum": 1, "maximum": 12}]}
QUANTILE = {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}
PARAMETER = {"type": "string", "pattern": r"^\s*\{[A-Za-z_][A-Za-z0-9_]*\}\s*$"}       # a number the request chooses: "{quantile}"
VALUE = {"type": ["string", "number", "boolean"]}
DIM_TYPE = {"const": "date", "description": "the values are dates: a filter of a request writes them YYYY-MM-DD"}
DAY = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
BINS = {"anyOf": [{"type": "array", "items": {"type": "number"}, "minItems": 1},
                  {"type": "object", "properties": {"width": {"type": "number", "exclusiveMinimum": 0}, "from": {"type": "number"}},
                   "required": ["width"], "additionalProperties": False}]}
MEASURED_BINS = {"anyOf": [*BINS["anyOf"], {"type": "object", "properties": {
    "quantiles": {"anyOf": [{"type": "integer", "minimum": 2, "maximum": 100},
                            {"type": "array", "items": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}, "minItems": 1}]},
    "among": {"type": "object", "minProperties": 1}}, "required": ["quantiles"], "additionalProperties": False}]}
PEERS = {"type": "object", "properties": {"alike_in": TEXT, "nearest": {"type": "integer", "minimum": 1, "maximum": 1000}, "within": {"type": "number", "minimum": 0},
                                          "same": {"anyOf": [TEXT, TEXTS]}, "among": {"type": "object", "minProperties": 1}},
         "required": ["alike_in"], "anyOf": [{"required": ["nearest"]}, {"required": ["within"]}], "additionalProperties": False}
WINDOW = {"anyOf": [{"enum": ["as_of", "request"]}, {"type": "array", "items": DAY, "minItems": 2, "maxItems": 2},
                    {"type": "object", "properties": {"unit": {"enum": ["day", "week", "month", "quarter", "year"]}, "from": {"type": "integer"}, "to": {"type": "integer"}},
                     "required": ["unit", "from", "to"], "additionalProperties": False}]}
BIN_LABELS = {"anyOf": [{"enum": ["integer", "interval"]}, {"type": "array", "items": TEXT, "minItems": 1}]}
AGGS = "sum|count|count_distinct|min|max|avg|median|stddev"
NESTED_AGGS = "sum|count|min|max|avg|median|stddev|mix|rate"
BRACKET = {"anyOf": [{"type": "integer", "minimum": 0, "maximum": 9999}, {"type": "string", "pattern": r"^\s*(?:0|[1-9]\d{0,3})\s*(?:-\s*[1-9]\d{0,3}|\+)?\s*$"}]}
STEPS = {"type": "object", "propertyNames": {"pattern": "^life_[A-Za-z0-9_]+$"},       # life_fortnight: 14; life_bracket: [0, 1-6, 30+]
         "additionalProperties": {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 9999}, {"type": "array", "items": BRACKET, "minItems": 1}]}}
REQUEST = {"type": "object", "description": "a request, as a query: measures, by, period, filters ... "
                                            "(`python -m maratus schema MODEL` gives its schema for one model)"}


def _map(section: str) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": {"$ref": f"#/$defs/{section}"}}


def _any_map(*sections: str) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": {"anyOf": [{"$ref": f"#/$defs/{s}"} for s in sections]}}


TYPES: dict[str, dict[str, Any]] = {
    "model": {"extends": {"anyOf": [TEXT, TEXTS]}, "map": NAMES,
              "except": {"type": "object", "additionalProperties": False, "properties": {s: TEXTS for s in SECTIONS}},
              "name": TEXT, "watermark": {"type": "boolean"}, "as_of_lag": {"type": "integer", "minimum": 0}, "min_group": TEXT, "timezone": TEXT, "tables": _map("table"),
              "entity": {"$ref": "#/$defs/entity"}, "entities": _map("entity"), "facts": _map("fact"), "dimensions": _any_map("dimension", "dimension of a state", "dimension from a measure", "dimension of facts", "first or last value", "dimension over dimensions"),
              "measures": _any_map("base measure", "derived measure", "nested measure"), "funnels": _map("funnel"),
              "modifiers": _any_map("filter modifier", "trim modifier", "cap modifier"), "controls": _map("control"), "saved": _map("saved request"),
              "rollups": _map("rollup"), "samples": _map("sample"), "parameters": _map("parameter"), "calendar": {"$ref": "#/$defs/calendar"},
              "experiments": _map("experiment"), "units": _map("unit")},
    "unit": {"round": PLACES},
    "calendar": {"week_start": WEEKDAY, "fiscal_year_start": MONTH, "retail": {"$ref": "#/$defs/retail calendar"}, "year_named": {"enum": ["end", "start"]}},
    "retail calendar": {"weeks": {"enum": list(PATTERNS)}, "year_end": MONTH, "week_start": WEEKDAY, "year_ends": {"enum": ["last", "nearest"]}},
    "table": {"key": TEXT, "bridge": {"anyOf": [TEXT, {"$ref": "#/$defs/table bridge"}]}, "table": TEXT, "source": TEXT, "hierarchy": {"$ref": "#/$defs/table hierarchy"},
              "joins": NAMES, "columns": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": TEXT}, "zoned": TEXTS, "zone": NAMES, "missing": {"type": "object", "additionalProperties": CODES},
              "private": TEXTS, "orphans": {"enum": ["warn", "fail", "accept"]}, "groups": {"$ref": "#/$defs/table groups"}, "union": {"$ref": "#/$defs/table union"}, "sql": TEXT},
    "table groups": {"of": TEXT, "per": {"anyOf": [TEXT, TEXTS]}, "where": TEXT, "order": {"anyOf": [TEXT, TEXTS]},
                     "columns": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"$ref": "#/$defs/table groups column"}}},
    "table groups column": {"agg": {"enum": list(GROUP_AGGS)}, "expr": TEXT, "where": TEXT, "skip_empty": {"type": "boolean"}},
    "table union": {"column": TEXT, "columns": TEXTS, "parts": {"type": "object", "minProperties": 2, "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
                                                             "additionalProperties": {"anyOf": [{"$ref": "#/$defs/table union part"}, {"type": "null"}]}}},
    "table union part": {"table": TEXT, "where": TEXT, "columns": {"type": "object", "additionalProperties": {"type": ["string", "null"]}}},
    "table bridge": {"column": TEXT, "weight": TEXT},
    "table hierarchy": {"parent": TEXT, "closure": TEXT, "node": TEXT, "ancestor": TEXT, "distance": TEXT, "max_levels": {"type": "integer", "minimum": 2, "maximum": 1000}},
    "entity": {"table": TEXT, "key": TEXT, "anchor": TEXT, "anchors": NAMES, "joins": NAMES, "steps": STEPS,
               "axes": {"type": "object", "additionalProperties": {"anyOf": [TEXT, {"$ref": "#/$defs/axis"}]}}, "present": TEXT, "hash": TEXT},
    "axis": {"since": TEXT, "units": {"type": "array", "items": {"enum": ["hour", "day", "week"]}, "minItems": 1, "uniqueItems": True}},
    "sample": {"fraction": QUANTILE, "facts": {"type": "array", "items": TEXT, "minItems": 1, "uniqueItems": True}, "whole": {"$ref": "#/$defs/sample whole"}, "description": TEXT},
    "sample whole": {"measure": TEXT, "above_quantile": QUANTILE, "above_value": {"type": "number"}},
    "fact": {"caveat": TEXT, "table": TEXT, "date": TEXT, "dates": NAMES, "from": TEXT, "to": TEXT, "last_day": TEXT, "until_next": TEXT,
             "open": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}, "latest_end": TEXT,
             "observed_from": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}, "time": TEXT, "entity": {"type": ["string", "null"]}, "entities": NAMES, "joins": NAMES,
             "needs_period": {"anyOf": [{"const": True}, {"type": "integer", "minimum": 1}]},
             "watermark": {"anyOf": [{"type": "boolean"}, TEXT]},
             "loaded_at": TEXT, "freshness": {"$ref": "#/$defs/freshness"},
             "previous": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"anyOf": [TEXT, {"$ref": "#/$defs/fact neighbour"}]}},
             "next": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"anyOf": [TEXT, {"$ref": "#/$defs/fact neighbour"}]}},
             "previous_per": {"anyOf": [TEXT, TEXTS]}, "ties": {"anyOf": [TEXT, TEXTS]},
             "row_number": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"anyOf": [TEXT, TEXTS, {"$ref": "#/$defs/fact row number"}]}},
             "pairs": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"$ref": "#/$defs/fact pair"}},
             "counters": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"$ref": "#/$defs/fact counter"}},
             "changes": {"$ref": "#/$defs/fact changes"}, "unlinked": {"enum": ["empty", "whole"]}, "gaps": {"enum": ["zero", "empty"]}, "grain": {"enum": list(UNIT_OF)}, "ahead": {"type": "boolean"},
             "not_null": {"anyOf": [TEXT, TEXTS]},
             "versions": {"$ref": "#/$defs/fact versions"},
             "stored_totals": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "minProperties": 1,
                               "additionalProperties": {"anyOf": [VALUE, {"type": "array", "items": VALUE, "minItems": 1}, {"$ref": "#/$defs/fact stored total"}]}},
             "needs_one": {"anyOf": [TEXT, TEXTS]},
             "sessions": {"type": "object", "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"}, "additionalProperties": {"anyOf": [PAUSE_TEXT, {"$ref": "#/$defs/fact sessions"}]}},
             "sample_by": {"type": "string", "pattern": r"^\s*[A-Za-z0-9_]+\s*\(\s*[A-Za-z_][A-Za-z0-9_]*\s*\)\s*$"},
             "survey": {"anyOf": [{"$ref": "#/$defs/fact survey"}, {"type": "array", "items": {"$ref": "#/$defs/fact survey"}, "minItems": 1}]}},
    "fact neighbour": {"expr": TEXT, "where": TEXT, "skip_empty": {"type": "boolean"}},
    "fact pair": {"agg": {"enum": list(get_args(PairAgg))}, "expr": TEXT, "where": TEXT},
    "fact row number": {"per": {"anyOf": [TEXT, TEXTS]}, "where": TEXT},
    "fact sessions": {"pause": PAUSE_TEXT, "per": TEXT, "where": TEXT, "cut": {"const": "day"}},
    "fact survey": {"weight": TEXT, "replicates": {"anyOf": [{"type": "string", "pattern": r"^\s*[A-Za-z_]\w*\d\s*\.\.\s*[A-Za-z_]\w*\d\s*$"}, TEXTS]},
                    "method": {"enum": list(SURVEY_METHODS)}, "factor": {"type": "number", "minimum": 0, "exclusiveMaximum": 1}, "waves": TEXT},
    "fact versions": {"version": {"anyOf": [TEXT, TEXTS]}, "per": {"anyOf": [TEXT, TEXTS]}, "lines": {"anyOf": [TEXT, TEXTS]}, "values": {"type": "array", "items": VALUE, "minItems": 1}, "default": {"enum": ["last", "first"]}},
    "fact stored total": {"values": {"anyOf": [VALUE, {"type": "array", "items": VALUE, "minItems": 1}]}, "default": {"enum": ["total", "parts"]}},
    "fact counter": {"of": TEXT, "reset": {"enum": ["restart", "ignore", "refuse"]}},
    "fact changes": {"of": TEXT, "key": TEXT, "value": {"anyOf": [TEXT, NAMES]}, "where": TEXT, "pick": {"enum": ["max", "min", "avg"]}},
    "dimension": {"caveat": TEXT, "table": TEXT, "expr": TEXT, "bins": BINS, "labels": BIN_LABELS, "type": DIM_TYPE, "longest": WITHIN_TEXT, "description": TEXT, "synonyms": TEXTS, "examples": {"type": "array", "items": VALUE}, "values": {"type": "array", "items": VALUE}},
    "dimension of a state": {"caveat": TEXT, "fact": TEXT, "table": TEXT, "expr": TEXT, "agg": {"const": "count"}, "type": DIM_TYPE, "per": TEXT, "before": {"type": "boolean"}, "description": TEXT, "synonyms": TEXTS, "examples": {"type": "array", "items": VALUE}, "values": {"type": "array", "items": VALUE}},
    "first or last value": {"caveat": TEXT, "fact": TEXT, "take": {"enum": ["first", "last"]}, "table": TEXT, "expr": TEXT, "where": TEXT, "ties": {"anyOf": [TEXT, TEXTS]}, "type": DIM_TYPE, "period": WINDOW,
                            "description": TEXT, "synonyms": TEXTS, "examples": {"type": "array", "items": VALUE}, "values": {"type": "array", "items": VALUE}},
    "dimension of facts": {"caveat": TEXT, "facts": NAMES, "type": DIM_TYPE, "description": TEXT, "synonyms": TEXTS, "examples": {"type": "array", "items": VALUE}, "values": {"type": "array", "items": VALUE}},
    "dimension over dimensions": {"caveat": TEXT, "expr": {"type": "string", "pattern": r"\{"}, "type": DIM_TYPE, "description": TEXT, "synonyms": TEXTS,
                                  "examples": {"type": "array", "items": VALUE}, "values": {"type": "array", "items": VALUE}},
    "dimension from a measure": {"caveat": TEXT, "measure": TEXT, "per": TEXT, "peers": PEERS, "agg": {"type": "string", "pattern": rf"^({NESTED_AGGS}|quantile\(\s*0?\.\d+\s*\))$"}, "bins": MEASURED_BINS, "labels": BIN_LABELS,
                                 "description": TEXT, "synonyms": TEXTS,
                                 "period": WINDOW},
    "freshness": {"warn_after": {"$ref": "#/$defs/freshness limit"}, "error_after": {"$ref": "#/$defs/freshness limit"}},
    "freshness limit": {"count": {"type": "integer", "minimum": 1}, "period": {"enum": ["minute", "hour", "day"]}},
    "parameter": {"of": TEXT, "default": {"type": ["string", "number", "boolean"]}, "description": TEXT,
                  "values": {"type": "array", "items": {"type": ["string", "number", "boolean"]}, "minItems": 1, "uniqueItems": True}},
    "base measure": {"caveat": TEXT, "fact": TEXT, "date": TEXT, "via": NAMES, "agg": {"type": "string", "pattern": rf"^({AGGS}|quantile\(\s*0?\.\d+\s*\))$"}, "expr": TEXT, "where": TEXT,
                     "at": {"type": "string", "pattern": r"^([01]\d|2[0-3]):[0-5]\d$"}, "merge_overlaps": TEXT, "ended_by": {"enum": list(ENDED_BY)}, "one_entity_per_value": {"type": "boolean"}, "never_negative": {"type": "boolean"},
                     "kind": {"enum": list(KINDS)}, "unit": TEXT, "round": PLACES, "life": {"type": "boolean"}, "read": {"enum": list(ON)}, "drill": TEXTS,
                     "description": TEXT, "guard": TEXT, "volume": TEXT, "synonyms": TEXTS, "questions": TEXTS},
    "derived measure": {"caveat": TEXT, "expr": TEXT, "round": PLACES, "drill": TEXTS, "description": TEXT, "guard": TEXT, "volume": TEXT, "synonyms": TEXTS, "questions": TEXTS},
    "nested measure": {"caveat": TEXT, "agg": {"type": "string", "pattern": rf"^({NESTED_AGGS}|quantile\(\s*0?\.\d+\s*\))$"}, "of": TEXT,
                       "per": {"anyOf": [TEXT, {"type": "array", "items": TEXT, "minItems": 1}]}, "round": PLACES, "drill": TEXTS, "description": TEXT, "guard": TEXT, "volume": TEXT,
                       "synonyms": TEXTS, "questions": TEXTS},
    "filter modifier": {"filters": {"type": "object"}, "where": TEXT, "description": TEXT},
    "trim modifier": {"trim": {"$ref": "#/$defs/trim"}, "description": TEXT},
    "trim": {"measure": TEXT, "drop_above": {"anyOf": [QUANTILE, PARAMETER]}, "drop_below": {"anyOf": [QUANTILE, PARAMETER]},
             "drop_largest": {"anyOf": [{"type": "integer", "minimum": 1}, PARAMETER]}, "per": TEXT, "unranked": {"enum": ["keep", "drop"]}},
    "cap modifier": {"cap": {"$ref": "#/$defs/cap"}, "description": TEXT},
    "cap": {"measure": TEXT, "quantile": {"anyOf": [QUANTILE, PARAMETER]}, "per": TEXT},
    "funnel": {"fact": TEXT, "per": TEXT, "within": {"type": "string", "pattern": r"^\s*([1-9]\d*|\{[A-Za-z_][A-Za-z0-9_]*\})\s+(minute|hour|day)s?\s*$"},
               "steps": NAMES, "order": {"enum": ["ordered", "strict", "any"]},
               "exclude": {"type": "object", "additionalProperties": {"anyOf": [TEXT, {"$ref": "#/$defs/funnel exclusion"}]}},
               "times": {"type": "object", "additionalProperties": {"anyOf": [{"type": "null"}, {"$ref": "#/$defs/funnel time"}]}}, "hold": TEXT, "description": TEXT},
    "funnel exclusion": {"where": TEXT, "between": {"type": "array", "items": TEXT, "minItems": 2, "maxItems": 2}},
    "funnel time": {"agg": {"type": "string", "pattern": r"^(avg|median|min|max|quantile\(\s*0?\.\d+\s*\))$"}, "from": TEXT, "to": TEXT,
                    "unit": {"type": "string", "pattern": r"^(second|minute|hour|day)s?$"}},
    "control": {"request": REQUEST, "sql": TEXT,
                "expect": {"anyOf": [{"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "boolean", "null"]}}}, {"type": "number"}]},
                "tolerance": {"type": "number", "minimum": 0, "exclusiveMaximum": 1}, "source": TEXT, "description": TEXT},
    "saved request": {"request": REQUEST, "as": {"enum": ["view", "table", "xlsx", "parquet"]}, "description": TEXT,
                      "dates": {"anyOf": [{"type": "array", "items": {"type": "string", "format": "date"}, "minItems": 1, "maxItems": 120},
                                          {"type": "object", "properties": {"every": {"enum": ["day", "week", "month", "quarter", "year"]},
                                                                            "last": {"type": "integer", "minimum": 1, "maximum": 120}},
                                           "required": ["every", "last"], "additionalProperties": False}]}},
    "rollup": {"measures": {"type": "array", "items": TEXT, "minItems": 1}, "dimensions": TEXTS, "grain": {"enum": list(UNIT_OF)},
               "cohort": {"type": "boolean"}, "table": TEXT, "description": TEXT, "partition": {"enum": ["month"]}},
    "experiment": {"table": TEXT, "entity": TEXT, "variant": TEXT, "exposed": TEXT, "control": {"type": ["string", "number", "boolean"]},
                   "split": {"type": "object", "minProperties": 2, "additionalProperties": QUANTILE}, "where": TEXT, "ends": DAY,
                   "cuped": {"type": "integer", "minimum": 1, "maximum": 3650},
                   "sequential": {"type": "integer", "minimum": 2}, "loaded_at": TEXT, "description": TEXT},
}
REQUIRED = {"fact neighbour": ["expr"], "fact row number": ["per", "where"], "fact pair": ["agg", "where"], "fact sessions": ["pause"], "table union": ["columns", "parts"], "table groups": ["of", "per"], "table groups column": ["agg"], "entity": ["table", "key"], "axis": ["since"], "dimension": ["table"], "dimension of a state": ["fact"], "first or last value": ["fact", "take"], "dimension from a measure": ["measure"], "dimension of facts": ["facts"], "dimension over dimensions": ["expr"], "base measure": ["fact", "agg"], "table bridge": ["column"],
            "derived measure": ["expr"], "nested measure": ["agg", "of", "per"], "trim modifier": ["trim"], "cap modifier": ["cap"],
            "trim": ["measure"], "cap": ["measure", "quantile"], "funnel": ["fact", "within", "steps"], "funnel exclusion": ["where"], "control": ["request"], "saved request": ["request"],
            "rollup": ["measures"], "sample": ["fraction"], "sample whole": ["measure"], "parameter": ["default"], "freshness limit": ["count", "period"], "fact counter": ["of", "reset"], "fact changes": ["of", "key", "value"],
            "experiment": ["table", "entity", "variant", "exposed", "control", "split"]}
ONE_OF = {"filter modifier": [["filters"], ["where"]], "control": [["sql"], ["expect"]], "table hierarchy": [["parent"], ["closure", "node", "ancestor"]]}
# a fact of events (`date`), of intervals (`from`), of changes (`changes`), or without a date (none): at most one of them
NOT_BOTH = {"fact": ["date", "from", "changes"]}


def meanings(reference: str) -> dict[str, dict[str, str]]:
    """section -> key -> the meaning column of docs/reference.md, for the model's sections."""
    out: dict[str, dict[str, str]] = {}
    for part in reference.split("## A request")[0].split("\n### ")[1:]:
        head, body = part.split("\n", 1)
        for m in re.finditer(r"^\| `([a-z_]+)` \| .*? \| (.*) \|$", body, re.MULTILINE):
            out.setdefault(head.strip(), {})[m[1]] = m[2]
    return out


def build(docs: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The schema from the types above and the meanings of the reference."""
    if set(TYPES) != set(MODEL_KEYS) or any(set(TYPES[s]) != set(MODEL_KEYS[s]) for s in TYPES):
        raise ValueError("model_schema.TYPES and model.MODEL_KEYS name different keys")
    defs = {}
    for section, keys in MODEL_KEYS.items():
        props = {k: {**TYPES[section][k], "description": docs.get(section, {}).get(k, "")} for k in keys}
        d: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": props}
        if section in REQUIRED:
            d["required"] = REQUIRED[section]
        if section in ONE_OF:
            d["oneOf"] = [{"required": r} for r in ONE_OF[section]]
        if section in NOT_BOTH:
            pairs = [[a, b] for n, a in enumerate(NOT_BOTH[section]) for b in NOT_BOTH[section][n + 1:]]
            d["not"] = {"anyOf": [{"required": pair} for pair in pairs]}
        defs[section] = d
    # a model that extends another writes only what it adds or changes: the same keys, none of them required
    defs |= {f"{name}{REFINED}": _refined(d) for name, d in defs.items()}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "a model of maratus",
            "if": {"required": ["extends"]}, "then": {"$ref": f"#/$defs/model{REFINED}"}, "else": {"$ref": "#/$defs/model"}, "$defs": defs}


REFINED = ", in a model that extends another"


def _refined(value: Any) -> Any:
    """A definition without `required`, `oneOf` and `not` (keys that must not come together), its references to the same
    kind of definition."""
    if isinstance(value, dict):
        return {k: (v + REFINED if k == "$ref" else _refined(v)) for k, v in value.items()
                if k not in ("required", "oneOf", "not")}
    return [_refined(v) for v in value] if isinstance(value, list) else value


def schema() -> dict[str, Any]:
    """The schema shipped with the package."""
    out: dict[str, Any] = json.loads(FILE.read_text(encoding="utf-8"))
    return out


def text(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1) + "\n"


if __name__ == "__main__":          # python -m maratus.model_schema docs/reference.md
    FILE.write_text(text(build(meanings(Path(sys.argv[1]).read_text(encoding="utf-8")))), encoding="utf-8")
    print(f"wrote {FILE}")
