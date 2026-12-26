"""The rows of an answer whose every measure lifts `period` (`@ignore(period)`): those of the request without it (a clinic's vaccinated
patients, dated by birth, by age group, 23 Dec 2026: 0 rows, beside 990 patients without the breakdown)."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest
from hypothesis import strategies as st
from reference import Data, Evaluator, with_roles
from test_differential import DIFF_MODEL, REF_MODEL, case, compare, data, dirty, dirty_backend, requests, sharded, sort_kept

from maratus import Engine, build
from maratus.dialect import DIALECTS

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

PERIOD = ["2026-01-01", "2026-03-31"]
AS_OF = "2026-12-31"
MODEL: dict[str, Any] = {
    "tables": {"patients": {"key": "patient"}}, "entity": {"table": "patients", "key": "patient"},
    "facts": {"patients": {"table": "patients", "date": "born", "entity": "patient"}, "shots": {"table": "shots", "date": "day", "entity": "patient"}},
    "dimensions": {"group": {"table": "patients", "expr": "CASE WHEN born < DATE '1980-01-01' THEN 'old' ELSE 'young' END"}, "town": {"table": "patients"}},
    "measures": {"patients": {"fact": "patients", "agg": "count"}, "vaccinated": {"fact": "patients", "agg": "sum", "expr": "vaccinated"},
                 "shots": {"fact": "shots", "agg": "count"}, "share": {"expr": "vaccinated / nullif(patients, 0)"},
                 "shots_ever": {"expr": "shots@ignore(period) + 0"},
                 "per_patient": {"agg": "avg", "of": "shots_ever", "per": "entity"},                       # every measure of its formula lifts the period
                 "twice": {"expr": "shots * 2"}, "avg_shots": {"agg": "avg", "of": "twice", "per": "entity"},                           # none does
                 "of_period": {"expr": "CASE WHEN shots > 0 THEN shots@ignore(period) END"}, "avg_of_period": {"agg": "avg", "of": "of_period", "per": "entity"},
                 "avg_month": {"agg": "avg", "of": "twice", "per": "month"}, "avg_month_ever": {"agg": "avg", "of": "shots_ever", "per": "month"}}}


@pytest.fixture
def db() -> duckdb.DuckDBPyConnection:
    """Two old patients in Ulm and one in Bonn, two young ones in Ulm; Ann alone (old, Ulm) had a shot in the period, Cid (Bonn) one the year before."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE patients AS SELECT * FROM (VALUES ('ann', DATE '1950-05-01', 'Ulm', 1), ('bob', DATE '1960-05-01', 'Ulm', 0), ('cid', DATE '1970-05-01', 'Bonn', 1),
                       ('dan', DATE '1990-05-01', 'Ulm', 1), ('eva', DATE '1999-05-01', 'Ulm', 0)) t(patient, born, town, vaccinated)""")
    con.execute("CREATE TABLE shots AS SELECT * FROM (VALUES ('ann', DATE '2026-02-01'), ('ann', DATE '2025-02-01'), ('cid', DATE '2025-03-01')) t(patient, day)")
    return con


def _all(db: Any, q: dict[str, Any]) -> list[tuple[Any, ...]]:
    m = with_roles(build(MODEL))
    q = {"period": PERIOD, "as_of": AS_OF, **q}
    rows = [tuple(r) for r in Engine(m, con=db).run(q).rows]
    want = [tuple(r) for r in Evaluator(m, db, Data(m, db)).answer({"by": [], **q})]
    assert rows == want, (rows, want)
    return rows


LIFTED = ["patients@ignore(period)", "vaccinated@ignore(period)"]


def test_every_measure_lifts_the_period(db):
    assert _all(db, {"measures": LIFTED}) == [(5, 3)]
    assert _all(db, {"measures": LIFTED, "by": ["group"]}) == [("old", 3, 2), ("young", 2, 1)]                   # no rows at all before
    assert _all(db, {"measures": ["share@ignore(period)"], "by": ["town"]}) == [("Bonn", 1.0), ("Ulm", 0.5)]
    # with another @ or a share of the whole beside it: the same rows
    assert _all(db, {"measures": ["patients@ignore(period)@total(town)"], "by": ["group", "town"]}) == [("old", "Bonn", 3), ("old", "Ulm", 3), ("young", "Ulm", 2)]
    assert _all(db, {"measures": LIFTED[:1], "by": ["group"], "totals": True}) == [("old", 3, False), ("young", 2, False), (None, 5, True)]


def test_some_of_the_towns_only_were_lost(db):
    """The same defect with rows in the period: Bonn, whose only shot was the year before, was not in the answer, and nothing said so."""
    assert _all(db, {"measures": ["shots@ignore(period)"], "by": ["town"]}) == [("Bonn", 1), ("Ulm", 2)]


def test_who_keeps_the_rows_of_the_period(db):
    """A measure that keeps the period makes the rows; a month is shown by the period."""
    assert _all(db, {"measures": ["shots@ignore(period)", "shots"], "by": ["town"]}) == [("Ulm", 2, 1)]
    assert [n for _, n in _all(db, {"measures": ["shots@ignore(period)"], "by": ["month"]})] == [0, 1, 0]


def test_the_groups_of_a_nested_measure_that_lifts_the_period(db):
    """Shots per patient, doubled: Ann 4 and Cid 2 over the whole history, on average 3. Over the patients of the period it was 4, Ann alone."""
    assert _all(db, {"measures": ["avg_shots", "avg_shots@ignore(period)"]}) == [(2.0, 3.0)]
    assert _all(db, {"measures": ["avg_shots@ignore(period)"], "by": ["town"]}) == [("Bonn", 2.0), ("Ulm", 4.0)]            # Bonn was lost
    # beside a measure that keeps the period: its rows, the same values; the total over every patient
    assert _all(db, {"measures": ["shots", "avg_shots@ignore(period)"], "by": ["town"], "totals": True}) == [("Ulm", 1, 4.0, False), (None, 1, 3.0, True)]
    assert _all(db, {"measures": ["avg_shots@ignore(period)"], "by": ["month"]})[1][1] == 2.0                               # February's own patients
    assert _all(db, {"measures": ["avg_shots@ignore(period)"], "by": ["town"]}) == _all(db, {"measures": ["avg_shots"], "by": ["town"], "period": ["2000-01-01", AS_OF]})


def test_a_nested_measure_of_a_total_alone(db):
    """Over every town, alone in the answer: its rows are those of the measure without @total, still without the period, as a base measure's are. Doubled shots
    per patient, 3 among the old (Ann 4, Cid 2; no young one had any); the reference looked for the rows in the period: Bonn's was missing."""
    assert _all(db, {"measures": ["avg_shots@total(town)@ignore(period)"], "by": ["group", "town"]}) == [("old", "Bonn", 3.0), ("old", "Ulm", 3.0)]


