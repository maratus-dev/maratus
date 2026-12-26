"""Survival curves and projections along the steps of life (docs/design/survival.md): survival(x, n), the Kaplan-Meier
product of each step's share kept among the cohorts that have lived it, and projected(x), the cells of the triangle the
cohorts have not lived filled by the chain-ladder of the older cohorts' growth. Every test compares the engine's rows
with SQL written by hand on the raw tables: the cells first, then the shares, the products and the estimates by joins
and DuckDB's product(), not by the window functions the engine writes."""
from __future__ import annotations

import jsonschema
import pytest
from conftest import MODEL
from test_states_in_context import CUSTOMERS, HELD

from maratus import Engine, QueryError, answer_schema

AS_OF = "2026-03-20"
LIVED = "least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{as_of}') + CAST({last} AS INTEGER) <= DATE '{as_of}'"


def chain(cells: str, *cols: str, relative: bool = False) -> str:
    """The rows of an answer by (g, m, k), from `cells`: g the other key ('' without one), m the cohort month, k the step,
    x, n (x before the first step; x itself when `relative`), lived (the cohort has lived the cell); `cols` over them and over s (the survival
    curve at the step) and e (x where lived, else the estimate: x of the cohort's last lived cell with a value times the
    shares of the steps after it up to the cell). A share is the sum of x at the step over the sum of x at the step before
    (n before the first) among the cohorts that have lived the step and have both; one unknown: the product is."""
    return f"""
        WITH cells AS ({cells}),
             o AS (SELECT *, dense_rank() OVER (ORDER BY k) AS i FROM cells),
             pairs AS (SELECT a.g, a.i, a.x, CASE WHEN a.i = 1 THEN a.{'x' if relative else 'n'} ELSE b.x END AS p FROM o a
                       LEFT JOIN o b ON b.g = a.g AND b.m = a.m AND b.i = a.i - 1 WHERE a.lived),
             f AS (SELECT g, i, sum(x) / nullif(sum(p), 0) AS f FROM pairs WHERE x IS NOT NULL AND p IS NOT NULL GROUP BY g, i),
             steps AS (SELECT DISTINCT g, i FROM o),
             s AS (SELECT st.g, st.i, CASE WHEN (SELECT count(*) FROM f WHERE f.g = st.g AND f.i <= st.i AND f.f IS NOT NULL) = st.i
                                           THEN (SELECT product(f.f) FROM f WHERE f.g = st.g AND f.i <= st.i) END AS s FROM steps st),
             a AS (SELECT g, m, max(i) AS a FROM o WHERE lived AND x IS NOT NULL GROUP BY g, m),
             e AS (SELECT o.g, o.m, o.i, CASE WHEN o.lived THEN o.x
                          WHEN (SELECT count(*) FROM f WHERE f.g = o.g AND f.i > a.a AND f.i <= o.i AND f.f IS NOT NULL) = o.i - a.a
                          THEN (SELECT x FROM o y WHERE y.g = o.g AND y.m = o.m AND y.i = a.a)
                               * coalesce((SELECT product(f.f) FROM f WHERE f.g = o.g AND f.i > a.a AND f.i <= o.i), 1) END AS e
                   FROM o LEFT JOIN a USING (g, m))
        SELECT {', '.join(cols)} FROM o JOIN s USING (g, i) JOIN e USING (g, m, i) ORDER BY g, m, k"""


# buyers of a cohort month in each week of life (k), the cohort's size (n), and whether the whole cohort has lived the week
WEEKS = f"""
    SELECT '' AS g, c.m, CAST(k.k AS INTEGER) AS k,
           (SELECT count(DISTINCT o.customer_id) FROM orders o JOIN {CUSTOMERS} x USING (customer_id)
            WHERE x.m = c.m AND o.order_date - x.a BETWEEN 7 * k.k AND 7 * k.k + 6) AS x,
           (SELECT count(*) FROM customers WHERE CAST(date_trunc('month', first_order_date) AS DATE) = c.m) AS n,
           {LIVED.format(as_of=AS_OF, last='7 * k.k + 6')} AS lived
    FROM (SELECT DISTINCT m FROM {CUSTOMERS} t WHERE t.a <= DATE '{AS_OF}' AND {LIVED.format(as_of=AS_OF, last='6')}) c, range(0, 6) k(k)"""


