"""Old words of a request (renamed 23 Dec 2026, before the first release) are refused with the word written now: no alias reads them."""
from __future__ import annotations

from typing import Any

import pytest
from conftest import MODEL

from maratus import Engine, QueryError


@pytest.mark.parametrize("written, said", [
    ({"sample": {"fraction": 0.1, "whole": {"measure": "revenue", "top": 0.9}}}, "sample.whole: `top` is now `above_quantile`"),
    ({"sample": {"fraction": 0.1, "whole": {"measure": "revenue", "above": 9}}}, "sample.whole: `above` is now `above_value`"),
    ({"where": {"or": [{"country": "DE"}]}}, "query: `where` is now `filters`"),
    ({"measures": ["x"], "define": {"x": {"of": "revenue", "where": {"country": "DE"}}}}, "define.x: `where` is now `filters`"),
    ({"sample": {"fraction": 0.1, "whole": {"above_value": 9, "by": "revenue"}}}, "sample.whole: `by` is now `measure`"),
])
def test_an_old_word_of_a_request_is_refused_with_the_new_one(written: dict[str, Any], said: str) -> None:
    with pytest.raises(QueryError) as e:
        Engine.from_file(MODEL).compile({"measures": ["revenue"], "as_of": "2026-03-20", **written})
    assert said in str(e.value)
