"""A field of a column (a STRUCT, a VARIANT, JSON: the properties of an event) in a model's SQL.

Six events, four of the plan pro and two of free. `v.plan` reads as the column `plan` of a table `v`, which nothing joins, and the refusal
sent the author to declare a dimension on `v`, where there is no table to declare one on. What it says to write must run and give 4 and 2.
"""
from __future__ import annotations

import re

import duckdb
import pytest

from maratus import Engine, ModelError, build

KINDS = {"STRUCT": "{'plan': p, 'at': {'city': c}}", "VARIANT": "{'plan': p, 'at': {'city': c}}::VARIANT",
         "JSON": "to_json({'plan': p, 'at': {'city': c}})"}


def _model(expr: str | None = None, where: str | None = None) -> dict:
    return {"name": "m", "tables": {"events": {"key": "id"}}, "facts": {"events": {"date": "day"}},
            "dimensions": {"p": {"table": "events", "expr": expr or "id"}}, "measures": {"n": {"fact": "events", "agg": "count", **({"where": where} if where else {})}}}


def _rows(kind: str, raw: dict, by: list[str]) -> list[tuple]:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE events AS SELECT id, DATE '2026-01-05' AS day, {KINDS[kind]} AS v FROM (VALUES (1, 'pro', 'Oslo'), (2, 'pro', 'Oslo'), "
                "(3, 'pro', 'Riga'), (4, 'pro', 'Riga'), (5, 'free', 'Riga'), (6, 'free', 'Riga')) t(id, p, c)")
    return con.execute(Engine(build(raw)).compile({"measures": ["n"], "by": by, "as_of": "2026-02-01"}).sql).fetchall()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("written", "want"), [("v.plan", [("free", 2), ("pro", 4)]), ("events.v.plan", [("free", 2), ("pro", 4)]), ("v.at.city", [("Oslo", 2), ("Riga", 4)])])
def test_the_refusal_of_a_field_says_what_runs(kind, written, want):
    with pytest.raises(ModelError) as e:
        build(_model(written))
    found = re.search(r"where v is a column that has fields, write (\S+) \(a STRUCT, MAP or VARIANT\) or (\S+) \(JSON\)$", str(e.value))
    assert found and "declare a dimension on" in str(e.value)               # a table's column is told as before
    assert sorted(_rows(kind, _model(found[2 if kind == "JSON" else 1]), ["p"])) == want


def test_a_measures_condition_says_it_too():
    with pytest.raises(ModelError, match=r"read another table through a \{dimension\}; where v is a column that has fields, write v\['plan'\]"):
        build(_model(where="v.plan = 'pro'"))
    assert _rows("VARIANT", _model(where="v['plan'] = 'pro'"), []) == [(4,)]
