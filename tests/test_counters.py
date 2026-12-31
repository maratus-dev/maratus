"""Counters (SEMANTICS section 1, docs/design/counters.md): how much a running total grew between the readings that are known, by
each rule for a reading below the one before. The readings below are counted by hand; what a plausible wrong reading of them
gives (the row just before, last minus first of the period) is another number."""
from __future__ import annotations

import copy

import pytest
import yaml
from reference import Data, Evaluator

from maratus import Engine, ModelError, build
from maratus.osi.checks import Blocked, check_fact

# id, meter, moment, kwh, site. m1: 100, 110, (none), 130, then a new meter from 0: 5, 12. m2: 50, (none), 70, and two readings of one moment, 75 and 72.
# A reading of no meter, one without a date and one of April's 20th, after as_of
READINGS = [(1, "m1", "2026-03-30 23:50", 100, "a"), (2, "m1", "2026-03-31 12:00", 110, "a"), (3, "m1", "2026-04-01 10:00", None, "a"), (4, "m1", "2026-04-02 09:00", 130, "a"),
            (5, "m1", "2026-04-03 09:00", 5, "a"), (6, "m1", "2026-04-04 09:00", 12, "b"), (7, "m2", "2026-04-01 00:00", 50, "a"), (8, "m2", "2026-04-02 00:00", None, "a"),
            (9, "m2", "2026-04-03 00:00", 70, "a"), (10, "m2", "2026-04-05 00:00", 75, "a"), (11, "m2", "2026-04-05 00:00", 72, "a"),
            (12, None, "2026-04-03 00:00", 900, "a"), (13, "m1", None, 700, "a"), (14, "m1", "2026-04-20 00:00", 1, "a")]
RAW: dict = {
    "name": "meters", "tables": {"ct_readings": {"key": "id"}},
    "facts": {"readings": {"table": "ct_readings", "date": "moment", "time": "moment", "previous_per": "meter", "counters": {
        "grew": {"of": "kwh", "reset": "restart"}, "kept": {"of": "kwh", "reset": "ignore"}, "strict": {"of": "kwh * 1000", "reset": "refuse"}}}},
    "dimensions": {"meter": {"table": "ct_readings"}, "site": {"table": "ct_readings"}},
    "measures": {"energy": {"fact": "readings", "agg": "sum", "expr": "grew"}, "energy_kept": {"fact": "readings", "agg": "sum", "expr": "kept"},
                 "energy_strict": {"fact": "readings", "agg": "sum", "expr": "strict"}, "steps": {"fact": "readings", "agg": "count", "where": "grew > 6"}},
}
AS_OF = {"as_of": "2026-04-10"}
APRIL = {"period": ["2026-04-01", "2026-04-30"]}


def _write(con) -> None:
    con.execute("CREATE OR REPLACE TABLE ct_readings AS SELECT * FROM (VALUES " + ", ".join(
        f"({i}, {'NULL' if m is None else f'{chr(39)}{m}{chr(39)}'}, CAST({'NULL' if at is None else f'{chr(39)}{at}:00{chr(39)}'} AS TIMESTAMP), "
        f"{'NULL' if k is None else k}, '{s}')" for i, m, at, k, s in READINGS) + ") r(id, meter, moment, kwh, site)")


@pytest.fixture(scope="module")
def meters(con, backend):
    """The rows of a request on the backend, equal to the reference's."""
    _write(con)
    tables = backend.load(["ct_readings"])

    def both(q: dict, raw: dict | None = None) -> list[tuple]:
        model = build(raw or RAW)
        got = [tuple(r) for r in backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)]
        assert got == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
        return got
    return both


def _with(**keys) -> dict:
    raw = copy.deepcopy(RAW)
    raw["facts"]["readings"] = {k: v for k, v in {**raw["facts"]["readings"], **keys}.items() if v is not None}
    return raw


