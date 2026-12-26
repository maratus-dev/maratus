"""The moment a state is read at, and what a fact of intervals is read from: a dimension of a state just before a row's
time (`before`), the end of a row labelled when it ends, the day read inside a measure's value (`{day}`), `from` written
as SQL, and `check` counting the rows with no row in force of a state per a value. Every answer is compared with SQL
written by hand on the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, rates_note
from test_intervals import AS_OF, months

from maratus import Engine, ModelError, build

# the plan of the customer's subscription in force at a moment, the one started latest (then the greater plan); just
# before the moment: started before it, still holding at it or ending then
PLAN_AT = """(SELECT plan FROM subscriptions s WHERE s.customer_id = {row}.customer_id AND s.started_on <= {at}
              AND (s.ended_on IS NULL OR s.ended_on > {at}) ORDER BY s.started_on DESC, s.plan DESC LIMIT 1)"""
PLAN_BEFORE = """(SELECT plan FROM subscriptions s WHERE s.customer_id = {row}.customer_id AND s.started_on < {at}
                  AND (s.ended_on IS NULL OR s.ended_on >= {at}) ORDER BY s.started_on DESC, s.plan DESC LIMIT 1)"""


def _engine(backend, **more) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for section, items in more.items():
        raw[section].update(items)
    return Engine(build(raw), dialect=backend.name)


def _same(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        assert len(g) == len(w), (g, w)
        for a, b in zip(g, w):
            assert a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else a == b, (g, w)


def test_a_dimension_read_just_before_the_row_gives_what_a_change_left(check, con):
    """Orders by the plan just before the order (a music service: cancellations by the plan they left, upgrades from free): an
    order on the day a new plan starts is on the plan before it, one on the day a plan ends is still on it. 30 orders fall
    on the day a plan starts and 36 on the day one ends, so `plan_then` and `plan_before` differ."""
    assert con.execute("SELECT count(*) FROM orders o JOIN subscriptions s ON s.customer_id = o.customer_id "
                       "AND o.order_date IN (s.started_on, s.ended_on)").fetchone()[0] > 0
    got = check({"measures": ["revenue", "orders"], "by": ["plan_before"], "as_of": AS_OF},
                f"""SELECT p, sum(amount), count(*) FROM (SELECT o.amount, {PLAN_BEFORE.format(row='o', at='o.order_date')} AS p
                    FROM orders o) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    then = con.execute(f"SELECT p, count(*) FROM (SELECT {PLAN_AT.format(row='o', at='o.order_date')} AS p FROM orders o) "
                       "GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall()
    assert [(r[0], r[2]) for r in got] != then
    check({"measures": ["orders"], "by": ["month"], "filters": {"plan_before": ["pro"]}, "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          f"""SELECT CAST(date_trunc('month', o.order_date) AS DATE), count(*) FROM orders o
              WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {PLAN_BEFORE.format(row='o', at='o.order_date')} = 'pro'
              GROUP BY 1 ORDER BY 1""")


def test_the_end_of_a_row_is_labelled_at_the_moment_it_ends(check):
    """What ended a row: a subscription that ends is labelled by the plan in force when it ends, the plan it was replaced
    by (none when nothing follows), and just before it by its own plan (or a later one held next to it); a start is
    labelled when it starts. A music service: paid stretches ended by a downgrade or by a cancellation."""
    ends = f"(SELECT s.*, s.ended_on AS t FROM subscriptions s WHERE s.ended_on BETWEEN DATE '2026-01-01' AND DATE '{AS_OF}')"   # up to as_of
    check({"measures": ["ended_subscriptions"], "by": ["month", "plan_then", "plan_before"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF,
           "fill": False},
          f"""SELECT CAST(date_trunc('month', e.t) AS DATE) AS m, {PLAN_AT.format(row='e', at='e.t')} AS a, {PLAN_BEFORE.format(row='e', at='e.t')} AS b,
                     count(*) FROM {ends} e GROUP BY 1, 2, 3 ORDER BY 1, 2 NULLS LAST, 3 NULLS LAST""")
    # a filter reads the same moment: the subscriptions that ended into a pro plan; the starts on the pro plan when they start
    check({"measures": ["ended_subscriptions", "new_subscriptions"], "by": ["month"], "filters": {"plan_then": ["pro"]},
           "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f"""
          SELECT r.m, (SELECT count(*) FROM {ends} e WHERE date_trunc('month', e.t) = r.m AND {PLAN_AT.format(row='e', at='e.t')} = 'pro'),
                      (SELECT count(*) FROM subscriptions x WHERE date_trunc('month', x.started_on) = r.m AND x.started_on <= r.e
                       AND {PLAN_AT.format(row='x', at='x.started_on')} = 'pro')
          FROM r ORDER BY 1""")


def test_the_plan_a_change_left_and_what_ended_a_stretch_on_a_change_log(con, backend):
    """A music service's change log: a row holds until the customer's next change (`until_next`). Cancellations (a change to no plan)
    by the plan they left; the stretches that end by what came next: the change that ended them."""
    log = """(SELECT customer_id, started_on AS changed_at, plan, 'start' AS change FROM subscriptions WHERE plan <> 'legacy'
              UNION ALL SELECT customer_id, ended_on, NULL, 'cancel' FROM subscriptions s WHERE ended_on IS NOT NULL AND plan <> 'legacy'
                AND NOT EXISTS (SELECT 1 FROM subscriptions n WHERE n.customer_id = s.customer_id AND n.started_on = s.ended_on))"""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["changes"] = {"table": "changes", "from": "changed_at", "until_next": "customer_id", "entity": "customer_id"}
    raw["dimensions"] |= {"plan_left": {"fact": "changes", "expr": "plan", "before": True}, "change_then": {"fact": "changes", "expr": "change"}}
    raw["measures"] |= {"cancels": {"fact": "changes", "agg": "count", "where": "change = 'cancel'", "read": "started"},
                        "stretch_ends": {"fact": "changes", "agg": "count", "where": "plan IS NOT NULL", "read": "ended"}}
    engine = Engine(build(raw), {"changes": log}, dialect=backend.name)
    con.execute(f"CREATE OR REPLACE TEMP VIEW w2sb_changes AS SELECT * FROM {log}")
    # the balance in force when a subscription starts: the latest change by then, until the customer's next change
    nxt = "(SELECT *, lead(changed_at) OVER (PARTITION BY customer_id ORDER BY changed_at) AS t FROM w2sb_changes)"
    left = "(SELECT p.plan FROM w2sb_changes p WHERE p.customer_id = c.customer_id AND p.changed_at < c.changed_at ORDER BY p.changed_at DESC LIMIT 1)"
    _same(backend.query(engine.compile({"measures": ["cancels"], "by": ["plan_left"], "as_of": AS_OF}).sql),
          con.execute(f"SELECT {left} AS p, count(*) FROM w2sb_changes c WHERE change = 'cancel' "
                      f"AND c.changed_at <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall())
    _same(backend.query(engine.compile({"measures": ["stretch_ends"], "by": ["change_then"], "as_of": AS_OF}).sql),
          con.execute(f"""SELECT (SELECT n.change FROM w2sb_changes n WHERE n.customer_id = c.customer_id AND n.changed_at = c.t), count(*)
                          FROM {nxt} c WHERE c.plan IS NOT NULL AND c.t IS NOT NULL AND c.t <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall())


AGE = "date_diff('day', started_on, {day})"       # portable: ClickHouse subtracts no Date from a Date32
DAY_MEASURES = {"age_sum": {"fact": "subscriptions", "agg": "sum", "expr": AGE},
                "age_opening": {"fact": "subscriptions", "agg": "sum", "expr": AGE, "read": "opening"},
                "age_days": {"fact": "subscriptions", "agg": "sum", "expr": AGE, "read": "each_day"},
                "age_average": {"fact": "subscriptions", "agg": "sum", "expr": AGE, "read": "average"},
                "old_days": {"fact": "subscriptions", "agg": "count", "expr": f"CASE WHEN {AGE} >= 30 THEN 1 END", "read": "each_day"}}


def test_the_day_read_inside_a_value(check, con, backend):
    """{day} is the day a state is read on (HR's tenure, a bank's principal outstanding that day): the average age of the
    subscriptions held at the end of each month (20 March, as_of, in March); the sum of their ages at the opening (the
    end of the day before); added up over each day a row holds (`days`), and over the days on average (`average`); a
    count of the days on which a subscription was at least 30 days old. Not a running total: the value changes daily."""
    held = "started_on <= r.e AND (ended_on IS NULL OR ended_on > r.e)"
    check({"measures": ["subscription_age"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f" SELECT r.m, (SELECT avg(r.e - started_on) FROM subscriptions WHERE {held}) FROM r ORDER BY 1")
    engine = _engine(backend, measures=DAY_MEASURES)
    q = {"measures": list(DAY_MEASURES), "by": ["month", "plan"], "period": ["2026-01-10", "2026-03-31"], "as_of": AS_OF}
    a, b = "greatest(x.started_on, r.s0)", "least(coalesce(x.ended_on - 1, r.e), r.e)"     # the days of the month a row holds on
    n = f"(date_diff('day', {a}, {b}) + 1)"
    ages = f"{n} * ({a} - x.started_on) + {n} * ({n} - 1) / 2"             # the sum of its ages on those days
    old = f"greatest(0, date_diff('day', greatest({a}, x.started_on + 30), {b}) + 1)"
    want = con.execute(months("2026-01-10", "2026-03-31") + f""", p AS (SELECT DISTINCT plan FROM subscriptions)
        SELECT r.m, p.plan,
               (SELECT sum(r.e - started_on) FROM subscriptions x WHERE x.plan = p.plan AND {held}),
               (SELECT sum(r.s0 - 1 - started_on) FROM subscriptions x WHERE x.plan = p.plan AND started_on <= r.s0 - 1
                AND (ended_on IS NULL OR ended_on > r.s0 - 1)),
               (SELECT sum({ages}) FROM subscriptions x WHERE x.plan = p.plan AND {b} >= {a}),
               (SELECT sum({ages}) FROM subscriptions x WHERE x.plan = p.plan AND {b} >= {a}) / (date_diff('day', r.s0, r.e) + 1),
               (SELECT coalesce(sum({old}), 0) FROM subscriptions x WHERE x.plan = p.plan AND {b} >= {a})
        FROM r CROSS JOIN p ORDER BY 1, 2""").fetchall()
    _same(backend.query(engine.compile(q).sql), want)


def test_the_day_read_is_refused_where_there_is_no_such_day():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for v, why in [({"fact": "orders", "agg": "sum", "expr": "{day} - order_date"}, r"expr reads \{day\}.*not an ordinary fact"),
                   ({"fact": "subscriptions", "agg": "count", "expr": "{day}", "read": "touching"}, r"expr reads \{day\}.*not read: touching"),
                   ({"fact": "subscriptions", "agg": "sum", "expr": "{day} - started_on", "read": "started"}, r"not read: started"),
                   ({"fact": "subscriptions", "agg": "count", "where": "{day} > started_on"}, r"where: unknown dimension day")]:
        with pytest.raises(ModelError, match=why):
            build({**raw, "measures": {**raw["measures"], "x": v}})


def test_from_written_as_sql(con, backend):
    """`from` is SQL over the fact's table, as `to` is (a music service: an account known from the later of its registration
    and the start of the log): subscriptions counted from 1 January at the earliest, so nothing is known in December and
    the January openings hold the December subscriptions only from 1 January on."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["subscriptions"]["from"] = "greatest(started_on, DATE '2026-01-01')"
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["subscribers", "subscribers_at_start", "new_subscriptions"], "by": ["month"], "period": ["2025-12-01", "2026-03-31"], "as_of": AS_OF}
    f = "greatest(started_on, DATE '2026-01-01')"
    want = con.execute(months("2025-12-01", "2026-03-31") + f"""
        SELECT r.m, CASE WHEN r.e >= DATE '2026-01-01' THEN (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {f} <= r.e
                                                             AND (ended_on IS NULL OR ended_on > r.e)) END,
               CASE WHEN r.s0 - 1 >= DATE '2026-01-01' THEN (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {f} <= r.s0 - 1
                                                                 AND (ended_on IS NULL OR ended_on > r.s0 - 1)) END,
               (SELECT count(*) FROM subscriptions WHERE date_trunc('month', {f}) = r.m AND {f} <= r.e)
        FROM r ORDER BY 1""").fetchall()
    _same(backend.query(engine.compile(q).sql), want)
    raw["facts"]["subscriptions"]["from"] = "greatest(started_on, customers.signup_date)"
    with pytest.raises(ModelError, match=r"fact subscriptions: from: reads customers\.…"):
        build(raw)


def test_check_counts_the_rows_with_no_row_in_force_per_value(con):
    """Rates of EUR only from 1 February: the orders in EUR before it, and every order in GBP, have none in force, counted
    per currency (a retailer: PKR, KGS and TMM without a rate); the measures that read the rate are named. The rows of `from`
    written as SQL are read as the engine reads them."""
    tables = {"fx_rates": "(SELECT * FROM fx_rates WHERE currency <> 'EUR' OR day >= DATE '2026-02-01')"}
    report = Engine.from_file(MODEL, tables, con=con).check()
    con.execute(f"CREATE OR REPLACE TEMP VIEW w2sb_rates AS SELECT * FROM {tables['fx_rates']}")
    assert report.ok and report.notes == (rates_note(con, tables={"fx_rates": "w2sb_rates"}),), report
    assert "EUR" in report.notes[0] and "GBP" in report.notes[0]
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["rates"]["from"] = "day + 1"           # each rate known a day later
    report = Engine(build(raw), con=con).check()
    con.execute("CREATE OR REPLACE TEMP VIEW w2sb_rates AS SELECT currency, day + 1 AS day FROM fx_rates")
    assert report.ok and report.notes == (rates_note(con, tables={"fx_rates": "w2sb_rates"}),), report


def test_rows_that_never_end_have_no_end_to_label(con, backend):
    """A fact of intervals with `from` alone: its rows never end, so an `end` by a dimension of a state has no rows, and
    a numeric dimension (the wallet's balance) stacks with the starts on every database; the starts by the balance held
    when each subscription starts."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    del raw["facts"]["subscriptions"]["to"]
    raw["dimensions"]["balance_then"] = {"fact": "wallet", "expr": "balance"}
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["ended_subscriptions", "new_subscriptions"], "by": ["balance_then"], "as_of": AS_OF, "fill": False}
    # the balance in force when a subscription starts: the latest change by then, until the customer's next change
    nxt = "(SELECT *, lead(changed_at) OVER (PARTITION BY customer_id ORDER BY changed_at) AS t FROM wallet)"
    held = f"(SELECT w.balance FROM {nxt} w WHERE w.customer_id = x.customer_id AND w.changed_at <= x.started_on AND (w.t IS NULL OR w.t > x.started_on) " \
           "ORDER BY w.changed_at DESC, w.balance DESC LIMIT 1)"
    want = con.execute(f"SELECT {held} AS b, 0, count(*) FROM subscriptions x WHERE x.started_on <= DATE '{AS_OF}' GROUP BY 1 "
                       "ORDER BY 1 NULLS LAST").fetchall()
    _same(backend.query(engine.compile(q).sql), want)
