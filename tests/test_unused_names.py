"""A formula or a definition of a request that nothing names is not in the answer, and the answer says so (UNUSED_NAME):
nothing is dropped silently."""
from __future__ import annotations

from typing import Any

import pytest
from conftest import MODEL

from maratus import compile_query, load
from maratus.difference import compile_difference

AS_OF = "2026-03-15"


def _said(query: dict[str, Any]) -> list[str]:
    return [str(n) for n in compile_query(load(MODEL), {"as_of": AS_OF, **query}).notes if getattr(n, "code", None) == "UNUSED_NAME"]


@pytest.mark.parametrize(("query", "named"), [
    ({"measures": ["orders"], "formulas": {"twice": "2 * orders"}}, "formulas.twice"),
    ({"measures": ["orders"], "define": {"largest": {"of": "revenue", "agg": "max"}}}, "define.largest"),
    ({"measures": ["orders"], "formulas": {"a": "2 * orders", "b": "a + 1"}}, "formulas.a, formulas.b"),
])
def test_a_name_nothing_names_is_said(query, named):
    said = _said(query)
    assert len(said) == 1 and said[0].startswith(f"{named} "), said
    assert "put" in said[0] and "`measures`" in said[0]


@pytest.mark.parametrize("query", [
    {"measures": ["twice"], "formulas": {"twice": "2 * orders"}},
    {"measures": ["b@D7"], "formulas": {"a": "2 * orders", "b": "a + 1"}},
    {"measures": ["orders"], "having": {"twice": {"gt": 1}}, "formulas": {"twice": "2 * orders"}},
    {"measures": ["twice"], "sort": ["twice", "desc"], "by": ["country"], "formulas": {"twice": "2 * orders"}},
    {"measures": ["ratio"], "define": {"largest": {"of": "revenue", "agg": "max"}}, "formulas": {"ratio": "largest / revenue"}},
    {"measures": ["largest"], "define": {"largest": {"of": "revenue", "agg": "max"}}},
])
def test_a_name_that_is_named_is_not_said(query):
    assert not _said(query)


def test_a_difference_says_it_once():
    """Its steps compute one side each: a formula of the other side is not unused."""
    model = load(MODEL)
    start = {"measures": ["twice"], "formulas": {"twice": "2 * orders"}, "period": ["2026-01-01", "2026-01-31"], "as_of": AS_OF}
    end = {**start, "period": ["2026-02-01", "2026-02-28"]}
    difference = compile_difference(model, start, end)
    assert not [n for n in difference.notes if getattr(n, "code", None) == "UNUSED_NAME"], difference.notes
    difference = compile_difference(model, {**start, "formulas": {**start["formulas"], "thrice": "3 * orders"}}, end)
    assert [str(n).split()[0] for n in difference.notes if getattr(n, "code", None) == "UNUSED_NAME"] == ["formulas.thrice"], difference.notes
