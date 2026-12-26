"""Rows for the declared values of a dimension (`"fill": ["priority"]`, SEMANTICS section 5, "Declared values"), counted by hand.

    id  day     priority  team   minutes      priority declares critical, high, moderate, low; team declares desk, field, night
    1   2 Mar   high      desk   10
    2   3 Mar   high      desk   30
    3   10 Mar  low       field  20
    4   1 Apr   low       desk   40
    5   2 Apr   unset     desk   5            a value the model does not declare
    6   3 Apr   empty     field  7

Without the word an answer by priority has no row for critical (the support field's question 3): "0 critical incidents" is not said.
"""
from __future__ import annotations

import pytest
import yaml

from maratus import Engine, QueryError, build
from maratus.catalog import request_schema
from maratus.errors import Conflict

ROWS = [(1, "2026-03-02", "high", "desk", 10), (2, "2026-03-03", "high", "desk", 30), (3, "2026-03-10", "low", "field", 20),
        (4, "2026-04-01", "low", "desk", 40), (5, "2026-04-02", "unset", "desk", 5), (6, "2026-04-03", None, "field", 7)]
RAW = """
name: incidents
tables: {incidents: {key: id}}
facts: {incidents: {date: day}}
dimensions:
  priority: {table: incidents, values: [critical, high, moderate, low]}
  team: {table: incidents, values: [desk, field, night]}
  owner: {table: incidents, expr: team}
  level: {table: incidents, expr: "minutes / 10.0", values: [0.5, 1, 2, 9]}
measures:
  incidents: {fact: incidents, agg: count}
  minutes: {fact: incidents, agg: sum, expr: minutes}
  longest: {fact: incidents, agg: max, expr: minutes}
  mean: {expr: "minutes / nullif(incidents, 0)"}
"""
MODEL = yaml.safe_load(RAW)
ASKED = {"as_of": "2026-04-30"}


@pytest.fixture(scope="module")
def ask(con, backend):
    con.execute("CREATE OR REPLACE TABLE dv_incidents (id INTEGER, day DATE, priority VARCHAR, team VARCHAR, minutes INTEGER)")
    con.execute("INSERT INTO dv_incidents VALUES " + ", ".join(
        f"({i}, DATE '{d}', {'NULL' if p is None else repr(p)}, '{t}', {m})" for i, d, p, t, m in ROWS))
    tables = backend.load(["incidents"], prefix="dv_")

    def of(request: dict, **model: object) -> list[tuple]:
        return [tuple(r) for r in backend.query(Engine(build({**MODEL, **model}), tables, dialect=backend.name).compile({**ASKED, **request}).sql)]
    return of


def test_every_declared_value_is_a_row(ask):
    """critical and moderate: 0 incidents, 0 minutes, no longest one; the values the data has beside the declared ones stay. Wrong: no rows for the two."""
    request = {"measures": ["incidents", "minutes", "longest", "mean"], "by": ["priority"]}
    found = [("high", 2, 40, 30, 20), ("low", 2, 60, 40, 30), ("unset", 1, 5, 5, 5), (None, 1, 7, 7, 7)]
    assert ask(request) == ask({**request, "fill": False}) == found
    assert ask({**request, "fill": ["priority"]}) == [("critical", 0, 0, None, None), found[0], found[1], ("moderate", 0, 0, None, None), found[2], found[3]]


def test_the_filters_of_the_request_cut_the_declared_values(ask):
    """A value no row of the answer may have is no row: a 0 for `high` under a filter on `critical` would say there were none."""
    of = lambda **q: ask({"measures": ["incidents"], "by": ["priority"], "fill": ["priority"], **q})
    assert of(filters={"priority": ["critical", "low"]}) == [("critical", 0), ("low", 2)]
    assert of(filters={"priority": {"not": ["low", "high"]}}) == [("critical", 0), ("moderate", 0), ("unset", 1), (None, 1)]
    assert of(filters={"priority": {"empty": True}}) == [(None, 1)]
    assert of(filters={"team": ["field"]}) == [("critical", 0), ("high", 0), ("low", 1), ("moderate", 0), (None, 1)]
    assert of(filters={"or": [{"priority": "critical"}, {"priority": {"starts_with": "l"}, "team": "desk"}]}) == [("critical", 0), ("low", 1)]
    assert of(period=["2025-01-01", "2025-01-31"]) == [("critical", 0), ("high", 0), ("low", 0), ("moderate", 0)]      # no row of the data at all


