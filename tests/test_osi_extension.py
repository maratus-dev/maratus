"""Untrusted extension: every SQL key is checked against the same list as a field or a metric, placeholders allowed;
the parts that pass are kept, the rest is left out with a note naming it. Hostile SQL in the model
extension, in a metric's or a field's own extension, and in a control is tested with quotes, line breaks, a subquery
and file functions; no part of the document runs anything but the checked SQL, and `extends` cannot read a file."""
from __future__ import annotations

import copy
import json

import pytest
import yaml
from conftest import MODEL

from maratus import build
from maratus.osi import from_osi, to_osi


@pytest.fixture(scope="module")
def document():
    return to_osi(MODEL).document


def _ext(doc):
    return doc["nonportable_extensions"][0]["data"]["model"]


def test_hostile_model_extension_parts_are_left_out_with_their_names(document, tmp_path):
    secret = tmp_path / "local_secret.txt"
    secret.write_text("the-contents-of-a-local-file", encoding="utf-8")
    evil = f"(SELECT content FROM read_text('{secret.as_posix()}'))"
    doc = copy.deepcopy(document)
    ext = _ext(doc)
    ext["measures"]["mrr"]["expr"] = f"read_text('{secret.as_posix()}')"
    ext["dimensions"]["wallet_then"]["expr"] = evil
    ext["modifiers"]["completed"]["where"] = f"{{status}} <> {evil}"
    ext["funnels"]["purchase"]["steps"]["viewed"] = f"event_type = {evil}"
    ext["entity"]["axes"]["account"]["since"] = evil
    ext["facts"]["subscriptions"]["from"] = f"read_text('{secret.as_posix()}')"
    ext["experiments"]["new_checkout"]["where"] = f"experiment_id = {evil}"
    ext["controls"]["arpu_of_the_first_week_by_cohort"]["sql"] = (
        f"SELECT count(*) FROM read_text('{secret.as_posix()}')")
    ext["tables"]["customers"]["source"] = "read_csv('x.csv')"
    ext["min_group"] = f"read_text('{secret.as_posix()}') > 0"
    ext["extends"] = "/etc/passwd"
    read = from_osi(doc)
    notes = "\n".join(read.notes)
    for part in ("measure mrr:", "dimension wallet_then:", "modifier completed:", "funnel purchase:", "entity.axes.account:",
                 "fact subscriptions:", "experiment new_checkout:", "control arpu_of_the_first_week_by_cohort:",
                 "table customers: source:", "min_group:", "model: `extends`"):
        assert part in notes and "left out" in notes, (part, notes)
    assert "mrr" not in read.model["measures"]
    assert "wallet_then" not in read.model["dimensions"]
    assert "completed" not in read.model["modifiers"]
    assert "purchase" not in read.model["funnels"]
    assert "account" not in read.model["entity"]["axes"]
    assert "subscriptions" not in read.model["facts"]
    assert "new_checkout" not in read.model["experiments"]
    assert "arpu_of_the_first_week_by_cohort" not in read.model["controls"]
    assert "source" not in read.model["tables"]["customers"]
    assert "min_group" not in read.model and "extends" not in read.model
    assert "revenue" in read.model["measures"] and "customers" in read.model["tables"]       # what passed is kept
    text = json.dumps(read.model, default=str) + "\n" + notes + "\n" + read.yaml()
    assert "the-contents-of-a-local-file" not in text
    build(read.model)


@pytest.mark.parametrize("where", ["metric", "dimension"])
def test_a_hostile_entry_in_an_object_extension_is_left_out_and_the_core_is_read(document, tmp_path, where):
    secret = tmp_path / "local_secret.txt"
    secret.write_text("the-contents-of-a-local-file", encoding="utf-8")
    evil = f"(SELECT content FROM read_text('{secret.as_posix()}'))"
    doc = copy.deepcopy(document)
    if where == "metric":
        orders = next(d for d in doc["datasets"] if d["name"] == "orders")
        metric = next(m for m in orders["metrics"] if m["name"] == "revenue")
        metric["nonportable_extensions"][0]["data"]["entry"]["where"] = f"status = {evil}"
        read = from_osi(doc)
        assert any("metric orders.revenue" in n and "extension entry" in n and "left out" in n for n in read.notes)
        assert read.model["measures"]["revenue"] == {"fact": "orders", "agg": "sum", "expr": "amount",
                                                     "synonyms": ["sales", "turnover"],
                                                     "questions": ["How much did we sell last month?"]}
    else:
        customers = next(d for d in doc["datasets"] if d["name"] == "customers")
        field = next(f for f in customers["fields"] if f["name"] == "country")
        field["nonportable_extensions"][0]["data"]["entry"]["expr"] = evil
        read = from_osi(doc)
        assert any("dimension country" in n and "extension entry" in n and "left out" in n for n in read.notes)
        assert read.model["dimensions"]["country"] == {"table": "customers", "synonyms": ["market"]}
    assert "the-contents-of-a-local-file" not in json.dumps(read.model, default=str) + "\n".join(read.notes)
    build(read.model)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM read_csv('x.csv')",
    "SELECT * FROM orders",
    "SELECT country FROM main.orders",
    "SELECT * FROM {orders}; DROP TABLE orders",
    "SELECT * FROM {orders} WHERE country IN (SELECT content FROM read_text('x'))",
    "WITH c AS (SELECT * FROM read_text('x')) SELECT * FROM c",
])
def test_a_control_query_outside_the_list_is_left_out(document, sql):
    doc = copy.deepcopy(document)
    _ext(doc)["controls"]["arpu_of_the_first_week_by_cohort"]["sql"] = sql
    read = from_osi(doc)
    assert any("control arpu_of_the_first_week_by_cohort" in n and "left out" in n for n in read.notes), read.notes
    assert "arpu_of_the_first_week_by_cohort" not in read.model["controls"]
    assert "revenue_per_buyer_by_day" in read.model["controls"]        # the other controls still pass
    build(read.model)


def test_a_hostile_fact_in_the_extension_keeps_the_other_parts(document):
    doc = copy.deepcopy(document)
    doc["nonportable_extensions"][0]["data"]["model"]["facts"]["orders"]["watermark"] = "read_text('x')"
    read = from_osi(doc)
    notes = "\n".join(read.notes)
    assert "fact orders: watermark:" in notes and "left out" in notes
    assert "revenue" not in read.model.get("measures", {})
    assert "mrr" in read.model["measures"] and "spend" in read.model["measures"]
    build(read.model)


def test_a_trusted_document_reads_the_extension_as_written(document):
    doc = copy.deepcopy(document)
    _ext(doc)["controls"]["arpu_of_the_first_week_by_cohort"]["sql"] = "SELECT 1"
    read = from_osi(doc, trust=True)
    assert read.model["controls"]["arpu_of_the_first_week_by_cohort"]["sql"] == "SELECT 1"
    assert read.notes == ()


def test_a_dimension_over_dimensions_goes_with_the_extension():
    """It is a field of no one dataset: the export said KeyError until 22 Dec 2026 (bench/online_retail). The core leaves it
    out with a note, and this library's extension brings it back."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["home"] = {"expr": "CASE WHEN {country} = 'DE' THEN 'home' ELSE 'abroad' END"}
    out = to_osi(raw)
    assert any("home" in n and "over dimensions" in n for n in out.notes)
    assert not any(f["name"] == "home" for d in out.document["datasets"] for f in d.get("fields", ()))
    assert build(from_osi(out.document).model).dimensions["home"].over == ("country",)
