"""A state by a key of a second time axis (`by: [account_week]` with a measure of a fact of intervals): each customer's
subscriptions read on that customer's own days of each step since the sign-up, as a state by a step of life reads the
days of each step of life. The shop's sign-ups run from 22 November 2025, the subscriptions from 15 December 2025 (the
data start), one customer in eight signs up after the first order, and many subscribe before signing up: steps below 0,
steps whose eve is before the data start, steps not lived by as_of. Every answer is compared with SQL written by hand
on the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, QueryError, build

AS_OF = "2026-04-30"
LO = "(SELECT min(started_on) FROM subscriptions)"     # the first day of the subscriptions' data
S = "CAST(c.signup_at AS DATE)"                         # the day the customer's axis starts on
# a subscription holds at the end of day d / touches days a..b / the days of a..b it holds (`to` is not included)
HELD = "x.started_on <= {d} AND (x.ended_on IS NULL OR x.ended_on > {d})"
TOUCHES = "x.started_on <= {b} AND (x.ended_on IS NULL OR x.ended_on - 1 >= {a})"
OVERLAP = "greatest(0, date_diff('day', greatest(x.started_on, {a}), least(coalesce(x.ended_on - 1, {b}), {b})) + 1)"


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def steps(n: int, period: tuple[str, str] | None = None) -> str:
    """Each customer's steps of n days since the sign-up (k: whole steps, floored) that the customer has lived by as_of,
    as days a..b read: cut to `period` and to the data start (a piece of the step, as the calendar's pieces are cut)."""
    first = f"greatest({LO}, DATE '{period[0]}')" if period else LO
    last = f"DATE '{min(period[1], AS_OF)}'" if period else f"DATE '{AS_OF}'"
    a, b = f"{S} + {n} * CAST(k.k AS INTEGER)", f"{S} + {n} * CAST(k.k AS INTEGER) + {n - 1}"
    return f"""(SELECT * FROM (SELECT c.customer_id, CAST(k.k AS INTEGER) AS k, greatest({a}, {first}) AS a, least({b}, {last}) AS b
                              FROM customers c, range(-200, 200) k(k) WHERE {b} <= DATE '{AS_OF}') s WHERE a <= b)"""


def _plain(sql: str) -> str:
    return sql.replace("x.", "")


HELD_B, EVE, TOUCH = _plain(HELD.format(d="b")), f"(a > {LO} AND {_plain(HELD.format(d='a - 1'))})", _plain(TOUCHES.format(a="a", b="b"))
READ = {"subscribers": (HELD_B, f"count(DISTINCT customer_id) FILTER (WHERE {HELD_B})"),        # each measure: when a row is read, its value
        "subscribers_at_start": (EVE, f"count(DISTINCT customer_id) FILTER (WHERE {EVE})"),
        "subscribed": (TOUCH, f"count(DISTINCT customer_id) FILTER (WHERE {TOUCH})"),
        "subscription_days": (TOUCH, f"coalesce(sum({_plain(OVERLAP.format(a='a', b='b'))}), 0)"),
        "mrr": (HELD_B, f"coalesce(sum(mrr) FILTER (WHERE {HELD_B}), 0)")}
MEASURES = list(READ)


def by_step(n: int, period: tuple[str, str] | None = None, measures: list[str] = MEASURES, keys: str = "k", where: str = "TRUE") -> str:
    """The measures by each step read (and `keys`): subscribers at the end of the step, at its start (the end of the day
    before, known from the data start on), on any of its days, the days held, the MRR at its end; the rows: the steps
    with a subscription read by one of them."""
    read = " OR ".join(dict.fromkeys(READ[m][0] for m in measures))
    return f"""WITH t AS (SELECT s.*, x.plan, x.mrr, x.started_on, x.ended_on FROM {steps(n, period)} s JOIN subscriptions x USING (customer_id))
               SELECT {keys}, {', '.join(READ[m][1] for m in measures)} FROM t WHERE ({read}) AND {where} GROUP BY {keys} ORDER BY {keys}"""




def test_the_data_has_steps_before_the_sign_up_the_data_start_and_as_of(con):
    """Subscriptions before the sign-up (negative steps), weeks whose eve is before the data start, and weeks a customer
    has not lived by as_of while others have: each tells a wrong reading from the right one."""
    before, early, late = con.execute(
        f"SELECT count(*) FILTER (WHERE x.started_on < {S}), count(*) FILTER (WHERE {S} - 7 < {LO}), "
        f"(SELECT count(*) FROM customers c WHERE date_diff('day', {S}, DATE '{AS_OF}') % 7 <> 6) "
        "FROM subscriptions x JOIN customers c USING (customer_id)").fetchone()
    assert before > 100 and early > 20 and late > 300


def test_a_state_by_weeks_since_the_sign_up(check):
    """Week k of a customer is days 7k..7k+6 since the sign-up's day (floored: week -1 is days -7..-1): the subscribers at
    the end of its last day, at the end of the day before its first (only from the data start on: before it nothing is
    known), on any of its days, the days held, the MRR at its end. A week the customer has not lived by as_of is not
    counted for that customer, while others are counted in it."""
    got = check({"measures": MEASURES, "by": ["account_week"], "as_of": AS_OF, "fill": False}, by_step(7), notes=1)
    assert got[0][0] < -10 and got[-1][0] > 15


def test_a_state_by_days_since_the_sign_up_in_a_period(check):
    """By day since the sign-up, in February and March: each customer's days in the period only, read on that day."""
    check({"measures": MEASURES, "by": ["account_day"], "as_of": AS_OF, "period": ["2026-02-01", "2026-03-31"], "fill": False},
          by_step(1, ("2026-02-01", "2026-03-31")), notes=1)


def test_a_week_cut_by_period_reads_its_days_in_period(check):
    """A week that runs over the end (or the start) of `period` reads its days in `period`, as a month cut by `period`
    does (DAX reads a closing balance on the last date of the dates kept): the subscribers at the end of 15 March for a
    week of 12-18 March; the eve of a week cut at the start is the day before `period`."""
    check({"measures": MEASURES, "by": ["account_week"], "as_of": AS_OF, "period": ["2026-02-04", "2026-03-15"], "fill": False},
          by_step(7, ("2026-02-04", "2026-03-15")), notes=1)


def test_a_state_by_the_axis_and_a_dimension_with_a_filter_on_the_axis(check):
    """By week and plan, weeks -2 to 3 (a filter on the key itself keeps whole steps), and by day with a filter on the
    week (a day lies in one week): the axis's filter reads the step, as `by` does."""
    check({"measures": MEASURES, "by": ["account_week", "plan"], "as_of": AS_OF, "fill": False,
           "filters": {"account_week": {"between": [-2, 3]}}}, by_step(7, keys="k, plan", where="k BETWEEN -2 AND 3"), notes=1)
    check({"measures": MEASURES, "by": ["account_day"], "as_of": AS_OF, "fill": False, "filters": {"account_week": [0, 2]}},
          by_step(1, where="floor(k / 7) IN (0, 2)"), notes=1)


def test_a_state_by_the_axis_and_a_cohort_key(check):
    """By cohort month and week since the sign-up: a day read before the customer's first order (the anchor) belongs to no
    cohort, and of the days of a week only those from the anchor on are a cohort's (as a state by a cohort key reads them)."""
    a = "greatest(a, first_order_date)"
    touch, overlap = _plain(TOUCHES.format(a=a, b="b")), _plain(OVERLAP.format(a=a, b="b"))
    check({"measures": ["subscribers", "subscribers_at_start", "subscription_days"], "by": ["cohort_month", "account_week"], "as_of": AS_OF, "fill": False},
          f"""WITH t AS (SELECT s.*, x.started_on, x.ended_on, c.first_order_date, CAST(date_trunc('month', c.first_order_date) AS DATE) AS m
                         FROM {steps(7)} s JOIN subscriptions x USING (customer_id) JOIN customers c USING (customer_id)
                         WHERE b >= c.first_order_date)
              SELECT m, k, count(DISTINCT customer_id) FILTER (WHERE {HELD_B}), count(DISTINCT customer_id) FILTER (WHERE {EVE}),
                     coalesce(sum({overlap}) FILTER (WHERE {touch}), 0)
              FROM t WHERE {HELD_B} OR {EVE} OR {touch} GROUP BY 1, 2 ORDER BY 1, 2""", notes=1)


def test_the_spine_of_a_state_by_the_axis(check):
    """`fill`: every week between the smallest and the largest found is a row (the series has no gaps), as for events;
    a filter bounded on both sides adds the weeks it keeps, 0 where no subscription is read."""
    got = check({"measures": ["subscribers", "subscription_days"], "by": ["account_week"], "as_of": AS_OF,
                 "filters": {"account_week": {"between": [-30, 30]}}},
                f"""WITH v(k, n, d) AS ({by_step(7, measures=["subscribers", "subscription_days"]).split(" ORDER BY")[0]})
                    SELECT r.k, coalesce(v.n, 0), coalesce(v.d, 0) FROM range(-30, 31) r(k) LEFT JOIN v ON v.k = r.k ORDER BY 1""", notes=1)
    assert got[0] == (-30, 0, 0) and len(got) == 61


def test_an_entity_without_the_axis_date_is_in_the_empty_row(con, backend):
    """A subscription of a customer the customers' table does not have (no sign-up): in the empty row of the key, read
    as without the key, on as_of (the end of `period`), as an order of such a customer is in the empty row by its date."""
    con.execute("CREATE TABLE IF NOT EXISTS l_ax_subscriptions AS SELECT * FROM subscriptions "
                "UNION ALL SELECT 9001, 9999, 'pro', 30, DATE '2026-01-10', NULL UNION ALL SELECT 9002, 9998, 'basic', 12, DATE '2026-01-10', DATE '2026-02-01'")
    tables = backend.load(["ax_subscriptions"], "l_")
    engine = Engine(build(_raw()), {"subscriptions": tables.get("ax_subscriptions", "l_ax_subscriptions")}, dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["subscribers", "mrr"], "by": ["account_week"], "as_of": AS_OF, "fill": False}).sql)
    assert got[-1] == (None, 1, 30)
    assert got[:-1] == [tuple(r) for r in con.execute(by_step(7, measures=["subscribers", "mrr"])).fetchall()]