def test_survival_multiplies_the_shares_kept_among_the_cohorts_old_enough(check):
    """Buyers by cohort month and week of life as of 20 March: January has lived six weeks, February three, March none.
    survival(buyers, new_customers) at week 3 is the curve at week 2 times January's own share from week 2 to week 3
    (February is censored there, not lost): 0.514, where the buyers of week 3 over the customers of the cohorts that
    lived it (Amplitude's overall row) give 0.527. survival(buyers) starts at 1 on the first week."""
    got = check({"measures": ["buyers", "new_customers", "km", "km1", "pooled"], "by": ["cohort_month", "life_week"], "as_of": AS_OF,
                 "formulas": {"km": "survival(buyers, new_customers)", "km1": "survival(buyers)", "pooled": "average(retention, new_customers)"}},
                f"""WITH r AS ({chain(WEEKS, 'm', 'k', 'x', 'n', 's', 'lived')}),
                         one AS ({chain(WEEKS, 'm', 'k', 's', relative=True)})
                    SELECT r.m, r.k, r.x, r.n, r.s, one.s, sum(r.x) OVER (PARTITION BY r.k) / sum(r.n) OVER (PARTITION BY r.k)
                    FROM r JOIN one USING (m, k) WHERE r.lived ORDER BY 1, 2""")
    week3 = next(r for r in got if r[1] == 3)
    assert week3[4] == pytest.approx(0.5138, abs=1e-4) and week3[6] == pytest.approx(0.5273, abs=1e-4)   # the data tells KM from the average


def test_projected_fills_the_cells_not_lived_from_the_older_cohorts_growth(check, engine):
    """projected(buyers) by cohort month and week: February's weeks 3-5 (not lived by 20 March) are rows marked
    is_estimate, February's week 2 times January's growth from week 2 to 3, 3 to 4, 4 to 5; every other measure and
    calculation is empty there (buyers, the cohort size, running), never a 0 that reads as a drop; March has lived no
    week and gets none. The note says which rows are estimates."""
    query = {"measures": ["buyers", "new_customers", "p", "so_far"], "by": ["cohort_month", "life_week"], "as_of": AS_OF,
             "formulas": {"p": "projected(buyers)", "so_far": "running(buyers)"}}
    got = check(query, f"""WITH r AS ({chain(WEEKS, 'm', 'k', 'x', 'n', 'e', 'lived')})
                           SELECT m, k, CASE WHEN lived THEN x END, CASE WHEN lived THEN n END, e,
                                  CASE WHEN lived THEN sum(x) OVER (PARTITION BY m ORDER BY k) END, NOT lived FROM r ORDER BY 1, 2""", notes=2)     # PROJECTED, and the RUNNING_NOT_ADDITIVE of so_far: running(buyers)
    assert [(r[0].month, r[1]) for r in got if r[-1]] == [(2, 3), (2, 4), (2, 5)]
    assert engine.compile(query).columns[-1] == "is_estimate"
    assert {n.code for n in engine.compile(query).notes} == {"PROJECTED", "RUNNING_NOT_ADDITIVE"}


def test_the_flag_of_estimates_has_a_role_of_its_own(con):
    """In the answer as JSON, is_estimate is not a measure: its role says what it marks, and the answer fits its schema."""
    result = Engine.from_file(MODEL, con=con).run({"measures": ["p"], "by": ["cohort_month", "life_week"], "as_of": AS_OF,
                                                   "formulas": {"p": "projected(buyers)"}})
    data = result.to_dict()
    jsonschema.validate(data, answer_schema())
    assert [c["role"] for c in data["columns"]] == ["key", "key", "measure", "estimate"]


def test_a_projected_ltv_is_the_chain_ladder_of_cumulative_revenue_by_channel(check):
    """The lifetime value of young cohorts, by the channel that brought them: the cumulative revenue (running) projected
    by the growth of the older cohorts of the same channel (each channel its own factors), over the cohort size projected
    (the same in every step: its factor is 1). The chain-ladder of cumulative values, volume-weighted: a cohort with
    more revenue weighs more, as the actuaries' development factors."""
    cells = f"""
        SELECT ch.channel AS g, c.m, CAST(k.k AS INTEGER) AS k,
               (SELECT coalesce(sum(o.amount), 0) FROM orders o JOIN {CUSTOMERS} x USING (customer_id) JOIN customers y USING (customer_id)
                JOIN campaigns p ON p.campaign_id = y.acq_campaign_id
                WHERE x.m = c.m AND p.channel = ch.channel AND o.order_date - x.a <= 7 * k.k + 6) AS x,
               NULL AS n, {LIVED.format(as_of=AS_OF, last='7 * k.k + 6')} AS lived
        FROM (SELECT DISTINCT m FROM {CUSTOMERS} t WHERE t.a <= DATE '{AS_OF}' AND {LIVED.format(as_of=AS_OF, last='6')}) c, range(0, 6) k(k),
             (SELECT DISTINCT channel FROM campaigns) ch"""
    size = """(SELECT count(*) FROM customers y JOIN campaigns p ON p.campaign_id = y.acq_campaign_id
                WHERE CAST(date_trunc('month', y.first_order_date) AS DATE) = r.m AND p.channel = r.g)"""
    check({"measures": ["ltv"], "by": ["acq_channel", "cohort_month", "life_week"], "as_of": AS_OF,
           "formulas": {"ltv": "projected(running(revenue)) / nullif(projected(new_customers), 0)"}},
          f"""WITH r AS ({chain(cells, 'g', 'm', 'k', 'e', 'lived')})
              SELECT g, m, k, e / {size}, NOT lived FROM r ORDER BY 1, 2, 3""", notes=1)


