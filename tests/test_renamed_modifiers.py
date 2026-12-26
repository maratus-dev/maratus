"""Modifiers whose word changed (renamed.py): the old one is refused, in a request, inside share(...) and in a model, with the word to write now."""
from __future__ import annotations

import jsonschema
import pytest

from maratus import ModelError, QueryError, build
from maratus.renamed import MODIFIERS, modifier_now

MODEL = {
    "name": "stand", "facts": {"sales": {"table": "sales", "date": "day"}}, "dimensions": {"category": {"table": "sales", "expr": "category"}},
    "measures": {"revenue": {"fact": "sales", "agg": "sum", "expr": "amount"}},
}
# (an old reference, its old word, the reference now)
OLD = [
    ("revenue@all(category)", "all", "revenue@total(category)"),
    ("revenue@shift(-1, month)@all", "all", "revenue@shift(-1, month)@total"),
    ("revenue@change(-1, month)", "change", "revenue@relative_change(-1, month)"),
    ("revenue@all(category)@change(-1, month)", "all", "revenue@total(category)@relative_change(-1, month)"),
]


@pytest.mark.parametrize(("old", "word", "now"), OLD)
def test_an_old_word_is_refused_and_the_request_written_with_the_new_one_is_offered(engine, old, word, now):
    q = {"measures": [old.replace("category", "country")], "by": ["month"], "period": ["2026-03-01", "2026-03-31"]}
    with pytest.raises(QueryError, match=f"`@{word}` is now `@{MODIFIERS[word]}`") as e:
        engine.compile(q)
    offered = [a.request["measures"] for a in e.value.alternatives]
    assert offered == [[now.replace("category", "country")]]
    with pytest.raises(ModelError, match=f"`@{word}` is now `@{MODIFIERS[word]}`"):
        build({**MODEL, "measures": {**MODEL["measures"], "x": {"expr": f"{old} + 1"}}})


@pytest.mark.parametrize(("bare", "now"), [
    ("revenue@paid@share", "revenue@share(paid)"),
    ("revenue@D7@paid@share", "revenue@D7@share(paid)"),
    ("revenue@share@paid", None),
    ("revenue@paid@shift(-1, month)@delta", "revenue@paid@delta(-1, month)"),
    ("revenue@same_entities@shift(-1, period)@relative_change", "revenue@same_entities@relative_change(-1, period)"),
    ("revenue@shift(-1, month)@delta@paid", "revenue@delta(-1, month)@paid"),
])
def test_a_word_without_its_brackets_is_refused_with_the_reference_that_has_them(engine, bare, now):
    """`@share` meant the last modifier before it, `@delta` the shift before it: the order said what brackets say (until 23 Dec 2026)."""
    q = {"measures": [bare], "by": ["month"], "period": ["2026-03-01", "2026-03-31"]}
    with pytest.raises(QueryError, match="says in brackets") as e:
        engine.compile(q)
    assert f"write {now}" in str(e.value) if now else "write revenue@share(month)@paid for the part of each row in the total over month" in str(e.value)
    if now:
        assert [a.request["measures"] for a in e.value.alternatives] == [[now]]
    assert not jsonschema.Draft202012Validator(engine.request_schema()).is_valid(q)
    with pytest.raises(ModelError, match="says in brackets"):
        build({**MODEL, "measures": {**MODEL["measures"], "x": {"expr": "revenue@shift(-1, month)@delta + 1"}}})


@pytest.mark.parametrize(("bare", "said"), [
    ("revenue@share", "revenue@share(country)"), ("revenue@delta", "revenue@delta(-1, month)"), ("revenue@paid@relative_change", "revenue@paid@relative_change(-1, month)")])
def test_a_word_with_nothing_before_it_has_an_example_of_the_request(engine, bare, said):
    with pytest.raises(QueryError) as e:
        engine.compile({"measures": [bare], "by": ["country"], "period": ["2026-03-01", "2026-03-31"]})
    assert f"write {said}" in str(e.value)


def test_a_word_that_was_not_renamed_has_no_new_one():
    assert modifier_now("total(country)") is None and modifier_now("allvip") is None
