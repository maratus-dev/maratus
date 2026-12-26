"""The catalog in steps: the overview of a small model and of a large one, the search, the details of a name."""
from __future__ import annotations

import json

import pytest

from maratus import Engine, QueryError
from maratus.catalog import catalog
from maratus.model import build


def large(n: int) -> Engine:
    return Engine(build({"name": "large", "facts": {"t": {"table": "t", "date": "d"}}, "dimensions": {"region": {"table": "t", "expr": "region"}},
                         "measures": {f"measure_{i:04}": {"fact": "t", "agg": "sum", "expr": f"c{i}", "description": f"the total of column {i}",
                                                          **({"synonyms": ["churn"]} if i == n - 1 else {})} for i in range(n)}}))


def test_the_overview_names_everything_of_a_small_model_with_a_line(engine):
    seen, whole = engine.overview(), catalog(engine.model)
    for section in ("measures", "dimensions", "modifiers"):
        assert list(seen[section]) == [x["name"] for x in whole[section]] and all(seen[section].values())
    keys = seen["calendar"]["keys"].split(", ")
    units = keys[:keys.index("retail_year") + 1]                            # each prefix goes before a period: together every key of `by`
    assert {*keys, *(f"{p}{u}" for p in ("cohort_", "stage_") for u in units), *(f"lifecycle_{u}" for u in units[:5])} == set(whole["calendar"])
    assert list(seen["request"]) == list(engine.short_schema()["properties"]) and seen["topics"]["examples"].startswith("worked requests")
    assert seen["measures"]["revenue"] == "sum of amount in orders; also sales, turnover"
    assert seen["dimensions"]["country"] == "country of customers: DE, FR, US; also market"
    assert seen["modifiers"]["paid"] == 'only channel: ["paid"]' and seen["modifiers"]["no_whales"] == "without entities by revenue: above the 0.99 quantile"


def test_opened_and_closed_are_not_told_alike(engine):
    """Both are a count of the rows of `tickets`: neither the catalog nor explain said which day a row counts on."""
    seen = engine.overview()["measures"]
    assert seen["tickets_opened"].endswith("on the day each starts") and seen["tickets_closed"].endswith("on the day each ends")
    assert engine.explain("tickets_opened") != engine.explain("tickets_closed").replace("closed", "opened")
    assert {x["name"]: x.get("read") for x in engine.catalog()["measures"]}["tickets_closed"] == "ended"


def test_a_large_model_comes_as_names_and_a_larger_one_says_what_it_left_out():
    some, many = large(300).overview(), large(3000).overview()
    assert len(some["measures"]) == 300 and isinstance(some["measures"], list) and "names without their lines" in some["next"]
    assert len(json.dumps(many)) < 20_000 and f"({len(many['measures'])} of 3000 measures" in many["next"] and "catalog(search=...)" in many["next"]
    assert large(3000).find("churn")["measures"] == {"measure_2999": "the total of column 2999; also churn"}
    assert next(iter(large(3000).find("measure_1234")["measures"])) == "measure_1234"


def test_a_search_reads_names_synonyms_words_and_values(engine):
    assert list(engine.find("sales")["measures"]) == ["revenue"]
    assert list(engine.find("refund")["measures"])[:2] == ["refunds", "refunded_amount"]
    assert next(iter(engine.find("average order")["measures"])) in ("median_aov", "avg_aov")
    assert "country" in engine.find("FR")["dimensions"]
    assert "forecasts" in engine.find("unusual days")["topics"]
    assert "cohort_month" in engine.find("cohort month")["calendar"]
    nothing = engine.find("profit")
    assert set(nothing) == {"search", "next"} and "the model does not hold it: say so" in nothing["next"]
    assert "the closest is revenue" in engine.find("revnue")["next"]


def test_the_details_of_each_kind_of_name(engine):
    whole = engine.catalog()
    got = engine.details(["arpu", "arpu@D7@paid", "country", "paid", "@paid", "D7", "shift(-1, month)", "life_week", "acq_campaigns__channel", "purchase.bought"])["names"]
    assert got["arpu"] == {**next(m for m in whole["measures"] if m["name"] == "arpu"), "counts": engine.explain("arpu")}
    assert got["arpu@D7@paid"] == {"counts": engine.explain("arpu@D7@paid")}
    assert got["country"] == next(d for d in whole["dimensions"] if d["name"] == "country") and got["paid"] == got["@paid"] == whole["modifiers"][0]
    assert list(got["D7"]["written"]) == ["D<n>"] and list(got["shift(-1, month)"]["written"]) == ["shift(n, unit)", "shift(n, period)"]
    assert got["life_week"]["kind"] == "calendar key of `by`" and got["acq_campaigns__channel"]["role_of"] == "channel"


def test_a_name_the_catalog_lacks_is_refused_with_the_one_meant(engine):
    for name, said in (("sales", "did you mean revenue"), ("market", "did you mean country"), ("profit", "'profit' is no name of the catalog"), ("revenue@whales", "unknown modifier 'whales'")):
        with pytest.raises(QueryError, match=said):
            engine.details([name])
