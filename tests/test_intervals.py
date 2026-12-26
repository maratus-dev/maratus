"""Facts of intervals: a row holds from `from` until its end. Every answer is compared with SQL written by hand on the raw
tables: the subscriptions (dates), the support tickets (times of day) and the wallet (a balance until the next change)."""
from __future__ import annotations

import datetime as dt
import itertools

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL
from hypothesis import given, settings
from hypothesis import strategies as st
from reference import Evaluator, with_roles

from maratus import NOTE_CODES, Engine, ModelError, QueryError, build
from maratus.model import load

AS_OF = "2026-03-20"

# the reading days of each month of a period: s and e, cut to the period, to as_of and (s) to the start of the data
MONTHS = """WITH m AS (SELECT CAST(x AS DATE) AS m FROM range(DATE '{lo}', DATE '{hi}' + INTERVAL 1 DAY, INTERVAL 1 MONTH) t(x)),
                 c AS (SELECT CAST(date_trunc('month', m) AS DATE) AS m FROM m GROUP BY 1),
                 r AS (SELECT m, greatest(m, DATE '{lo}') AS s0, least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{hi}', DATE '{as_of}') AS e FROM c)"""
# a wallet's balance holds until the customer's next change
WALLET = "(SELECT *, lead(changed_at) OVER (PARTITION BY customer_id ORDER BY changed_at) AS next_at FROM wallet)"


def months(lo: str, hi: str, as_of: str = AS_OF) -> str:
    return MONTHS.format(lo=lo, hi=hi, as_of=as_of)


def test_a_state_is_read_at_the_end_of_the_last_day_of_each_month(check):
    """Not summed over the days: the subscribers of March are those on 20 March (as_of). A subscription ending on 1 March
    (`to`, not included) is not there on 1 March; a ticket closed at 15:00 on the last day is not open at its end, and of
    two changes of a wallet on one day the later holds. Before the data starts (subscriptions from 15 December) and after
    as_of nothing is known: empty, not 0."""
    lo = "(SELECT min(started_on) FROM subscriptions)"
    tlo, wlo = "(SELECT min(CAST(opened_at AS DATE)) FROM tickets)", "(SELECT min(CAST(changed_at AS DATE)) FROM wallet)"
    known = f"r.m <= DATE '{AS_OF}' AND r.e >= {{}}"
    holds = "started_on <= r.e AND (ended_on IS NULL OR ended_on > r.e)"
    check({"measures": ["subscribers", "mrr", "open_tickets", "balance"], "by": ["month"], "period": ["2025-11-01", "2026-04-30"], "as_of": AS_OF},
          months("2025-11-01", "2026-04-30") + f"""
          SELECT r.m,
                 CASE WHEN {known.format(lo)} THEN (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {holds}) END,
                 CASE WHEN {known.format(lo)} THEN (SELECT coalesce(sum(mrr), 0) FROM subscriptions WHERE {holds}) END,
                 CASE WHEN {known.format(tlo)} THEN (SELECT count(*) FROM tickets WHERE opened_at < r.e + 1
                                                     AND (closed_at IS NULL OR closed_at >= r.e + 1)) END,
                 CASE WHEN {known.format(wlo)} THEN (SELECT coalesce(sum(balance), 0) FROM {WALLET} w WHERE changed_at < r.e + 1
                                                     AND (next_at IS NULL OR next_at >= r.e + 1)) END
          FROM r ORDER BY 1""", notes=1)


