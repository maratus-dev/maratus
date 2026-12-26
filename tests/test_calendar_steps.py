"""Steps of life by the calendar (life_calendar_month, life_calendar_quarter, life_calendar_year; SEMANTICS section 5): the months from the
one a customer came in, counted by the boundaries crossed. The expected rows are counted by hand, or by SQL written by hand on the shop."""
from __future__ import annotations

import itertools

import duckdb
import pytest
from test_nested_contexts import engine_on, rows_of

from maratus import Engine, ModelError, QueryError, build
from maratus.dialect import DIALECTS

# Ann came on the last day of January, Bob on the 10th, Cid on the last day of February, Dan on the last day of the year before.
# Ann's order of 1 February is in her second calendar month and in her first 30 days; no complete month has passed by then.
SHOP = """
CREATE TABLE people AS SELECT * FROM (VALUES ('Ann', DATE '2026-01-31'), ('Bob', DATE '2026-01-10'), ('Cid', DATE '2026-02-28'),
                                             ('Dan', DATE '2025-12-31')) t(who, came);
CREATE TABLE sales AS SELECT * FROM (VALUES ('Ann', DATE '2026-01-31', 10), ('Ann', DATE '2026-02-01', 20), ('Ann', DATE '2026-03-02', 30),
    ('Bob', DATE '2026-01-02', 1000), ('Bob', DATE '2026-01-10', 5), ('Bob', DATE '2026-02-09', 7), ('Bob', DATE '2026-03-31', 9),
    ('Cid', DATE '2026-02-28', 4), ('Cid', DATE '2026-03-01', 6), ('Dan', DATE '2025-12-31', 1), ('Dan', DATE '2026-03-31', 2)) t(who, sold_on, amount);
CREATE TABLE plans AS SELECT * FROM (VALUES ('Ann', DATE '2026-01-31', NULL, 100), ('Bob', DATE '2026-01-10', DATE '2026-02-20', 50),
    ('Bob', DATE '2026-03-05', NULL, 70), ('Cid', DATE '2026-02-28', DATE '2026-03-31', 40)) t(who, starts, ends, mrr);
"""
MODEL = {
    "tables": {"people": {"key": "who"}},
    "entity": {"table": "people", "key": "who", "anchor": "came"},
    "facts": {"people": {"table": "people", "date": "came", "entity": "who"}, "sales": {"table": "sales", "date": "sold_on", "entity": "who"},
              "plans": {"table": "plans", "from": "starts", "to": "ends", "entity": "who"}},
    "measures": {"came": {"fact": "people", "agg": "count"}, "revenue": {"fact": "sales", "agg": "sum", "expr": "amount"},
                 "mrr": {"fact": "plans", "agg": "sum", "expr": "mrr", "read": "closing"}, "mrr_opening": {"fact": "plans", "agg": "sum", "expr": "mrr", "read": "opening"},
                 "plan_days": {"fact": "plans", "agg": "sum", "expr": "1", "read": "each_day"},
                 "best_month": {"agg": "max", "of": "revenue", "per": "life_calendar_month"}},
}


@pytest.fixture
def ask():
    con = duckdb.connect()
    con.execute(SHOP)

    def rows(measures: list[str], by: list[str], as_of: str = "2026-03-31", **more) -> list[tuple]:
        sql = Engine(build(MODEL)).sql({"measures": measures, "by": by, "as_of": as_of, **more})
        return [tuple(v.isoformat()[:7] if hasattr(v, "isoformat") else v for v in r) for r in con.execute(sql).fetchall()]
    return rows


TRIANGLE = {("2025-12", 0): 1, ("2025-12", 1): 0, ("2025-12", 2): 0, ("2025-12", 3): 2,
            ("2026-01", 0): 15, ("2026-01", 1): 27, ("2026-01", 2): 39, ("2026-02", 0): 4, ("2026-02", 1): 6}