def test_the_days_before_the_data_start_are_not_read(con, backend):
    """With the subscriptions observed from 5 January (`observed_from`: a state before it is not known, though rows start
    earlier), a step's days are read from that day on, and the eve of a step only when it is that day or later: the
    subscribers at the start of a week that begins on 3 January are not known, not those held on 2 January."""
    raw = _raw()
    raw["facts"]["subscriptions"]["observed_from"] = "2026-01-05"
    engine = Engine(build(raw), dialect=backend.name)
    for by, n in (("account_week", 7), ("account_day", 1)):
        got = backend.query(engine.compile({"measures": MEASURES, "by": [by], "as_of": AS_OF, "fill": False}).sql)
        want = con.execute(by_step(n).replace(LO, "DATE '2026-01-05'")).fetchall()
        assert got == [tuple(r) for r in want] and len(got) > 20


@pytest.mark.parametrize(("req", "match"), [
    ({"measures": ["subscribers"], "by": ["account_hour"]}, "not of each hour"),
    ({"measures": ["subscribers"], "by": ["account_week", "account_day"]}, "two keys of axes"),
    ({"measures": ["subscribers"], "by": ["account_week", "month"]}, "calendar key"),
    ({"measures": ["subscribers"], "by": ["account_week", "life_week"]}, "step of life"),
    ({"measures": ["subscribers@D7"], "by": ["account_week"]}, "step of life or a life window"),
    ({"measures": ["subscribers@shift(-1, month)"], "by": ["account_week"]}, "with a shift"),
    ({"measures": ["subscription_days@last(7, day)"], "by": ["account_week"]}, "window over dates"),
    ({"measures": ["subscribers"], "filters": {"account_week": [0]}}, "only when broken down by that key"),
    ({"measures": ["subscribers"], "by": ["account_week"], "filters": {"account_day": [0]}}, "several values of account_day"),
    ({"measures": ["subscribers"], "by": ["account_day"], "filters": {"account_hour": [0]}}, "several values of account_hour"),
])
def test_what_a_state_by_the_axis_refuses(engine, req, match):
    with pytest.raises(QueryError, match=match):
        engine.compile({**req, "as_of": AS_OF})


def test_a_filter_on_another_axis_is_refused():
    raw = _raw()
    raw["entity"]["axes"]["buyer"] = {"since": "first_order_date", "units": ["day", "week"]}
    with pytest.raises(QueryError, match="lie on another axis"):
        Engine(build(raw)).compile({"measures": ["subscribers"], "by": ["account_week"], "filters": {"buyer_week": [0]}, "as_of": AS_OF})


def test_under_all_of_the_axis_key_a_state_is_read_as_without_it(check):
    """`subscribers@total(account_week)` next to the state by the week: the subscribers on as_of in every row (DAX's
    ALL removes the column it is not broken down by)."""
    check({"measures": ["subscribers", "subscribers@total(account_week)"], "by": ["account_week"], "as_of": AS_OF, "fill": False},
          f"""SELECT t.*, (SELECT count(DISTINCT customer_id) FROM subscriptions x WHERE {HELD.format(d=f"DATE '{AS_OF}'")})
              FROM ({by_step(7, measures=["subscribers"])}) t ORDER BY 1""", notes=2)