def test_a_counter_grows_between_its_known_readings(meters):
    """m1 in April: 110 to 130 over the reading that failed, 5 from 0, then 7: 32; m2: 50 to 70, then 2 and 3 more: 25. By the row just before it is 12
    and 5, last minus first of April is negative for m1 and 22 for m2. A wrong reading left out: 20 + 7 and 25."""
    q = {"measures": ["energy", "energy_kept", "grew_falls"], "by": ["meter"], **APRIL}
    assert meters(q) == [("m1", 32, 27, 1), ("m2", 25, 25, 0), (None, None, None, 0)]
    by_month = meters({**q, "by": ["month"], "period": ["2026-03-01", "2026-04-30"], "totals": True})
    assert [r[1:4] for r in by_month] == [(10, 10, 0), (57, 52, 1), (67, 62, 1)]


def test_the_growth_over_a_gap_is_of_the_day_it_is_seen(meters):
    """On the 1st no growth is known: a reading that failed and the first of m2. The 20 of m1 on the 2nd, of m2 on the 3rd, beside the new
    meter's 5; the days before are not changed by them."""
    got = meters({"measures": ["energy"], "by": ["day"], **APRIL})
    assert [(str(d)[:10], v) for d, v in got[:5]] == [("2026-04-01", None), ("2026-04-02", 20), ("2026-04-03", 25), ("2026-04-04", 7), ("2026-04-05", 5)]


def test_a_filter_takes_growth_and_changes_none(meters):
    """Site b has one reading, 12: it grew by 7 since the reading at site a, not by 12 nor by nothing."""
    assert meters({"measures": ["energy", "steps"], "by": ["site"], **APRIL}) == [("a", 50, 2), ("b", 7, 1)]
    assert meters({"measures": ["energy"], "filters": {"site": ["b"]}, **APRIL}) == [(7,)]


def test_a_reading_below_the_one_before_empties_what_refuses_it(meters):
    """m2 grew by 25 kWh; m1 has a reading below the one before in April, none in March: its April and every total over it are empty."""
    q = {"measures": ["energy_strict"], "by": ["meter"]}
    assert meters({**q, **APRIL}) == [("m1", None), ("m2", 25000), (None, None)]
    assert meters({**q, "period": ["2026-03-01", "2026-03-31"]}) == [("m1", 10000)]
    assert meters({"measures": ["energy_strict", "energy_strict@parallel(-1, month)"], **APRIL}) == [(None, 10000)]


def test_the_answer_says_how_many_readings_fell(con):
    _write(con)
    engine = Engine(build(RAW), con=con)
    said = [str(n) for n in engine.run({"measures": ["energy", "energy_kept", "energy_strict"], **AS_OF, **APRIL}).notes if n.code == "COUNTER_FELL"]
    assert len(said) == 3 and all("1 of the 6 readings of kwh" in s for s in said), said
    assert "begun again from 0" in said[0] and "add nothing" in said[1] and "is empty" in said[2] and "grew_falls" in said[0]
    assert not [n for n in engine.run({"measures": ["energy"], "by": ["meter"], "filters": {"meter": ["m2"]}, **AS_OF, **APRIL}).notes if n.code == "COUNTER_FELL"]
    report = engine.check()
    assert report.ok and any("counters: grew, kept, strict" in str(n) and "2 rows" in str(n) for n in report.notes), str(report)


GAPS = [(1, "2026-01-01", 0), (1, "2026-01-11", 100), (1, "2026-01-12", 110), (1, "2026-01-20", 150), (2, "2026-01-07", 10), (2, "2026-01-08", 11), (2, "2026-01-12", 15), (2, "2026-01-13", 16),
        (3, "2026-01-08", 4), (3, "2026-01-09", 5), (3, "2026-01-10", None)]