def test_a_months_place_is_the_boundaries_crossed_from_the_anchors_month(ask):
    """January's cohort: 15 in January, 27 in February, 39 in March. By steps of 30 days the same rows are 35 and 37 (Ann's order of the next day is
    in her first step), and by complete months Ann's order of 2 March would be in February's column. Bob's 1,000 of the days before he came is in no
    step. Dan bought nothing in January and February: rows of 0. Nobody is asked for a month that is not over."""
    assert {r[:2]: r[2] for r in ask(["revenue"], ["cohort_month", "life_calendar_month"])} == TRIANGLE
    days = {r[:2]: r[2] for r in ask(["revenue"], ["cohort_month", "life_month"])}
    assert days[("2026-01", 0)] == 35 and days[("2026-01", 1)] == 37
    size = ask(["came", "revenue"], ["cohort_month", "life_calendar_month"])
    assert [r[2] for r in size if r[0] == "2026-01"] == [2, 2, 2]


def test_a_month_not_over_is_no_row(ask):
    """A day before the end of March nobody has lived March: January's cohort has two months, February's one, and March's sales are in no row.
    The month a cohort is in on as_of is not over either: on 27 February February's cohort has no row at all."""
    by = ["cohort_month", "life_calendar_month"]
    assert ask(["revenue"], by, as_of="2026-03-30") == [("2025-12", 0, 1), ("2025-12", 1, 0), ("2026-01", 0, 15), ("2026-01", 1, 27), ("2026-02", 0, 4)]
    assert ask(["revenue"], by, as_of="2026-02-27") == [("2025-12", 0, 1), ("2026-01", 0, 15)]


def test_the_months_of_every_cohort_together_are_those_each_has_lived(ask):
    """Without the cohort's key the column of the triangle: 20 in month 0, 33 in month 1, 39 in month 2 (February's cohort has not lived it),
    2 in month 3. The best month of all of them: 39, over the months the cohorts of `cohort` have lived."""
    got = ask(["revenue@total(cohort_month)"], ["cohort_month", "life_calendar_month"])
    assert {r[1]: r[2] for r in got} == {0: 20, 1: 33, 2: 39, 3: 2}
    assert ask(["best_month"], [], cohort=["2026-01-01", "2026-01-31"]) == [(39,)]


def test_quarters_and_years_of_the_calendar(ask):
    """Dan came on the last day of 2025: his first quarter and his first year have one day, and his order of 31 March is in the second of both."""
    assert ask(["revenue"], ["cohort_quarter", "life_calendar_quarter"]) == [("2025-10", 0, 1), ("2025-10", 1, 2), ("2026-01", 0, 91)]
    assert ask(["revenue"], ["cohort_year", "life_calendar_year"], as_of="2026-12-31") == [("2025-01", 0, 1), ("2025-01", 1, 2), ("2026-01", 0, 91)]


def test_a_level_is_read_at_the_end_of_each_month_of_the_calendar(ask):
    """MRR at the close of month k (finance's cohort table): January's cohort 150, then 100 (Bob left on 20 February), then 170 (he came back at 70).
    The opening of a month is the close of the one before: nothing before the anchor's day. The days held: Ann 1 and Bob 22 in January."""
    got = {r[:2]: r[2:] for r in ask(["mrr", "mrr_opening", "plan_days"], ["cohort_month", "life_calendar_month"], cohort=["2026-01-01", "2026-02-28"])}
    assert {k: v[0] for k, v in got.items()} == {("2026-01", 0): 150, ("2026-01", 1): 100, ("2026-01", 2): 170, ("2026-02", 0): 40, ("2026-02", 1): 0}
    assert [got["2026-01", k][1] or 0 for k in (0, 1, 2)] == [0, 150, 100]
    assert [got["2026-01", k][2] for k in (0, 1, 2)] == [1 + 22, 28 + 19, 31 + 27]


