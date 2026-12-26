"""Groups of entities by what they did in a window the request chooses (`define` with a `period`, docs/design/define-groups.md): counted
by hand on a clinic of six patients, and the same on the shop against SQL written by hand."""
from __future__ import annotations

import duckdb
import jsonschema
import pytest

from maratus import Engine, ModelError, QueryError, build
from maratus.catalog import request_schema

# doses of a drug: ann in both quarters; bob in the first; cid in the second; dot in none; eve on the last day of the first quarter and in July;
# fay was born (joined) in June and has none. Visits of July and August are what is asked of the group.
CLINIC = """
CREATE TABLE patients (id VARCHAR, joined DATE);
INSERT INTO patients VALUES ('ann', '2025-01-01'), ('bob', '2025-01-01'), ('cid', '2025-01-01'), ('dot', '2025-01-01'), ('eve', '2025-01-01'), ('fay', '2026-06-10');
CREATE TABLE doses (id INTEGER, patient VARCHAR, day DATE, mg INTEGER, form VARCHAR);
INSERT INTO doses VALUES (1, 'ann', '2026-01-10', 10, 'pill'), (2, 'ann', '2026-04-05', 30, 'drops'), (3, 'bob', '2026-02-01', 20, 'pill'),
    (4, 'cid', '2026-04-20', 40, 'pill'), (5, 'eve', '2026-03-31', 50, 'drops'), (6, 'eve', '2026-07-02', 60, 'pill'), (7, 'bob', '2026-02-20', 5, 'drops');
CREATE TABLE visits (patient VARCHAR, day DATE, cost INTEGER);
INSERT INTO visits VALUES ('ann', '2026-07-05', 1), ('bob', '2026-07-06', 10), ('cid', '2026-08-01', 100), ('dot', '2026-08-02', 1000),
    ('eve', '2026-08-03', 10000), ('fay', '2026-08-04', 100000), ('bob', '2026-02-01', 500000);
"""
MODEL = {
    "name": "clinic",
    "tables": {"patients": {"key": "id"}},
    "entity": {"table": "patients", "key": "id", "anchor": "joined"},
    "facts": {"doses": {"table": "doses", "date": "day", "entity": "patient"}, "visits": {"table": "visits", "date": "day", "entity": "patient"},
              "patients": {"table": "patients", "date": "joined", "entity": "id"}},
    "dimensions": {"patient": {"table": "patients", "expr": "id"}, "form": {"table": "doses"},
                   "last_form": {"fact": "doses", "expr": "form", "take": "last"}, "form_in_period": {"fact": "doses", "expr": "form", "take": "first", "period": "request"},
                   "doses_now": {"measure": "doses", "period": "request"}},
    "measures": {"doses": {"fact": "doses", "agg": "count"}, "mg": {"fact": "doses", "agg": "sum", "expr": "mg"}, "strength": {"fact": "doses", "agg": "avg", "expr": "mg"},
                 "cost": {"fact": "visits", "agg": "sum", "expr": "cost"}, "patients": {"fact": "patients", "agg": "count"},
                 "mean_cost": {"agg": "avg", "of": "cost", "per": "entity"}},
    "modifiers": {"no_top": {"trim": {"measure": "cost", "drop_largest": 1}}},
}
Q1, Q2, SUMMER = ["2026-01-01", "2026-03-31"], ["2026-04-01", "2026-06-30"], ["2026-07-01", "2026-08-31"]
QUARTERS = {"q1": {"measure": "doses", "period": Q1}, "q2": {"measure": "doses", "period": Q2}}
AS_OF = "2026-08-31"


@pytest.fixture(scope="module")
def clinic():
    con = duckdb.connect()
    con.execute(CLINIC)
    engine = Engine(build(MODEL), con=con)
    return lambda request: engine.run({"as_of": AS_OF, **request})


def rows(answer) -> list[tuple]:
    return [tuple(r) for r in answer.rows]


def codes(answer) -> set[str]:
    return {n.code for n in answer.notes}


