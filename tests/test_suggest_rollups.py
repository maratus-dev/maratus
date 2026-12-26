"""Rollups suggested from a log of requests: what they propose is what the engine then reads (its own matching rules),
the measures only the rows answer are not proposed, and the suggestions load as a model's `rollups`."""
from __future__ import annotations

import json

import yaml
from conftest import MODEL

from maratus import build, compile_query, load, rollup_sql
from maratus.__main__ import main
from maratus.suggest import read_log, suggest_rollups

LOG = [
    {"measures": ["revenue", "orders"], "by": ["month"], "as_of": "2026-03-20"},
    {"request": {"measures": ["revenue", "aov"], "by": ["month", "channel"], "as_of": "2026-03-20"}, "ms": 120},   # a log line with the request inside
    {"measures": ["revenue@D7", "new_customers@D7", "arpu@D7"], "by": ["cohort_month"], "as_of": "2026-03-20"},
    {"measures": ["buyers", "revenue"], "by": ["country"], "as_of": "2026-03-20"},             # buyers: a distinct count, from the rows
    {"measures": ["revenue@last(7, day)"], "by": ["day"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-03-20"},
    {"measures": ["revenue@no_whales"], "by": ["month"], "as_of": "2026-03-20"},              # a trim: from the rows
    {"measures": ["revenue", "spend"], "by": ["month"], "as_of": "2026-03-20"},
    {"measures": ["nope"]},                                                                     # refused by the model
]


def test_rollups_are_suggested_from_a_log_of_requests(tmp_path, capsys):
    path = tmp_path / "log.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in LOG), encoding="utf-8")
    model = load(MODEL)
    s = suggest_rollups(model, read_log(path))
    shapes = {x.name: (x.measures, x.shape.dimensions, x.shape.grain, x.shape.cohort, len(x.requests)) for x in s.rollups}
    assert shapes == {
        "orders_by_month": (["revenue", "orders"], (), "month", False, 2),          # the first and the last request
        "orders_by_month_channel": (["revenue", "orders"], ("channel",), "month", False, 1),
        "orders_by_day_cohorts": (["revenue"], (), "day", True, 1),
        "customers_by_day_cohorts": (["new_customers"], (), "day", True, 1),
        "orders_by_year_country": (["revenue"], ("country",), "year", False, 1),   # by country over all time: one row per year is enough
        "orders_by_day": (["revenue"], (), "day", False, 1),                       # a window reads days
        "spend_by_month": (["spend"], (), "month", False, 1),
    }
    assert s.rollups[0].name == "orders_by_month"                   # the most used first
    assert (s.requests, s.refused, s.answered, s.rows) == (8, 1, 6, 2)
    # as text, a `rollups:` section of the model; every request then reads every measure a rollup can hold from them
    assert main(["suggest-rollups", str(MODEL), str(path)]) == 0
    text = capsys.readouterr().out
    assert text == str(s) and text.startswith("# rollups suggested from 8 logged requests (1 refused by the model)\n")
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["rollups"] = yaml.safe_load(text)["rollups"]
    rolled = build(raw)
    for line in read_log(path)[:-1]:
        request = line.get("request", line)
        c = compile_query(rolled, request, rollups=dict.fromkeys(rolled.rollups, "2026-06-30"))
        read = {u.measure for u in c.rollups if u.verdict == "read"}
        assert read >= ({"revenue", "orders", "spend", "revenue@D7", "new_customers@D7", "revenue@last(7, day)"} & {u.measure for u in c.rollups}), request
    assert len(suggest_rollups(model, LOG).rollups) == 7


def _rounded(rows: list[tuple]) -> list[str]:
    """The rows in any order, floats rounded (sums in another order)."""
    return sorted(repr(tuple(round(v, 6) if isinstance(v, float) else v for v in r)) for r in rows)


def test_with_a_limit_the_narrower_rollups_are_folded_into_wider_ones(con):
    """Three tables instead of seven: the five of orders become one that answers every request of them, so each request
    still reads it (fewer tables, slower reads); the limit below the number of facts leaves the lightest out, and says so."""
    model = load(MODEL)
    s = suggest_rollups(model, LOG, limit=3)
    assert sorted(x.shape.fact for x in s.rollups) == ["customers", "orders", "spend"]
    orders = next(x for x in s.rollups if x.shape.fact == "orders")
    assert (orders.shape.grain, orders.shape.cohort, orders.shape.dimensions) == ("day", True, ("channel", "country"))
    assert len(orders.folded) >= 4 and s.answered == 6 and not s.dropped
    assert "folded in: " in str(s)
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["rollups"] = yaml.safe_load(str(s))["rollups"]
    rolled = build(raw)
    built = dict.fromkeys(rolled.rollups, "2026-06-30")
    tables = {}
    for r in rolled.rollups.values():
        con.execute(f"CREATE OR REPLACE TEMP TABLE fold_{r.name} AS {rollup_sql(rolled, r.name, '2026-06-30')}")
        tables[r.table] = f"fold_{r.name}"
    for request in LOG[:-1]:
        body = request.get("request", request)
        with_them = compile_query(rolled, body, tables, rollups=built)
        without = compile_query(rolled, body, rollups={})
        assert _rounded(con.execute(with_them.sql).fetchall()) == _rounded(con.execute(without.sql).fetchall()), body
    two = suggest_rollups(model, LOG, limit=2)
    assert len(two.rollups) == 2 and len(two.dropped) == 1 and "left out by the limit" in str(two)


def test_requests_are_weighed_by_the_time_they_took():
    """The same two requests: with the times of the log the slow one comes first and survives a limit its table cannot
    be folded into; without times the order is by name (one request each)."""
    by_fact = [{"measures": ["spend"], "by": ["month"], "as_of": "2026-03-20"}, {"measures": ["new_customers"], "by": ["month"], "as_of": "2026-03-20"}]
    timed = [{"request": by_fact[0], "ms": 9000}, {"request": by_fact[1], "seconds": 0.5}]
    model = load(MODEL)
    s = suggest_rollups(model, timed, limit=1)
    assert [x.shape.fact for x in s.rollups] == ["spend"] and s.timed == 2 and s.rollups[0].weight == 9.0
    assert 0.9 < s.share < 1.0 and "weighed by their time: 2 of 2" in str(s)
    assert [x.shape.fact for x in suggest_rollups(model, by_fact, limit=1).rollups] == ["customers"]
    swapped = [{"request": by_fact[0], "ms": 10}, {"request": by_fact[1], "ms": 9000}]
    assert [x.shape.fact for x in suggest_rollups(model, swapped, limit=1).rollups] == ["customers"]


def test_a_log_without_requests_a_rollup_can_answer():
    s = suggest_rollups(load(MODEL), [{"measures": ["buyers"], "by": ["month"]}, "not a request"])
    assert (s.rollups, s.requests, s.refused, s.answered, s.rows) == ((), 2, 1, 0, 1)
    assert str(s).endswith("rollups: {}\n")
