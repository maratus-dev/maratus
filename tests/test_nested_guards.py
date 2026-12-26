"""A nested measure over a measure with a guard (SEMANTICS sections 3 and 5): the guard is asked in each group, whatever `per` is. Counted by hand."""
from __future__ import annotations

import pytest
from reference import Data, Evaluator

from maratus import Engine, build

# id, meter, site, day, kwh: m1 10 and 20, m2 one reading of 90, m3 40 and 20, m4 none with a site; a reading of no meter
READINGS = [(1, "m1", "a", "2026-04-01", 10), (2, "m1", "a", "2026-04-02", 20), (3, "m2", "a", "2026-04-02", 90),
            (4, "m3", "b", "2026-04-02", 40), (5, "m3", "b", "2026-04-03", 20), (6, None, "b", "2026-04-03", 500), (7, None, "b", "2026-04-03", 500)]
GUARDED = {"fact": "readings", "agg": "sum", "expr": "kwh", "guard": "n >= 2"}
RAW: dict = {
    "name": "meters", "tables": {"ng_readings": {"key": "id"}, "ng_meters": {"key": "meter"}},
    "entity": {"table": "ng_meters", "key": "meter"},
    "facts": {"readings": {"table": "ng_readings", "date": "day", "entity": "meter"}},
    "dimensions": {"meter": {"table": "ng_readings"}, "site": {"table": "ng_readings"}},
    "measures": {"n": {"fact": "readings", "agg": "count"}, "kwh": GUARDED, "same": {"expr": "kwh + 0"},
                 **{f"avg_{per}": {"agg": "avg", "of": "kwh", "per": per} for per in ("meter", "entity", "day")},
                 "avg_of_formula": {"agg": "avg", "of": "same", "per": "meter"}, "meters": {"agg": "count", "of": "kwh", "per": "meter"},
                 "own": {"agg": "avg", "of": "kwh", "per": "meter", "guard": "n >= 5"}},
}
AS_OF = {"as_of": "2026-04-10"}


@pytest.fixture(scope="module")
def ask(con, backend):
    """The rows of a request on the backend, equal to the reference's."""
    con.execute("CREATE OR REPLACE TABLE ng_readings AS SELECT i AS id, m AS meter, s AS site, CAST(d AS DATE) AS day, k AS kwh FROM (VALUES " + ", ".join(
        f"({i}, {'NULL' if m is None else f'{chr(39)}{m}{chr(39)}'}, '{s}', '{d}', {k})" for i, m, s, d, k in READINGS) + ") r(i, m, s, d, k)")
    con.execute("CREATE OR REPLACE TABLE ng_meters AS SELECT * FROM (VALUES ('m1'), ('m2'), ('m3')) r(meter)")
    tables, model = backend.load(["ng_readings", "ng_meters"]), build(RAW)

    def both(q: dict) -> list[tuple]:
        got = [tuple(r) for r in backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)]
        assert got == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
        return got
    return both


def test_the_average_per_meter_leaves_out_a_meter_the_guard_empties(ask):
    """m1 30 and m3 60 are 45; with the one reading of m2, 90, it was 60 (30 if m2 were a 0). Per day: 1 April has one reading; 150 on the 2nd and
    1020 on the 3rd are 585."""
    assert ask({"measures": ["avg_meter", "avg_entity", "avg_of_formula", "avg_day", "meters"]}) == [(45, 45, 45, 585, 2)]
    assert ask({"measures": ["avg_meter", "avg_entity"], "guards": False}) == [(60, 60)]


def test_the_guard_is_asked_in_the_group_and_not_in_the_answer_s_row(ask):
    """Site a: m1's 30 (with m2's 90 it was 60); from 2 April on, no meter of a has two readings, though the site has them. By day no meter has two."""
    assert ask({"measures": ["avg_meter", "meters"], "by": ["site"], "totals": True}) == [("a", 30, 1, False), ("b", 60, 1, False), (None, 45, 2, True)]
    assert ask({"measures": ["avg_meter", "meters", "n"], "by": ["site"], "period": ["2026-04-02", "2026-04-03"]}) == [("a", None, 0, 2), ("b", 60, 1, 4)]
    assert ask({"measures": ["avg_meter@last(3, day)"], "by": ["day"], "period": ["2026-04-02", "2026-04-03"]})[0][1] == 30
    assert ask({"measures": ["own"]}) == [(45,)] and ask({"measures": ["own"], "by": ["site"]}) == [("a", None), ("b", None)]


def test_the_notes_name_the_guard_or_that_it_is_off(con, ask):
    engine = Engine(build(RAW), con=con)
    assert "kwh: shown only where n >= 2 (the model's guard)" in [str(n) for n in engine.run({"measures": ["avg_meter"], **AS_OF}).notes]
    assert "GUARD_OFF" in [n.code for n in engine.run({"measures": ["avg_meter"], "guards": False, **AS_OF}).notes]


def test_the_rows_behind_the_average_show_the_group_the_guard_empties(con, ask):
    """m2's group is there without a value (it showed 90, and the average of the rows was 60, not the cell's 45), over a formula too."""
    engine = Engine(build(RAW), con=con)
    for measure in ("avg_meter", "avg_of_formula"):
        assert sorted(engine.rows({"measures": [measure], **AS_OF}, {}).rows) == [("m1", 30), ("m2", None), ("m3", 60)]
        assert sorted(engine.rows({"measures": [measure], "guards": False, **AS_OF}, {}).rows) == [("m1", 30), ("m2", 90), ("m3", 60)]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_it_is_written_for_every_database(dialect):
    Engine(build(RAW), dialect=dialect).compile({"measures": ["avg_meter", "avg_entity"], "by": ["site"], **AS_OF, "totals": True})
