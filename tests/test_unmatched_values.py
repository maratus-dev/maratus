"""A row whose key finds no row of the joined table is in the empty group of what is read through that table, whatever the dimension's
expression makes of empty columns (SEMANTICS section 1). Counted by hand:

| order | client | campaign | amount |      | campaign | channel | cost |      | client | brought by |
|-------|--------|----------|--------|      |----------|---------|------|      |--------|------------|
| 1 Mar | 1      | a        | 1      |      | a        | ads     | 5    |      | 1      | a          |
| 2 Mar | 2      | b        | 2      |      | b        | (empty) | 20   |      | 2      | z (none)   |
| 3 Mar | 2      | c (none) | 4      |
| 4 Mar | 1      | (empty)  | 8      |

`source: coalesce(channel, 'unknown')`: ads 1, unknown 2 (the campaign is there, its channel is empty), empty 12. An outer join's empty columns
read as the table's own give unknown 14."""
from __future__ import annotations

import copy
import re
from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator, with_roles

from maratus import Engine, build, rollup_sql
from maratus.dialect import DIALECTS
from maratus.model.reached import fills_empty

ROWS = """
CREATE TABLE campaigns AS SELECT * FROM (VALUES ('a', 'ads', 5), ('b', NULL, 20)) t(campaign, channel, cost);
CREATE TABLE clients AS SELECT * FROM (VALUES (1, DATE '2026-03-01', 'a'), (2, DATE '2026-03-01', 'z')) t(client, came, brought_by);
CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2026-03-01', 1, 'a', 1), (2, DATE '2026-03-02', 2, 'b', 2), (3, DATE '2026-03-03', 2, 'c', 4),
    (4, DATE '2026-03-04', 1, NULL, 8)) t(id, day, client, campaign, amount);
CREATE TABLE tags AS SELECT * FROM (VALUES (1, 'x'), (1, 'y'), (2, NULL)) t(id, tag);
CREATE TABLE plans AS SELECT * FROM (VALUES (1, 'a', DATE '2026-03-01'), (2, 'c', DATE '2026-03-01')) t(client, campaign, since);
"""
RAW: dict[str, Any] = {
    "name": "shop",
    "entity": {"table": "clients", "key": "client", "anchor": "came", "joins": {"acquired": "brought_by"}},
    "tables": {"campaigns": {"key": "campaign"}, "acquired": {"table": "campaigns", "key": "campaign"}, "tags": {"bridge": "id"}},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "client", "joins": {"campaigns": "campaign", "tags": "id"}},
              "plans": {"table": "plans", "from": "since", "entity": "client", "joins": {"campaigns": "campaign"}},
              "launches": {"table": "campaigns"}},
    "dimensions": {"channel": {"table": "campaigns"}, "source": {"table": "campaigns", "expr": "coalesce(channel, 'unknown')"},
                   "kind": {"table": "campaigns", "expr": "CASE WHEN channel = 'ads' THEN 'paid' ELSE 'other' END"},
                   "size": {"table": "campaigns", "expr": "coalesce(cost, 0)", "bins": [0, 10]},
                   "tag": {"table": "tags", "expr": "coalesce(tag, 'none')"},
                   "brought": {"table": "acquired", "expr": "coalesce(channel, 'unknown')"},
                   "plan": {"fact": "plans", "table": "campaigns", "expr": "coalesce(channel, 'unknown')"},
                   "first_source": {"fact": "orders", "take": "first", "table": "campaigns", "expr": "coalesce(channel, 'unknown')"},
                   "last_source": {"fact": "orders", "take": "last", "table": "campaigns", "expr": "coalesce(channel, 'unknown')"},
                   "source_orders": {"measure": "orders", "per": "source"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                 "launches": {"fact": "launches", "agg": "count"}, "unnamed": {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{source} = 'unknown'"}},
    "modifiers": {"not_paid": {"filters": {"kind": "other"}}},
}
SPAN = {"period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(ROWS)
    yield c
    c.close()


@pytest.mark.parametrize("asked, rows", [
    ({"by": ["source"]}, {("ads", 1), ("unknown", 2), (None, 12)}),
    ({"by": ["kind"]}, {("paid", 1), ("other", 2), (None, 12)}),
    ({"by": ["size"]}, {(0, 1), (10, 2), (None, 12)}),
    ({"by": ["acquired__source"]}, {("ads", 9), (None, 6)}),                       # through another role of the table
    ({"by": ["brought"]}, {("ads", 9), (None, 6)}),                                # client 2 was brought by a campaign that is not there
    ({"by": ["tag"]}, {("x", 1), ("y", 1), ("none", 2), (None, 12)}),              # through a bridge
    ({"by": ["plan"]}, {("ads", 9), (None, 6)}),                                   # the row in force, of a campaign that is not there
    ({"by": ["first_source"]}, {("ads", 9), ("unknown", 6)}),                      # the first order whose campaign is there
    ({"by": ["last_source"]}, {("ads", 9), ("unknown", 6)}),                       # not the last order, whose campaign is not
    ({"by": ["source_orders"]}, {(1, 3), (None, 12)}),                             # rows without a value of `per` have none
    ({"filters": {"source": "unknown"}}, {(2,)}),
    ({"filters": {"and": [{"source": {"not": ["ads"]}}]}}, {(14,)}),                         # `not` keeps the rows without a value
    ({"measures": ["revenue@not_paid", "unnamed"]}, {(2, 2)}),
    ({"measures": ["launches"], "by": ["source"], "period": None}, {("ads", 1), ("unknown", 1)}),     # the table's own rows
])
def test_a_row_that_finds_nothing_has_no_value(con, asked, rows):
    model = build(RAW)
    request = {k: v for k, v in {"measures": ["revenue"], **SPAN, **asked}.items() if v is not None}
    assert set(Engine(model, con=con, check_keys=False).run(request).rows) == rows
    ref = with_roles(model)
    assert set(Evaluator(ref, con, Data(ref, con)).answer(request)) == rows


VISITS = """
CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-01', TIMESTAMPTZ '2026-01-01 00:00:00+00'), (2, NULL, NULL), (3, DATE '2026-01-02', TIMESTAMPTZ '2026-01-02 00:00:00+00')) t(id, born, born_at);
CREATE TABLE visits AS SELECT * FROM (VALUES (1, DATE '2026-01-03', 1), (2, DATE '2026-01-03', 2), (3, DATE '2026-01-03', 4), (99, DATE '2026-01-03', 7), (NULL, DATE '2026-01-03', 9)) t(who, day, v);
CREATE TABLE stays AS SELECT who, day - 1 AS a, CASE WHEN who IN (1, 99) THEN day + 1 END AS b, v FROM visits;
"""


@pytest.mark.parametrize("since, zoned", [("coalesce(born, DATE '2026-01-01')", False), ("CASE WHEN born IS NULL THEN DATE '2026-01-01' ELSE born END", False),
                                          ("coalesce(born_at, TIMESTAMP '2026-01-01 00:00:00')", True)])
def test_an_axis_counts_from_no_date_of_an_entity_that_is_not_there(since, zoned):
    """Visits of 3 January: 1 of who was born on the 1st, 2 of who has no date (from 1 January by the SQL), 4 of who was born on the 2nd, 7 of 99,
    whom the table does not hold, and 9 of nobody: the last two, 16, are in the empty row. On day 2 with the first two they were 19."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute(VISITS)
    raw = {**({"timezone": "UTC"} if zoned else {}),
           "entity": {"table": "people", "key": "id", "anchor": "born", "axes": {"age": {"since": since, "units": ["hour", "day", "week"]}}},
           "tables": {"people": {"key": "id", **({"zoned": ["born_at"]} if zoned else {})}},
           "facts": {"visits": {"table": "visits", "date": "day", "entity": "who"}, "stays": {"table": "stays", "from": "a", "to": "b", "entity": "who"},
                     "births": {"table": "people", "date": "born", "entity": "id"}},
           "measures": {"x": {"fact": "visits", "agg": "sum", "expr": "v"}, "held": {"fact": "stays", "agg": "sum", "expr": "v"},
                        "began": {"fact": "stays", "agg": "sum", "expr": "v", "read": "started"}, "ended": {"fact": "stays", "agg": "sum", "expr": "v", "read": "ended"},
                        "births": {"fact": "births", "agg": "count"}}}
    model = build(raw)
    engine, ref = Engine(model, con=con, check_keys=False), with_roles(model)

    def ask(**request):
        request = {**request, "as_of": "2026-01-04"}
        got = {tuple(r) for r in engine.run(request).rows}
        if not zoned:            # the reference reads no SQL over an instant in `since`
            assert got == {tuple(r) for r in Evaluator(ref, con, Data(ref, con)).answer(request)}, request
        return got
    assert ask(measures=["x"], by=["age_day"]) == {(1, 4), (2, 3), (None, 16)}
    assert ask(measures=["x"], by=["age_week"]) == {(0, 7), (None, 16)}
    assert ask(measures=["x"], by=["age_hour"], fill=False) == {(24, 4), (48, 3), (None, 16)}
    assert ask(measures=["x", "x@total"], by=["age_day"]) == {(1, 4, 23), (2, 3, 23), (None, 16, 23)}
    assert ask(measures=["x", "x@ignore(age_day)"], filters={"age_day": {"between": [0, 9]}}) == {(7, 23)}
    assert ask(measures=["x"], filters={"age_hour": {"between": [0, 99]}}) == {(7,)}
    assert ask(measures=["began"], by=["age_day"]) == {(0, 4), (1, 3), (None, 16)}
    assert ask(measures=["ended"], by=["age_day"]) == {(3, 1), (None, 7)}
    assert ask(measures=["held"], by=["age_day"]) == {(0, 4), (1, 7), (2, 7), (3, 2), (None, 9)}      # each on its own days, up to 4 January; 9 in force that day
    assert ask(measures=["births"], by=["age_day"]) == {(0, 2), (None, 1)}          # the entity's own rows are there; one is on no day


def test_a_key_of_a_rollup_reads_it_so_too(con):
    """A rollup by the campaign answers `source` through it: the campaigns that are not there stay in the empty group."""
    raw = copy.deepcopy(RAW)
    raw["dimensions"]["campaign"] = {"table": "campaigns", "expr": "campaign"}
    raw["rollups"] = {"daily": {"measures": ["revenue"], "dimensions": ["campaign"], "grain": "day"}}
    model = build(raw)
    con.execute(f"CREATE OR REPLACE TABLE {model.rollups['daily'].table} AS {rollup_sql(model, 'daily', '2026-03-31')}")
    engine = Engine(model, con=con, rollups={"daily": "2026-03-31"})
    for by, want in (("source", {("ads", 1), ("unknown", 2), (None, 12)}), ("size", {(0, 1), (10, 2), (None, 12)})):
        got = engine.run({"measures": ["revenue"], "by": [by], **SPAN})
        assert set(got.rows) == want and "daily" in got.sql


def test_every_dialect_compiles_it():
    for dialect in DIALECTS:
        engine = Engine(build(RAW), dialect=dialect)
        for by, table in (("source", "campaigns"), ("kind", "campaigns"), ("size", "campaigns"), ("tag", "tags"), ("plan", "campaigns"), ("first_source", "campaigns")):
            sql = engine.compile({"measures": ["revenue"], "by": [by], **SPAN}).sql
            assert re.search(rf'WHEN (NOT )?\(?["\[]?{table}["\]]?\.["\[]?(campaign|id)["\]]? IS (NOT )?NULL', sql, re.IGNORECASE), (dialect, by, sql)
        plain = engine.compile({"measures": ["revenue"], "by": ["channel"], **SPAN}).sql
        assert not re.search(r"WHEN (NOT )?\S*campaigns\S* IS", plain, re.IGNORECASE), (dialect, "a plain column is read as it was")


def test_which_expressions_fill_empty_columns():
    """Those that surely do not are read as they were, without the check of the joined column."""
    for expr in ("channel", "upper(channel)", "cost / 10", "CAST(cost AS VARCHAR)", "CASE WHEN cost > 5 THEN 'x' END", "nullif(channel, 'ads')",
                 "coalesce(channel, kind)", "CASE WHEN cost > 5 AND channel IS NULL THEN 'x' END", "CASE channel WHEN 'ads' THEN 1 END"):
        assert not fills_empty(expr), expr
    for expr in ("coalesce(channel, 'x')", "CASE WHEN cost > 5 THEN 'x' ELSE 'y' END", "channel IS NULL", "'all'", "CASE WHEN channel IS NULL THEN 'x' END",
                 "concat(channel, 'x')", "nullif('x', channel)", "cost > 5 OR channel IS NULL", "greatest(cost, 1)", "some_function(channel)"):
        assert fills_empty(expr), expr
