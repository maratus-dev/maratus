"""States in the context of an entity and of the request: a state on days of each customer's life (a life window, a step
of life, a stage), trimmed, capped and ranked by, with @ignore(period), as a dimension from a measure; a funnel on a fact
of intervals, and a cap read through a dimension in a dimension of a state. Every answer is compared with SQL written by
hand on the raw tables. The subscriptions start from 15 December 2025, the customers' first orders (their anchors) from
1 January 2026: many customers subscribed before their first order, so a day of life is not a day of the subscription."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known
from test_engine import funnel_sql
from test_intervals import AS_OF, months

from maratus import Engine, QueryError, build

# a subscription holds at the end of day d / touches day d (`to` is not included; every row here lasts some days)
HELD = "x.started_on <= {d} AND (x.ended_on IS NULL OR x.ended_on > {d})"
TOUCHES = "x.started_on <= {b} AND (x.ended_on IS NULL OR x.ended_on - 1 >= {a})"
OVERLAP = "greatest(0, date_diff('day', greatest(x.started_on, {a}), least(coalesce(x.ended_on - 1, {b}), {b})) + 1)"
CUSTOMERS = "(SELECT customer_id, first_order_date AS a, CAST(date_trunc('month', first_order_date) AS DATE) AS m FROM customers)"


def _of(cohort: str, measure: str, where: str) -> str:
    """A measure over the subscriptions of the customers of a cohort month (c.m), each read on days of its own life (c.a)."""
    return f"(SELECT {measure} FROM {CUSTOMERS} c JOIN subscriptions x USING (customer_id) WHERE c.m = {cohort} AND {where})"


def test_a_state_on_a_day_of_life_is_read_on_that_day_of_each_customer(check):
    """`subscribers@DAY29`: customers of a cohort with a subscription at the end of their 30th day (each its own day, not
    the cohort month's end); the opening of day 30 is the end of day 29; `life(7, 13)` any of days 8-14, `D30` the days of
    the first 30 held, `D7` their average. Only cohorts that have lived the window (as for events): DAY29 of the March
    cohorts is not known yet, empty, not 0."""
    mature = "c.a <= DATE '{as_of}' - {n}"
    day30, day14, day7 = (mature.format(as_of=AS_OF, n=n) for n in (29, 13, 6))
    rows = f"SELECT DISTINCT m FROM {CUSTOMERS} c WHERE {day7}"
    check({"measures": ["subscribers@DAY29", "mrr@DAY29", "subscribers_at_start@DAY29", "subscribed@life(7, 13)", "subscription_days@D30",
                        "avg_subscriptions@D7", "new_customers@DAY29"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""SELECT k.m,
                     CASE WHEN k.m <= DATE '2026-02-19' THEN {_of('k.m', 'count(DISTINCT x.customer_id)', day30 + ' AND ' + HELD.format(d='c.a + 29'))} END,
                     CASE WHEN k.m <= DATE '2026-02-19' THEN {_of('k.m', 'coalesce(sum(x.mrr), 0)', day30 + ' AND ' + HELD.format(d='c.a + 29'))} END,
                     CASE WHEN k.m <= DATE '2026-02-19' THEN {_of('k.m', 'count(DISTINCT x.customer_id)', day30 + ' AND ' + HELD.format(d='c.a + 28'))} END,
                     {_of('k.m', 'count(DISTINCT x.customer_id)', day14 + ' AND ' + TOUCHES.format(a='c.a + 7', b='c.a + 13'))},
                     CASE WHEN k.m <= DATE '2026-02-19' THEN {_of('k.m', f"coalesce(sum({OVERLAP.format(a='c.a', b='c.a + 29')}), 0)", day30)} END,
                     {_of('k.m', f"coalesce(sum({OVERLAP.format(a='c.a', b='c.a + 6')}), 0) / 7", day7)},
                     CASE WHEN k.m <= DATE '2026-02-19' THEN (SELECT count(*) FROM {CUSTOMERS} c WHERE c.m = k.m AND {day30}) END
              FROM ({rows}) k ORDER BY 1""", notes=3)


