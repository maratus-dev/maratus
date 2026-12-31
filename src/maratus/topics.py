"""What an assistant reads of a request: a short schema with the keys nearly every question needs, and the rest by topic.

The whole JSON Schema (request_schema.py) names every measure and dimension and tells every key; an assistant pays for it with its context before its first
question. `short_schema(model)` has no names (they are the catalog's) and eleven keys (`written(model)`: the same in words, for a reader); `topic(model, "cohorts")` gives the keys, the functions and the parts of
the catalog that belong to one subject; `short_schema(model, "cohorts")` is the schema with both. Every key of a request is in the short schema or in one topic
(tests/test_topics.py). The engine checks a request by the model, not by these: a request written from less is refused with what is wrong."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args

from .catalog import catalog
from .formula_words import SCALARS, called, told
from .limits import MAX_LIMIT
from .model import Model
from .model.lives import has_events
from .request_schema import MEASURE, NAME, SORT_PAIR, SPAN, anchors, lives, relative_period, request_schema, text_forms, value_forms

TopicName = Literal["modifiers", "formulas", "cohorts", "funnels", "define", "layout", "noise", "forecasts", "experiments", "chart", "data", "speed"]


@dataclass(frozen=True, slots=True)
class Topic:
    """`words`: when to ask for it, the line of the overview; `keys`: the keys of a request it tells; `parts`: the parts of the catalog it shows;
    `more`: what no schema says."""
    words: str
    keys: tuple[str, ...] = ()
    parts: tuple[str, ...] = ()
    more: str = ""


TOPICS: dict[TopicName, Topic] = {
    "modifiers": Topic("what each @modifier counts exactly, and how they combine", parts=("modifiers", "built_in_modifiers")),
    "formulas": Topic("functions over the rows of the answer: running totals, ranks, the row before, streaks, the pace against a plan",
                      more="Written in `formulas`, then named in `measures`. They go along the date (or step of life) of `by`, for each value of the other keys."),
    "cohorts": Topic("customers by the day their life started: which cohorts, life windows, steps of life, retention triangles, payback, survival; whose lives",
                     ("anchor", "entity"), ("steps", "axes", "anchors", "entities"),
                     "`cohort` chooses the customers whose life started in it, `period` the days of the rows. By cohort_month and life_week an answer is a triangle; a cell a cohort has not "
                     "lived is empty, not 0. revenue@D30 counts only the cohorts that have lived 30 days by as_of."),
    "funnels": Topic("steps in order within a time: which funnels the model has, their steps and times", parts=("funnels",),
                     more="Each step is a measure (`purchase.bought`): those who reached it, counted in the row of their first step, a start whose time is not over by as_of left out. "
                          "The conversion is a formula: purchase.bought / purchase.viewed."),
    "define": Topic("a measure the model lacks, made from its parts: another aggregate, fewer rows, per customer; a group of customers by what they did", ("define",)),
    "layout": Topic("subtotals, a row for everything beyond `limit`, empty periods, small groups", ("subtotals", "sort_groups", "others", "fill", "min_group")),
    "noise": Topic("is a change real: intervals of the values, rates of small groups", ("intervals",)),
    "forecasts": Topic("the next periods and their bounds, how good a method is, unusual days", more="Written in `formulas`, along the date of `by`; they need `period`, whose whole periods they are fitted on: \"last 12 months\"."),
    "experiments": Topic("A/B tests of the model: lifts with intervals, the sample ratio", ("experiment",), ("experiments",)),
    "chart": Topic("the points that draw a long line", ("chart",)),
    "data": Topic("another time zone, what was known at a moment, a snapshot, guards; facts with versions, stored totals, survey weights, caveats",
                  ("timezone", "known_as_of", "snapshot", "guards"), ("facts", "versions", "rows_of_kinds", "surveys")),
    "speed": Topic("a faster answer on large data: a sample, approximate counts, the largest groups first", ("approximate", "sample", "candidates")),
}
SHORT_KEYS = ("measures", "by", "period", "cohort", "filters", "as_of", "formulas", "having", "sort", "limit", "totals")
SHORT_FUNCTIONS = (*SCALARS, "running", "previous", "next", "first", "rank")      # the short schema says what they do
ANY_KEY = {"type": "string"}


def topics(model: Model) -> dict[TopicName, str]:
    """The topics this model has something under -> when to ask for each."""
    absent = {"funnels": not model.funnels, "experiments": not model.experiments, "cohorts": model.entity is None or not lives(model)}
    return {name: t.words for name, t in TOPICS.items() if not absent.get(name)}


def topic(model: Model, name: TopicName) -> dict[str, Any]:
    """One topic: `keys` (each with its schema, to stand beside the short schema's), `functions` of `formulas`, and what the model has of it."""
    t, whole = TOPICS[name], request_schema(model)
    keys = {k: _apart(whole["properties"][k], whole) for k in t.keys if k in whole["properties"]}
    functions = told(name)
    has = {**catalog(model), "funnels": funnels(model)} if t.parts else {}
    return {"topic": name, "about": t.words, **({"more": t.more} if t.more else {}), **({"keys": keys} if keys else {}), **({"functions": functions} if functions else {}),
            **{p: has[p] for p in t.parts if has.get(p)}}


def needed(request: Mapping[str, Any]) -> list[TopicName]:
    """The topics a request's keys and functions are told in, those of the short schema aside: what an assistant had to read to write it."""
    used = {f for text in _texts(request.get("formulas")) for f in re.findall(r"(?<!@)\b([a-z_]+)\(", text)} - set(SHORT_FUNCTIONS)
    return [name for name, t in TOPICS.items() if set(t.keys) & set(request) or used & called(name)]


def short_schema(model: Model, *of: TopicName) -> dict[str, Any]:
    """The JSON Schema of a request without the model's names: the eleven keys nearly every question needs, and those of the topics named."""
    extra = {k: v for name in of for k, v in topic(model, name).get("keys", {}).items()}
    return {
        "type": "object", "additionalProperties": False, "required": ["measures"],
        "$defs": {"values": value_forms(), "texts": text_forms(),
                  "conditions": {"type": "object", "additionalProperties": {"$ref": "#/$defs/values"}, "minProperties": 1, "properties": {
                      j: {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/conditions"}} for j in ("or", "and")}}},
        "properties": {**_short_keys(model), **extra}}


def _short_keys(model: Model) -> dict[str, Any]:
    ent, named = model.entity, anchors(model)
    who = ent.name if ent else "entity"
    return {
        "measures": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "pattern": rf"^{MEASURE}(?:@[A-Za-z_][A-Za-z0-9_]*\+?(?:\([^@]*\))?)*$"},
                     "description": "measures of the catalog, and the names you give in `formulas` (paid_aov), each with any @modifiers after it (revenue@paid@D7): a modifier of the catalog; "
                                    + (f"@D7 (the rows on days 0 to 6 of the life of each row of {who}, counted from the day that life started, from no other event), @DAY7 (day 7 alone), @DAY30+, @life(7, 13); " if lives(model) else "")
                                    + "@shift(-1, month) (the value a month before, in this row; @shift(-1, period): the previous period), @delta(-1, month) (the change from it), @relative_change(-1, year) "
                                    "(0.25: 25 % more), @parallel(-1, month) (the whole last month); @last(7, day) (up to the row's last day), @to_date(month) (from the month's start); "
                                    "@total(country) (not broken down by country; @total: by nothing), @by(month) (by month only), @share(country) (the row's part of the total over "
                                    "countries), @share(paid) (the part a modifier keeps); @ignore(country) (without the request's filter on it), @ignore(period); @before(2026-03-01), @after(last 3 months); "
                                    "@same_entities(-1, month) (only those present in both)"
                                    + (f"; @anchor({named[0]}) (whose day life starts on)" if named else "")
                                    + ("; @each(orders) (a window around each order)" if has_events(model) else "")
                                    + ("; @version(first)" if any(f.versions for f in model.facts.values()) else "")},
        "by": {"type": "array", "uniqueItems": True, "items": ANY_KEY,
               "description": "the breakdown, a row for each combination: dimensions of the catalog and its `calendar` keys: month (written as its first day), day_of_week (1 Monday), hour"
                              + (", cohort_month (the month the entity's life started), life_week (weeks since then), stage_month (new or returning)" if ent and lives(model) else "")},
        "period": {"anyOf": [SPAN, relative_period(model)], "description": "the days counted; all when absent. Relative words count back from as_of; write dates when the user names them"},
        **({"cohort": {"anyOf": [SPAN, relative_period(model)], "description": f"which cohorts to count, by the day the life of {who} started: written as `period`, not a filter on "
                                                                               "cohort_month"}} if ent and lives(model) else {}),
        "filters": {"$ref": "#/$defs/conditions", "description": "dimension (or calendar key) -> a value, a list, or {in, not, between, gt, contains, empty ...}, all to hold: "
                                                                 "{\"country\": [\"DE\", \"FR\"], \"status\": {\"not\": \"refunded\"}, \"age\": {\"between\": [18, null]}, \"month\": \"2026-03\", "
                                                                 "\"or\": [{\"plan\": \"pro\"}, {\"channel\": \"paid\"}]}. Look the spelling up with `values` first"
                                                                 + ("; a parameter of the catalog is chosen here, one value" if model.parameters else "")},
        "as_of": {"type": "string", "pattern": r"^(?:\d{4}-\d{2}-\d{2}|data)$",
                  "description": f"the last complete day: nothing after it is read (today minus {model.as_of_lag} day(s) when absent); data: the last complete day of the data"},
        "formulas": {"type": "object", "propertyNames": {"pattern": f"^{NAME}$"}, "additionalProperties": {"type": "string"},
                     "description": "measures of this request: a new name -> arithmetic over measures, then named in `measures`: {\"paid_aov\": \"revenue@paid / orders@paid\"}. A division by 0 is "
                                    f"empty. Also comparisons, CASE, {', '.join(SCALARS)}; and over the rows of the answer running(x) (so far), previous(x) and next(x) (the row before, after), "
                                    "first(x), rank(x) (1 the largest within a date), rank(x, key) (within that key), rank(x, all). The rest: topics formulas, forecasts, cohorts"},
        "having": {"type": "object", "minProperties": 1, "additionalProperties": {"$ref": "#/$defs/values"},
                   "description": "a measure, shown or not -> the rows of the answer to keep: {\"orders\": {\"gt\": 100}}; a flag takes true"},
        "sort": {"anyOf": [{"type": "string"}, SORT_PAIR, {"type": "array", "minItems": 1, "items": SORT_PAIR}], "description": "[\"revenue\", \"desc\"], or a list of such pairs"},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "description": "rows, after sort"},
        "totals": {"enum": [True, False, "shown"], "description": "one more row over every row, counted again from the data (is_total), beside `by`; shown: over the rows `having` and `limit` keep. "
                                                                   "Ask for it instead of adding rows up"},
    }


FORMS = {"measures": "a list, always needed", "by": "a list", "cohort": "two dates or words", "filters": "an object", "as_of": '"2026-03-31"', "formulas": "an object",
         "having": "an object", "limit": "a whole number", "totals": 'true or "shown"'}


def written(model: Model) -> dict[str, str]:
    """The short schema in words, a line for each key: what an assistant reads, in half the characters (the patterns and the shapes a program checks are not
    read, and a real model copied `{from, to}` out of the words around them)."""
    units = ", ".join(u.replace("_", " ") for u in model.calendar.units)
    forms = {**FORMS, "period": f'["2026-01-01", "2026-03-31"], both days counted, or "last 7 days", "last 3 months" (complete months), "this month" (to date), of {units}'}
    many = "; every: true (each value of a row passes, not one of them)" if model.bridges else ""
    return {k: ". ".join(x for x in (forms.get(k), v["description"] + (many if k == "filters" else "")) if x) for k, v in _short_keys(model).items()}


def funnels(model: Model) -> dict[str, Any]:
    """The funnels of the model: the steps in order, the time they have and what else a journey must hold."""
    return {fn.name: {k: v for k, v in {"steps": [s for s, _ in fn.steps], "within": f"{fn.within[0]} {fn.within[1]}", "per": fn.per, "hold": fn.hold or None, "order": fn.order,
                                        "times": [t.name for t in fn.times] or None}.items() if v is not None} for fn in model.funnels.values()}


def _texts(formulas: Any) -> list[str]:
    return [t for t in formulas.values() if isinstance(t, str)] if isinstance(formulas, dict) else []


def _apart(x: Any, whole: dict[str, Any]) -> Any:
    """A part of the whole schema to stand beside the short one: names as any text, `definition` written out, the conditions the short schema's."""
    if isinstance(x, list):
        return [_apart(v, whole) for v in x]
    if not isinstance(x, dict):
        return x
    match x.get("$ref"):
        case "#/properties/by/items/anyOf/0":
            return ANY_KEY
        case "#/$defs/definition":
            return _apart(whole["$defs"]["definition"], whole)
        case "#/$defs/conditions of define":
            return {**x, "$ref": "#/$defs/conditions"}
    return {k: _apart(v, whole) for k, v in x.items()}


assert set(get_args(TopicName)) == set(TOPICS)