def test_in_the_first_quarter_and_not_in_the_second(clinic):
    """bob (doses in February alone) and eve (31 March, the last day of the window; her dose of July is in neither): their visits of the
    summer cost 10 + 10000. The plausible wrong answers: 10011 keeps ann, whose doses of the first quarter are rows 'not in the second';
    0 reads the doses in the request's own period."""
    got = clinic({"measures": ["cost"], "period": SUMMER, "define": QUARTERS, "filters": {"q1": {"gt": 0}, "q2": 0}})
    assert rows(got) == [(10010,)]
    assert "DEFINED" in codes(got) and not {"UNUSED_NAME", "WINDOW_SO_FAR"} & codes(got)
    assert "q1 (doses per id of patients in 2026-01-01 to 2026-03-31)" in next(str(n) for n in got.notes if n.code == "DEFINED")
    assert rows(clinic({"measures": ["cost"], "period": SUMMER, "define": QUARTERS, "filters": {"q1": {"gt": 0}, "q2": {"gt": 0}}})) == [(1,)]          # in both


def test_a_breakdown_by_the_group_with_totals(clinic):
    """The groups of the two windows as keys: dot (and fay, who joined after both) did nothing in either, 0 and not empty; the totals row
    is the whole of the summer. The value of an average is empty where no row is in the window: `lt` does not keep it, `empty` does."""
    got = clinic({"measures": ["cost", "patients@ignore(period)"], "by": ["q1", "q2"], "period": SUMMER, "define": QUARTERS, "totals": True})
    assert rows(got) == [(0, 0, 101000, 2, False), (0, 1, 100, 1, False), (1, 0, 10000, 1, False), (1, 1, 1, 1, False), (2, 0, 10, 1, False), (None, None, 111111, 6, True)]
    weak = {"weak": {"measure": "strength", "period": Q1}}
    assert rows(clinic({"measures": ["cost"], "period": SUMMER, "define": weak, "filters": {"weak": {"lt": 20}}})) == [(11,)]            # ann 10, bob 12.5
    assert rows(clinic({"measures": ["cost"], "period": SUMMER, "define": weak, "filters": {"weak": {"empty": True}}})) == [(101100,)]   # cid, dot, fay


def test_a_condition_on_the_rows_and_bins(clinic):
    """Who had pills in the first quarter (a measure of the request's own, counted in the window), and the milligrams of it in bins."""
    define = {"pills": {"of": "doses", "filters": {"form": ["pill"]}}, "had_pills": {"measure": "pills", "period": Q1}, "mg_band": {"measure": "mg", "period": Q1, "bins": [0, 20]}}
    got = clinic({"measures": ["cost"], "by": ["mg_band"], "period": SUMMER, "define": define, "filters": {"had_pills": {"gt": 0}}})
    assert rows(got) == [(0, 1), (20, 10)]              # ann 10 mg, bob 25 mg; eve had drops
    assert "UNUSED_NAME" not in codes(got)


def test_a_measure_a_nested_one_and_a_trim_beside_the_group(clinic):
    """A definition's own filters read a group (columns side by side); the mean per patient and a trim inside the group: of bob and eve the
    trim leaves bob, of all patients fay is the largest."""
    define = {**QUARTERS, "stopped": {"of": "cost", "filters": {"q1": {"gt": 0}, "q2": 0}}, "doses_of_group": {"of": "q1", "fact": "patients", "agg": "sum"}}
    got = clinic({"measures": ["stopped", "cost", "doses_of_group@ignore(period)"], "period": SUMMER, "define": define})
    assert rows(got) == [(10010, 111111, 4)]
    only = {"period": SUMMER, "define": QUARTERS, "filters": {"q1": {"gt": 0}, "q2": 0}}
    assert rows(clinic({"measures": ["mean_cost", "cost@no_top"], **only})) == [(5005.0, 10)]


def test_the_last_value_of_a_window(clinic):
    """The form of each patient's last dose in the half year (eve's July pill is not read), and of the first in the request's period."""
    define = {"form_then": {"of": "last_form", "period": ["2026-01-01", "2026-06-30"]}}
    got = clinic({"measures": ["cost"], "by": ["form_then"], "period": SUMMER, "define": define})
    assert rows(got) == [("drops", 10011), ("pill", 100), (None, 101000)]        # ann drops, bob drops, eve drops of March; up to as_of eve would be pill
    assert rows(clinic({"measures": ["cost"], "by": ["form_in_period"], "period": SUMMER})) == [("pill", 10000), (None, 101111)]
    # another window of a dimension of the model from a measure
    then = {"spring": {"of": "doses_now", "period": Q2}}
    assert rows(clinic({"measures": ["cost"], "period": SUMMER, "define": then, "filters": {"spring": {"gt": 0}}})) == [(101,)]