def test_with_the_other_keys_found_and_with_the_periods(ask):
    """By owner (not declared) each owner found has every priority; by month every month of `period`, also May, which has no data."""
    got = ask({"measures": ["incidents"], "by": ["owner", "priority"], "fill": ["priority"], "period": ["2026-03-01", "2026-03-31"]})
    assert got == [("desk", "critical", 0), ("desk", "high", 2), ("desk", "low", 0), ("desk", "moderate", 0),
                   ("field", "critical", 0), ("field", "high", 0), ("field", "low", 1), ("field", "moderate", 0)]
    months = ask({"measures": ["incidents"], "by": ["month", "priority"], "fill": ["priority"], "period": ["2026-02-01", "2026-03-31"]})
    assert [(str(m)[:7], p, n) for m, p, n in months] == [
        ("2026-02", "critical", 0), ("2026-02", "high", 0), ("2026-02", "low", 0), ("2026-02", "moderate", 0),
        ("2026-03", "critical", 0), ("2026-03", "high", 2), ("2026-03", "low", 1), ("2026-03", "moderate", 0)]
    empty = ask({"measures": ["incidents"], "by": ["month", "priority"], "fill": ["priority"], "period": ["2025-01-01", "2025-02-28"]})
    assert len(empty) == 8 and {n for *_, n in empty} == {0}
    late = ask({"measures": ["incidents"], "by": ["month", "priority"], "fill": ["priority"], "period": ["2026-04-01", "2026-05-31"],
                "filters": {"priority": ["low"]}})
    assert [n for *_, n in late] == [1, None]            # nothing is known of May as of 30 April


def test_two_dimensions_cross_their_values_and_those_found(ask):
    """Four priorities by three teams, and `unset` and the empty one with each of the three teams: eighteen rows, six of them found."""
    request = {"measures": ["incidents"], "by": ["priority", "team"]}
    got = ask({**request, "fill": ["priority", "team"]})
    assert len(got) == 18 and {r for r in got if r[2]} == set(ask(request))
    assert ("critical", "night", 0) in got and ("unset", "night", 0) in got and (None, "desk", 0) in got
    assert len(ask({**request, "fill": ["priority"]})) == 2 * 4 + 2      # desk and field are found, night is not


def test_totals_shares_and_the_order_read_the_same_rows(ask):
    """An added row is a row: 0 % of the whole, sorted among the others, kept or cut by `having`; the total does not change."""
    request = {"measures": ["incidents", "part"], "formulas": {"part": "incidents / incidents@total(priority)"}, "by": ["priority"], "fill": ["priority"],
               "filters": {"priority": ["critical", "high", "low"]}}
    assert ask({**request, "totals": True}) == [("critical", 0, 0, False), ("high", 2, 0.5, False), ("low", 2, 0.5, False), (None, 4, 1, True)]
    assert ask({**request, "sort": "incidents", "limit": 2}) == [("high", 2, 0.5), ("low", 2, 0.5)]
    assert ask({**request, "having": {"incidents": {"lt": 1}}}) == [("critical", 0, 0)]
    levels = ask({"measures": ["incidents"], "by": ["owner", "priority"], "fill": ["priority"], "subtotals": True, "filters": {"owner": ["field"]}})
    assert [r[:3] for r in levels] == [("field", "critical", 0), ("field", "high", 0), ("field", "low", 1), ("field", "moderate", 0), ("field", None, 1),
                                       ("field", None, 2)]


