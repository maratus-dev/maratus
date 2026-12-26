"""Old words of facts, dimensions and measures (renamed 23 Dec 2026, before the first release) are refused with the word written now: no alias reads them."""
from __future__ import annotations

import copy
from typing import Any

import pytest

from maratus.model import ModelError, build

RAW: dict[str, Any] = {"tables": {"shops": {"key": "id"}},
                       "facts": {"stays": {"table": "stays", "from": "came", "to": "went"}, "sales": {"table": "sales", "date": "day", "joins": {"shops": "shop_id"}}},
                       "dimensions": {"shop": {"table": "shops", "expr": "id"}},
                       "measures": {"held": {"fact": "stays", "agg": "count"}, "sold": {"fact": "sales", "agg": "count"}}}


@pytest.mark.parametrize("path, written, said", [
    (("facts", "stays"), {"last": "went"}, "fact stays: `last` is now `last_day`"),
    (("facts", "sales", "versions"), {"version": "published", "per": "month", "read": "first"}, "fact sales: versions: `read` is now `default`"),
    (("dimensions", "shop"), {"lasts": "2 days"}, "dimension shop: `lasts` is now `longest`"),
    (("measures", "held"), {"read": "last"}, "`read: last` is now `read: closing`"),
    (("measures", "held"), {"read": "first"}, "`read: first` is now `read: opening`"),
    (("measures", "held"), {"read": "any"}, "`read: any` is now `read: touching`"),
    (("measures", "held"), {"read": "days"}, "`read: days` is now `read: each_day`"),
    (("measures", "held"), {"read": "start"}, "`read: start` is now `read: started`"),
    (("measures", "held"), {"read": "end"}, "`read: end` is now `read: ended`"),
    (("measures", "sold"), {"read": "last"}, "`read: last` is now `read: closing`"),
    (("facts", "stays"), {"next": "guest"}, "fact stays: `next` is now `until_next`"),
    (("facts", "sales"), {"following": {"after": "amount"}}, "fact sales: `following` is now `next`"),
    (("facts", "stays"), {"cap": "came + 30"}, "fact stays: `cap` is now `latest_end`"),
    (("measures", "held"), {"read": "ended", "ended": "cap"}, "measure held: `ended` is now `ended_by`"),
    (("facts", "prices", "changes"), {"of": "sales", "key": "shop_id", "value": "price", "ties": "max"}, "fact prices: changes: `ties` is now `pick`"),
    (("measures", "held"), {"read": "duration", "agg": "sum", "unit": "hours", "union": "shop"}, "measure held: `union` is now `merge_overlaps`"),
    (("measures", "held"), {"window": "event"}, "measure held: `window` is now `life: false` for `window: event`"),
    (("measures", "sold"), {"label": "sales"}, "`label` is now `description`"),
    (("dimensions", "shop"), {"label": "the shop"}, "`label` is now `description`"),
    (("modifiers", "m"), {"where": "day > 0", "label": "late"}, "`label` is now `description`"),
    (("facts", "sales"), {"design": {"weight": "w"}}, "`design` is now `survey`"),
    (("measures", "sold"), {"entity_values": True}, "`entity_values` is now `one_entity_per_value`"),
    (("tables", "both"), {"union": {"column": "part", "columns": ["id"], "of": {}}}, "`of` is now `parts`"),
    (("tables", "staff"), {"key": "id", "hierarchy": {"parent": "boss", "levels": 5}}, "`levels` is now `max_levels`"),
    (("calendar",), {"retail": {"ends": "last"}}, "`ends` is now `year_ends`"),
    (("facts", "sales"), {"source": "raw.sales"}, "`source` is now `source` of the table in `tables"),
    (("modifiers", "m", "trim"), {"measure": "sold", "top": 0.99}, "modifier m: trim: `top` is now `drop_above`"),
    (("modifiers", "m", "trim"), {"measure": "sold", "bottom": 0.99}, "modifier m: trim: `bottom` is now `drop_below`"),
    (("modifiers", "m", "trim"), {"measure": "sold", "top_n": 3}, "modifier m: trim: `top_n` is now `drop_largest`"),
    (("modifiers", "m", "cap"), {"measure": "sold", "top": 0.99}, "modifier m: cap: `top` is now `quantile`"),
    (("modifiers", "m"), {"filter": {"shop": [1]}}, "modifier m: `filter` is now `filters`"),
    (("modifiers", "m", "trim"), {"drop_above": 0.99, "by": "sold"}, "modifier m: trim: `by` is now `measure`"),
    (("modifiers", "m", "cap"), {"quantile": 0.99, "by": "sold"}, "modifier m: cap: `by` is now `measure`"),
    (("tables", "days", "groups"), {"of": "sales", "by": "day"}, "table days: groups: `by` is now `per`"),
    (("facts", "sales", "sessions", "visit"), {"pause": "30 minutes", "by": "shop_id"}, "fact sales: sessions.visit: `by` is now `per`"),
    (("facts", "sales", "versions"), {"per": "shop_id", "by": "day"}, "fact sales: versions: `by` is now `version`"),
    (("modifiers", "m", "trim"), {"measure": "sold", "drop_above": 0.99, "empty": False}, "modifier m: trim: `empty` is now `unranked: drop` for `empty: false`"),
    (("facts", "sales", "versions"), {"version": "published", "per": "month", "order": ["adopted", "modified"]}, "fact sales: versions: `order` is now `values`"),
])
def test_an_old_word_is_refused_with_the_new_one(path: tuple[str, ...], written: dict[str, Any], said: str) -> None:
    raw = copy.deepcopy(RAW)
    at = raw
    for k in path:
        at = at.setdefault(k, {})
    at |= written
    with pytest.raises(ModelError) as e:
        build(raw)
    assert said in str(e.value)


def test_the_model_itself_loads() -> None:
    build(copy.deepcopy(RAW))