def test_a_state_on_day_n_or_later_is_read_up_to_as_of(check):
    """`DAY29+`: from day 30 of each customer's life to as_of, as the open retention of events: the subscribers on as_of
    of the cohorts that have lived 30 days, and the days held since their 30th."""
    day30 = f"c.a <= DATE '{AS_OF}' - 29"
    check({"measures": ["subscribers@DAY29+", "subscription_days@DAY29+"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""SELECT k.m, {_of('k.m', 'count(DISTINCT x.customer_id)', day30 + ' AND ' + HELD.format(d=f"DATE '{AS_OF}'"))},
                     {_of('k.m', f"coalesce(sum({OVERLAP.format(a='c.a + 29', b=f'DATE {AS_OF!r}')}), 0)", day30)}
              FROM (SELECT DISTINCT m FROM {CUSTOMERS} c WHERE {day30}) k ORDER BY 1""", notes=1)


def test_a_state_in_a_life_window_with_period_reads_days_after_period(check):
    """With a life window `period` picks the cohorts (anchors in January), not the days read: day 30 of a customer who
    first ordered on 20 January is in February, and a subscription started in February counts there."""
    jan = "c.m = DATE '2026-01-01' AND c.a <= DATE '2026-01-31'"
    check({"measures": ["subscribers@DAY29", "subscription_days@D30"], "period": ["2026-01-01", "2026-01-31"], "as_of": AS_OF},
          f"""SELECT {_of("DATE '2026-01-01'", 'count(DISTINCT x.customer_id)', jan + ' AND ' + HELD.format(d='c.a + 29'))},
                     {_of("DATE '2026-01-01'", f"coalesce(sum({OVERLAP.format(a='c.a', b='c.a + 29')}), 0)", jan)}""")


def test_a_state_by_a_step_of_life_is_read_on_the_days_of_each_step(check):
    """The survival curve: by cohort month and week of life, the subscribers at the end of each customer's week, the
    opening (the end of the day before it), any day of it and the days held in it. A cell is there once its whole cohort
    has lived through it (the March cohorts are not asked for), as for events; one without subscribers is 0."""
    cells = f"""SELECT m.m, CAST(k.k AS INTEGER) AS k FROM (SELECT DATE '2026-01-01' AS m UNION ALL SELECT DATE '2026-02-01') m, range(0, 19) k(k)
                WHERE least(CAST(m.m + INTERVAL 1 MONTH AS DATE) - 1, DATE '2026-02-28') + 7 * CAST(k.k AS INTEGER) + 6 <= DATE '{AS_OF}'"""
    first, last = "c.a + 7 * w.k", "c.a + 7 * w.k + 6"
    check({"measures": ["subscribers", "subscribers_at_start", "subscribed", "subscription_days"], "by": ["cohort_month", "life_week"],
           "cohort": ["2026-01-01", "2026-02-28"], "as_of": AS_OF},
          f"""SELECT w.m, w.k, {_of('w.m', 'count(DISTINCT x.customer_id)', HELD.format(d=last))},
                     {_of('w.m', 'count(DISTINCT x.customer_id)', HELD.format(d=first + ' - 1'))},
                     {_of('w.m', 'count(DISTINCT x.customer_id)', TOUCHES.format(a=first, b=last))},
                     {_of('w.m', f"coalesce(sum({OVERLAP.format(a=first, b=last)}), 0)", 'TRUE')}
              FROM ({cells}) w ORDER BY 1, 2""")


def test_a_state_by_brackets_of_life_reads_an_open_bracket_up_to_as_of(check):
    """Brackets of days 0, 1-6, 7-29, 30+: the subscribers at the end of each bracket's last day (as_of for 30+), and
    the days held in it; the January cohorts."""
    brackets = """SELECT * FROM (VALUES (0, 0, 0), (1, 1, 6), (7, 7, 29), (30, 30, NULL)) b(k, f, l)"""
    last = f"coalesce(c.a + b.l, DATE '{AS_OF}')"
    jan = "c.m = DATE '2026-01-01'"
    check({"measures": ["subscribers", "subscription_days"], "by": ["life_bracket"], "cohort": ["2026-01-01", "2026-01-31"], "as_of": AS_OF},
          f"""SELECT b.k,
                     (SELECT count(DISTINCT x.customer_id) FROM {CUSTOMERS} c JOIN subscriptions x USING (customer_id) WHERE {jan} AND {HELD.format(d=last)}),
                     (SELECT coalesce(sum({OVERLAP.format(a='c.a + b.f', b=last)}), 0) FROM {CUSTOMERS} c JOIN subscriptions x USING (customer_id) WHERE {jan})
              FROM ({brackets}) b ORDER BY 1""")


def _stage(grain: str, day: str) -> str:
    """The customer's stage on a day: none before the first order (c.a), new in its period of the grain, returning after."""
    return f"CASE WHEN c.a IS NULL OR c.a > {day} THEN NULL WHEN date_trunc('{grain}', c.a) = date_trunc('{grain}', {day}) THEN 'new' ELSE 'returning' END"


# each subscription on each day of the period up to as_of it touches, with the customer's stage that day
DAYS_HELD = """days AS (SELECT CAST(t AS DATE) AS d FROM range(DATE '2026-01-01', DATE '{as_of}' + INTERVAL 1 DAY, INTERVAL 1 DAY) x(t)),
     held AS (SELECT x.customer_id, x.mrr, d.d, CAST(date_trunc('month', d.d) AS DATE) AS m, {stage} AS s
              FROM subscriptions x JOIN days d ON {touches} LEFT JOIN (SELECT customer_id, first_order_date AS a FROM customers) c USING (customer_id))"""
STAGES = "s AS (SELECT * FROM (VALUES ('new'), ('returning'), (NULL)) s(s))"


def test_a_state_by_a_stage_is_new_in_the_month_of_the_anchor(check):
    """By month and stage: a subscriber whose first order is in the month read is new, one with an earlier first order
    returning; one who has not ordered yet by the day read (a subscription before the first order) has no stage. The
    opening reads the stage on the first day of the month, the end on its last; the days each on its own day, so the
    days of the month before the first order have none (16 Dec 2026: they were new, as the month's last day)."""
    held = "FROM subscriptions x LEFT JOIN (SELECT customer_id, first_order_date AS a FROM customers) c USING (customer_id)"
    days = DAYS_HELD.format(as_of=AS_OF, stage=_stage("month", "d.d"), touches=TOUCHES.format(a="d.d", b="d.d"))
    check({"measures": ["subscribers", "subscribers_at_start", "subscription_days"], "by": ["month", "stage_month"],
           "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f""", {STAGES}, {days}
          SELECT r.m, s.s,
                 (SELECT count(DISTINCT x.customer_id) {held} WHERE {HELD.format(d='r.e')} AND {_stage('month', 'r.e')} IS NOT DISTINCT FROM s.s),
                 (SELECT count(DISTINCT x.customer_id) {held} WHERE {HELD.format(d='r.s0 - 1')} AND {_stage('month', 'r.s0')} IS NOT DISTINCT FROM s.s),
                 (SELECT count(*) FROM held h WHERE h.m = r.m AND h.s IS NOT DISTINCT FROM s.s)
          FROM r CROSS JOIN s ORDER BY 1, 2 NULLS LAST""")


def test_a_state_read_on_several_days_takes_each_day_s_own_stage(check):
    """By month and stage_week: the days of a month fall under the stage of each day, not of the month's last day
    (16 Dec 2026): a customer whose first order is on 14 January has the subscription days of 14-18 January new (the
    rest of its week), the later ones returning, the earlier ones none, so the days of a stage by month are its days by
    day added up. `any`
    counts a customer in each stage whose days the month touches; `average` divides each stage's days by the month's."""
    days = DAYS_HELD.format(as_of=AS_OF, stage=_stage("week", "d.d"), touches=TOUCHES.format(a="d.d", b="d.d"))
    check({"measures": ["subscribed", "subscription_days", "avg_subscriptions", "earned"], "by": ["month", "stage_week"],
           "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f""", {STAGES}, {days}
          SELECT r.m, s.s,
                 (SELECT count(DISTINCT h.customer_id) FROM held h WHERE h.m = r.m AND h.s IS NOT DISTINCT FROM s.s),
                 (SELECT count(*) FROM held h WHERE h.m = r.m AND h.s IS NOT DISTINCT FROM s.s),
                 (SELECT count(*) / (r.e - r.s0 + 1) FROM held h WHERE h.m = r.m AND h.s IS NOT DISTINCT FROM s.s),
                 (SELECT coalesce(sum(h.mrr * 12 / 365.0), 0) FROM held h WHERE h.m = r.m AND h.s IS NOT DISTINCT FROM s.s)
          FROM r CROSS JOIN s ORDER BY 1, 2 NULLS LAST""")


# the customers' revenue per month (every order of the month): the ranking of no_top1 and no_whales
SCORES = """(SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, sum(amount) AS s FROM orders GROUP BY 1, 2)"""


def test_a_state_trimmed_leaves_out_the_outliers_of_its_month(check):
    """`mrr@no_top1` by month: the MRR at the end of each month without the customer who spent most in that month; with
    no_whales, without those above the 99th percentile of the month's customers."""
    top1 = f"(SELECT customer_id FROM {SCORES} o WHERE o.m = r.m ORDER BY o.s DESC, o.customer_id LIMIT 1)"
    whales = f"(SELECT o.customer_id FROM {SCORES} o WHERE o.m = r.m AND o.s > (SELECT quantile_cont(p.s, 0.99) FROM {SCORES} p WHERE p.m = r.m))"
    check({"measures": ["mrr@no_top1", "subscribers@no_whales", "subscription_days@no_top1"], "by": ["month"],
           "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f"""
          SELECT r.m, (SELECT sum(x.mrr) FROM subscriptions x WHERE {HELD.format(d='r.e')} AND x.customer_id NOT IN {top1}),
                 (SELECT count(DISTINCT x.customer_id) FROM subscriptions x WHERE {HELD.format(d='r.e')} AND x.customer_id NOT IN {whales}),
                 (SELECT sum({OVERLAP.format(a='r.s0', b='r.e')}) FROM subscriptions x WHERE x.customer_id NOT IN {top1})
          FROM r ORDER BY 1""", notes=5)


def _ranked(dialect: str) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["modifiers"].update({"no_top_mrr": {"trim": {"measure": "mrr", "drop_largest": 2}}, "mrr_capped": {"cap": {"measure": "mrr", "quantile": 0.9}}})
    return Engine(build(raw), dialect=dialect)


def test_entities_ranked_by_a_state(con, backend):
    """Ranked by MRR at the end of each month: the two customers with the largest MRR then are left out of that month's
    revenue and MRR (a tie: the smaller customer first); capped at the 90th percentile of the customers' MRR then, a
    customer above it counts as it. DAX ranks customers by a closing balance the same way: the measure per customer in
    the row's filter context."""
    q = {"measures": ["revenue@no_top_mrr", "mrr@no_top_mrr", "mrr@mrr_capped", "mrr"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"],
         "as_of": AS_OF}
    compiled = _ranked(backend.name).compile(q)
    got = backend.query(compiled.sql)
    score = f"(SELECT x.customer_id, sum(x.mrr) AS s FROM subscriptions x WHERE {HELD.format(d='r.e')} GROUP BY 1)"
    top = f"(SELECT customer_id FROM {score} t ORDER BY t.s DESC, t.customer_id LIMIT 2)"
    want = known(con, AS_OF).execute(months("2026-01-01", "2026-03-31") + f"""
        SELECT r.m, (SELECT sum(amount) FROM orders o WHERE date_trunc('month', o.order_date) = r.m AND o.customer_id NOT IN {top}),
               (SELECT sum(x.mrr) FROM subscriptions x WHERE {HELD.format(d='r.e')} AND x.customer_id NOT IN {top}),
               (SELECT sum(least(t.s, (SELECT quantile_cont(u.s, 0.9) FROM {score} u))) FROM {score} t),
               (SELECT sum(x.mrr) FROM subscriptions x WHERE {HELD.format(d='r.e')})
        FROM r ORDER BY 1""").fetchall()
    assert len(got) == len(want) and all(g[0] == w[0] and list(g[1:]) == pytest.approx(list(w[1:]), rel=1e-9) and g[3] < g[4]
                                         for g, w in zip(got, want)), (got, want)
    assert [n.code for n in compiled.notes] == ["TRIM_KEYS_DIFFER", *["NOT_RANKED"] * 3] and "the day subscriptions is read on as a state" in compiled.notes[0]


def test_a_trim_by_a_state_by_the_hour_of_the_day_ranks_on_hour_0(con, backend):
    """By `hour_of_day` a state has no hour: it is read at the end of a day, and a day is on hour 0 as any date. So the
    two customers with the largest MRR at the end of the period are left out of the row of hour 0 only (the note says
    the keys differ); a filter on the hour reads the same hour 0. (17 Dec 2026: the statement read the time of the
    state's rows, a column they do not have.)"""
    late = "2026-04-30"         # the whole period is known: the state is read on its last day
    q = {"measures": ["carts@no_top_mrr", "carts"], "by": ["hour_of_day"], "period": ["2026-01-01", "2026-03-31"], "as_of": late}
    compiled = _ranked(backend.name).compile(q)
    got = backend.query(compiled.sql)
    top = f"""(SELECT t.customer_id FROM (SELECT x.customer_id, sum(x.mrr) AS s FROM subscriptions x WHERE {HELD.format(d="DATE '2026-03-31'")}
                                         GROUP BY 1) t ORDER BY t.s DESC, t.customer_id LIMIT 2)"""
    carts = "FROM events e WHERE e.event_type = 'cart' AND CAST(e.event_time AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
    want = known(con, late).execute(f"""
        SELECT hour(e.event_time), count(*) FILTER (WHERE hour(e.event_time) <> 0 OR e.customer_id IS NULL OR e.customer_id NOT IN {top}), count(*)
        {carts} GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == want and len(got) == 24
    assert [g[0] for g in got if g[1] != g[2]] == [0]
    assert [n.code for n in compiled.notes] == ["TRIM_KEYS_DIFFER", "NOT_RANKED", "HOUR_OF_DATE"]
    by_month = _ranked(backend.name).compile({**q, "by": ["month"], "filters": {"hour_of_day": [0, 9]}})
    want = known(con, late).execute(months("2026-01-01", "2026-03-31") + f"""
        SELECT r.m, (SELECT count(*) {carts} AND date_trunc('month', e.event_time) = r.m AND hour(e.event_time) IN (0, 9)
                            AND (hour(e.event_time) <> 0 OR e.customer_id IS NULL OR e.customer_id NOT IN
                                 (SELECT t.customer_id FROM (SELECT x.customer_id, sum(x.mrr) AS s FROM subscriptions x WHERE {HELD.format(d="r.e")}
                                                             GROUP BY 1) t ORDER BY t.s DESC, t.customer_id LIMIT 2))),
               (SELECT count(*) {carts} AND date_trunc('month', e.event_time) = r.m AND hour(e.event_time) IN (0, 9))
        FROM r ORDER BY 1""").fetchall()
    assert [tuple(g) for g in backend.query(by_month.sql)] == want


def _ranked_in_windows(dialect: str) -> Engine:
    """The shop with trims by states of every reading: MRR at the end of the day and at its start, the subscription days,
    their average, the subscriptions of any day."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    sub = {"fact": "subscriptions", "agg": "sum", "expr": "mrr"}
    raw["measures"].update({"mrr_at_start": {**sub, "read": "opening"}, "mrr_any": {**sub, "read": "touching"}, "mrr_average": {**sub, "read": "average"}})
    raw["modifiers"].update({f"no_top_{by}": {"trim": {"measure": by, "drop_largest": 2}} for by in ("mrr", "mrr_at_start", "mrr_any", "mrr_average", "subscription_days")})
    return Engine(build(raw), dialect=dialect)


def test_a_trim_by_a_state_in_a_window_ranks_on_the_windows_last_day(con, backend):
    """`revenue@no_top_mrr@to_date(year)` by month: the revenue from 1 January to the end of each month (March: to as_of)
    without the two customers with the largest MRR at the end of that last day: the closing balance, as DAX's TOPN by a
    semi-additive measure inside DATESYTD, never the MRR added up over the days of the window (which would leave out a
    customer who paid much in January and left). The last 7 days the same. Shifted, the window and the day read move
    together: a week ahead, the orders of 8 January .. the last day + 7 without the top two by MRR on that day (on as_of at
    the latest: review R1, 20 Dec 2026, a ranking read past as_of read the ends after it); a month
    back, the year up to the day the shift reads (28 February: 31 January), ranked on it. A trim by the days held is
    ranked over the days of the window, also a week ahead."""
    q = {"measures": ["revenue@no_top_mrr@to_date(year)", "revenue@no_top_mrr@last(7, day)", "revenue@no_top_mrr@shift(1, week)@to_date(year)",
                      "revenue@no_top_mrr@shift(-1, month)@to_date(year)", "revenue@no_top_subscription_days@last(1, month)",
                      "revenue@no_top_subscription_days@shift(1, week)@to_date(month)"],
         "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    compiled = _ranked_in_windows(backend.name).compile(q)
    got = backend.query(compiled.sql)

    def kept(a: str, b: str, score: str) -> str:      # the orders of a .. b without the top two customers of `score`
        top = f"(SELECT customer_id FROM {score} t ORDER BY t.s DESC, t.customer_id LIMIT 2)"
        return f"(SELECT coalesce(sum(o.amount), 0) FROM orders o WHERE o.order_date BETWEEN {a} AND {b} AND o.customer_id NOT IN {top})"

    def closing(d: str) -> str:
        return f"(SELECT x.customer_id, sum(x.mrr) AS s FROM subscriptions x WHERE {HELD.format(d=d)} GROUP BY 1)"

    def held(a: str, b: str) -> str:
        return f"(SELECT x.customer_id, sum({OVERLAP.format(a=a, b=b)}) AS s FROM subscriptions x GROUP BY 1 HAVING sum({OVERLAP.format(a=a, b=b)}) > 0)"
    want = known(con, AS_OF).execute(months("2026-01-01", "2026-03-31") + f""",
        w AS (SELECT r.*, CAST(date_trunc('year', r.e) AS DATE) AS y, CAST(date_trunc('month', r.e) AS DATE) AS ms,
                     greatest(CAST(r.e - INTERVAL 1 MONTH AS DATE), CAST(r.e + 1 - INTERVAL 1 MONTH AS DATE) - 1) AS back FROM r)
        SELECT w.m, {kept('w.y', 'w.e', closing('w.e'))}, {kept('w.e - 6', 'w.e', closing('w.e'))},
               {kept('w.y + 7', 'w.e + 7', closing(f"least(w.e + 7, DATE '{AS_OF}')"))},
               {kept("CAST(date_trunc('year', w.back) AS DATE)", 'w.back', closing('w.back'))},
               {kept('greatest(CAST(w.e - INTERVAL 1 MONTH AS DATE) + 1, CAST(w.e + 1 - INTERVAL 1 MONTH AS DATE))', 'w.e',
                     held('greatest(CAST(w.e - INTERVAL 1 MONTH AS DATE) + 1, CAST(w.e + 1 - INTERVAL 1 MONTH AS DATE))', 'w.e'))},
               {kept('w.ms + 7', 'w.e + 7', held('w.ms + 7', f"least(w.e + 7, DATE '{AS_OF}')"))}
        FROM w ORDER BY 1""").fetchall()
    assert len(got) == len(want) == 3
    for g, w in zip(got, want):
        assert g[0] == w[0] and list(g[1:]) == pytest.approx(list(w[1:]), rel=1e-9), (got, want)
    # the closing balance ranks other customers than the MRR of every day added up would: January's top two by the sum of
    # the year's days are not March's top two at its end
    summed = known(con, AS_OF).execute(f"""SELECT customer_id FROM (SELECT x.customer_id, sum(x.mrr * {OVERLAP.format(a="DATE '2026-01-01'", b=f"DATE '{AS_OF}'")}) s
                             FROM subscriptions x GROUP BY 1) ORDER BY s DESC, customer_id LIMIT 2""").fetchall()
    closing_top = known(con, AS_OF).execute(f"SELECT customer_id FROM {closing(f'DATE {AS_OF!r}')} t ORDER BY t.s DESC, t.customer_id LIMIT 2").fetchall()
    assert summed != closing_top


def test_a_trim_by_a_state_in_a_window_that_is_not_built_is_refused():
    """In a window, a trim by a state read `opening` or `touching` is refused, and so is one by a state read over days when the
    window is shifted by months (each day moved by a month would count a month's last day several times); an average
    over the days ranks as the days do, shifted by days or weeks too."""
    engine = _ranked_in_windows("duckdb")
    base = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    for ref, why in (("revenue@no_top_mrr_at_start@last(7, day)", "read `opening`"), ("revenue@no_top_mrr_any@to_date(month)", "read `touching`"),
                     ("revenue@no_top_subscription_days@shift(-1, month)@last(7, day)", "shifted by months"),
                     ("revenue@no_top_mrr_average@shift(1, quarter)@to_date(year)", "shifted by quarters")):
        with pytest.raises(QueryError, match=why):
            engine.compile({**base, "measures": [ref]})
    for ref in ("revenue@no_top_mrr_average@shift(1, week)@to_date(month)", "revenue@no_top_mrr_at_start", "revenue@no_top_mrr_any@shift(-1, month)",
                "revenue@no_top_mrr@shift(-1, quarter)@last(7, day)"):
        engine.compile({**base, "measures": [ref]})


def test_a_state_with_ignore_period_reads_the_whole_of_each_period(check):
    """@ignore(period): the period does not cut the days read. By month, January from 10 January and February to 15
    February: the MRR at the end of the whole month, the opening on the day before its first, its days, starts and ends."""
    whole = months("2026-01-01", "2026-02-28")
    check({"measures": ["mrr", "mrr@ignore(period)", "subscribers_at_start@ignore(period)", "subscription_days@ignore(period)",
                        "new_subscriptions@ignore(period)", "ended_subscriptions@ignore(period)"],
           "by": ["month"], "period": ["2026-01-10", "2026-02-15"], "as_of": AS_OF},
          whole + f""", p AS (SELECT r.*, least(r.e, DATE '2026-02-15') AS pe FROM r)
          SELECT p.m, (SELECT sum(x.mrr) FROM subscriptions x WHERE {HELD.format(d='p.pe')}),
                 (SELECT sum(x.mrr) FROM subscriptions x WHERE {HELD.format(d='p.e')}),
                 (SELECT count(DISTINCT x.customer_id) FROM subscriptions x WHERE {HELD.format(d='p.m - 1')}),
                 (SELECT sum({OVERLAP.format(a='p.m', b='p.e')}) FROM subscriptions x),
                 (SELECT count(*) FROM subscriptions x WHERE date_trunc('month', x.started_on) = p.m),
                 (SELECT count(*) FROM subscriptions x WHERE x.ended_on IS NOT NULL AND date_trunc('month', greatest(x.ended_on, x.started_on)) = p.m)
          FROM p ORDER BY 1""")


def test_a_state_with_ignore_period_and_no_calendar_key_is_read_on_as_of(check, engine):
    """Without a calendar key a state @ignore(period) is read as without `period`: on as_of, over every day from the data
    start (15 December 2025) to as_of; the notes name the days, next to a state read on the end of `period`."""
    check({"measures": ["mrr@ignore(period)", "subscription_days@ignore(period)", "subscribers"], "period": ["2026-01-01", "2026-02-15"], "as_of": AS_OF},
          f"""SELECT (SELECT sum(x.mrr) FROM subscriptions x WHERE {HELD.format(d=f"DATE '{AS_OF}'")}),
                     (SELECT sum({OVERLAP.format(a="DATE '2025-12-15'", b=f"DATE '{AS_OF}'")}) FROM subscriptions x),
                     (SELECT count(DISTINCT x.customer_id) FROM subscriptions x WHERE {HELD.format(d="DATE '2026-02-15'")})""", notes=3)
    notes = engine.compile({"measures": ["mrr@ignore(period)", "subscribers"], "period": ["2026-01-01", "2026-02-15"], "as_of": AS_OF}).notes
    assert sorted(n.code for n in notes) == ["STATE_DAY", "STATE_DAY"] and any(f"at the end of {AS_OF}" in n for n in notes)


def test_a_funnel_step_with_ignore_period_counts_every_start_up_to_as_of(check):
    """`purchase.bought@ignore(period)` next to February's funnel by channel: every customer's furthest start of all
    time (up to as_of), in the channel of that start."""
    feb = funnel_sql(("2026-02-01", "2026-02-28"), "2026-04-30", row="a.channel")
    ever = funnel_sql(("2000-01-01", "2100-12-31"), "2026-04-30", row="a.channel")
    check({"measures": ["purchase.viewed", "purchase.bought@ignore(period)"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"],
           "as_of": "2026-04-30"},
          f"""SELECT f.r, f.n, coalesce(a.n, 0) FROM ({feb} SELECT r, count(*) AS n FROM b GROUP BY 1) f
              LEFT JOIN ({ever} SELECT r, count(*) FILTER (WHERE lvl >= 3) AS n FROM b GROUP BY 1) a ON a.r IS NOT DISTINCT FROM f.r
              ORDER BY 1 NULLS LAST""")


def test_a_funnel_on_a_fact_of_intervals_reads_the_starts(con, backend):
    """A funnel's steps on a fact of intervals are its rows at the moment they start: a pro subscription, then a basic one
    within 60 days (a downgrade), per customer, in the month of the pro start that got furthest; the starts in January
    and February whose 60 days have passed by as_of."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["funnels"]["downgrade"] = {"fact": "subscriptions", "within": "60 days", "steps": {"pro": "plan = 'pro'", "basic": "plan = 'basic'"}}
    q = {"measures": ["downgrade.pro", "downgrade.basic"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-10"}
    got = backend.query(Engine(build(raw), dialect=backend.name).compile(q).sql)
    want = con.execute("""
        WITH s AS (SELECT a.customer_id AS k, a.started_on AS t1, CAST(date_trunc('month', a.started_on) AS DATE) AS r,
                          (SELECT min(b.started_on) FROM subscriptions b WHERE b.customer_id = a.customer_id AND b.plan = 'basic'
                                                                          AND b.started_on >= a.started_on) AS t2
                   FROM subscriptions a WHERE a.plan = 'pro' AND a.started_on BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'
                                              AND a.started_on + 60 <= DATE '2026-04-10' + 1),
             v AS (SELECT *, 1 + CASE WHEN t2 <= t1 + 60 THEN 1 ELSE 0 END AS lvl FROM s),
             b AS (SELECT * FROM v QUALIFY row_number() OVER (PARTITION BY k ORDER BY lvl DESC, t1, r) = 1)
        SELECT r, count(*), count(*) FILTER (WHERE lvl >= 2) FROM b GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and all(w[2] > 0 for w in want) and want[0][1] > want[0][2], (got, want)


def test_a_dimension_of_a_state_stops_at_a_cap_read_through_a_dimension(con, backend):
    """A trial: a subscription holds at most 30 days after the customer's first order (a cap through the customer's row).
    Orders by the plan in force on their day: an order after the cap has no plan, though the subscription is still open."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["subscriptions"] = {"table": "subscriptions", "from": "started_on", "to": "ended_on", "latest_end": "{first_order} + 30", "entity": "customer_id"}
    raw["dimensions"]["first_order"] = {"table": "customers", "expr": "first_order_date"}
    q = {"measures": ["orders", "revenue"], "by": ["plan_then", "tier_then"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    got = backend.query(Engine(build(raw), dialect=backend.name).compile(q).sql)
    want = known(con, AS_OF).execute("""
        SELECT p.plan, p.tier, count(*), sum(o.amount)
        FROM orders o LEFT JOIN LATERAL (SELECT x.plan, pl.tier FROM subscriptions x JOIN customers c USING (customer_id) JOIN plans pl USING (plan)
                                         WHERE x.customer_id = o.customer_id AND x.started_on <= o.order_date
                                           AND (x.ended_on IS NULL OR x.ended_on > o.order_date) AND c.first_order_date + 31 > o.order_date
                                         ORDER BY x.started_on DESC, x.plan DESC LIMIT 1) p ON TRUE
        WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2 NULLS LAST""").fetchall()
    plain = known(con, AS_OF).execute(f"""SELECT count(*) FROM orders o WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'
                            AND EXISTS (SELECT 1 FROM subscriptions x WHERE x.customer_id = o.customer_id AND {HELD.format(d='o.order_date - 1')})""").fetchone()
    assert len(got) == len(want) and all(g[:3] == w[:3] and g[3] == pytest.approx(w[3]) for g, w in zip(got, want)), (got, want)
    assert sum(w[2] for w in want if w[0] is not None) < plain[0]       # the cap ends some plans before their subscriptions


def _valued(dialect: str) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"].update({"mrr_now": {"measure": "mrr", "bins": [0, 10, 20]}, "days_subscribed": {"measure": "subscription_days", "bins": [0, 30, 60]}})
    return Engine(build(raw), dialect=dialect)


def test_a_dimension_from_a_measure_of_a_state_is_read_on_as_of(con, backend):
    """A customer's MRR on as_of, and the days it held a subscription from the data start to as_of, as dimensions in bins:
    new customers and revenue by them. A customer without a subscription then has 0; one whose first order is after
    as_of is no new customer yet and has no order to count: no row dated after as_of is read."""
    q = {"measures": ["new_customers", "revenue"], "by": ["mrr_now", "days_subscribed"], "as_of": AS_OF}
    compiled = _valued(backend.name).compile(q)
    got = backend.query(compiled.sql)
    want = known(con, AS_OF).execute(f"""
        WITH v AS (SELECT c.customer_id,
                          (SELECT coalesce(sum(x.mrr), 0) FROM subscriptions x WHERE x.customer_id = c.customer_id
                                                                                 AND {HELD.format(d=f"DATE '{AS_OF}'")}) AS mrr,
                          (SELECT coalesce(sum({OVERLAP.format(a="DATE '2025-12-15'", b=f"DATE '{AS_OF}'")}), 0)
                           FROM subscriptions x WHERE x.customer_id = c.customer_id) AS days
                   FROM customers c WHERE c.first_order_date <= DATE '{AS_OF}'),
             b AS (SELECT customer_id, CASE WHEN mrr >= 20 THEN 20 WHEN mrr >= 10 THEN 10 WHEN mrr >= 0 THEN 0 END AS mb,
                          CASE WHEN days >= 60 THEN 60 WHEN days >= 30 THEN 30 WHEN days >= 0 THEN 0 END AS db FROM v)
        SELECT b.mb, b.db, count(DISTINCT b.customer_id), coalesce(sum(o.amount), 0) FROM b LEFT JOIN orders o USING (customer_id)
        GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2 NULLS LAST""").fetchall()
    assert len(got) == len(want) and all(g[:3] == w[:3] and g[3] == pytest.approx(w[3]) for g, w in zip(got, want)), (got, want)
    assert len(want) == 9 and con.execute(f"SELECT count(*) FROM customers WHERE first_order_date > DATE '{AS_OF}'").fetchone()[0] > 0
    assert {n.code for n in compiled.notes} == {"STATE_DAY", "STATE_DAYS"} and all("as a dimension from a measure" in n for n in compiled.notes)
