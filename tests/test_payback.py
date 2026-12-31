"""`having` on a payback compared with a date or a step, and a payback per cohort as a measure of the model, whatever
`by` is (docs/design/cumulative-and-payback.md, "Payback in `having`, and as a measure of the model"). Every answer is
compared with SQL written by hand on the shop's tables. The cohorts pay back in different weeks (January in the 4th,
February in the 1st, March in the 2nd, April never) and the channels on different days, so a condition that kept or
dropped the wrong rows, or a measure read along the wrong key, gives other rows."""
from __future__ import annotations

import datetime as dt

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, QueryError, build

M = "CAST(date_trunc('month', {}) AS DATE)"

# the running revenue of each channel by day in January, and the first day it reaches 20 000 (test_engine's)
BY_DAY = """WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-01-01', DATE '2026-02-01', INTERVAL 1 DAY)),
                  ch AS (SELECT DISTINCT channel FROM campaigns),
                  rv AS (SELECT o.order_date d, c.channel, sum(o.amount) v FROM orders o JOIN campaigns c USING (campaign_id)
                         WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' GROUP BY 1, 2),
                  x AS (SELECT d.d, ch.channel, coalesce(rv.v, 0) r FROM d CROSS JOIN ch LEFT JOIN rv USING (d, channel)),
                  y AS (SELECT *, sum(r) OVER (PARTITION BY channel ORDER BY d) cr FROM x),
                  z AS (SELECT d, channel, r, min(CASE WHEN cr >= 20000 THEN d END) OVER (PARTITION BY channel) p FROM y)"""

# the running revenue per customer of each cohort by week of life, against 12 times its CAC (test_engine's)
BY_WEEK = f"""WITH cu AS (SELECT customer_id, first_order_date a, {M.format('first_order_date')} cm FROM customers),
                   size AS (SELECT cm, count(*) n FROM cu GROUP BY 1),
                   sp AS (SELECT {M.format('day')} cm, sum(cost) s FROM ad_spend GROUP BY 1),
                   r AS (SELECT (o.order_date - cu.a) // 7 w, cu.cm, sum(o.amount) v FROM orders o JOIN cu USING (customer_id) GROUP BY 1, 2),
                   x AS (SELECT r.w, r.cm, r.v / size.n arpu, sp.s / size.n * 12 t FROM r JOIN size USING (cm) LEFT JOIN sp USING (cm)
                         WHERE least(last_day(r.cm), DATE '2026-06-30') + CAST(7 * r.w + 6 AS INTEGER) <= DATE '2026-06-30'),
                   y AS (SELECT *, sum(arpu) OVER (PARTITION BY cm ORDER BY w) run FROM x),
                   z AS (SELECT cm, w, run, min(CASE WHEN run >= t THEN w END) OVER (PARTITION BY cm) p FROM y)"""


@pytest.fixture()
def answer(con, backend):
    """The rows of a request on every reachable database, to a model with the measures added."""
    def _answer(request: dict, measures: dict | None = None) -> list[tuple]:
        raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
        raw["measures"].update(measures or {})
        return backend.query(Engine(build(raw), dialect=backend.name).compile(request).sql)
    return _answer