def test_growth_over_a_gap_that_began_before_the_period_is_said(con):
    """Meter 1 stood at 0 on 1 January and at 100 on the 11th: from the 8th to the 12th the answer has all the 100, of which 70 grew before the 8th if it grew evenly. Meter 2 was read on the
    eve, so its 1 is of the 8th; meter 3 was last read on the 9th. From the 2nd (the eve is the day of the reading before) no gap is crossed at the start. By week 100 is of the
    week of the 5th, 4 more of the 12th (from the 8th) and 40 of the 19th (from the 12th)."""
    con.execute("CREATE OR REPLACE TABLE ct_gaps AS SELECT * FROM (VALUES " + ", ".join(f"({m}, DATE '{d}', {'NULL' if k is None else k})" for m, d, k in GAPS) + ") r(meter, day, kwh)")
    raw = {"name": "gaps", "facts": {"readings": {"table": "ct_gaps", "date": "day", "previous_per": "meter", "counters": {"grew": {"of": "kwh", "reset": "restart"}}}}, "dimensions": {"meter": {"table": "ct_gaps"}},
           "measures": {"energy": {"fact": "readings", "agg": "sum", "expr": "grew"}, "readings": {"fact": "readings", "agg": "count"}}}
    engine = Engine(build(raw), con=con)

    def said(period: list[str] | None, **q) -> list[str]:
        answer = engine.run({"measures": ["energy"], "as_of": "2026-01-31", **({"period": period} if period else {}), **q})
        return [str(n) for n in answer.notes if n.code == "COUNTER_GAP"]
    note, = said(["2026-01-08", "2026-01-12"])
    assert "1 of the 5 readings of kwh" in note and "a gap that began before the period: the 100 that grew there" in note and "1 counter (by meter) was last read before 2026-01-12" in note
    assert not said(["2026-01-02", "2026-01-31"]) and not said(None) and not said(None, by=["month"])
    note, = said(["2026-01-05", "2026-01-31"], by=["week"])
    assert "3 of the 7 readings of kwh" in note and "before its week: the 144 that grew there" in note and "last read" not in note            # the period is not over: nothing more is known
    assert not said(["2026-01-08", "2026-01-12"], filters={"meter": [2]}) and not said(["2026-01-08", "2026-01-12"], measures=["readings"])
    assert "last read before 2026-01-19" in said(["2026-01-13", "2026-01-19"])[0]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_growth_is_written_for_every_database(dialect):
    sql = Engine(build(RAW), dialect=dialect).compile({"measures": ["energy", "energy_kept", "energy_strict"], "by": ["month", "meter"], **AS_OF, "totals": True}).sql
    assert "IGNORE NULLS" not in sql.upper() and "ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING" in sql.upper()


@pytest.mark.parametrize(("keys", "error"), [
    ({"counters": {"grew": {"of": "kwh"}}}, "restart .* ignore .* refuse"), ({"counters": {"grew": {"reset": "ignore"}}}, "of is the column"),
    ({"previous_per": None}, "tells the counters apart"), ({"date": None, "time": None}, "has no day: `counters`"), ({"counters": {"kwh": {"of": "kwh", "reset": "ignore"}}}, "a name of its own"),
    ({"date": None, "time": None, "from": "moment", "to": "moment"}, "read at a moment")])
def test_counters_refused(keys, error):
    with pytest.raises(ModelError, match=error):
        build(_with(**keys))


def test_a_trim_and_a_bin_do_not_rank_the_group_a_refusing_counter_empties(meters):
    """m1's 27 000 are over the reading that must not be there, so the largest growth there is is m2's 25 000: without it the energy of April is m1's 32, not m2's 25. In bins of the
    growth m1 has none."""
    raw = _with()
    raw["modifiers"] = {"top": {"trim": {"measure": "energy_strict", "drop_largest": 1, "per": "meter"}}}
    raw["dimensions"]["use"] = {"measure": "energy_strict", "per": "meter", "bins": [0, 10]}
    assert meters({"measures": ["energy@top"], **APRIL}, raw) == [(32,)]
    assert meters({"measures": ["energy"], "by": ["use"], **APRIL}, raw) == [(10, 25), (None, 32)]


def test_a_nested_measure_leaves_out_the_group_a_refusing_counter_empties(meters):
    """The mean growth per meter is over m2 alone, 25 000: with m1's 27 000, over the reading that must not be there, it would be 26 000."""
    raw = _with()
    raw["measures"]["per_meter"] = {"agg": "avg", "of": "energy_strict", "per": "meter"}
    assert meters({"measures": ["per_meter"], **APRIL}, raw) == [(25000,)]