def test_first_day_any_day_average_and_days_of_each_month(check):
    """By month inside a period from 10 January: January reads 10-31 January. The opening: subscribed at the end of the day
    before (as DAX's OPENINGBALANCEMONTH, so a subscription starting on the 10th is not in January's opening); any day: at
    some moment; the average: subscriptions on each day over the days; days: every day touched (a ticket closed at midnight
    does not touch that day, one closed when it opened touches none); an end on the day of `to`, the first day it no
    longer holds at the end of. The starts and the ends of March are those of 1-20 March, its days up to as_of."""
    touched_to = "CASE WHEN closed_at IS NULL THEN NULL WHEN closed_at <= opened_at THEN CAST(opened_at AS DATE) - 1 " \
                 "WHEN CAST(CAST(closed_at AS DATE) AS TIMESTAMP) = closed_at THEN CAST(closed_at AS DATE) - 1 ELSE CAST(closed_at AS DATE) END"
    overlap = "greatest(0, date_diff('day', greatest(a, r.s0), least(coalesce(b, r.e), r.e)) + 1)"
    subs = "(SELECT *, started_on AS a, ended_on - 1 AS b FROM subscriptions)"
    tickets = f"(SELECT *, CAST(opened_at AS DATE) AS a, {touched_to} AS b FROM tickets)"
    check({"measures": ["subscribers_at_start", "subscribed", "avg_subscriptions", "subscription_days", "earned", "ticket_days",
                        "new_subscriptions", "ended_subscriptions"],
           "by": ["month"], "period": ["2026-01-10", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-10", "2026-03-31") + f"""
          SELECT r.m,
                 (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE started_on < r.s0 AND (ended_on IS NULL OR ended_on >= r.s0)),
                 (SELECT count(DISTINCT customer_id) FROM {subs} x WHERE {overlap} > 0),
                 (SELECT coalesce(sum({overlap}), 0) FROM {subs} x) / (date_diff('day', r.s0, r.e) + 1),
                 (SELECT coalesce(sum({overlap}), 0) FROM {subs} x),
                 (SELECT coalesce(sum(mrr * 12 / 365.0 * {overlap}), 0) FROM {subs} x),
                 (SELECT coalesce(sum({overlap}), 0) FROM {tickets} x),
                 (SELECT count(*) FROM subscriptions WHERE started_on BETWEEN r.s0 AND r.e),
                 (SELECT count(*) FROM subscriptions WHERE ended_on IS NOT NULL AND greatest(ended_on, started_on) BETWEEN r.s0 AND r.e)
          FROM r ORDER BY 1""")


def test_a_key_in_force_has_a_row_without_any_event_of_its_own(check):
    """The legacy plan started in December 2025 and never ends: no start or end in 2026, yet it is in force every month."""
    got = check({"measures": ["subscribers", "new_subscriptions"], "by": ["month", "plan"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
                months("2026-01-01", "2026-03-31") + """, p AS (SELECT DISTINCT plan FROM subscriptions)
                SELECT r.m, p.plan,
                       (SELECT count(DISTINCT customer_id) FROM subscriptions s WHERE s.plan = p.plan AND started_on <= r.e AND (ended_on IS NULL OR ended_on > r.e)),
                       (SELECT count(*) FROM subscriptions s WHERE s.plan = p.plan AND date_trunc('month', started_on) = r.m AND started_on <= r.e)
                FROM r CROSS JOIN p ORDER BY 1, 2""")
    assert [(r[2], r[3]) for r in got if r[1] == "legacy"] == [(7, 0)] * 3


def test_a_state_without_a_calendar_key_is_read_on_one_day_and_says_which(check):
    """No calendar key: the state on the end of `period`, not after as_of; the totals row is the same state."""
    holds = "started_on <= DATE '2026-02-28' AND (ended_on IS NULL OR ended_on > DATE '2026-02-28')"
    check({"measures": ["subscribers", "mrr"], "by": ["plan"], "period": ["2026-01-01", "2026-02-28"], "totals": True, "as_of": AS_OF},
          f"""SELECT plan, count(DISTINCT customer_id), sum(mrr), false FROM subscriptions WHERE {holds} GROUP BY 1
              UNION ALL SELECT NULL, count(DISTINCT customer_id), sum(mrr), true FROM subscriptions WHERE {holds} ORDER BY 4, 1""", notes=1)
    notes = Engine.from_file(MODEL).compile({"measures": ["subscribers", "mrr"], "as_of": AS_OF}).notes
    assert [n.code for n in notes] == ["STATE_DAY"] and "2026-03-20" in notes[0] and "subscribers, mrr" in notes[0]


def test_an_opening_without_period_is_empty_in_the_totals_and_without_a_key(check):
    """Without `period` the opening of the whole answer is the day before the data starts (a music service): empty, not 0, as
    the note says; each month's opening is the close of the day before it (December's, before the data, is no row)."""
    held = "started_on <= m - 1 AND (ended_on IS NULL OR ended_on > m - 1)"
    check({"measures": ["subscribers_at_start"], "by": ["month"], "totals": True, "as_of": AS_OF},
          f"""SELECT m, (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {held}), false
              FROM (SELECT CAST(x AS DATE) AS m FROM range(DATE '2026-01-01', DATE '{AS_OF}', INTERVAL 1 MONTH) t(x))
              UNION ALL SELECT NULL, NULL, true ORDER BY 3, 1""", notes=1)
    check({"measures": ["subscribers_at_start", "open_tickets_before"], "as_of": AS_OF}, "SELECT NULL, NULL", notes=1)


def test_a_state_by_day_is_empty_before_the_data_starts(check):
    """Subscriptions start on 15 December 2025: the days before are not known (empty), the first ones count."""
    check({"measures": ["subscribers", "subscription_days"], "by": ["day"], "period": ["2025-12-10", "2025-12-20"], "as_of": AS_OF},
          """SELECT CAST(d AS DATE),
                    CASE WHEN d >= DATE '2025-12-15' THEN (SELECT count(DISTINCT customer_id) FROM subscriptions
                                                           WHERE started_on <= d AND (ended_on IS NULL OR ended_on > d)) END,
                    CASE WHEN d >= DATE '2025-12-15' THEN (SELECT count(*) FROM subscriptions
                                                           WHERE started_on <= d AND (ended_on IS NULL OR ended_on > d)) END
             FROM range(DATE '2025-12-10', DATE '2025-12-21', INTERVAL 1 DAY) t(d) ORDER BY 1""")


def test_a_quarter_is_its_last_month_end_not_the_sum_of_its_months(check):
    """The trap the analysts fell into (a retailer by quarter, a bank, a music service): a state is not summed over time."""
    rows = check({"measures": ["mrr"], "by": ["quarter"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"},
                 """SELECT DATE '2026-01-01', sum(mrr) FROM subscriptions WHERE started_on <= DATE '2026-03-31' AND (ended_on IS NULL OR ended_on > DATE '2026-03-31')""")
    months = Engine.from_file(MODEL).compile({"measures": ["mrr"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"})
    c = duckdb.connect()
    c.execute(DATA)
    by_month = c.execute(months.sql).fetchall()
    assert rows[0][1] == by_month[-1][1] != sum(r[1] for r in by_month)


def test_filters_and_breakdowns_by_attributes_of_the_customer(check):
    """A state is cut by a request's filters like any measure: subscribers in DE and FR by month, by the country of the
    customer (through the entity)."""
    check({"measures": ["subscribers", "mrr"], "by": ["month", "country"], "filters": {"country": ["DE", "FR"]},
           "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + """, k AS (SELECT DISTINCT country FROM customers WHERE country IN ('DE', 'FR'))
          SELECT r.m, k.country,
                 (SELECT count(DISTINCT s.customer_id) FROM subscriptions s JOIN customers cu USING (customer_id)
                  WHERE cu.country = k.country AND started_on <= r.e AND (ended_on IS NULL OR ended_on > r.e)),
                 (SELECT coalesce(sum(mrr), 0) FROM subscriptions s JOIN customers cu USING (customer_id)
                  WHERE cu.country = k.country AND started_on <= r.e AND (ended_on IS NULL OR ended_on > r.e))
          FROM r CROSS JOIN k ORDER BY 1, 2""")


def _variant(fact: dict, **more) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["subscriptions"] = fact
    for d in ("plan_then", "plan_before", "tier_then"):     # the variants are about the fact's own rows
        del raw["dimensions"][d]
    for section, items in more.items():
        raw[section].update(items)
    return build(raw)


@pytest.mark.parametrize("fact", [
    # the same subscriptions written with their last day, an open one as 9999-01-01
    {"table": "subscriptions", "from": "started_on", "last_day": "coalesce(ended_on - 1, DATE '9999-01-01')", "open": "9999-01-01", "entity": "customer_id"},
    # ... or with an end that is a time of day: midnight is not included
    {"table": "subscriptions", "from": "started_on", "to": "CAST(ended_on AS TIMESTAMP)", "entity": "customer_id"},
])
def test_an_end_written_as_the_last_day_or_a_time_means_the_same(con, backend, fact):
    model = _variant(fact)
    plain = Engine.from_file(MODEL, dialect=backend.name)
    q = {"measures": ["subscribers", "subscribers_at_start", "subscription_days", "ended_subscriptions"], "by": ["month"], "as_of": AS_OF}
    assert backend.query(Engine(model, dialect=backend.name).compile(q).sql) == backend.query(plain.compile(q).sql)


def test_a_cap_stops_an_open_row(con, backend):
    """A trial: a subscription holds at most 30 days after the customer's first order (a cap read through the entity)."""
    model = _variant({"table": "subscriptions", "from": "started_on", "to": "ended_on", "latest_end": "{first_order} + 30", "entity": "customer_id"},
                     dimensions={"first_order": {"table": "customers", "expr": "first_order_date"}})
    q = {"measures": ["subscribers", "subscription_days", "ended_subscriptions"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    got = backend.query(Engine(model, dialect=backend.name).compile(q).sql)
    want = con.execute(months("2026-01-01", "2026-03-31") + """,
        x AS (SELECT s.*, started_on AS a, CASE WHEN ended_on IS NULL OR ended_on - 1 > c.first_order_date + 30 THEN c.first_order_date + 30
                                               ELSE ended_on - 1 END AS b
              FROM subscriptions s JOIN customers c USING (customer_id))
        SELECT r.m, (SELECT count(DISTINCT customer_id) FROM x WHERE a <= r.e AND b >= r.e),
               (SELECT coalesce(sum(greatest(0, date_diff('day', greatest(a, r.s0), least(b, r.e)) + 1)), 0) FROM x),
               (SELECT count(*) FROM x WHERE date_trunc('month', greatest(a, b + 1)) = r.m AND greatest(a, b + 1) <= r.e)
        FROM r ORDER BY 1""").fetchall()
    assert got == want


@pytest.mark.parametrize("fact, error", [
    ({"table": "subscriptions", "from": "started_on", "to": "ended_on", "until_next": "customer_id"}, "one of them, not to and until_next"),
    ({"table": "subscriptions", "date": "started_on", "to": "ended_on"}, "`to` belongs to a fact of intervals"),
    ({"table": "subscriptions", "from": "started_on", "date": "started_on"}, "has `from`.*not `date`"),
    ({"table": "subscriptions", "from": "started_on", "until_next": "customer_id", "open": "9999-01-01"}, "open is a value of `to` or `last_day`"),
    ({"table": "subscriptions", "from": "started_on", "to": "ended_on", "open": "never"}, "open is a date"),
    ({"table": "subscriptions", "from": "started_on", "to": "ended_on", "latest_end": "{nope}"}, "latest_end reads {nope}"),
    ({"table": "subscriptions", "from": "started_on", "to": "ended_on", "latest_end": "{channel}"}, "no link to it"),
])
def test_a_fact_of_intervals_is_checked_at_load(fact, error):
    with pytest.raises(ModelError, match=error):
        _variant(fact)


def test_a_dimension_of_a_state_whose_cap_reads_another_state_is_refused():
    """plan_then ends a plan at a cap that reads wallet_then, the state of another fact: states that end each other."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["subscriptions"]["latest_end"] = "CASE WHEN {wallet_then} = 'high' THEN started_on + 30 END"
    with pytest.raises(ModelError, match="dimension plan_then: subscriptions's latest_end reads {wallet_then}, a dimension of a state"):
        build(raw)


@pytest.mark.parametrize("measure, error", [
    ({"fact": "orders", "agg": "count", "read": "closing"}, "read is for a measure of a fact of intervals"),
    ({"fact": "subscriptions", "agg": "count", "read": "middle"}, "read must be one of"),
    ({"fact": "subscriptions", "agg": "max", "expr": "mrr", "read": "each_day"}, "agg is sum or count"),
    ({"fact": "subscriptions", "agg": "count_distinct", "expr": "customer_id", "read": "average"}, "agg is sum or count, not count_distinct"),
])
def test_how_a_measure_reads_is_checked_at_load(measure, error):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["x"] = measure
    with pytest.raises(ModelError, match=error):
        build(raw)


@pytest.mark.parametrize("request_, error", [
    ({"measures": ["subscribers"], "by": ["month", "life_week"]}, "a calendar key .month. is not built: the days of a step may lie in two periods"),
    ({"measures": ["subscribers@D7"], "by": ["life_week"]}, "in a life window .D7. by a step of life .life_week. is not built"),
    ({"measures": ["subscribers"], "by": ["life_week", "life_day"]}, "two steps of life"),
    ({"measures": ["subscribers@shift(-1, month)"], "by": ["cohort_month", "life_week"]}, "with a shift is not built"),
    ({"measures": ["subscribers@D7@shift(-1, month)"]}, "a state in a life window .* a shift does not move them"),
    ({"measures": ["subscribed@D7@last(7, day)"]}, "a window over dates does not move them"),
    ({"measures": ["subscription_days@no_top1@last(7, day)"]}, "a trim or a cap of a state in a window over dates"),
])
def test_what_a_state_does_not_take_yet_is_refused(engine, request_, error):
    with pytest.raises(QueryError, match=error):
        engine.compile({**request_, "as_of": AS_OF})


def test_a_state_of_a_fact_without_a_link_to_a_dimension_is_empty_with_a_note(engine):
    notes = engine.compile({"measures": ["balance"], "by": ["month", "plan"], "as_of": AS_OF}).notes
    assert [n.code for n in notes] == ["NO_LINK", "NO_ROWS"] and all(n.code in NOTE_CODES for n in notes)


def test_a_shift_reads_the_state_on_the_day_it_reads(check):
    """@shift(-1, month) by month: the row's days a month back. The end of a month reads the end of the month before
    (31 January in February); March ends on as_of, 20 March, and reads 20 February; the opening reads the close of the
    day before the month before began. Before the data starts (30 November) nothing is known."""
    known = "x.m <= DATE '{as_of}' AND {day} >= DATE '2025-12-15'"
    holds = "started_on <= {day} AND (ended_on IS NULL OR ended_on > {day})"
    before = "CAST(r.s0 - INTERVAL 1 MONTH AS DATE)"            # the row's first day, a month back
    # the last day read: a month back, a month's last day to the last day of the month before
    back = "greatest(CAST(r.e - INTERVAL 1 MONTH AS DATE), CAST(r.e + 1 - INTERVAL 1 MONTH AS DATE) - 1)"
    check({"measures": ["mrr@shift(-1, month)", "subscribers_at_start@shift(-1, month)", "subscription_days@shift(-1, month)"],
           "by": ["month"], "period": ["2025-12-01", "2026-03-31"], "as_of": AS_OF},
          months("2025-12-01", "2026-03-31") + f""", x AS (SELECT r.*, {before} AS b, {before} - 1 AS o, {back} AS be FROM r)
          SELECT x.m,
                 CASE WHEN {known.format(as_of=AS_OF, day='x.be')} THEN (SELECT coalesce(sum(mrr), 0) FROM subscriptions WHERE {holds.format(day='x.be')}) END,
                 CASE WHEN {known.format(as_of=AS_OF, day='x.o')} THEN (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {holds.format(day='x.o')}) END,
                 CASE WHEN {known.format(as_of=AS_OF, day='x.be')} THEN (SELECT coalesce(sum(greatest(0, date_diff('day', greatest(started_on, x.b),
                       least(coalesce(ended_on - 1, x.be), x.be)) + 1)), 0) FROM subscriptions) END
          FROM x ORDER BY 1""")


def test_a_window_adds_up_the_days_of_a_state(check):
    """Customers with a subscription on any day of the 30 days up to each month's end (as_of in March), and the days of
    subscriptions since the start of the year: a window over a state reads it day by day."""
    overlap = "greatest(0, date_diff('day', greatest(started_on, {s}), least(coalesce(ended_on - 1, r.e), r.e)) + 1)"
    check({"measures": ["subscribed@last(30, day)", "subscription_days@to_date(year)"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"],
           "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f"""
          SELECT r.m,
                 (SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {overlap.format(s='r.e - 29')} > 0),
                 (SELECT coalesce(sum({overlap.format(s="CAST(date_trunc('year', r.e) AS DATE)")}), 0) FROM subscriptions)
          FROM r ORDER BY 1""")


@pytest.mark.parametrize("ref", ["subscribers@last(7, day)", "avg_subscriptions@to_date(month)", "earned@last(7, day)@shift(-1, month)",
                                 "mrr@last(1, month)"])
def test_a_window_on_a_state_that_is_not_read_on_days_is_refused(engine, ref):
    with pytest.raises(QueryError, match="a window adds up a state's days"):
        engine.compile({"measures": [ref], "by": ["month"], "as_of": AS_OF})


# the customer's plan in force at a moment: of the subscriptions that hold then, the one started latest (the greater plan
# on a tie); a legacy subscription, open since December, is in force again when a later one ends
PLAN_AT = """(SELECT plan FROM subscriptions s WHERE s.customer_id = {row}.customer_id AND s.started_on <= {at}
              AND (s.ended_on IS NULL OR s.ended_on > {at}) ORDER BY s.started_on DESC, s.plan DESC LIMIT 1)"""


def test_a_state_as_a_dimension_of_another_fact_is_the_row_in_force_at_its_time(check):
    """Orders by the plan the customer was on that day: an order on the day a subscription ends is not on it, an order
    of a customer without a subscription then has no plan, and a legacy customer whose later plan ended is on legacy again."""
    check({"measures": ["revenue", "orders"], "by": ["plan_then"], "as_of": AS_OF},
          f"""SELECT p, sum(amount), count(*) FROM (SELECT o.amount, {PLAN_AT.format(row='o', at='o.order_date')} AS p
              FROM orders o) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_state_as_a_dimension_reads_the_time_of_day_and_the_next_row(check):
    """Carts by the wallet's balance at the moment of the cart: the change before it holds until the customer's next
    change, at a time of day (a change later that day is not yet there); a customer without a change before has none."""
    level = "CASE WHEN w.balance >= 250 THEN 'high' ELSE 'low' END"
    check({"measures": ["carts"], "by": ["month", "wallet_then"], "as_of": AS_OF},
          f"""SELECT m, b, count(*) FROM (
                SELECT CAST(date_trunc('month', e.event_time) AS DATE) AS m,
                       (SELECT {level} FROM wallet w WHERE w.customer_id = e.customer_id AND w.changed_at <= e.event_time
                        ORDER BY w.changed_at DESC LIMIT 1) AS b
                FROM events e WHERE e.event_type = 'cart')
              GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""")


def test_a_state_as_a_dimension_of_its_own_fact_and_in_a_filter(check):
    """On the subscriptions themselves the plan in force at a row's start (a legacy customer starting a basic plan is on
    basic then); as a filter it keeps the orders made on the pro plan."""
    check({"measures": ["new_subscriptions"], "by": ["plan_then"], "as_of": AS_OF},
          f"""SELECT {PLAN_AT.format(row='x', at='x.started_on')} AS p, count(*) FROM subscriptions x WHERE x.started_on <= DATE '{AS_OF}'
              GROUP BY 1 ORDER BY 1 NULLS LAST""")
    check({"measures": ["revenue"], "by": ["month"], "filters": {"plan_then": "pro"}, "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          f"""SELECT CAST(date_trunc('month', o.order_date) AS DATE), sum(amount) FROM orders o
              WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {PLAN_AT.format(row='o', at='o.order_date')} = 'pro'
              GROUP BY 1 ORDER BY 1""")


@pytest.mark.parametrize("where", ["request", "modifier", "measure"])
def test_a_condition_on_a_bridge_or_a_state_reads_the_state_on_the_day_read(con, backend, where):
    """A segment (through a bridge) or the wallet (a dimension of a state), on a state read on days: the wallet of the
    day read (its end), not of the subscription's start, on each of the customer's segments; a row is kept once per
    segment that passes. Under a request's `or`, in a modifier's `where` and a measure's alike (12 Dec 2026: the bridge's rows were
    cut before the days were read, by the wallet of the subscription's start)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    cond = "{segment} = 'b2b' OR {wallet_then} = 'high'"
    raw["modifiers"]["b2b_or_high"] = {"where": cond}
    for m in ("subscribers", "mrr", "subscription_days"):
        raw["measures"][f"{m}_b2b_or_high"] = {**raw["measures"][m], "where": cond}
    names = ["subscribers", "mrr", "subscription_days"]
    q = {"by": ["segment"], "period": ["2026-02-01", AS_OF], "as_of": AS_OF}
    match where:
        case "request":
            q |= {"measures": names, "filters": {"or": [{"segment": "b2b"}, {"wallet_then": "high"}]}}
        case "modifier":
            q |= {"measures": [f"{m}@b2b_or_high" for m in names]}
        case "measure":
            q |= {"measures": [f"{m}_b2b_or_high" for m in names]}
    got = backend.query(Engine(build(raw), dialect=backend.name).compile(q).sql)
    want = con.execute(f"""
        WITH held AS (SELECT s.subscription_id, s.customer_id, s.mrr, CAST(t.d AS DATE) AS d,
                             (SELECT CASE WHEN w.balance >= 250 THEN 'high' ELSE 'low' END FROM wallet w
                              WHERE w.customer_id = s.customer_id AND w.changed_at < CAST(t.d AS DATE) + 1 ORDER BY w.changed_at DESC LIMIT 1) AS wallet
                      FROM subscriptions s JOIN range(DATE '2026-02-01', DATE '{AS_OF}' + INTERVAL 1 DAY, INTERVAL 1 DAY) t(d)
                        ON s.started_on <= CAST(t.d AS DATE) AND (s.ended_on IS NULL OR s.ended_on > CAST(t.d AS DATE))),
             x AS (SELECT DISTINCT h.subscription_id, h.customer_id, h.mrr, h.d, cs.segment
                   FROM held h LEFT JOIN customer_segments cs ON cs.customer_id = h.customer_id WHERE cs.segment = 'b2b' OR h.wallet = 'high')
        SELECT segment, count(DISTINCT customer_id) FILTER (WHERE d = DATE '{AS_OF}'), sum(mrr) FILTER (WHERE d = DATE '{AS_OF}'), count(*)
        FROM x GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert got == want


@pytest.mark.parametrize("dimension, error", [
    ({"fact": "orders", "expr": "status"}, "fact must be a fact of intervals"),
    ({"fact": "subscriptions", "expr": "{country}"}, "reads columns of subscriptions only"),
    ({"fact": "subscriptions", "expr": "plan", "description": "x", "join": "campaigns"}, "unknown key 'join'"),
    ({"fact": "subscriptions", "expr": "channel", "table": "campaigns"}, "subscriptions does not reach campaigns"),
    ({"fact": "subscriptions", "expr": "plan", "table": "nowhere"}, "unknown table nowhere"),
])
def test_a_dimension_of_a_state_is_checked_at_load(dimension, error):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["then"] = dimension
    with pytest.raises(ModelError, match=error):
        build(raw)


@pytest.mark.parametrize("request_, note", [
    ({"by": ["month"], "period": ["2026-01-01", "2026-04-30"]}, True),      # April starts after as_of
    ({"by": ["month"], "period": ["2026-01-01", "2026-03-31"]}, False),     # March is read on as_of: no row after it
    ({"by": ["week"], "period": ["2026-03-01", "2026-03-22"]}, False),      # the week of 16 March holds as_of
    ({"by": ["week"], "period": ["2026-03-01", "2026-03-23"]}, True),       # the week of 23 March starts after it
    ({"by": ["country"], "period": ["2026-04-01", "2026-04-30"]}, True),    # the whole period is after as_of
])
def test_rows_after_as_of_are_empty_for_windows_and_states_and_a_note_says_so(engine, request_, note):
    """Nothing is known after as_of: a window or a state there is empty, not 0, and the answer says so; a plain measure
    has no rows there, and is empty in every row when the whole period is after as_of, with a note of its own."""
    q = {"measures": ["revenue", "revenue@last(30, day)", "subscribers"], "as_of": AS_OF, **request_}
    notes = [n for n in engine.compile(q).notes if n.code == "AFTER_AS_OF"]
    assert bool(notes) == note
    if note:
        assert any(str(n).startswith("revenue@last(30, day), subscribers: empty in the rows after as_of, 2026-03-20") for n in notes)
        whole = [n for n in notes if str(n).startswith("revenue: empty, the days asked for start after as_of, 2026-03-20")]
        assert bool(whole) == (request_["period"][0] > AS_OF)


def test_the_opening_plus_the_flows_is_the_close(check):
    """Tickets by day, with times of day: the opening is the close of the day before (as DAX's OPENINGBALANCEMONTH); a
    ticket ends on the first day at whose end it is no longer open, the day of closed_at (one closed at midnight ends
    that day, one closed when it opened ends the day it opened), so open at the start + opened - closed = open at the end."""
    q = {"measures": ["open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets"], "by": ["day"],
         "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF}
    at_end = "opened_at < CAST(d AS DATE) + 1 AND (closed_at IS NULL OR closed_at >= CAST(d AS DATE) + 1)"
    got = check(q, f"""SELECT CAST(d AS DATE),
                         (SELECT count(*) FROM tickets WHERE opened_at < CAST(d AS DATE) AND (closed_at IS NULL OR closed_at >= CAST(d AS DATE))),
                         (SELECT count(*) FROM tickets WHERE CAST(opened_at AS DATE) = CAST(d AS DATE)),
                         (SELECT count(*) FROM tickets WHERE closed_at IS NOT NULL AND greatest(CAST(closed_at AS DATE), CAST(opened_at AS DATE)) = CAST(d AS DATE)),
                         (SELECT count(*) FROM tickets WHERE {at_end})
                  FROM range(DATE '2026-02-01', DATE '2026-03-01', INTERVAL 1 DAY) t(d) ORDER BY 1""")
    assert all(r[1] + r[2] - r[3] == r[4] for r in got) and all(a[4] == b[1] for a, b in itertools.pairwise(got))
    assert sum(r[3] for r in got) > 0


def test_the_starts_and_the_ends_are_those_of_the_rows_days_up_to_as_of(check):
    """As of 20 March, March's row reads 1-20 March: its opening, its close on 20 March, and the tickets opened and closed
    on those days only, not those of 21-31 March (the data holds them: a request as of a past day), so the flows add up.
    The parallel column reads the whole of February, as a parallel period of a state does; April is after as_of: empty.
    (Found by an independent check: April as of 10 April gave 44 + 27 - 28 = 47.)"""
    q = {"measures": ["open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets", "tickets_closed@parallel(-1, month)"],
         "by": ["month"], "period": ["2026-02-01", "2026-04-30"], "as_of": AS_OF}
    closed = "closed_at IS NOT NULL AND greatest(CAST(closed_at AS DATE), CAST(opened_at AS DATE))"
    known = f"r.m <= DATE '{AS_OF}'"
    got = check(q, months("2026-02-01", "2026-04-30") + f"""
          SELECT r.m,
                 CASE WHEN {known} THEN (SELECT count(*) FROM tickets WHERE opened_at < r.s0 AND (closed_at IS NULL OR closed_at >= r.s0)) END,
                 CASE WHEN {known} THEN (SELECT count(*) FROM tickets WHERE CAST(opened_at AS DATE) BETWEEN r.s0 AND r.e) END,
                 CASE WHEN {known} THEN (SELECT count(*) FROM tickets WHERE {closed} BETWEEN r.s0 AND r.e) END,
                 CASE WHEN {known} THEN (SELECT count(*) FROM tickets WHERE opened_at < r.e + 1 AND (closed_at IS NULL OR closed_at >= r.e + 1)) END,
                 CASE WHEN {known} THEN (SELECT count(*) FROM tickets WHERE {closed} BETWEEN CAST(r.m - INTERVAL 1 MONTH AS DATE) AND r.m - 1) END
          FROM r ORDER BY 1""", notes=2)
    assert all(r[1] + r[2] - r[3] == r[4] for r in got if r[1] is not None)
    con = duckdb.connect()
    con.execute(DATA)
    late = con.execute(f"SELECT count(*) FROM tickets WHERE CAST(opened_at AS DATE) BETWEEN DATE '{AS_OF}' + 1 AND DATE '2026-03-31'").fetchone()
    assert late and late[0] > 0         # the data holds starts after as_of in March's period: the cut is seen


def test_the_starts_and_the_ends_up_to_as_of_without_period(check):
    """Without `period` the row's days are the data start to as_of: the tickets opened and closed up to it."""
    as_of = "2026-03-05"
    check({"measures": ["tickets_opened", "tickets_closed", "open_tickets"], "as_of": as_of},
          f"""SELECT (SELECT count(*) FROM tickets WHERE CAST(opened_at AS DATE) <= DATE '{as_of}'),
                     (SELECT count(*) FROM tickets WHERE closed_at IS NOT NULL AND greatest(CAST(closed_at AS DATE), CAST(opened_at AS DATE)) <= DATE '{as_of}'),
                     (SELECT count(*) FROM tickets WHERE opened_at < DATE '{as_of}' + 1 AND (closed_at IS NULL OR closed_at >= DATE '{as_of}' + 1))""",
          notes=1)


@settings(max_examples=25, deadline=None)
@given(day=st.dates(dt.date(2026, 1, 3), dt.date(2026, 4, 20)), grain=st.sampled_from(["day", "week", "month", "quarter"]))
def test_the_opening_plus_the_flows_is_the_close_as_of_any_day(engine, con, day, grain):
    """first + start - end = last in every answer row of a count, for any as_of inside the period (SEMANTICS section 10),
    of the tickets (times of day) and of the subscriptions (dates)."""
    define = {"held_first": {"of": "subscribers_at_start", "agg": "count"}, "held_last": {"of": "subscribers", "agg": "count"}}
    for first, start, end, last in (("open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets"),
                                    ("held_first", "new_subscriptions", "ended_subscriptions", "held_last")):
        q = {"measures": [first, start, end, last], "by": [grain], "period": ["2026-01-01", "2026-04-30"], "as_of": day.isoformat(), "define": define}
        rows = [r for r in engine.run(q, con).rows if r[4] is not None]     # a row after as_of reads no day
        assert rows and all(None not in r[2:] for r in rows)
        assert all((r[1] or 0) + r[2] - r[3] == r[4] for r in rows), (q, rows)   # an opening before the data start: empty


# the tickets of a cohort over the days s0..e of a row r, by hand: the opening (held at the end of the eve, by customers
# already in the cohort then), the tickets opened from the first order on, those that arrive (opened before the first
# order and still open when its day comes), the tickets closed and the close; t: a ticket with its customer's anchor
COHORT_TICKETS = """(SELECT x.*, CAST(x.opened_at AS DATE) AS od, greatest(CAST(x.closed_at AS DATE), CAST(x.opened_at AS DATE)) AS cd,
                            cu.first_order_date AS born FROM tickets x JOIN customers cu USING (customer_id))"""
COHORT_FLOWS = """(SELECT count(*) FROM t WHERE {c} AND opened_at < r.s0 AND (closed_at IS NULL OR closed_at >= r.s0) AND born < r.s0),
                  (SELECT count(*) FROM t WHERE {c} AND od BETWEEN r.s0 AND r.e AND od >= born),
                  (SELECT count(*) FROM t WHERE {c} AND born BETWEEN r.s0 AND r.e AND opened_at < born AND (closed_at IS NULL OR closed_at >= born)),
                  (SELECT count(*) FROM t WHERE {c} AND closed_at IS NOT NULL AND cd BETWEEN r.s0 AND r.e AND cd >= born),
                  (SELECT count(*) FROM t WHERE {c} AND opened_at < r.e + 1 AND (closed_at IS NULL OR closed_at >= r.e + 1) AND born <= r.e)"""
FLOWS = ["open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets"]
MARCH = "born BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'"


def test_the_flows_of_a_cohort_add_up_in_the_month_of_its_anchor(check, con):
    """The rule of 16 Dec 2026 (the accounting convention: an opening is the previous period's close). The
    March cohort in March: no customer of it is in a cohort on 28 February, so the opening is 0; 9 tickets are opened
    from the first order on, and 15 opened before it are still open when its day comes: they arrive in the cohort that
    day, starts. 0 + (9 + 15) - 11 = 13. Without the arrivals the 15 were in the close and among the ends, in no start."""
    one = "SELECT DATE '2026-03-01' AS s0, DATE '2026-03-31' AS e"
    by_hand = con.execute(f"WITH t AS {COHORT_TICKETS}, r AS ({one}) SELECT {COHORT_FLOWS.format(c=MARCH)} FROM r").fetchone()
    assert by_hand == (0, 9, 15, 11, 13)
    request_ = {"cohort": ["2026-03-01", "2026-03-31"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-09"}
    check({"measures": FLOWS, **request_}, "SELECT 0, 9 + 15, 11, 13", notes=["STATE_DAY", "STATE_DAY", "ARRIVALS"])
    # by month around it: February has nothing of the cohort, April opens with March's close and has arrivals of its own: none
    got = check({"measures": FLOWS, "by": ["month"], "cohort": ["2026-03-01", "2026-03-31"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-05-09"},
                f"""WITH t AS {COHORT_TICKETS}, r AS (SELECT CAST(m AS DATE) AS s0, CAST(m + INTERVAL 1 MONTH AS DATE) - 1 AS e
                                                    FROM range(DATE '2026-02-01', DATE '2026-05-01', INTERVAL 1 MONTH) x(m)),
                         f(m, a, b, c, d, e) AS (SELECT r.s0, {COHORT_FLOWS.format(c=MARCH)} FROM r)
                    SELECT m, a, b + c, d, e FROM f ORDER BY 1""", notes=["ARRIVALS"])
    assert [r[1:] for r in got] == [(0, 0, 0, 0), (0, 24, 11, 13), (13, 12, 11, 14)]


def test_the_flows_of_a_cohort_add_up_by_day_and_by_cohort(check, con):
    """Day by day: a customer whose first order is on the row's day is not in a cohort on the eve, so its tickets open
    then are not in that day's opening (they were, by the rule of the row's first day); they arrive that day. Each
    day adds up, each day's close is the next day's opening, and the days' starts add up to the month's. By cohort
    month over March, each cohort adds up too; as of 20 March an arrival after it is not counted yet."""
    days = "SELECT CAST(d AS DATE) AS s0, CAST(d AS DATE) AS e FROM range(DATE '2026-03-01', DATE '2026-04-01', INTERVAL 1 DAY) x(d)"
    got = check({"measures": FLOWS, "by": ["day"], "cohort": ["2026-03-01", "2026-03-31"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-09"},
                f"""WITH t AS {COHORT_TICKETS}, r AS ({days}), f(m, a, b, c, d, e) AS (SELECT r.s0, {COHORT_FLOWS.format(c=MARCH)} FROM r)
                    SELECT m, a, b + c, d, e FROM f ORDER BY 1""", notes=["ARRIVALS"])
    assert all(r[1] + r[2] - r[3] == r[4] for r in got) and all(a[4] == b[1] for a, b in itertools.pairwise(got))
    assert sum(r[2] for r in got) == 24 and got[0][1] == 0 and got[-1][4] == 13
    # the old rule's opening of a day counted the tickets held on the eve by customers whose first order is that day: the data has them
    held = con.execute(f"""WITH t AS {COHORT_TICKETS} SELECT count(*) FROM t WHERE {MARCH} AND opened_at < born
                           AND (closed_at IS NULL OR closed_at >= born)""").fetchone()
    assert held == (15,)
    for as_of in ("2026-05-09", "2026-03-20"):
        last = f"least(DATE '2026-03-31', DATE '{as_of}')"
        got = check({"measures": FLOWS, "by": ["cohort_month"], "period": ["2026-03-01", "2026-03-31"], "as_of": as_of},
                    f"""WITH t AS {COHORT_TICKETS}, r AS (SELECT DATE '2026-03-01' AS s0, {last} AS e),
                             k AS (SELECT DISTINCT CAST(date_trunc('month', born) AS DATE) AS k FROM t WHERE born <= {last}),
                             f(m, a, b, c, d, e) AS (SELECT k.k, {COHORT_FLOWS.format(c="date_trunc('month', born) = k.k")} FROM r, k)
                        SELECT m, a, b + c, d, e FROM f ORDER BY 1""", notes=["STATE_DAY", "STATE_DAY", "ARRIVALS"])
        assert all(r[1] + r[2] - r[3] == r[4] for r in got) and len(got) == 3
    assert got[-1][2] < 24           # as of 20 March: the arrivals of 21-31 March are not known yet


def test_the_arrivals_of_a_cohort_pass_a_condition_as_their_rows_do(check, con):
    """A modifier's condition (`where`) holds an arrival as it holds its row (SEMANTICS section 10: the row with its own
    values and labels). The March cohort's customers with two orders or more in their first 7 days: of the 15 tickets that
    arrive, 12 are theirs, so 9 + 12 starts, not 9 (the arrivals dropped: the reference did so under a condition until
    21 Dec 2026, a differential request of a feature table found it) nor 9 + 15 (the condition ignored)."""
    repeat = """customer_id IN (SELECT o.customer_id FROM orders o JOIN customers cu USING (customer_id)
                                WHERE o.order_date BETWEEN cu.first_order_date AND cu.first_order_date + 6 GROUP BY 1 HAVING count(*) >= 2)"""
    one = "SELECT DATE '2026-03-01' AS s0, DATE '2026-03-31' AS e"
    flows = COHORT_FLOWS.format(c=f"{MARCH} AND {repeat}")
    assert con.execute(f"WITH t AS {COHORT_TICKETS}, r AS ({one}) SELECT {flows} FROM r").fetchone() == (0, 9, 12, 11, 10)
    req = {"measures": [f"{m}@repeat_d7" for m in FLOWS], "cohort": ["2026-03-01", "2026-03-31"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-09"}
    check(req, f"WITH t AS {COHORT_TICKETS}, r AS ({one}), f(a, b, c, d, e) AS (SELECT {flows} FROM r) SELECT a, b + c, d, e FROM f",
          notes=["YOUNG_ENTITIES", "STATE_DAY", "STATE_DAY", "ARRIVALS"])
    assert Evaluator(with_roles(load(MODEL)), con).answer(req) == [(0, 21, 11, 10)]


@settings(max_examples=25, deadline=None)
@given(day=st.dates(dt.date(2026, 1, 3), dt.date(2026, 5, 9)), grain=st.sampled_from(["day", "week", "month", "quarter"]),
       cohort=st.sampled_from([None, ["2026-01-01", "2026-01-31"], ["2026-02-10", "2026-03-05"], ["2026-03-01", "2026-03-31"], ["2026-01-01", "2026-04-30"]]))
def test_the_opening_plus_the_flows_is_the_close_of_a_cohort_as_of_any_day(engine, con, day, grain, cohort):
    """first + start - end = last in every answer row of a count for a cohort too, the period of its anchor included:
    with `cohort`, by a cohort key, as of any day, of the tickets (times of day) and of the subscriptions (dates)."""
    define = {"held_first": {"of": "subscribers_at_start", "agg": "count"}, "held_last": {"of": "subscribers", "agg": "count"}}
    for first, start, end, last in (("open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets"),
                                    ("held_first", "new_subscriptions", "ended_subscriptions", "held_last")):
        q = {"measures": [first, start, end, last], "by": [grain, *([] if cohort else ["cohort_month"])], "period": ["2026-01-01", "2026-04-30"],
             "as_of": day.isoformat(), "define": define, **({"cohort": cohort} if cohort else {})}
        rows = [r for r in engine.run(q, con).rows if r[-1] is not None]     # a row after as_of reads no day
        assert rows or (cohort and cohort[0] > day.isoformat()), q           # ... and a cohort that starts after it has none
        assert all((r[-4] or 0) + (r[-3] or 0) - (r[-2] or 0) == r[-1] for r in rows), (q, rows)   # an opening before the data start: empty


def test_a_shift_moves_the_days_and_keeps_the_cohort_of_each_row(check, con):
    """As DATEADD and PARALLELPERIOD in DAX, a shift moves the date filter and keeps the others: the cohort of the row
    stays (review of 20 Dec 2026). The March cohort shifted a month back reads its own tickets of the month before: in
    April's row, March's 0 + 24 - 11 = 13; in March's, February's, when no customer of it was in a cohort yet. The anchor
    moved with the date before, so April's row read February's cohort in March (14 + 31 - 25 = 13: the arrivals of
    another cohort, a close that was not March's). By cohort month over March, each cohort's row is its row over
    February, the March cohort's empty of everything; a first order after the day read is no arrival there."""
    lo = "(SELECT min(CAST(opened_at AS DATE)) FROM tickets)"            # an opening on the data's first day: empty
    flows = f"CASE WHEN r.s0 > {lo} THEN a END, b + c, d, e"
    for shift in ("@shift(-1, month)", "@parallel(-1, month)"):
        got = check({"measures": [m + shift for m in FLOWS], "by": ["month"], "cohort": ["2026-03-01", "2026-03-31"],
                     "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-05-09"},
                    f"""WITH t AS {COHORT_TICKETS}, r AS (SELECT CAST(m AS DATE) AS s0, CAST(m + INTERVAL 1 MONTH AS DATE) - 1 AS e,
                                                             CAST(m + INTERVAL 1 MONTH AS DATE) AS m FROM range(DATE '2026-01-01', DATE '2026-04-01', INTERVAL 1 MONTH) x(m)),
                             f(m, s0, a, b, c, d, e) AS (SELECT r.m, r.s0, {COHORT_FLOWS.format(c=MARCH)} FROM r)
                        SELECT m, {flows} FROM f r ORDER BY 1""", notes=["ARRIVALS"])
        assert [x[1:] for x in got[1:]] == [(0, 0, 0, 0), (0, 24, 11, 13)]
    got = check({"measures": [m + "@shift(-1, month)" for m in FLOWS], "by": ["cohort_month"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-09"},
                f"""WITH t AS {COHORT_TICKETS}, r AS (SELECT DATE '2026-02-01' AS s0, DATE '2026-02-28' AS e),
                         k AS (SELECT DISTINCT CAST(date_trunc('month', born) AS DATE) AS k FROM t WHERE born <= DATE '2026-03-31'),
                         f(m, a, b, c, d, e) AS (SELECT k.k, {COHORT_FLOWS.format(c="date_trunc('month', born) = k.k")} FROM r, k)
                    SELECT m, a, b + c, d, e FROM f ORDER BY 1""", notes=["STATE_DAY", "STATE_DAY", "ARRIVALS"])
    assert len(got) == 3 and got[-1][1:] == (0, 0, 0, 0) and all(x[1] + x[2] - x[3] == x[4] for x in got)


def test_a_shift_reads_the_same_moved_days_for_the_flows_and_the_states(check):
    """Without a cohort, a row's moved days are the same for its opening, flows and close. A month back, the week of 30
    March (30-31 March, the period's end) has no day of its own: 30 and 31 March both fall on 28 February, which the
    week before reads already; it reads none, its opening and close both the close of 28 February, no flows. Its
    opening was the close of 27 February while its close was that of 28 February: 33 + 0 - 0 = 34."""
    closed = "closed_at IS NOT NULL AND greatest(CAST(closed_at AS DATE), CAST(opened_at AS DATE))"
    got = check({"measures": [m + "@shift(-1, month)" for m in FLOWS], "by": ["week"], "period": ["2026-03-23", "2026-03-31"], "as_of": "2026-05-09"},
                f"""WITH r(w, s0, e) AS (VALUES (DATE '2026-03-23', DATE '2026-02-23', DATE '2026-02-28'), (DATE '2026-03-30', DATE '2026-03-01', DATE '2026-02-28'))
                    SELECT w, (SELECT count(*) FROM tickets WHERE opened_at < r.s0 AND (closed_at IS NULL OR closed_at >= r.s0)),
                              (SELECT count(*) FROM tickets WHERE CAST(opened_at AS DATE) BETWEEN r.s0 AND r.e),
                              (SELECT count(*) FROM tickets WHERE {closed} BETWEEN r.s0 AND r.e),
                              (SELECT count(*) FROM tickets WHERE opened_at < r.e + 1 AND (closed_at IS NULL OR closed_at >= r.e + 1)) FROM r ORDER BY 1""")
    assert all(x[1] + x[2] - x[3] == x[4] for x in got) and got[1][1:] == (got[0][4], 0, 0, got[0][4])


@settings(max_examples=25, deadline=None)
@given(day=st.dates(dt.date(2026, 1, 3), dt.date(2026, 5, 9)), grain=st.sampled_from(["day", "week", "month"]),
       shift=st.sampled_from(["@shift(-1, month)", "@parallel(-1, month)", "@shift(-7, day)", "@shift(-1, week)", "@shift(-1, quarter)"]),
       cohort=st.sampled_from([None, ["2026-02-01", "2026-03-15"], ["2026-03-01", "2026-03-31"]]))
def test_the_opening_plus_the_flows_is_the_close_under_a_shift(engine, con, day, grain, shift, cohort):
    """first + start - end = last under a shift back too, with and without a cohort (review of 20 Dec 2026: by cohort
    month a shifted row read the cohort a period earlier for its flows and its own for its states, 0 + 26 - 15 = 14 in
    March's row of the March cohort; without a cohort the week of 30 March read its opening on another day than its close)."""
    define = {"held_first": {"of": "subscribers_at_start", "agg": "count"}, "held_last": {"of": "subscribers", "agg": "count"}}
    grain = "month" if shift.startswith("@parallel") else grain           # a parallel period reads whole months
    for first, start, end, last in (("open_tickets_before", "tickets_opened", "tickets_closed", "open_tickets"),
                                    ("held_first", "new_subscriptions", "ended_subscriptions", "held_last")):
        q = {"measures": [first + shift, start + shift, end + shift, last + shift], "by": [grain, *([] if cohort else ["cohort_month"])],
             "period": ["2026-01-01", "2026-04-30"], "as_of": day.isoformat(), "define": define, **({"cohort": cohort} if cohort else {})}
        rows = [r for r in engine.run(q, con).rows if r[-1] is not None]
        assert all((r[-4] or 0) + (r[-3] or 0) - (r[-2] or 0) == r[-1] for r in rows), (q, rows)


# the plan in force at the end of a day: of the subscriptions held then, the one started latest (the greater plan on a tie)
PLAN_END = """(SELECT plan FROM subscriptions s WHERE s.customer_id = {row}.customer_id AND s.started_on <= {day}
               AND (s.ended_on IS NULL OR s.ended_on > {day}) ORDER BY s.started_on DESC, s.plan DESC LIMIT 1)"""


def test_a_state_by_a_dimension_of_a_state_reads_both_on_the_same_day(check):
    """Subscribers by the plan in force at each month's end, not at the start of each subscription: a legacy customer on a
    basic plan at the month end counts once, under basic; the opening reads both at the close of the day before."""
    check({"measures": ["subscribers", "subscribers_at_start"], "by": ["month", "plan_then"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f""",
          e AS (SELECT r.m, x.customer_id, {PLAN_END.format(row='x', day='r.e')} AS p FROM r, subscriptions x
                WHERE x.started_on <= r.e AND (x.ended_on IS NULL OR x.ended_on > r.e)),
          o AS (SELECT r.m, x.customer_id, {PLAN_END.format(row='x', day='r.s0 - 1')} AS p FROM r, subscriptions x
                WHERE x.started_on <= r.s0 - 1 AND (x.ended_on IS NULL OR x.ended_on > r.s0 - 1)),
          a AS (SELECT m, p, count(DISTINCT customer_id) AS n FROM e GROUP BY 1, 2),
          b AS (SELECT m, p, count(DISTINCT customer_id) AS n FROM o GROUP BY 1, 2)
          SELECT coalesce(a.m, b.m) AS m, coalesce(a.p, b.p) AS p, coalesce(a.n, 0), coalesce(b.n, 0)
          FROM a FULL JOIN b ON a.m = b.m AND a.p = b.p ORDER BY 1, 2""")


def test_a_state_filtered_by_a_dimension_of_a_state_reads_it_on_the_same_day(check):
    """A filter on the plan in force reads it on the day the balance is read, as the breakdown does: a wallet changed
    before the customer took the plan is still counted at the month end (found by the differential test)."""
    check({"measures": ["balance"], "by": ["month"], "filters": {"plan_then": ["pro"]}, "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          months("2026-01-01", "2026-03-31") + f"""
          SELECT r.m, sum(w.balance) FROM r JOIN {WALLET} w ON CAST(w.changed_at AS DATE) <= r.e
                 AND (w.next_at IS NULL OR CAST(w.next_at AS DATE) > r.e)
          WHERE {PLAN_END.format(row='w', day='r.e')} = 'pro' GROUP BY 1 ORDER BY 1""")


# the days of January to as_of, and the subscriptions and tickets that touch each, with the plan in force at its end
DAYS = """WITH d AS (SELECT CAST(x AS DATE) AS d FROM range(DATE '2026-01-01', DATE '{as_of}' + INTERVAL 1 DAY, INTERVAL 1 DAY) t(x)),
               n AS (SELECT CAST(date_trunc('month', d) AS DATE) AS m, count(*) AS n FROM d GROUP BY 1),
               h AS (SELECT d.d, x.customer_id, x.mrr, {plan} AS p FROM d, subscriptions x
                     WHERE x.started_on <= d.d AND (x.ended_on IS NULL OR x.ended_on > d.d)),
               k AS (SELECT d.d, t.customer_id, {ticket_plan} AS p FROM d, tickets t
                     WHERE t.opened_at < d.d + 1 AND (t.closed_at IS NULL OR (t.closed_at > d.d AND t.closed_at > t.opened_at)))
""".format(as_of=AS_OF, plan=PLAN_END.format(row="x", day="d.d"), ticket_plan=PLAN_END.format(row="t", day="d.d"))


def test_a_state_read_on_several_days_by_a_dimension_of_a_state_is_cut_where_it_changes(check):
    """Days, payroll and the average by the plan in force at the end of each day (HR: payroll by the department in force
    on each day): a subscription's days in a month are split between the plans its customer was on, a legacy customer's
    days go to basic while a basic plan overlaps. Tickets (times of day) of customers without a plan go to the empty plan."""
    check({"measures": ["subscription_days", "earned", "avg_subscriptions", "ticket_days"], "by": ["month", "plan_then"],
           "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF, "fill": False},
          DAYS + """,
          a AS (SELECT CAST(date_trunc('month', h.d) AS DATE) AS m, p, count(*) AS days, sum(mrr * 12 / 365.0) AS earned FROM h GROUP BY 1, 2),
          b AS (SELECT CAST(date_trunc('month', k.d) AS DATE) AS m, p, count(*) AS days FROM k GROUP BY 1, 2)
          SELECT coalesce(a.m, b.m) AS m, coalesce(a.p, b.p) AS p, coalesce(a.days, 0), coalesce(a.earned, 0),
                 coalesce(a.days, 0) / n.n, coalesce(b.days, 0)
          FROM a FULL JOIN b ON a.m = b.m AND a.p IS NOT DISTINCT FROM b.p JOIN n ON n.m = coalesce(a.m, b.m) ORDER BY 1, 2 NULLS LAST""")


def test_a_state_read_on_any_day_filtered_by_a_dimension_of_a_state(check):
    """Customers with a subscription on a day of the month on which they were on pro: not those whose subscription started
    on pro (found as refused before 6 Dec 2026; now read as a breakdown reads it)."""
    check({"measures": ["subscribed"], "by": ["month"], "filters": {"plan_then": ["pro"]}, "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
          DAYS + """
          SELECT n.m, count(DISTINCT h.customer_id) FROM n LEFT JOIN h ON CAST(date_trunc('month', h.d) AS DATE) = n.m AND h.p = 'pro'
          GROUP BY 1 ORDER BY 1""")


def test_a_shift_of_a_state_keeps_the_cohort(check):
    """@shift(-1, month) reads the day a month back for the same rows: the cohort of the answer row stays, as DATEADD in DAX
    moves only dates; a customer is of the cohort on the day read (a customer of the February cohort is not one yet at the
    end of January: 0 in February's row), so the shifted row of (cohort, March) is the row of (cohort, February) (review
    of 20 Dec 2026)."""
    held = "x.started_on <= {day} AND (x.ended_on IS NULL OR x.ended_on > {day})"
    back = "greatest(CAST(r.e - INTERVAL 1 MONTH AS DATE), CAST(r.e + 1 - INTERVAL 1 MONTH AS DATE) - 1)"
    rows = """SELECT r.m, CAST(date_trunc('month', cu.first_order_date) AS DATE) AS c, count(DISTINCT x.customer_id) AS n
              FROM r, subscriptions x JOIN customers cu USING (customer_id) WHERE {held} AND {day} >= cu.first_order_date GROUP BY 1, 2"""
    check({"measures": ["subscribers", "subscribers@shift(-1, month)"], "by": ["month", "cohort_month"], "period": ["2026-02-01", "2026-03-31"],
           "as_of": AS_OF, "fill": False},
          months("2026-02-01", "2026-03-31") + f""",
          a AS ({rows.format(held=held.format(day='r.e'), day='r.e')}), b AS ({rows.format(held=held.format(day=back), day=back)})
          SELECT coalesce(a.m, b.m) AS m, coalesce(a.c, b.c) AS c, coalesce(a.n, 0), coalesce(b.n, 0) FROM a FULL JOIN b ON a.m = b.m AND a.c = b.c
          ORDER BY 1, 2""")


def test_a_state_read_on_days_counts_a_cohort_s_days_from_the_anchor(check):
    """With `cohort` or by a cohort key, the days of a state are the cohort's from each customer's anchor on: a day before
    the first order belongs to no cohort, as an order dated before it. Whatever the piece of days read: the whole period
    (it counted every day of a piece that ended after the anchor: the days by month did not add up to it), a month, a day."""
    touched_to = "CASE WHEN closed_at IS NULL THEN NULL WHEN closed_at <= opened_at THEN CAST(opened_at AS DATE) - 1 " \
                 "WHEN CAST(CAST(closed_at AS DATE) AS TIMESTAMP) = closed_at THEN CAST(closed_at AS DATE) - 1 ELSE CAST(closed_at AS DATE) END"
    subs = "(SELECT x.*, started_on AS a, ended_on - 1 AS b, cu.first_order_date AS born FROM subscriptions x JOIN customers cu USING (customer_id))"
    tickets = f"(SELECT x.*, CAST(opened_at AS DATE) AS a, {touched_to} AS b, cu.first_order_date AS born FROM tickets x JOIN customers cu USING (customer_id))"
    overlap = "greatest(0, date_diff('day', greatest(a, r.s0, born), least(coalesce(b, r.e), r.e)) + 1)"
    whole = "WITH w AS (SELECT DATE '2026-01-20' AS s0, DATE '2026-03-10' AS e)"
    by_month = """WITH r AS (SELECT * FROM (VALUES (DATE '2026-01-01', DATE '2026-01-20', DATE '2026-01-31'), (DATE '2026-02-01', DATE '2026-02-01', DATE '2026-02-28'),
                                                  (DATE '2026-03-01', DATE '2026-03-01', DATE '2026-03-10')) t(m, s0, e))"""
    measures = ["subscription_days", "avg_subscriptions", "subscribed", "earned", "ticket_days"]
    values = f"""(SELECT coalesce(sum({overlap}), 0) FROM {subs} x WHERE {{cohort}}),
                 (SELECT coalesce(sum({overlap}), 0) FROM {subs} x WHERE {{cohort}}) / (date_diff('day', r.s0, r.e) + 1),
                 (SELECT count(DISTINCT customer_id) FROM {subs} x WHERE {{cohort}} AND {overlap} > 0),
                 (SELECT coalesce(sum(mrr * 12 / 365.0 * {overlap}), 0) FROM {subs} x WHERE {{cohort}}),
                 (SELECT coalesce(sum({overlap}), 0) FROM {tickets} x WHERE {{cohort}})"""
    february = "born BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'"
    check({"measures": measures, "cohort": ["2026-02-01", "2026-02-28"], "period": ["2026-01-20", "2026-03-10"], "as_of": AS_OF},
          whole + f" SELECT {values.format(cohort=february)} FROM w r")
    check({"measures": measures, "by": ["month"], "cohort": ["2026-02-01", "2026-02-28"], "period": ["2026-01-20", "2026-03-10"], "as_of": AS_OF},
          by_month + f" SELECT r.m, {values.format(cohort=february)} FROM r ORDER BY 1")
    check({"measures": measures, "by": ["cohort_month"], "period": ["2026-01-20", "2026-03-10"], "as_of": AS_OF},
          whole + f""", k AS (SELECT DISTINCT CAST(date_trunc('month', first_order_date) AS DATE) AS k FROM customers WHERE first_order_date <= DATE '2026-03-10')
          SELECT k.k, {values.format(cohort="date_trunc('month', born) = k.k")} FROM w r, k ORDER BY 1""")


def test_a_state_read_over_days_without_a_calendar_key_or_period_names_the_days(check, engine):
    """A hospital: the average number of inpatients with no period was averaged over 33,502 days, from the first admission to
    as_of, and nothing said so. Now a note names the days, as STATE_DAY names the day of `closing` and `opening`."""
    check({"measures": ["avg_subscriptions", "subscription_days"], "as_of": AS_OF},
          f"""WITH d AS (SELECT CAST(x AS DATE) AS d FROM range((SELECT min(started_on) FROM subscriptions), DATE '{AS_OF}' + INTERVAL 1 DAY,
                                                         INTERVAL 1 DAY) t(x)),
                   h AS (SELECT d.d FROM d, subscriptions x WHERE x.started_on <= d.d AND (x.ended_on IS NULL OR x.ended_on > d.d))
              SELECT (SELECT count(*) FROM h) / (SELECT count(*) FROM d), (SELECT count(*) FROM h)""", notes=1)
    notes = engine.compile({"measures": ["avg_subscriptions", "ticket_days"], "by": ["plan"], "totals": True, "as_of": AS_OF}).notes
    assert sorted(n.code for n in notes) == ["NO_LINK", "STATE_DAYS"], notes     # ticket_days is empty by plan; the totals row: the same days
    said = next(n for n in notes if n.code == "STATE_DAYS")
    assert said.startswith("avg_subscriptions: a state without a calendar key read over days, over every day from the first day of the data "
                           f"of subscriptions to {AS_OF}; give `period`"), said
    for q in ({"by": ["month"]}, {"period": ["2026-01-01", "2026-01-31"]}, {"measures": ["subscribers"]}):
        codes = [n.code for n in engine.compile({"measures": ["avg_subscriptions"], "as_of": AS_OF, **q}).notes]
        assert "STATE_DAYS" not in codes, (q, codes)
    codes = [n.code for n in engine.compile({"measures": ["avg_subscriptions"], "by": ["month"], "totals": True, "as_of": AS_OF}).notes]
    assert codes == ["STATE_DAYS"], codes        # the totals row of the months is read over every day too


def test_a_distinct_count_read_on_days_counts_each_value_once_a_day(con, backend):
    """A hospital: two overlapping orders of one drug are one agent-day (NHSN days of therapy), not two order-days. Here: the
    customer-days with a subscription (a legacy customer with a basic plan too is one customer that day) against the
    subscription-days, by month and shifted a month back, the days of the month before."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["customer_days"] = {"fact": "subscriptions", "agg": "count_distinct", "expr": "customer_id", "read": "each_day"}
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["customer_days", "subscription_days", "customer_days@shift(-1, month)"], "by": ["month"],
         "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    got = backend.query(engine.compile(q).sql)
    want = con.execute(DAYS + """,
        p AS (SELECT CAST(x AS DATE) AS d FROM range(DATE '2025-12-01', DATE '2026-02-28' + INTERVAL 1 DAY, INTERVAL 1 DAY) t(x)),
        hp AS (SELECT p.d, x.customer_id FROM p, subscriptions x WHERE x.started_on <= p.d AND (x.ended_on IS NULL OR x.ended_on > p.d)),
        b AS (SELECT CAST(date_trunc('month', d) + INTERVAL 1 MONTH AS DATE) AS m, count(DISTINCT (d, customer_id)) AS n FROM hp
              WHERE d <= DATE '2026-02-20' OR date_trunc('month', d) <> DATE '2026-02-01' GROUP BY 1)
        SELECT n.m, count(DISTINCT (h.d, h.customer_id)), count(h.d), b.n FROM n LEFT JOIN h ON CAST(date_trunc('month', h.d) AS DATE) = n.m
        LEFT JOIN b ON b.m = n.m GROUP BY n.m, b.n ORDER BY 1""").fetchall()
    assert got == want and want[0][1] < want[0][2], (got, want)


def test_observed_from_says_where_a_fact_s_data_starts(con, backend):
    """A bank: the bank's data starts on 1 January 1993, the first loan on 5 July: no loan ran in between (0), and before
    1993 nothing is known (empty). A music service: the log starts on 1 October, accounts registered earlier are in it only if
    they lasted: before it nothing is known. Here: subscriptions observed from 12 December, the first starts on the 15th."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["subscriptions"]["observed_from"] = "2025-12-12"
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["subscribers", "subscription_days", "subscribers_at_start"], "by": ["day"], "period": ["2025-12-10", "2025-12-16"], "as_of": AS_OF}
    got = backend.query(engine.compile(q).sql)
    held = "(SELECT count({}) FROM subscriptions WHERE started_on <= {d} AND (ended_on IS NULL OR ended_on > {d}))"
    want = con.execute(f"""SELECT d,
                                  CASE WHEN d >= DATE '2025-12-12' THEN {held.format('DISTINCT customer_id', d='d')} END,
                                  CASE WHEN d >= DATE '2025-12-12' THEN {held.format('*', d='d')} END,
                                  CASE WHEN d - 1 >= DATE '2025-12-12' THEN {held.format('DISTINCT customer_id', d='d - 1')} END
                           FROM (SELECT CAST(x AS DATE) AS d FROM range(DATE '2025-12-10', DATE '2025-12-17', INTERVAL 1 DAY) t(x)) ORDER BY 1""").fetchall()
    assert got == want and want[2][1:] == (0, 0, None) and want[6][1] > 0, (got, want)
    with pytest.raises(ModelError, match="`observed_from` belongs to a fact of intervals"):
        raw["facts"]["orders"]["observed_from"] = "2026-01-01"
        build(raw)


def test_a_state_read_at_a_time_of_day_is_the_rows_in_force_at_that_moment(con, backend):
    """A hospital census: the patients in a unit at the 07:00 handover, the patient-days counted at midnight (NHSN). A row
    opened at 07:00 is there at 07:00, one closed at 07:00 is not; `first` reads 07:00 of the day before. Four tickets on
    the edges are added to the shop's own: 07:00 to 07:00 the next day, 06:59 to 07:00, 07:00 to 07:01, and from 07:01."""
    # a table of its own, copied to every database as it is (a timestamp literal would be read in ClickHouse's time zone)
    con.execute("""CREATE OR REPLACE TABLE at_edges_tickets AS SELECT * FROM tickets UNION ALL
                   SELECT * FROM (VALUES (901, 1, TIMESTAMP '2026-02-10 07:00', TIMESTAMP '2026-02-11 07:00'),
                   (902, 1, TIMESTAMP '2026-02-12 06:59', TIMESTAMP '2026-02-12 07:00'), (903, 2, TIMESTAMP '2026-02-13 07:00', TIMESTAMP '2026-02-13 07:01'),
                   (904, 2, TIMESTAMP '2026-02-14 07:01', NULL))""")
    tables, edges = backend.load(["tickets"], prefix="at_edges_"), "at_edges_tickets"
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"].update({"open_at_7": {"fact": "tickets", "agg": "count", "at": "07:00"},
                            "open_at_7_before": {"fact": "tickets", "agg": "count", "read": "opening", "at": "07:00"},
                            "ticket_midnights": {"fact": "tickets", "agg": "count", "read": "each_day", "at": "00:00"}})
    engine = Engine(build(raw), tables, dialect=backend.name)
    held = "(SELECT count(*) FROM t WHERE opened_at <= {m} AND (closed_at IS NULL OR closed_at > {m}))"
    q = {"measures": ["open_at_7", "open_at_7_before", "ticket_midnights", "open_tickets"], "by": ["day"], "period": ["2026-02-09", "2026-02-16"], "as_of": AS_OF}
    got = backend.query(engine.compile(q).sql)
    want = con.execute(f"""WITH t AS (SELECT * FROM {edges}) SELECT d, {held.format(m="d + INTERVAL '7 hour'")}, {held.format(m="d - 1 + INTERVAL '7 hour'")}, {held.format(m="CAST(d AS TIMESTAMP)")},
                                  (SELECT count(*) FROM t WHERE opened_at < d + 1 AND (closed_at IS NULL OR closed_at >= d + 1))
                           FROM (SELECT CAST(x AS DATE) AS d FROM range(DATE '2026-02-09', DATE '2026-02-17', INTERVAL 1 DAY) x(x)) ORDER BY 1""").fetchall()
    assert got == want and any(r[1] != r[4] for r in want), (got, want)
    q = {"measures": ["ticket_midnights", "ticket_days"], "by": ["month"], "as_of": AS_OF}
    got = backend.query(engine.compile(q).sql)
    want = con.execute(f"""WITH t AS (SELECT * FROM {edges}) SELECT CAST(date_trunc('month', d) AS DATE), sum({held.format(m="CAST(d AS TIMESTAMP)")}), sum(
                                  (SELECT count(*) FROM t WHERE opened_at < d + 1 AND (closed_at IS NULL OR (closed_at > d AND closed_at > opened_at))))
                           FROM (SELECT CAST(x AS DATE) AS d FROM range(DATE '2026-01-01', DATE '{AS_OF}' + INTERVAL 1 DAY, INTERVAL 1 DAY) x(x))
                           GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == [(m, int(a), int(b)) for m, a, b in want] and want[0][1] < want[0][2], (got, want)
    note = engine.compile({"measures": ["open_at_7"], "as_of": AS_OF}).notes
    assert any("at 07:00 on" in n for n in note), note


@pytest.mark.parametrize("at, error", [
    (420, "unquoted, YAML reads 7:00 as a number"),        # at: 7:00 without quotes is 420 in YAML 1.1
    ("24:00", "from \"00:00\" to \"23:59\""),
    ("7:00", "\"HH:MM\""),
])
def test_a_time_of_day_is_checked_at_load(at, error):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["x"] = {"fact": "tickets", "agg": "count", "at": at}
    with pytest.raises(ModelError, match=error):
        build(raw)
    raw["measures"]["x"] = {"fact": "tickets", "agg": "count", "read": "started", "at": "07:00"}
    with pytest.raises(ModelError, match="not read: started"):
        build(raw)


def test_a_state_read_as_running_totals_reads_a_value_through_a_dimension(con, backend):
    """A sum read at the end of a day is counted as running totals; its value may read another table's column through a
    {dimension} (the customer's country), as on every other path. Hand SQL: the MRR of German customers held at the end
    of each month's last day read, next to all of it."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["mrr_de"] = {"fact": "subscriptions", "agg": "sum", "expr": "mrr * CASE WHEN {country} = 'DE' THEN 1 ELSE 0 END"}
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["mrr_de", "mrr"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    got = backend.query(engine.compile(q).sql)
    holds = "s.started_on <= r.e AND (s.ended_on IS NULL OR s.ended_on > r.e)"
    want = con.execute(months("2026-01-01", "2026-03-31") + f"""
        SELECT r.m, (SELECT sum(s.mrr * CASE WHEN c.country = 'DE' THEN 1 ELSE 0 END) FROM subscriptions s
                     LEFT JOIN customers c ON c.customer_id = s.customer_id WHERE {holds}),
                    (SELECT sum(s.mrr) FROM subscriptions s WHERE {holds})
        FROM r ORDER BY 1""").fetchall()
    assert got == want and all(0 < de < total for _, de, total in want), (got, want)


def _approx(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        assert len(g) == len(w) and all(a == (pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(b, float) else b) for a, b in zip(g, w)), (g, w)


def test_a_state_does_not_read_rows_that_end_before_the_days_it_reads(con, backend):
    """Rows that no longer hold on the first day a state reads are left out before the pieces are met (a bound on the
    end); those that hold on its eve are not. A period from the day after some subscriptions' last day: they are in the
    opening (read on the eve), and a shift a month back reads rows that ended a month before the period. Written with the
    last day, so that the eve is the last day itself."""
    fact = {"table": "subscriptions", "from": "started_on", "last_day": "coalesce(ended_on - 1, DATE '9999-01-01')", "open": "9999-01-01", "entity": "customer_id"}
    engine = Engine(_variant(fact, measures={"opening_mrr": {"fact": "subscriptions", "agg": "sum", "expr": "mrr", "read": "opening"}}), dialect=backend.name)
    lo = con.execute("SELECT min(ended_on) FROM subscriptions WHERE ended_on > DATE '2026-01-15'").fetchone()[0].isoformat()
    holds = "started_on <= {d} AND (ended_on IS NULL OR ended_on > {d})"
    back = "greatest(CAST(r.e - INTERVAL 1 MONTH AS DATE), CAST(r.e + 1 - INTERVAL 1 MONTH AS DATE) - 1)"
    overlap = "greatest(0, date_diff('day', greatest(started_on, r.s0), least(coalesce(ended_on - 1, r.e), r.e)) + 1)"
    columns = {"subscribers_at_start": f"(SELECT count(DISTINCT customer_id) FROM subscriptions WHERE {holds.format(d='r.s0 - 1')})",
               "opening_mrr": f"(SELECT coalesce(sum(mrr), 0) FROM subscriptions WHERE {holds.format(d='r.s0 - 1')})",
               "avg_subscriptions": f"(SELECT sum({overlap}) FROM subscriptions) / (date_diff('day', r.s0, r.e) + 1)",
               "mrr@shift(-1, month)": f"(SELECT coalesce(sum(mrr), 0) FROM subscriptions WHERE {holds.format(d=back)})"}
    for measures in (["subscribers_at_start", "opening_mrr", "avg_subscriptions"], ["mrr@shift(-1, month)"]):    # each with its own bound
        q = {"measures": measures, "by": ["month"], "period": [lo, "2026-03-31"], "as_of": AS_OF}
        want = con.execute(months(lo, "2026-03-31") + f" SELECT r.m, {', '.join(columns[m] for m in measures)} FROM r ORDER BY 1").fetchall()
        _approx(backend.query(engine.compile(q).sql), want)
    # the data tells: subscriptions whose last day is the eve of the period, others that ended in the month before
    assert con.execute(f"SELECT count(*) FROM subscriptions WHERE ended_on = DATE '{lo}'").fetchone()[0] > 0
    assert con.execute(f"SELECT count(*) FROM subscriptions WHERE ended_on BETWEEN DATE '{lo}' - 31 AND DATE '{lo}' - 2").fetchone()[0] > 0


def test_a_state_over_days_sums_its_rows_by_what_its_keys_and_conditions_read(con, backend):
    """`each_day` and `average` of a sum add up groups of rows with the same days held and the same values of what the keys
    and conditions read (a plan, a customer's country, a column of a `where`), and a value read through a {dimension}:
    the same numbers as each row on each day. Hand SQL: each subscription's days in each month, by plan, for DE and FR."""
    raw = {"pro_days": {"fact": "subscriptions", "agg": "count", "read": "each_day", "where": "plan = 'pro'"},
           "earned_de": {"fact": "subscriptions", "agg": "sum", "expr": "mrr * 12 / 365.0 * CASE WHEN {country} = 'DE' THEN 1 ELSE 0 END",
                         "read": "each_day"}}
    engine = Engine(_variant({"table": "subscriptions", "from": "started_on", "to": "ended_on", "entity": "customer_id"}, measures=raw),
                    dialect=backend.name)
    q = {"measures": ["earned", "pro_days", "earned_de", "avg_subscriptions@de"], "by": ["month", "plan"], "filters": {"country": ["DE", "FR"]},
         "period": ["2026-01-10", "2026-03-31"], "as_of": AS_OF}
    overlap = "greatest(0, date_diff('day', greatest(s.started_on, r.s0), least(coalesce(s.ended_on - 1, r.e), r.e)) + 1)"
    rows = "FROM subscriptions s JOIN customers c USING (customer_id) WHERE s.plan = k.plan AND c.country IN ('DE', 'FR')"
    want = con.execute(months("2026-01-10", "2026-03-31") + f""", k AS (SELECT DISTINCT plan FROM subscriptions)
        SELECT r.m, k.plan, (SELECT coalesce(sum(s.mrr * 12 / 365.0 * {overlap}), 0) {rows}),
               (SELECT coalesce(sum({overlap}), 0) {rows} AND s.plan = 'pro'),
               (SELECT coalesce(sum(s.mrr * 12 / 365.0 * CASE WHEN c.country = 'DE' THEN 1 ELSE 0 END * {overlap}), 0) {rows}),
               (SELECT coalesce(sum({overlap}), 0) {rows} AND c.country = 'DE') / (date_diff('day', r.s0, r.e) + 1)
        FROM r CROSS JOIN k ORDER BY 1, 2""").fetchall()
    got = backend.query(engine.compile(q).sql)
    _approx(got, want)
    assert all(r[3] > 0 for r in want if r[1] == "pro") and all(0 < r[4] < r[2] for r in want if r[1] != "legacy"), want