def same(got: list[tuple], want: list[tuple]) -> None:
    """The same rows in the same order, numbers within a tiny tolerance."""
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}\n{got}\n{want}"
    for g, w in zip(got, want):
        assert len(g) == len(w), (g, w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


DAY = {"formulas": {"day_20k": "payback(revenue, 20000)"}, "measures": ["revenue", "day_20k"], "by": ["day", "channel"],
       "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-06-30"}


@pytest.mark.parametrize("condition, where", [
    ({"lt": "2026-01-23"}, "p < DATE '2026-01-23'"),                                   # paid back before the 23rd
    ({"between": ["2026-01-23", None]}, "p >= DATE '2026-01-23'"),
    ({"between": [None, "2026-01-25"], "not": ["2026-01-22"]}, "p <= DATE '2026-01-25' AND p <> DATE '2026-01-22'"),
    ({"in": ["2026-01-22", "2026-01-31"]}, "p IN (DATE '2026-01-22', DATE '2026-01-31')"),
])
def test_having_on_a_payback_along_days_compares_it_with_dates(answer, con, condition, where):
    """A payback along a date is the first day the running revenue reaches the target: "paid back before the 20th" keeps
    the rows of the channels whose day is before it, every day of theirs (the condition is on the measure's value in
    the row, the same in each row of a series)."""
    got = answer({**DAY, "having": {"day_20k": condition}})
    want = con.execute(f"{BY_DAY} SELECT d, channel, r, p FROM z WHERE {where} ORDER BY d, channel").fetchall()
    every = con.execute(f"{BY_DAY} SELECT DISTINCT p FROM z").fetchall()
    assert sorted(p for (p,) in every) == [dt.date(2026, 1, 22), dt.date(2026, 1, 25)] and len(want) == 31    # one channel of two kept
    same(got, want)


def test_having_on_a_payback_along_months_of_cohorts(answer, con):
    """Along cohort months the value is the month's first day: "the cohorts that paid back by February" are those whose
    running cost-covering month is on or before 2026-02-01 (a number would be refused: there is no month 2)."""
    request = {"formulas": {"first_month": "payback(new_customers, 40)"}, "measures": ["new_customers", "first_month"],
               "by": ["cohort_month", "acq_channel"], "as_of": "2026-06-30", "fill": False, "having": {"first_month": {"between": [None, "2026-02-01"]}}}
    got = answer(request)
    want = con.execute(f"""WITH cu AS (SELECT {M.format('c.first_order_date')} cm, k.channel ch FROM customers c LEFT JOIN campaigns k ON k.campaign_id = c.acq_campaign_id),
                                n AS (SELECT cm, ch, count(*) n FROM cu GROUP BY 1, 2),
                                y AS (SELECT *, min(CASE WHEN run >= 40 THEN cm END) OVER (PARTITION BY ch) p
                                      FROM (SELECT *, sum(n) OVER (PARTITION BY ch ORDER BY cm) run FROM n))
                           SELECT cm, ch, n, p FROM y WHERE p <= DATE '2026-02-01' ORDER BY cm, ch NULLS LAST""").fetchall()
    every = con.execute("""SELECT count(DISTINCT k.channel) FROM customers c JOIN campaigns k ON k.campaign_id = c.acq_campaign_id""").fetchone()[0]
    assert 0 < len({r[1] for r in want}) < every + 1, want
    same(got, want)


@pytest.mark.parametrize("condition, where", [
    ({"between": [None, 1]}, "p <= 1"),                     # within 2 weeks of life: weeks 0 and 1
    ({"gt": 0}, "p > 0"),
    ({"in": [3]}, "p = 3"),
])
def test_having_on_a_payback_along_weeks_of_life_compares_it_with_steps(answer, con, condition, where):
    """Along a step of life the value is the step: "the cohorts that pay back within 2 weeks of life" keep February (week 0)
    and March (week 1); January pays back in its 4th week, April never (empty: no condition on numbers keeps it)."""
    got = answer({"formulas": {"payback_week": "payback(arpu, cac@total(life_week) * 12)"}, "measures": ["payback_week"],
                  "by": ["cohort_month", "life_week"], "as_of": "2026-06-30", "fill": False, "having": {"payback_week": condition}})
    want = con.execute(f"{BY_WEEK} SELECT cm, w, p FROM z WHERE {where} ORDER BY cm, w").fetchall()
    assert {r[2] for r in con.execute(f"{BY_WEEK} SELECT cm, w, p FROM z").fetchall()} == {0, 1, 3, None}
    same(got, want)


@pytest.mark.parametrize("by, formula, condition, message", [
    (["day", "channel"], "payback(revenue, 20000)", {"lt": 20}, "gives a day .* not a number like 20: compare it with a date"),
    (["cohort_month", "acq_channel"], "payback(new_customers, 40)", {"in": [2]}, "gives a month .* not a number like 2"),
    (["cohort_month", "life_week"], "payback(arpu, 30)", {"lt": "2026-03-01"}, "gives a step .* not a date like 2026-03-01: compare it with a number"),
])
def test_having_on_a_payback_refuses_a_value_of_the_other_kind(engine, by, formula, condition, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"p": formula}, "measures": ["p"], "by": by, "as_of": "2026-06-30", "having": {"p": condition}})


@pytest.mark.parametrize("having, message", [
    ({"p": {"lt": "2026-02-30"}}, "a payback is compared with a number .* or a date .* not '2026-02-30'"),
    ({"p": {"lt": "March"}}, "a payback is compared with a number"),
    ({"revenue": {"lt": "2026-03-01"}}, "a measure's value is compared with a number, not '2026-03-01'"),
])
def test_a_date_in_having_is_a_real_day_and_only_for_a_payback(engine, having, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"p": "payback(revenue, 20000)"}, "measures": ["p", "revenue"], "by": ["day"], "having": having})