def test_relative_windows_and_as_of_inside_or_before_a_window(clinic):
    """`last 1 month` counts back from as_of; a window as_of cuts says so; one that starts after as_of is refused, not 0 for everyone."""
    month = {"recent": {"measure": "doses", "period": "last 2 months"}}
    assert rows(clinic({"measures": ["cost"], "define": month, "filters": {"recent": {"gt": 0}}})) == [(10000,)]         # July and August: eve
    cut = clinic({"measures": ["patients"], "define": QUARTERS, "filters": {"q1": {"gt": 0}, "q2": 0}, "as_of": "2026-04-04"})
    assert rows(cut) == [(3,)] and "WINDOW_SO_FAR" in codes(cut)              # ann's dose of 5 April is not known yet
    with pytest.raises(QueryError, match=r"define.q2.period: starts on 2026-04-01, after as_of \(2026-03-31\)"):
        clinic({"measures": ["patients"], "define": QUARTERS, "filters": {"q2": 0}, "as_of": "2026-03-31"})


def test_a_window_the_data_does_not_reach_and_a_date_before_it(clinic):
    """The doses are loaded to 2 July: a window to the end of August says so, though the period asked about (February) is whole; a feature table
    refuses a date before the window as a request does."""
    late = {"late": {"measure": "doses", "period": ["2026-06-01", "2026-08-31"]}}
    got = clinic({"measures": ["cost"], "period": ["2026-02-01", "2026-02-28"], "define": late, "filters": {"late": 0}})
    assert rows(got) == [(500000,)]
    assert any("late: the data of doses ends on 2026-07-02" in str(n) for n in got.notes if n.code == "DATA_ENDS")
    con = duckdb.connect()
    con.execute(CLINIC)
    with pytest.raises(QueryError, match=r"define.q2.period: starts on 2026-04-01, after as_of \(2026-02-10\)"):
        Engine(build(MODEL), con=con).features({"measures": ["cost"], "define": QUARTERS, "filters": {"q2": 0}}, dates=["2026-02-10", "2026-08-31"])


def test_where_the_data_ends_is_said_of_the_days_read(clinic):
    """The doses end on 2 July. Read for the two quarters alone, nothing of them is missing, though the summer asked about runs to 31 August; a value
    counted up to as_of is the one known by 2 July; a measure of the doses in the summer counts none after it. Until 23 Dec 2026 all three were
    told that `its measures count no rows` after 2 July."""
    said = lambda **request: [str(n) for n in clinic({"measures": ["cost"], "period": SUMMER, **request}).notes if n.code == "DATA_ENDS" and "doses" in str(n)]
    assert said(define=QUARTERS, filters={"q1": {"gt": 0}, "q2": 0}) == []
    (known,) = said(define={"ever": {"measure": "doses"}}, filters={"ever": {"gt": 0}})
    assert known.startswith("doses: its data ends on 2026-07-02") and "are those known by that day" in known
    (counted,) = said(measures=["cost", "doses"], define=QUARTERS, filters={"q1": {"gt": 0}, "q2": 0})
    assert "its measures count no rows because none are loaded" in counted
    (now,) = said(filters={"doses_now": 0})                 # a value counted in the request's period
    assert "its measures count no rows because none are loaded" in now


@pytest.mark.parametrize("d, why", [
    ({"measure": "doses", "period": Q1, "filters": {"form": ["pill"]}}, "define.g: filters beside measure"),
    ({"of": "doses", "period": Q1}, "define.g.of: unknown dimension 'doses'"),
    ({"of": "patient", "period": Q1}, "define.g.of: patient reads no window"),
    ({"of": "cost", "agg": "max", "period": Q1}, "define.g: agg beside period"),
    ({"measure": "dozes", "period": Q1}, "define.g.measure: unknown measure 'dozes'"),
    ({"measure": "doses@D7", "period": Q1}, "define.g: measure: @D7: a life window"),
    ({"measure": "doses", "period": ["2026-03-31", "2026-01-01"]}, "define.g.period: the first day 2026-03-31 is after the last"),
    ({"measure": "doses", "period": "next month"}, "define.g.period: expected two dates, or a period counted back"),
    ({"measure": "seen", "period": Q1}, "define.g: measure: reads other, another dimension from a measure"),
    ({"of": "cost", "bins": [0, 1]}, "define.g.bins"),
])
def test_what_is_refused(clinic, d, why):
    define = {"other": {"measure": "doses", "period": Q2}, "seen": {"of": "cost", "filters": {"other": {"gt": 0}}}, "g": d}
    with pytest.raises(QueryError) as e:
        clinic({"measures": ["cost"], "define": define, "by": ["g"]})
    assert why in str(e.value)