def test_the_triangle_of_the_shop_and_a_month_ahead(backend, con):
    """The shop's cohorts by week, a week judged by its last day (the last one by as_of, its last day known); and a month ahead, whose cells the later cohorts have to live."""
    engine, as_of = engine_on(backend, {}), "DATE '2026-03-31'"
    k = "(year({0}) * 12 + month({0})) - (year({1}) * 12 + month({1}))"
    x = f"""SELECT date_trunc('week', c.first_order_date)::DATE w, date_trunc('month', c.first_order_date)::DATE m, c.first_order_date a,
                   {k.format('o.order_date', 'c.first_order_date')} k, o.amount
            FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date BETWEEN c.first_order_date AND {as_of}"""
    end = "(date_trunc('month', {}) + to_months(CAST(k + 1 AS INTEGER)))::DATE - 1"
    rows_of(backend, con, engine, {"measures": ["orders", "revenue"], "by": ["cohort_week", "life_calendar_month"], "as_of": "2026-03-31", "fill": False},
            f"WITH x AS ({x}) SELECT w, k, count(*), sum(amount) FROM x WHERE {end.format('least(w + 6, ' + as_of + ')')} <= {as_of} GROUP BY 1, 2 ORDER BY 1, 2")
    ahead = {"measures": ["revenue", "revenue@shift(1, month)"], "by": ["life_calendar_month"], "as_of": "2026-03-31", "period": ["2026-01-01", "2026-01-31"]}
    rows_of(backend, con, engine, ahead,
            f"""WITH x AS ({x}), k AS (SELECT CAST(range AS INTEGER) k FROM range(3))
                SELECT k.k, (SELECT sum(amount) FROM x WHERE x.k = k.k AND m = DATE '2026-01-01'),
                       CASE WHEN k.k < 2 THEN (SELECT sum(amount) FROM x WHERE x.k = k.k AND m = DATE '2026-02-01') END FROM k ORDER BY 1""")


def test_a_projection_goes_along_the_months_of_the_calendar(ask):
    """January's cohort made 27 of 15 in its second month and 39 of 27 in its third; February's 6 of 4 in its second: its third is
    6 * 39 / 27, a cell not lived."""
    got = ask(["p"], ["cohort_month", "life_calendar_month"], formulas={"p": "projected(revenue)"}, cohort=["2026-01-01", "2026-02-28"])
    row = next(r for r in got if r[:2] == ("2026-02", 2))
    assert row[2] == pytest.approx(6 * 39 / 27)


def test_the_steps_are_named_in_the_catalog_and_taken():
    engine = Engine(build(MODEL))
    steps = {s["name"]: s for s in engine.catalog()["steps"]}
    assert steps["life_calendar_month"] == {"name": "life_calendar_month", "calendar": "month"} and steps["life_month"]["days"] == 30
    with pytest.raises(ModelError, match="built in"):
        build({**MODEL, "entity": {**MODEL["entity"], "steps": {"life_calendar_month": 31}}})
    with pytest.raises(QueryError, match="calendar key"):          # as any step of life: a month of life of a level lies in two calendar months or none
        engine.sql({"measures": ["mrr"], "by": ["month", "life_calendar_month"], "as_of": "2026-03-31"})


def test_every_database_counts_the_months_from_the_parts_of_the_dates():
    """No database's own count of months between two dates (PostgreSQL's age counts complete ones)."""
    bys: list[list[str]] = [["cohort_month", "life_calendar_month"], ["cohort_month", "life_calendar_quarter"], ["life_calendar_year"]]
    for name, by in itertools.product(DIALECTS, bys):
        sql = Engine(build(MODEL), dialect=name).sql({"measures": ["revenue", "mrr", "came"], "by": by, "as_of": "2026-03-31"}).upper()
        assert "YEAR" in sql and "AGE(" not in sql and "MONTHS_BETWEEN" not in sql and "DATEDIFF(MONTH" not in sql
        # the first day of a step of a level: months added as each database adds a computed number of them
        assert {"postgres": "* INTERVAL '1 MONTH'", "pg_duckdb": "* INTERVAL '1 MONTH'", "trino": "* INTERVAL '1' MONTH", "clickhouse": "TOINTERVALMONTH(",
                "oracle": "ADD_MONTHS(", "mssql": "DATEADD(MONTH, CAST(", "duckdb": "TO_MONTHS("}[name] in sql
        assert name != "trino" or "DATE_ADD('DAY', ((CAST((" not in sql