# a payback per cohort as a measure: the curve along the weeks of life, then the nested measure that reads it per week
PER_WEEK = {"payback_curve": {"expr": "payback(arpu, cac@total(life_week) * 12)"},
            "payback_week": {"of": "payback_curve", "per": "life_week", "agg": "max"},
            "curve_1200": {"expr": "payback(arpu, 1200)"},
            "payback_1200": {"of": "curve_1200", "per": "life_week", "agg": "min"}}


def test_a_payback_per_cohort_is_a_measure_by_cohort_month_alone(answer, con):
    """`payback_week` by cohort month only: each cohort's week of life, the formula's value along the weeks of a request
    by [cohort_month, life_week], without the weeks in `by`. A having on it is a number (a step)."""
    got = answer({"measures": ["payback_week", "new_customers"], "by": ["cohort_month"], "as_of": "2026-06-30", "fill": False}, PER_WEEK)
    want = con.execute(f"""{BY_WEEK} SELECT z.cm, min(z.p), (SELECT count(*) FROM cu WHERE cu.cm = z.cm) FROM z GROUP BY z.cm ORDER BY 1""").fetchall()
    assert [r[1] for r in want] == [3, 0, 1, None]
    same(got, want)
    within = answer({"measures": ["payback_week"], "by": ["cohort_month"], "as_of": "2026-06-30", "fill": False, "having": {"payback_week": {"lt": 2}}}, PER_WEEK)
    same(within, [(r[0], r[1]) for r in want if r[1] is not None and r[1] < 2])


def test_a_payback_per_cohort_by_a_channel_pools_its_cohorts_and_the_total_row_pools_all(answer, con):
    """By the channel that brought the customers, the series is the channel's customers of January and February pooled
    (their running revenue per customer by week of life), as a request by [acq_channel, life_week] reads it; the totals
    row is the request without `by`: every customer of those cohorts. A formula along the rows would be empty there."""
    got = answer({"measures": ["payback_1200"], "by": ["acq_channel"], "cohort": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-30",
                  "fill": False, "totals": True}, PER_WEEK)

    def pooled(key: str) -> str:
        return f"""WITH cu AS (SELECT c.customer_id, c.first_order_date a, {key} ch FROM customers c LEFT JOIN campaigns k ON k.campaign_id = c.acq_campaign_id
                                WHERE c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
                        size AS (SELECT ch, count(*) n FROM cu GROUP BY 1),
                        r AS (SELECT cu.ch, (o.order_date - cu.a) // 7 w, sum(o.amount) v FROM orders o JOIN cu USING (customer_id) GROUP BY 1, 2),
                        x AS (SELECT r.ch, r.w, r.v / size.n arpu FROM r JOIN size ON size.ch IS NOT DISTINCT FROM r.ch
                              WHERE r.w >= 0 AND DATE '2026-02-28' + CAST(7 * r.w + 6 AS INTEGER) <= DATE '2026-04-30'),
                        y AS (SELECT *, sum(arpu) OVER (PARTITION BY ch ORDER BY w) run FROM x)
                   SELECT ch, min(CASE WHEN run >= 1200 THEN w END) FROM y GROUP BY ch"""
    rows = con.execute(f"SELECT *, false FROM ({pooled('k.channel')}) ORDER BY 1 NULLS LAST").fetchall()
    total = con.execute(f"SELECT NULL, p, true FROM ({pooled('1')}) t(ch, p)").fetchall()
    assert sorted(r[1] for r in rows) == [1, 3] and len(total) == 1, (rows, total)       # the channels pay back in other weeks
    same(got, rows + total)


def test_a_payback_per_step_refuses_another_step_in_by_and_a_target_only(engine):
    """By another step of life the inner answer would go along that one: refused, with the key to leave out. A measure
    per life_week whose every base measure is read with life_week taken out has no group: the model is refused."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"].update(PER_WEEK)
    e = Engine(build(raw))
    with pytest.raises(QueryError, match="by life_month as well, life_month and life_week cut each other; leave life_month out of `by`"):
        e.compile({"measures": ["payback_week"], "by": ["cohort_month", "life_month"], "as_of": "2026-06-30"})
    e.compile({"measures": ["payback_week"], "by": ["cohort_month", "life_week"], "as_of": "2026-06-30"})     # the same step: the formula's own
    raw["measures"]["cost_per_week"] = {"of": "cac@total(life_week)", "per": "life_week", "agg": "max"}
    with pytest.raises(ModelError, match="cost_per_week: per life_week: every measure under cac@total\\(life_week\\) is read with life_week taken out"):
        build(raw)
    raw["measures"]["cost_per_week"] = {"of": "cac", "per": "life_week", "agg": "max"}
    with pytest.raises(ModelError, match="spend has no day of life"):
        build(raw)
