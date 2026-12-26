"""The short schema of a request and its topics: small, and together all that a request may hold."""
from __future__ import annotations

import json
import re

import jsonschema
import pytest

from maratus import Engine, QueryError
from maratus.calc_words import CALC_WORDS
from maratus.compiler import REQUEST_KEYS
from maratus.formula import CALLS
from maratus.formula_words import FUNCTIONS
from maratus.model import build
from maratus.topics import SHORT_FUNCTIONS, SHORT_KEYS, TOPICS, needed, topics

AS_OF = {"as_of": "2026-04-30"}


def size(x) -> int:
    return len(json.dumps(x, ensure_ascii=False, separators=(",", ":")))


def test_every_key_of_a_request_is_in_the_short_schema_or_in_one_topic():
    told = [*SHORT_KEYS, *(k for t in TOPICS.values() for k in t.keys)]
    assert sorted(told) == sorted(REQUEST_KEYS), "a new key of a request goes into a topic of topics.py"


def test_every_part_of_the_catalog_is_in_the_overview_the_details_or_a_topic(engine):
    """What the whole catalog holds of a model can still be read: a part added to it is named here or in a topic."""
    by_name = {"name", "measures", "dimensions", "modifiers", "calendar", "parameters"}
    from maratus.catalog import catalog
    told = by_name | {p for t in TOPICS.values() for p in t.parts}
    assert set(catalog(engine.model)) <= told and {"facts", "versions", "rows_of_kinds", "surveys", "entities"} <= told
    for t in topics(engine.model):
        shown = engine.topic(t)
        assert all(shown[p] == catalog(engine.model)[p] for p in TOPICS[t].parts if p in catalog(engine.model))


def test_every_function_of_a_formula_is_told():
    told = {n for f in FUNCTIONS for n in f.names}
    assert {*CALLS, *re.findall(r"[a-z]{3,}(?:_[a-z]+)?", re.sub(r"\(.*?\)|\band\b", "", CALC_WORDS))} <= told
    assert all(set(re.findall(r"([a-z_]+)\(", f.written)) >= set(f.names) for f in FUNCTIONS)


def test_a_function_is_told_as_the_engine_takes_it(engine):
    """Each way of writing a function, with the shop's names put in: an assistant copies it."""
    failed = []
    for f in FUNCTIONS:
        for written in re.split(r"(?<=\)), (?=[a-z_]+\()", f.written):
            request = _with_names(f.topic, written)
            try:
                engine.compile(request)
            except QueryError as e:
                failed.append(f"{written} -> {request['formulas']}: {e}")
            assert needed(request) == ([] if f.names[0] in SHORT_FUNCTIONS else [f.topic]), written
    assert not failed, "\n".join(failed)


def _with_names(topic: str, written: str) -> dict:
    name, args = re.fullmatch(r"([a-z_]+)\((.*)\)", written).groups()
    given = {"x": "revenue", "METHOD": "linear", "n": "3", "h": "3", "k": "2", "c": "orders > 10", "late_share > 0.3": "aov > 100", "key": "country", "w": "new_customers",
             "weight": "new_customers", "target": "100"}
    if topic == "cohorts":
        given |= {"x": "arpu@D30"} if name in ("average", "complete", "lived") else {"x": "buyers", "n": "new_customers"} if name.startswith("survival") else {}
    if topic == "noise":
        given |= {"x": "refunds", "n": "orders"}
    by = ["month", "country"] if topic != "cohorts" else ["cohort_month"] if name in ("average", "complete", "lived") else ["cohort_month", "life_month"]
    call = f"{name}({', '.join(given.get(a, a) for a in args.split(', '))})"
    return {"measures": ["f"], "formulas": {"f": call}, "by": by, "period": "last 24 months", **AS_OF, **({"totals": True} if "all_levels" in args else {})}


@pytest.mark.parametrize(("request_", "need"), [
    ({"measures": ["revenue@paid@D7", "revenue@share(country)"], "by": ["cohort_month"], "having": {"orders": {"gt": 1}}, "sort": ["cohort_month", "desc"], "limit": 5, "totals": True}, []),
    ({"measures": ["f"], "formulas": {"f": "round(revenue@shift(-1, month) / nullif(rank(orders, country), 0), 2)"}, "by": ["month", "country"]}, []),
    ({"measures": ["f"], "formulas": {"f": "forecast(revenue, 3, linear)"}, "by": ["month"], "period": "last 12 months"}, ["forecasts"]),
    ({"measures": ["revenue"], "cohort": "last 3 months", "subtotals": True, "by": ["month", "country"]}, ["layout"]),
    ({"measures": ["x"], "define": {"x": {"of": "revenue", "agg": "max", "filters": {"country": ["DE"]}}}}, ["define"]),
    ({"measures": ["revenue"], "chart": {"width": 400}, "by": ["day"]}, ["chart"]),
])
def test_which_topics_a_request_needs(engine, request_, need):
    engine.compile({**request_, **AS_OF})
    assert needed(request_) == need
    assert jsonschema.Draft202012Validator(engine.short_schema(*need)).is_valid(request_)
    assert not need or not jsonschema.Draft202012Validator(engine.short_schema()).is_valid(request_) or need == ["forecasts"]


@pytest.mark.parametrize("wrong", [{"measures": []}, {"by": ["month"]}, {"measures": ["revenue"], "extra": 1}, {"measures": ["revenue@"]}, {"measures": ["revenue"], "as_of": "yesterday"},
                                   {"measures": ["revenue"], "filters": {"country": {"maybe": 1}}}, {"measures": ["revenue"], "limit": 0}, {"measures": ["revenue"], "period": ["2026-01-01"]}])
def test_the_short_schema_refuses_a_wrong_shape(engine, wrong):
    assert not jsonschema.Draft202012Validator(engine.short_schema()).is_valid(wrong)


def test_the_sizes(engine):
    """An assistant pays for each character before its first question; the whole schema of the shop had 72,927."""
    assert size(engine.short_schema()) < 7_000 and size(engine.overview()["request"]) < 4_000
    for t in topics(engine.model):
        jsonschema.Draft202012Validator.check_schema(engine.short_schema(t))
        assert size(engine.topic(t)) < 6_000, t


def test_a_model_is_offered_what_it_has(engine):
    plain = build({"name": "plain", "facts": {"t": {"table": "t", "date": "d"}}, "measures": {"n": {"fact": "t", "agg": "count"}}})
    assert set(topics(engine.model)) - set(topics(plain)) == {"experiments", "funnels", "cohorts"}
    assert engine.topic("funnels")["funnels"]["purchase"] == {"steps": ["viewed", "carted", "bought"], "within": "1 day", "per": "entity", "order": "ordered"}
    with pytest.raises(QueryError, match="topic: expected one of modifiers, formulas"):
        engine.topic("cohort")
    assert Engine(plain).topic("experiments")["keys"]["experiment"]["not"] == {}