def test_a_formula_whose_every_measure_lifts_it(db):
    """As with @ignore(period) on the nested measure; one that keeps the period makes the groups: the patients of the period, with a whole life."""
    assert _all(db, {"measures": ["per_patient", "avg_of_period"]}) == [(1.5, 2.0)]
    assert _all(db, {"measures": ["per_patient"], "by": ["town"]}) == [("Bonn", 1.0), ("Ulm", 2.0)]
    assert _all(db, {"measures": ["avg_of_period"], "by": ["town"]}) == [("Ulm", 2.0)]


def test_the_months_a_nested_measure_goes_over(db):
    """Per month: under @ignore(period) every month with a shot (three, one each, doubled: 2); a formula that lifts it goes over the months of the period."""
    assert _all(db, {"measures": ["avg_month@ignore(period)", "avg_month_ever"]}) == [(2.0, 1.0)]
    db.execute("INSERT INTO shots VALUES ('cid', DATE '2025-03-20'), ('cid', DATE '2025-03-21')")               # March 2025: 3 of its own
    assert _all(db, {"measures": ["avg_month@ignore(period)", "avg_month_ever"]}) == [(pytest.approx(10 / 3), 1.0)]


def test_it_compiles_on_every_database():
    for name in DIALECTS:
        assert Engine(build(MODEL), dialect=name).compile({"measures": [*LIFTED, "avg_shots@ignore(period)"], "by": ["group", "town"], "period": PERIOD, "as_of": AS_OF}).sql