def test_brackets_project_from_the_first_bracket(check):
    """By brackets of days of life (0, 1-6, 7-29, 30+) as of 20 March: March has lived its first day only, February up to
    days 1-6, January all four; the March cohort's brackets 1-6, 7-29 and 30+ are estimates grown from its day 0."""
    bracket = "CASE WHEN d = 0 THEN 0 WHEN d BETWEEN 1 AND 6 THEN 1 WHEN d BETWEEN 7 AND 29 THEN 7 WHEN d >= 30 THEN 30 END"
    last = "CASE k.k WHEN 0 THEN 0 WHEN 1 THEN 6 WHEN 7 THEN 29 ELSE 30 END"
    cells = f"""
        SELECT '' AS g, c.m, k.k,
               (SELECT count(DISTINCT o.customer_id) FROM orders o JOIN {CUSTOMERS} x USING (customer_id), LATERAL (SELECT o.order_date - x.a AS d)
                WHERE x.m = c.m AND {bracket} = k.k AND o.order_date <= DATE '{AS_OF}') AS x,
               NULL AS n, {LIVED.format(as_of=AS_OF, last=last)} AS lived
        FROM (SELECT DISTINCT m FROM {CUSTOMERS} t WHERE t.a <= DATE '{AS_OF}' AND {LIVED.format(as_of=AS_OF, last='0')}) c, (VALUES (0), (1), (7), (30)) k(k)"""
    got = check({"measures": ["p"], "by": ["cohort_month", "life_bracket"], "as_of": AS_OF, "formulas": {"p": "projected(buyers)"}},
                f"WITH r AS ({chain(cells, 'm', 'k', 'e', 'lived')}) SELECT m, k, e, NOT lived FROM r ORDER BY 1, 2", notes=1)
    assert [r[1] for r in got if r[0].month == 3 and r[-1]] == [1, 7, 30]


def test_survival_of_a_state_reads_the_subscribers_at_the_end_of_each_week(check):
    """A state as what is still active: the customers with a subscription at the end of each of their weeks of life (the
    survival curve of states by a step of life), relative to the first week, the January and February cohorts."""
    cells = f"""
        SELECT '' AS g, c.m, CAST(k.k AS INTEGER) AS k,
               (SELECT count(DISTINCT x.customer_id) FROM {CUSTOMERS} y JOIN subscriptions x USING (customer_id)
                WHERE y.m = c.m AND {HELD.format(d='y.a + CAST(7 * k.k + 6 AS INTEGER)')}) AS x,
               NULL AS n, {LIVED.format(as_of=AS_OF, last='7 * k.k + 6')} AS lived
        FROM (VALUES (DATE '2026-01-01'), (DATE '2026-02-01')) c(m), range(0, 7) k(k)
        WHERE {LIVED.format(as_of=AS_OF, last='7 * k.k + 6')}"""
    check({"measures": ["subscribers", "km"], "by": ["cohort_month", "life_week"], "cohort": ["2026-01-01", "2026-02-28"], "as_of": AS_OF,
           "formulas": {"km": "survival(subscribers)"}},
          f"WITH r AS ({chain(cells, 'm', 'k', 'x', 's', relative=True)}) SELECT * FROM r ORDER BY 1, 2")


@pytest.mark.parametrize(("query", "words"), [
    ({"measures": ["s"], "by": ["life_week"], "formulas": {"s": "survival(buyers)"}}, "cohort key"),
    ({"measures": ["s"], "by": ["cohort_month"], "formulas": {"s": "survival(buyers)"}}, "step of life"),
    ({"measures": ["p"], "by": ["cohort_month", "life_week"], "fill": False, "formulas": {"p": "projected(buyers)"}}, "fill"),
    ({"measures": ["p"], "by": ["cohort_month", "life_week"], "formulas": {"p": "projected(survival(buyers))"}}, "may not hold survival"),
    ({"measures": ["p"], "by": ["cohort_month", "life_week"], "formulas": {"p": "survival(payback(buyers, 3))"}}, "may not hold payback"),
])
def test_refused(engine, query, words):
    with pytest.raises(QueryError, match=words):
        engine.compile({**query, "as_of": AS_OF})


def test_survival_is_empty_in_the_totals_row(engine):
    compiled = engine.compile({"measures": ["s"], "by": ["cohort_month", "life_week"], "totals": True, "as_of": AS_OF,
                               "formulas": {"s": "survival(buyers)"}})
    assert "CALC_NOT_IN_TOTALS" in [n.code for n in compiled.notes]
