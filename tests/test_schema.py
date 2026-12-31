"""The JSON Schema of a request: every request the engine takes fits it, and names the model does not have do not."""
from __future__ import annotations

import json

import jsonschema
import pytest
from hypothesis import HealthCheck, given, settings
from test_differential import DIFF_MODEL, requests, triangle_requests, window_requests

from maratus import Engine, QueryError, answer_schema
from maratus.catalog import request_schema
from maratus.compiler import REQUEST_KEYS
from maratus.topics import needed, short_schema

SCHEMA = request_schema(DIFF_MODEL)
VALID = jsonschema.Draft202012Validator(SCHEMA)


def test_the_schema_is_a_valid_json_schema():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)
    assert json.loads(json.dumps(SCHEMA)) == SCHEMA


def test_the_schema_has_every_key_of_a_request():
    assert set(SCHEMA["properties"]) == set(REQUEST_KEYS) - {"entity"}      # offered only by a model with several entities to pick from


def test_the_schema_takes_a_date_or_a_relative_period_as_a_cut():
    """before() and after() take the words of `period` (docs/design/relative-cuts.md); the schema refused what the engine answers."""
    for cut, taken in (("after(2026-03-01)", True), ("after(last 45 days)", True), ("before(this month)", True), ("before(last month)", True), ("after(soon)", False)):
        assert VALID.is_valid({"measures": [f"revenue@{cut}"], "as_of": "2026-04-30"}) is taken, cut


def test_the_schema_takes_or_and_and_beside_the_dimensions():
    """Every entry of a mapping holds, so `or` stands beside a dimension, inside a part too."""
    req = {"measures": ["revenue"], "filters": {"country": "DE", "or": [{"status": "x"}, {"channel": "paid", "and": [{"status": {"not": ["y"]}}]}]}}
    Engine(DIFF_MODEL).compile(req)
    assert VALID.is_valid(req)


def test_a_step_of_a_funnel_stands_beside_a_formula_of_the_request():
    """With `formulas` any name is a measure's, and a step has a dot (a request the engine answered did not fit: the big run of 23 Dec 2026)."""
    req = {"measures": ["any_buy.bought", "f"], "by": ["country"], "formulas": {"f": "revenue * 2"}, "as_of": "2026-02-10"}
    Engine(DIFF_MODEL).compile(req)
    assert VALID.is_valid(req) and VALID.is_valid({**req, "define": {"heavy": {"measure": "orders"}}})
    assert not VALID.is_valid({**req, "measures": ["any_buy.bought.twice", "f"]})


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(req=requests() | window_requests() | triangle_requests())
def test_every_request_the_engine_takes_fits_the_schema(req):
    try:
        Engine(DIFF_MODEL).compile(req)
    except QueryError:
        return
    errors = [e.message for e in VALID.iter_errors(req)]
    assert not errors, (req, errors)
    short = jsonschema.Draft202012Validator(short_schema(DIFF_MODEL, *needed(req)))           # what an assistant reads: the short schema and the topics it was sent to
    assert not (errors := [e.message for e in short.iter_errors(req)]), (req, needed(req), errors)


@pytest.mark.parametrize("req", [
    {"measures": ["nope"]},
    {"measures": ["revenue@nope"]},
    {"measures": ["revenue@total(nope)"]},
    {"measures": ["revenue@total(country, nope)"]},
    {"measures": ["revenue@total(countrychannel)"]},
    {"measures": ["revenue@total(period)"]},
    {"measures": ["revenue@share(total(nope))"]},
    {"measures": ["revenue@share(nope)"]},
    {"measures": ["revenue"], "by": ["month", "country"], "subtotals": [["nope"]]},
    {"measures": ["revenue@shift(-1, fortnight)"]},
    {"measures": ["aov@anchor(nope)"]},
    {"measures": ["revenue"], "by": ["nope"]},
    {"measures": ["revenue"], "by": ["stage_decade"]},
    {"measures": ["revenue"], "filters": {"nope": 1}},
    {"measures": ["revenue"], "filters": {"country": {"maybe": 1}}},
    {"measures": ["revenue"], "filters": {"or": [{"country": "DE"}, {"nope": 1}]}},
    {"measures": ["revenue"], "filters": {"or": []}},
    {"measures": ["revenue"], "filters": {"or": [{"country": "DE"}, {}]}},
    {"measures": ["revenue"], "filters": {"or": [{"month": 1}]}},
    {"measures": ["revenue"], "filters": {"and": [{"country": {"maybe": 1}}]}},
    {"measures": ["revenue"], "period": ["2026-01-01"]},
    {"measures": ["revenue"], "limit": 0},
    {"measures": ["revenue"], "as_of": "yesterday"},
    {"measures": ["revenue"], "extra": 1},
    {"measures": []},
    {"by": ["month"]},
])
def test_names_the_model_does_not_have_are_refused_by_both(req):
    assert list(VALID.iter_errors(req))
    with pytest.raises(QueryError):
        Engine(DIFF_MODEL).compile(req)