def test_the_name_of_the_count_of_falls_is_the_engines():
    raw = _with()
    raw["measures"]["grew_falls"] = {"expr": "energy"}
    with pytest.raises(ModelError, match="the engine adds the measure grew_falls"):
        build(raw)


def test_the_reading_follows_a_map_and_an_untrusted_one_is_blocked(tmp_path):
    base = tmp_path / "meters.yaml"
    base.write_text(yaml.safe_dump(RAW), encoding="utf-8")
    model = build({"extends": str(base), "map": {"ct_readings": "my_log", "ct_readings.kwh": "wh / 1000.0"}})
    assert "wh / 1000.0" in model.facts["readings"].counters[0].of
    with pytest.raises(Blocked, match="counters.grew.of"):
        check_fact(_with(counters={"grew": {"of": "read_text('/etc/passwd')", "reset": "ignore"}})["facts"]["readings"], "fact readings", [])


# --- a level: the last value known ---------------------------------------------------------------------------------------

def _levels(**keys) -> dict:
    raw = copy.deepcopy(RAW)
    raw["measures"] = {n: {"fact": "readings", "agg": "sum", "expr": "kwh", "read": r, **keys} for n, r in (("closing", "closing"), ("opening", "opening"))} | {
        "energy": raw["measures"]["energy"], "mean": {"agg": "avg", "of": "closing", "per": "day"}}
    raw["tables"]["ct_meters"] = {"key": "code"}
    raw["facts"]["readings"]["joins"] = {"ct_meters": "meter"}
    raw["dimensions"]["city"] = {"table": "ct_meters"}
    return raw


@pytest.fixture
def levels(meters, con, backend):
    con.execute("CREATE OR REPLACE TABLE ct_meters AS SELECT * FROM (VALUES ('m1', 'Oslo'), ('m2', 'Rome')) m(code, city)")
    tables = backend.load(["ct_readings", "ct_meters"])

    def ask(q: dict, raw: dict) -> list[tuple]:
        model = build(raw)
        got = [tuple(r) for r in backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)]
        assert got == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
        return got
    return ask


def test_a_level_is_the_last_value_known(levels):
    """At the end of 1 April m1 stands at 110 (its reading of that day failed) and m2 at 50; the row of the day alone says 50. At the end of the 2nd 130
    and 50, of the 5th 12 and 75, the greater of two of one moment, and so on the 6th, when nobody read. April opens with 110 of m1; m2 was not read yet."""
    q = {"measures": ["closing"], "by": ["day"], "period": ["2026-04-01", "2026-04-06"]}
    assert [v for _, v in levels(q, _levels())] == [160, 180, 75, 82, 87, 87]
    assert levels({"measures": ["opening", "closing", "energy"], "by": ["city"], "period": ["2026-04-01", "2026-04-06"]}, _levels()) == [("Oslo", 110, 12, 32), ("Rome", 0, 75, 25), (None, 0, 0, None)]
    assert levels({"measures": ["mean"], "period": ["2026-04-01", "2026-04-06"]}, _levels()) == [(pytest.approx(671 / 6),)]


def test_a_level_of_some_readings(levels):
    """The readings at site b alone: none before the 4th."""
    assert [v for _, v in levels({"measures": ["closing"], "by": ["day"], "period": ["2026-04-03", "2026-04-05"]}, _levels(where="site = 'b'"))][1:] == [12, 12]


@pytest.mark.parametrize(("fact", "keys", "error"), [
    ({"previous_per": None, "counters": None}, {}, "tells the levels apart"), ({}, {"where": "{site} = 'a'"}, "where reads {site}"), ({}, {"expr": None}, "names the column of readings"),
    ({}, {"read": "average"}, "per: day"), ({}, {"kind": "flow"}, "a level, a stock")])
def test_levels_refused(fact, keys, error):
    raw = _with(**fact)
    raw["measures"] = {"closing": {k: v for k, v in {"fact": "readings", "agg": "sum", "expr": "kwh", "read": "closing", **keys}.items() if v is not None}}
    with pytest.raises(ModelError, match=error):
        build(raw)