def test_numbers_as_values(ask):
    got = ask({"measures": ["incidents"], "by": ["level"], "fill": ["level"], "filters": {"level": {"gt": 0.5, "lt": 9}}})
    assert [(float(v), n) for v, n in got] == [(0.7, 1), (1, 1), (2, 1), (3, 1), (4, 1)]
    assert [float(v) for v, n in ask({"measures": ["incidents"], "by": ["level"], "fill": ["level"]}) if not n] == [9]


@pytest.mark.parametrize("fill, said", [
    (["owner"], "declares no `values`"), (["team"], "team is not in `by`"), (["month"], "month is no dimension of the model with declared"),
    ([], "expected true, false"), (["priority", "priority"], "each once"), ("priority", "expected true, false")])
def test_what_fill_does_not_take(ask, fill, said):
    with pytest.raises(QueryError, match=said):
        ask({"measures": ["incidents"], "by": ["priority", "owner", "month"], "fill": fill})


def test_small_groups_and_candidates_refuse_the_word(ask):
    """A declared value without rows is a group below any minimum: the merge would hide it, or show what it protects."""
    request = {"measures": ["incidents"], "by": ["priority"], "fill": ["priority"]}
    with pytest.raises(Conflict, match='"min_group": false'):
        ask(request, min_group="incidents >= 2")
    assert len(ask({**request, "min_group": False}, min_group="incidents >= 2")) == 6
    many = {**MODEL["dimensions"], "team": {"table": "incidents", "values": list(range(5000))}}
    with pytest.raises(QueryError, match="20,000 combinations"):
        ask({"measures": ["incidents"], "by": ["priority", "team"], "fill": ["priority", "team"]}, dimensions=many)


def test_a_feature_table_over_a_spine_has_the_rows_of_its_spine():
    engine = Engine(build(MODEL), {"incidents": "incidents"})
    with pytest.raises(Conflict, match="the keys of the spine"):
        engine.compile_features({"measures": ["incidents"], "by": ["priority"], "fill": ["priority"]}, spine=[("high", "2026-03-20")])


def test_a_difference_from_a_pasted_query_names_the_rows_it_has_not(con):
    """The query's GROUP BY has no critical: the step from the query to its reading says so, as for a period without rows."""
    con.execute("CREATE OR REPLACE TABLE incidents AS SELECT * FROM (VALUES " + ", ".join(
        f"({i}, DATE '{d}', '{p}', '{t}', {m})" for i, d, p, t, m in ROWS[:4]) + ") v(id, day, priority, team, minutes)")
    try:
        sql = "SELECT priority, count(*) FROM incidents WHERE day BETWEEN '2026-03-01' AND '2026-04-30' GROUP BY 1"
        request = {"measures": ["incidents"], "by": ["priority"], "period": ["2026-03-01", "2026-04-30"], "fill": ["priority"], **ASKED}
        result = Engine(build(MODEL), con=con).difference_sql(sql, request)
        assert {r[2] for r in result.rows if r[0] == "critical" and r[1] == 1} == {"the query -> its reading: the model keeps a row for a period without rows"}
    finally:
        con.execute("DROP TABLE incidents")


def test_the_schema_names_the_dimensions_that_declare_values():
    listed = request_schema(build(MODEL))["properties"]["fill"]["anyOf"][1]["items"]["enum"]
    assert listed == ["priority", "team", "level"]
    plain = {**MODEL, "dimensions": {"owner": MODEL["dimensions"]["owner"]}}
    assert request_schema(build(plain))["properties"]["fill"]["type"] == "boolean"


def test_it_compiles_on_every_database():
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        engine = Engine(build(MODEL), {"incidents": "incidents"}, dialect=dialect)
        for by in (["priority"], ["month", "priority"], ["owner", "priority"]):
            sql = engine.compile({"measures": ["incidents", "longest"], "by": by, "fill": ["priority"], "period": ["2026-03-01", "2026-04-30"], **ASKED}).sql
            assert "'critical'" in sql and "'moderate'" in sql, dialect