def test_the_examples_in_the_schema_s_words_are_requests_the_engine_takes():
    """The words of `sample` and `intervals` showed forms the engine refuses since the words changed ({"replicates": 200}): an assistant copies what it reads."""
    shown = {}
    for key, x in SCHEMA["properties"].items():
        text, at = x.get("description", ""), 0
        while (at := text.find('{"', at)) >= 0:
            value, end = json.JSONDecoder().raw_decode(text[at:])
            shown.setdefault(key, []).append(value)
            at += end
    assert len(shown["sample"]) == 2 and len(shown["intervals"]) == 2
    for key in ("sample", "intervals"):
        for value in shown[key]:
            req = {"measures": ["revenue"], key: value, "as_of": "2026-04-30"}
            Engine(DIFF_MODEL).compile(req)
            assert VALID.is_valid(req), req


def test_a_list_of_names_stands_in_the_schema_once(engine):
    """The names of the dimensions stood in the pattern of each modifier that takes them, over and over: 73 thousand characters for the shop, half of them names.
    46 thousand, not 45: a filter's `gte`, `lte`, `ends_with`, `contains` and `case_sensitive` stand in it, no list of names twice."""
    assert len(json.dumps(engine.request_schema(), ensure_ascii=False)) < 46_000


def test_the_schema_names_every_measure_modifier_and_dimension(engine):
    schema = engine.request_schema()
    assert set(schema["properties"]["by"]["items"]["anyOf"][0]["enum"]) >= {"country", "orders_d7", "cohort_month", "life_week", "stage_month"}
    for m in engine.model.measures:
        assert m in schema["properties"]["measures"]["description"]
    valid = jsonschema.Draft202012Validator(schema)
    assert valid.is_valid({"measures": ["arpu@D7@no_whales@paid", "revenue@life( 7 , 13 )", "aov@anchor(signup)@D7", "buyers@last(7, day)", "revenue@total(country,month)"],
                           "by": ["month"], "filters": {"country": {"not": ["US"], "empty": False}}, "sort": ["month", "asc"], "totals": True})


ANSWER = jsonschema.Draft202012Validator(answer_schema())


@pytest.mark.parametrize("req", [
    {"measures": ["revenue", "spend"], "by": ["month", "country"], "totals": True},
    {"measures": ["retention", "arpu@D7"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30"},
    {"measures": ["revenue"], "by": ["country"], "filters": {"country": "nowhere"}},
])
def test_every_answer_fits_the_answer_schema(con, req):
    import datetime as dt
    import math
    from decimal import Decimal

    from conftest import MODEL

    from maratus import Result
    jsonschema.Draft202012Validator.check_schema(answer_schema())
    result = Engine.from_file(MODEL, con=con).run(req)
    odd = Result(("day", "x", "y"), ((dt.datetime(2026, 1, 1, 12), Decimal("1.5"), math.nan),), keys=("day",))
    for data in (json.loads(result.json()), result.to_dict() | {"sql": result.sql}, odd.to_dict()):
        assert not [e.message for e in ANSWER.iter_errors(data)]
    assert list(ANSWER.iter_errors(result.to_dict() | {"extra": 1}))


def test_the_command_line_prints_both_schemas(engine, capsys):
    from conftest import MODEL

    from maratus.__main__ import main
    assert main(["schema", str(MODEL)]) == 0
    assert json.loads(capsys.readouterr().out) == engine.request_schema()
    assert main(["schema", str(MODEL), "--answer"]) == 0
    assert json.loads(capsys.readouterr().out) == answer_schema()