# nested measures counted by an inner answer: over formulas, per a period, a cohort, a step of life, several keys, with trims, guards and windows
NESTED = ["median_aov", "avg_aov", "median_customer", "daily_revenue", "country_day_revenue", "best_country_day", "aov_week", "cohort_arpu", "best_week", "best_cohort", "median_aov_status",
          "mrr_each", "cart_rate_each", "week_share_each", "recent_part_each", "idle_subscribers", "median_recent", "guarded_median", "median_aov@no_whales", "avg_aov@D30", "avg_aov@paid",
          "median_aov@last(7, day)", "avg_aov@total(country)", "median_aov@anchor(signup)", "daily_revenue@shift(-1, month)", "moving_revenue"]
KEYS = ["country", "channel", "segment", "plan_then", "category", "acq_campaigns__channel", "customer_aov"]


@st.composite
def lifted_requests(draw):
    """A drawn request with nested measures whose every measure lifts `period`, by dimensions alone (one in five keeps its own keys, one in four a measure of the period)."""
    req = draw(requests())
    req["measures"] = [*req["measures"][:draw(st.integers(0, 2))], *draw(st.lists(st.sampled_from(NESTED), min_size=1, max_size=2, unique=True))]
    if "f1" not in req["measures"]:
        req.pop("formulas", None)
    kept = draw(st.sampled_from([None, None, None, "orders", "median_aov"]))
    req["measures"] = list(dict.fromkeys(m if "ignore(period" in m else f"{m}@ignore(period)" for m in req["measures"]))
    if kept:
        req["measures"].append(kept)
    req["period"] = req.get("period") or draw(st.sampled_from([["2026-02-10", "2026-03-05"], ["2026-01-05", "2026-01-06"], ["2025-01-01", "2025-01-31"]]))
    if draw(st.integers(0, 4)):
        req["by"] = draw(st.lists(st.sampled_from(KEYS), min_size=1, max_size=2, unique=True))
    return sort_kept({k: v for k, v in req.items() if k != "having"})


@case({"measures": ["revenue@ignore(period)", "buyers@ignore(period)@total(country)"], "by": ["country", "channel"], "as_of": "2026-04-01", "period": ["2026-01-05", "2026-01-06"]})
@case({"measures": ["revenue@last(7, day)@ignore(period)", "orders@D7@ignore(period)"], "by": ["country"], "as_of": "2026-04-01", "period": ["2026-01-05", "2026-01-06"], "totals": True})
@case({"measures": ["median_aov@ignore(period)"], "by": ["segment"], "as_of": "2026-04-01", "period": ["2026-01-05", "2026-01-06"]})
@case({"measures": ["median_aov@ignore(period)", "daily_revenue@ignore(period)", "orders"], "by": ["country"], "as_of": "2026-04-01", "period": ["2026-01-05", "2026-01-06"], "totals": True})
@case({"measures": ["median_recent@ignore(period)"], "by": ["country"], "as_of": "2026-02-06", "period": ["2026-02-10", "2026-03-05"]})      # a period after as_of, lifted
@case({"measures": ["avg_aov@ignore(period)", "cohort_arpu@ignore(period)"], "by": ["month"], "as_of": "2026-04-01", "period": ["2026-02-10", "2026-03-05"]})
@case({"measures": ["spend_spread@total(life_week)@ignore(period)", "avg_aov@total(country)@ignore(period)"], "by": ["country", "acq_campaigns__channel"], "as_of": "2026-04-30",
       "anchor": "first_order", "totals": True, "limit": 1, "period": ["2025-01-01", "2025-01-31"]})       # the rows of a nested measure's stand-in, without the period
@sharded(lifted_requests)
def test_the_rows_agree_with_the_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req, (DIFF_MODEL, REF_MODEL))