def test_the_draft_the_schema_and_an_unused_group(clinic):
    engine = Engine(build(MODEL))
    define = {**QUARTERS, "form_then": {"of": "last_form", "period": Q1, "description": "the last form of the first quarter"}}
    request = {"measures": ["cost"], "by": ["form_then"], "define": define, "filters": {"or": [{"q1": {"gt": 0}}]}, "as_of": AS_OF}
    assert engine.define_yaml(request).splitlines()[1:] == [
        "dimensions:", '  q1: {measure: doses, period: ["2026-01-01", "2026-03-31"]}', '  q2: {measure: doses, period: ["2026-04-01", "2026-06-30"]}',
        '  form_then: {fact: doses, take: last, table: doses, expr: form, period: ["2026-01-01", "2026-03-31"], description: the last form of the first quarter}']
    assert "define.q2 is named nowhere: it is not in the answer; put it into `filters` or `by`" in [str(n) for n in engine.compile(request).notes]
    check = jsonschema.Draft202012Validator(request_schema(engine.model))
    assert not list(check.iter_errors(request))
    # a group in the brackets of a modifier and under `or`; without `define`, no name the model does not have, wherever it stands
    engine_takes = {"measures": ["cost@total(q1)", "cost@share(q1, q2)", "cost@by(q2)", "cost@ignore(q1, period)"], "by": ["q1", "q2"], "define": QUARTERS,
                    "filters": {"or": [{"q1": {"gt": 0}}, {"and": [{"q2": 0}]}]}, "as_of": AS_OF}
    engine.compile(engine_takes)
    assert not list(check.iter_errors(engine_takes))
    for unknown in ({"by": ["form_then"]}, {"filters": {"q1": 0}}, {"filters": {"or": [{"q1": 0}]}}, {"filters": {"and": [{"or": [{"q1": 0}]}]}}, {"measures": ["cost@total(q1)"]}):
        assert list(check.iter_errors({"measures": ["cost"], **unknown})), unknown
    assert not list(check.iter_errors({"measures": ["cost@total(form)", "cost@ignore(period, form)"], "by": ["form"], "filters": {"or": [{"form": ["pill"]}]}}))


@pytest.mark.parametrize("name", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_compiles_on_every_database(name):
    sql = Engine(build(MODEL), dialect=name).sql({"measures": ["cost", "mean_cost"], "by": ["form_then", "q2"], "period": SUMMER, "as_of": AS_OF, "filters": {"q1": {"gt": 0}},
                                                  "define": {**QUARTERS, "form_then": {"of": "last_form", "period": Q1}}, "totals": True})
    assert "2026-04-01" in sql


def test_a_rollup_does_not_hold_a_value_of_the_requests_period():
    with pytest.raises(ModelError, match="form_in_period reads its value in"):
        build({**MODEL, "rollups": {"by_form": {"measures": ["cost"], "dimensions": ["form_in_period"]}}})


def test_the_shop_against_sql_by_hand(check):
    """Customers with an order in March and none in the first 20 days of April (who left), their orders of February by country: the group is
    told by days after the ones asked about."""
    had = lambda a, b: f"EXISTS (SELECT 1 FROM orders x WHERE x.customer_id = o.customer_id AND x.order_date BETWEEN DATE '{a}' AND DATE '{b}')"
    check({"measures": ["revenue", "buyers"], "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30",
           "define": {"march": {"measure": "orders", "period": ["2026-03-01", "2026-03-31"]}, "april": {"measure": "orders", "period": ["2026-04-01", "2026-04-20"]}},
           "filters": {"march": {"gt": 0}, "april": 0}},
          f"""SELECT cu.country, sum(o.amount), count(DISTINCT o.customer_id) FROM orders o JOIN customers cu USING (customer_id)
              WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND {had('2026-03-01', '2026-03-31')} AND NOT {had('2026-04-01', '2026-04-20')}
              GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=1)
