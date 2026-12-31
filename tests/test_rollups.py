"""Rollups: pre-aggregated tables filled by `rollup_sql` and read where they give the numbers of the rows. Every answer
read from a rollup is compared with a query written by hand against the raw tables, and the SQL shows what was read."""
from __future__ import annotations

import copy
import datetime as dt
import re

import pytest
import yaml
from conftest import MODEL, NOTE_CODES, known, rates_note, said

from maratus import Engine, ModelError, QueryError, build, compile_query, rollup_sql
from maratus.__main__ import main
from maratus.dialect import dialect as get_dialect

M = "CAST(date_trunc('month', {}) AS DATE)"
BUILT = "2026-06-30"            # after the last row of the shop: every rollup is fresh for a request as of an earlier day
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["measures"].update({
    "largest_order": {"fact": "orders", "agg": "max", "expr": "amount"},
    "refunds": {"fact": "orders", "agg": "sum", "expr": "amount", "where": "status = 'refunded'"},
    "avg_amount": {"fact": "orders", "agg": "avg", "expr": "amount"},
    "avg_tip": {"fact": "orders", "agg": "avg", "expr": "tip"},                       # no tips in January: empty there
    "avg_refund": {"fact": "orders", "agg": "avg", "expr": "amount", "where": "status = 'refunded'"},
})
RAW["rollups"] = {
    "orders_by_day": {"measures": ["revenue", "orders", "tips", "refunds", "largest_order", "avg_amount", "avg_tip", "avg_refund"],
                      "dimensions": ["channel", "country", "status"]},
    "orders_by_month": {"measures": ["revenue", "orders", "largest_order", "avg_amount", "avg_tip"], "dimensions": ["channel"], "grain": "month"},
    "orders_cohorts": {"measures": ["revenue", "orders"], "dimensions": ["acq_channel", "country"], "cohort": True},
    "customers_cohorts": {"measures": ["new_customers"], "dimensions": ["acq_channel", "country"], "cohort": True},
    "spend_by_day": {"measures": ["spend"], "dimensions": ["channel", "acq_channel"]},
    "carts_by_day": {"measures": ["carts"], "dimensions": ["channel", "product"]},
    "orders_by_plan": {"measures": ["revenue", "orders"], "dimensions": ["plan_then"], "grain": "month", "table": "plan_rollup"},
    "usd_by_day": {"measures": ["revenue_usd"], "dimensions": ["country"]},       # a value read through a dimension (a rate)
}
ROLLED = build(RAW)
EVERY = {name: BUILT for name in ROLLED.rollups}
STALE = "2026-03-19"            # every rollup built again as of this day too, as ro_<name>: a request about a later day adds the rows after it
OLD = {name: STALE for name in ROLLED.rollups}
# the facts as they were on that day, for the rollups built then: no row of a later day yet
BEFORE = {f.table: f"(SELECT * FROM {f.table} WHERE CAST({f.date} AS DATE) <= DATE '{STALE}')" for f in (ROLLED.facts[r.fact] for r in ROLLED.rollups.values())}


def _target(con, backend):
    return con if backend.other is None else getattr(backend.other, "client", None) or backend.other.con


def _build(backend, target, table: str, sql: str) -> None:
    ddl = Engine(ROLLED, dialect=backend.name, con=target)
    if backend.name != "clickhouse":
        for statement in ddl.dialect.replace_as("TABLE", table, sql):
            ddl._command(statement, target)
        return
    ddl._command(f"DROP TABLE IF EXISTS {table}", target)
    ddl._command(f"CREATE TABLE {table} ENGINE = MergeTree ORDER BY tuple() AS {sql}", target)


@pytest.fixture(scope="module")
def rolled(con, backend):
    """(backend, table names): every rollup of the model built in the backend by its own rollup_sql, as ru_<name>; and
    as of STALE, as ro_<name> (`_answer(..., old=True)` reads those)."""
    target = _target(con, backend)
    names = {}
    for r in ROLLED.rollups.values():
        names[r.table] = f"ru_{r.name}"
        _build(backend, target, f"ru_{r.name}", rollup_sql(ROLLED, r.name, BUILT, dialect=backend.name))
        _build(backend, target, f"ro_{r.name}", rollup_sql(ROLLED, r.name, STALE, BEFORE, dialect=backend.name))
    return backend, names


def _answer(rolled, query: dict, built: dict | None = None, model=ROLLED, old: bool = False):
    backend, names = rolled
    tables = {t: n.replace("ru_", "ro_", 1) for t, n in names.items()} if old else names
    c = compile_query(model, query, tables, backend.name, (OLD if old else EVERY) if built is None else built)
    return c, backend.query(c.sql)


def _same(got, want) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def _reads(sql: str, table: str, alias: str) -> bool:
    """The statement reads the table under the alias (Oracle writes a table's alias without AS)."""
    return re.search(rf"\b{table}(?: AS)? {alias}\b", sql) is not None


def _fact(sql: str, fact: str) -> bool:
    """The statement reads the fact's rows (FROM orders AS orders)."""
    return re.search(rf"\bFROM {fact}(?: AS)? {fact}\b", sql) is not None


def _check(rolled, con, query: dict, reference: str, reads: tuple[str, ...], rows: tuple[str, ...] = (), notes: int = 0, built: dict | None = None,
           old: bool = False):
    """The answer equals the hand-written rows; the SQL reads the rollups in `reads` and the facts in `rows`, no others."""
    c, got = _answer(rolled, query, built, old=old)
    _same(got, known(con, query.get("as_of")).execute(reference).fetchall())
    for name in ROLLED.rollups:
        assert _reads(c.sql, f"{'ro' if old else 'ru'}_{name}", "r") == (name in reads), (name, c.sql)
    for fact in ("orders", "customers", "ad_spend", "events"):
        assert _fact(c.sql, fact) == (fact in rows), (fact, c.sql)
    assert len(said(c.notes, rolled[0])) == notes and all(n.code in NOTE_CODES for n in c.notes), c.notes
    return c


def test_additive_measures_come_from_the_smallest_rollup_that_has_the_breakdown(rolled, con):
    """By month the monthly rollup is read, not the daily one; a ratio of two measures of it is computed over it. The
    rollups hold the months after as_of (built later): they are not read. As of a day inside a month the monthly rollup
    holds the rest of that month, which no answer reads: the daily one is read, up to as_of."""
    by_hand = f"SELECT {M.format('order_date')} m, sum(amount), count(*), sum(amount) / count(*), max(amount) FROM orders GROUP BY 1 ORDER BY 1"
    query = {"measures": ["revenue", "orders", "aov", "largest_order"], "by": ["month"]}
    _check(rolled, con, {**query, "as_of": "2026-03-31"}, by_hand, reads=("orders_by_month",))
    c = _check(rolled, con, {**query, "as_of": "2026-03-20"}, by_hand, reads=("orders_by_day",))
    assert str(c.rollups[0]) == ("revenue: not read from orders_by_month: its grain is month, and built as of 2026-06-30 it holds the days after "
                                 "as_of, 2026-03-20, of the month the request reads up to it")
    assert c.rollups[0].verdict == "not_fit"
    assert con.execute("SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-03-21' AND DATE '2026-03-31'").fetchone()[0] > 0
    # without a daily rollup: the whole months before it from the monthly one, the month of as_of from the rows up to that day
    c = _check(rolled, con, {**query, "as_of": "2026-03-20"}, by_hand, reads=("orders_by_month",), rows=("orders",),
               built={**EVERY, "orders_by_day": None, "orders_cohorts": None, "orders_by_plan": None})
    assert str(c.rollups[0]) == "revenue: read from orders_by_month up to 2026-02-28, and the rows of orders from 2026-03-01"


def test_two_facts_from_two_rollups_in_one_statement(rolled, con):
    """Two facts, each from its own rollup, and a ratio over them; a channel without spend (organic) has 0 next to its
    revenue, up to as_of: the months after it, which the rollups hold, are not read."""
    _check(rolled, con, {"measures": ["revenue", "spend", "roas"], "by": ["month", "channel"], "as_of": "2026-03-31"},
           f"""WITH o AS (SELECT {M.format('o.order_date')} m, c.channel ch, sum(o.amount) v FROM orders o JOIN campaigns c USING (campaign_id) GROUP BY 1, 2),
                    s AS (SELECT {M.format('a.day')} m, c.channel ch, sum(a.cost) v FROM ad_spend a JOIN campaigns c USING (campaign_id) GROUP BY 1, 2)
               SELECT coalesce(o.m, s.m) m, coalesce(o.ch, s.ch) ch, coalesce(o.v, 0), coalesce(s.v, 0), coalesce(o.v, 0) / nullif(coalesce(s.v, 0), 0)
               FROM o FULL JOIN s ON s.m = o.m AND s.ch = o.ch ORDER BY 1, 2""",
           reads=("orders_by_month", "spend_by_day"))


def test_a_distinct_count_is_read_from_the_rows_next_to_a_rollup(rolled, con):
    """Buyers cannot be added up from days: the same customer buys on many. One statement reads both."""
    _check(rolled, con, {"measures": ["buyers", "revenue", "arppu"], "by": ["country"], "as_of": "2026-03-20"},
           """SELECT cu.country, count(DISTINCT o.customer_id), sum(o.amount),
                     CASE WHEN count(DISTINCT o.customer_id) >= 20 THEN sum(o.amount) / count(DISTINCT o.customer_id) END
              FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""",
           reads=("orders_by_day",), rows=("orders",), notes=1)


def test_life_windows_from_rollups_with_the_anchor_day(rolled, con):
    """The control of the shop's model (the first week of every cohort) answered from the cohort rollups only."""
    sql = ROLLED.controls["arpu_of_the_first_week_by_cohort"].sql.replace("{customers}", "customers").replace("{orders}", "orders")
    _check(rolled, con, {"measures": ["revenue@D7", "new_customers@D7", "arpu@D7"], "by": ["cohort_month"], "as_of": "2026-03-20"},
           sql + " ORDER BY 1", reads=("orders_cohorts", "customers_cohorts"), notes=1)


def test_steps_of_life_and_an_open_window_from_a_cohort_rollup(rolled, con):
    """Day 30 and later (up to as_of) and the second week of life, per cohort week: days of life from the anchor day."""
    _check(rolled, con, {"measures": ["revenue@DAY29+", "orders@life(7, 13)"], "by": ["cohort_week"], "cohort": ["2026-01-01", "2026-02-28"],
                         "as_of": "2026-04-30", "fill": False},
           """WITH c AS (SELECT customer_id, first_order_date a FROM customers WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28')
              SELECT CAST(date_trunc('week', c.a) AS DATE) w,
                     coalesce(sum(o.amount) FILTER (WHERE o.order_date - c.a + 1 >= 30 AND o.order_date <= DATE '2026-04-30'
                                                    AND c.a <= DATE '2026-04-30' - 29), 0),
                     count(*) FILTER (WHERE o.order_date - c.a + 1 BETWEEN 8 AND 14 AND c.a <= DATE '2026-04-30' - 13)
              FROM c JOIN orders o USING (customer_id) WHERE c.a <= DATE '2026-04-30' - 13 GROUP BY 1
              HAVING count(*) FILTER (WHERE (o.order_date - c.a + 1 >= 30 AND c.a <= DATE '2026-04-30' - 29) OR o.order_date - c.a + 1 BETWEEN 8 AND 14) > 0
              ORDER BY 1""",
           reads=("orders_cohorts",))


def test_a_cohort_rollup_is_not_read_under_another_anchor(rolled, con):
    """The cohort rollups hold the default anchor's day (the first order); by sign-up (`anchor`) the cohorts and life
    windows read the rows, while revenue by month still comes from a rollup without the anchor."""
    _check(rolled, con, {"measures": ["revenue", "orders"], "by": ["cohort_month"], "anchor": "signup", "as_of": "2026-03-20", "fill": False},
           f"""SELECT {M.format('c.signup_date')}, sum(o.amount), count(*) FROM orders o JOIN customers c USING (customer_id)
               WHERE o.order_date >= c.signup_date GROUP BY 1 ORDER BY 1""",
           reads=(), rows=("orders",))
    _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "anchor": "signup", "as_of": "2026-03-31"},
           f"SELECT {M.format('order_date')}, sum(amount) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_month",))


def test_a_value_read_through_a_dimension_is_summed_up_in_the_rollup(rolled, con):
    """revenue_usd is amount * {usd_rate}, the rate of the order's currency on its day: the rollup holds the converted
    sums (the rate is read when it is built), and an order without a rate in force has no value there either."""
    _check(rolled, con, {"measures": ["revenue_usd"], "by": ["month"], "filters": {"country": ["DE"]}, "as_of": "2026-03-20"},
           f"""SELECT {M.format('o.order_date')}, sum(o.amount * r.usd_per_unit)
               FROM orders o JOIN customers c USING (customer_id) ASOF LEFT JOIN fx_rates r ON r.currency = o.currency AND o.order_date >= r.day
               WHERE c.country = 'DE' GROUP BY 1 ORDER BY 1""",
           reads=("usd_by_day",), notes=1)


def test_a_measure_with_where_makes_rows_only_where_it_has_rows(rolled, con):
    """A rollup's row holds every order of its day; refunds make a row only where a refunded order is (and carts where a
    cart is), as from the rows. Without that the other days would show an empty sum."""
    keys = "(CAST(event_time AS DATE), product_id)"
    days = con.execute(f"SELECT count(DISTINCT {keys}), count(DISTINCT {keys}) FILTER (WHERE event_type = 'cart') FROM events").fetchone()
    assert days[0] > days[1]                      # the data tells the two apart: products viewed on a day and not carted
    _check(rolled, con, {"measures": ["carts"], "by": ["day", "product"], "as_of": "2026-06-30"},
           "SELECT CAST(event_time AS DATE), product_id, count(*) FROM events WHERE event_type = 'cart' GROUP BY 1, 2 ORDER BY 1, 2",
           reads=("carts_by_day",))
    _check(rolled, con, {"measures": ["refunds"], "by": ["day", "country"], "as_of": "2026-06-30"},
           """SELECT o.order_date, cu.country, sum(o.amount) FROM orders o JOIN customers cu USING (customer_id)
              WHERE o.status = 'refunded' GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""", reads=("orders_by_day",))


def test_a_sum_of_empty_values_stays_empty(rolled, con):
    """Tips are not recorded in January: empty there, as from the rows, not 0."""
    c = _check(rolled, con, {"measures": ["tips", "orders"], "by": ["month"], "as_of": "2026-06-30"},
               f"SELECT {M.format('order_date')}, sum(tip), count(*) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_day", "orders_by_month"))
    assert _answer(rolled, {"measures": ["tips"], "by": ["month"], "as_of": "2026-06-30"})[1][0][1] is None and c


def test_a_rollup_without_a_dimension_of_a_filter_is_not_read(rolled, con):
    """The monthly rollup has no status: a filter on it reads the daily one."""
    _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "filters": {"status": ["completed"]}, "as_of": "2026-03-20"},
           f"SELECT {M.format('order_date')}, sum(amount) FROM orders WHERE status = 'completed' GROUP BY 1 ORDER BY 1", reads=("orders_by_day",))
    _check(rolled, con, {"measures": ["revenue@de"], "by": ["month"], "as_of": "2026-03-20"},          # a modifier's dimension too
           f"SELECT {M.format('o.order_date')}, coalesce(sum(o.amount) FILTER (WHERE cu.country = 'DE'), 0) FROM orders o JOIN customers cu USING (customer_id) "
           "GROUP BY 1 ORDER BY 1", reads=("orders_by_day",))


def test_a_coarser_grain_answers_only_whole_periods(rolled, con):
    """Months do not fall into weeks, and a period from 3 February is not whole months: both read the days. A period of
    whole months by quarter reads the months."""
    _check(rolled, con, {"measures": ["revenue"], "by": ["week"], "as_of": "2026-03-20"},
           "SELECT CAST(date_trunc('week', order_date) AS DATE), sum(amount) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_day",))
    _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "period": ["2026-02-03", "2026-03-31"], "as_of": "2026-04-30"},
           f"SELECT {M.format('order_date')}, sum(amount) FROM orders WHERE order_date BETWEEN '2026-02-03' AND '2026-03-31' GROUP BY 1 ORDER BY 1",
           reads=("orders_by_day",))
    _check(rolled, con, {"measures": ["revenue@paid"], "by": ["quarter"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"},
           """SELECT DATE '2026-01-01', sum(o.amount) FROM orders o JOIN campaigns c USING (campaign_id)
              WHERE c.channel = 'paid' AND o.order_date BETWEEN '2026-01-01' AND '2026-03-31'""", reads=("orders_by_month",))


def test_an_average_is_read_as_a_sum_over_a_count(rolled, con):
    """Looker's rule: a rollup holds an average's sum and the count of its values, and the average of a month is their
    sums divided, not the average of the days' averages (the data tells the two apart). Empty where no value is (tips
    in January); a measure with `where` makes rows only where it has rows."""
    by_days = con.execute(f"""SELECT {M.format('d')}, avg(a) FROM (SELECT order_date d, avg(amount) a FROM orders GROUP BY 1) GROUP BY 1 ORDER BY 1""").fetchall()
    true = con.execute(f"SELECT {M.format('order_date')}, avg(amount) FROM orders GROUP BY 1 ORDER BY 1").fetchall()
    assert all(abs(a[1] - b[1]) > 1e-6 for a, b in zip(by_days, true))
    _check(rolled, con, {"measures": ["avg_amount", "avg_tip", "avg_refund", "aov"], "by": ["month"], "as_of": "2026-06-30"},
           f"""SELECT {M.format('order_date')}, avg(amount), avg(tip), avg(amount) FILTER (WHERE status = 'refunded'), sum(amount) / count(*)
               FROM orders GROUP BY 1 ORDER BY 1""", reads=("orders_by_day", "orders_by_month"))
    _check(rolled, con, {"measures": ["avg_refund"], "by": ["channel"], "filters": {"country": ["DE", "FR"]}, "as_of": "2026-06-30"},
           """SELECT c.channel, avg(o.amount) FROM orders o JOIN campaigns c USING (campaign_id) JOIN customers cu USING (customer_id)
              WHERE o.status = 'refunded' AND cu.country IN ('DE', 'FR') GROUP BY 1 ORDER BY 1""", reads=("orders_by_day",))


def test_windows_over_dates_read_the_days_of_a_daily_rollup(rolled, con):
    """A window sums each day's rows first, then the days of each row's window: the daily rollup's days are those sums."""
    _check(rolled, con, {"measures": ["revenue@last(7, day)", "orders@to_date(month)", "largest_order@last(3, day)", "avg_amount@last(30, day)"],
                         "by": ["day"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-03-20"},
           """WITH d AS (SELECT CAST(range AS DATE) AS day FROM range(DATE '2026-02-01', DATE '2026-03-01', INTERVAL 1 DAY))
              SELECT d.day, (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date BETWEEN d.day - 6 AND d.day),
                     (SELECT count(*) FROM orders WHERE order_date BETWEEN date_trunc('month', d.day) AND d.day),
                     (SELECT max(amount) FROM orders WHERE order_date BETWEEN d.day - 2 AND d.day),
                     (SELECT avg(amount) FROM orders WHERE order_date BETWEEN d.day - 29 AND d.day)
              FROM d ORDER BY 1""", reads=("orders_by_day",))
    c = _check(rolled, con, {"measures": ["spend@last(2, month)"], "by": ["month", "channel"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-06-30"},
               """WITH s AS (SELECT CAST(date_trunc('month', a.day) AS DATE) m, c.channel ch, sum(a.cost) v FROM ad_spend a JOIN campaigns c USING (campaign_id) GROUP BY 1, 2),
                       k AS (SELECT DISTINCT q.m, s.ch FROM s JOIN (SELECT DISTINCT m FROM s WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30') q
                             ON s.m BETWEEN q.m - INTERVAL 1 MONTH AND q.m)
                  SELECT k.m, k.ch, (SELECT sum(v) FROM s WHERE s.ch = k.ch AND s.m BETWEEN k.m - INTERVAL 1 MONTH AND k.m) FROM k ORDER BY 1, 2""",
               reads=("spend_by_day",))
    assert [str(u) for u in c.rollups if u.verdict == "read"] == ["spend@last(2, month): read from spend_by_day"]


def test_a_shift_reads_the_rollup_with_its_dates_moved(rolled, con):
    """Last month's revenue in this month's row, from the monthly rollup (its months move by whole months); a shift by
    days from the daily one, and not from the monthly one."""
    _check(rolled, con, {"measures": ["revenue", "revenue@shift(-1, month)"], "by": ["month"], "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-06-30"},
           f"""WITH m AS (SELECT {M.format('order_date')} m, sum(amount) v FROM orders GROUP BY 1),
                    k AS (SELECT CAST(range AS DATE) m FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH))
               SELECT k.m, coalesce(a.v, 0), coalesce(b.v, 0) FROM k LEFT JOIN m a ON a.m = k.m LEFT JOIN m b ON CAST(b.m + INTERVAL 1 MONTH AS DATE) = k.m
               ORDER BY 1""", reads=("orders_by_month",))
    c = _check(rolled, con, {"measures": ["orders@shift(-7, day)"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-06-30"},
               f"""SELECT {M.format('CAST(order_date + 7 AS DATE)')}, count(*) FROM orders WHERE order_date + 7 BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'
                   GROUP BY 1 ORDER BY 1""", reads=("orders_by_day",))
    assert "orders@shift(-7, day): not read from orders_by_month: its grain is month, and a shift by days does not move whole months" in map(str, c.rollups)


N7 = """SELECT cu.customer_id,
                 CASE WHEN cu.first_order_date <= DATE '2026-03-20' - 6 THEN
                      (SELECT count(*) FROM orders o WHERE o.customer_id = cu.customer_id AND o.order_date - cu.first_order_date < 7) END AS n
          FROM customers cu"""                     # orders in each customer's first 7 days, as of 20 March; none for the young


def test_a_dimension_from_a_measure_is_read_from_a_rollup_built_as_of_the_request_day(rolled, con):
    """orders_d7 changes with as_of: a rollup by it answers a request as of the day it was built as of, and only that
    day; a breakdown without it reads it on any later day (with the rows after its day), and under another anchor not."""
    backend, _ = rolled
    raw = copy.deepcopy(RAW)
    raw["rollups"] = {"orders_by_d7": {"measures": ["revenue", "orders"], "dimensions": ["orders_d7", "country"], "table": "rd_orders_by_d7"}}
    model = build(raw)
    _build(backend, _target(con, backend), "rd_orders_by_d7", rollup_sql(model, "orders_by_d7", "2026-03-20", dialect=backend.name))
    built = {"orders_by_d7": "2026-03-20"}

    def answer(query: dict):
        c = compile_query(model, query, {}, backend.name, built)
        return c, backend.query(c.sql)
    query = {"measures": ["revenue", "orders"], "by": ["orders_d7"], "filters": {"country": ["DE", "US"]}, "as_of": "2026-03-20"}
    c, got = answer(query)
    _same(got, known(con, "2026-03-20").execute(f"""WITH c AS ({N7}) SELECT c.n, sum(o.amount), count(*) FROM orders o JOIN c USING (customer_id)
                                JOIN customers cu USING (customer_id) WHERE cu.country IN ('DE', 'US') GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall())
    assert _reads(c.sql, "rd_orders_by_d7", "r") and not _fact(c.sql, "orders") and [n.code for n in said(c.notes, backend)] == ["YOUNG_ENTITIES"]
    for day in ("2026-03-19", "2026-03-21"):          # its values of another day: neither before nor after (with the rows after it)
        c, _ = answer({**query, "as_of": day})
        assert not _reads(c.sql, "rd_orders_by_d7", "r")
        assert str(c.rollups[0]) == f"revenue: not read from orders_by_d7: it holds orders_d7 as of 2026-03-20, and the request is as of {day}"
    c, got = answer({"measures": ["revenue"], "by": ["country"], "as_of": "2026-04-30"})
    _same(got, known(con, "2026-04-30").execute("SELECT cu.country, sum(o.amount) FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1 "
                                                "ORDER BY 1 NULLS LAST").fetchall())
    assert str(c.rollups[0]) == "revenue: read from orders_by_d7 up to 2026-03-20, and the rows of orders from 2026-03-21"
    c, _ = answer({**query, "anchor": "signup"})
    assert str(c.rollups[0]) == "revenue: not read from orders_by_d7: its orders_d7 is counted from first_order_date, the request's anchor is signup_date"


def test_the_day_a_rollup_was_built_as_of_is_read_from_its_comment(rolled, con, monkeypatch):
    """rollup_comment_sql writes the day into the table's comment (a dbt post-hook); the engine reads the days of every
    rollup in one query of the catalog, and the column `__as_of` of a table without such a comment; a table that is not
    there is not built."""
    backend, names = rolled
    target = _target(con, backend)
    _build(backend, target, "rc_orders_by_month", rollup_sql(ROLLED, "orders_by_month", STALE, dialect=backend.name))
    tables = {**names, "orders_by_month": "rc_orders_by_month", "orders_by_day": "rc_no_such_table"}
    engine = Engine(ROLLED, tables=tables, con=target, dialect=backend.name)
    comment = engine.rollup_comment_sql("orders_by_month", "2026-03-18")      # another day than the column's: the comment is read
    # ... and the keys the rollup's SELECT reads one row per value, whose columns an engine with a connection knows the types of (kept.py)
    assert " __one_row_per=campaigns.campaign_id" in comment
    comment = comment.replace(" __one_row_per=campaigns.campaign_id", "")
    assert comment == {"clickhouse": "ALTER TABLE rc_orders_by_month MODIFY COMMENT '__as_of=2026-03-18'",
                       "mssql": "DECLARE @s sysname = SCHEMA_NAME(); IF EXISTS (SELECT 1 FROM sys.extended_properties WHERE class = 1 AND "
                                "major_id = OBJECT_ID(N'rc_orders_by_month') AND minor_id = 0 AND name = N'MS_Description') EXEC "
                                "sp_dropextendedproperty @name = N'MS_Description', @level0type = N'SCHEMA', @level0name = @s, @level1type = "
                                "N'TABLE', @level1name = N'rc_orders_by_month'; EXEC sp_addextendedproperty @name = N'MS_Description', @value = "
                                "N'__as_of=2026-03-18', @level0type = N'SCHEMA', @level0name = @s, @level1type = N'TABLE', @level1name = "
                                "N'rc_orders_by_month'"}.get(backend.name, "COMMENT ON TABLE rc_orders_by_month IS '__as_of=2026-03-18'")
    engine._command(comment, target)
    for r in ROLLED.rollups.values():
        if r.name not in ("orders_by_month", "orders_by_day", "spend_by_day"):
            engine._command(engine.rollup_comment_sql(r.name, BUILT), target)
    statements = []
    rows = Engine._rows
    monkeypatch.setattr(Engine, "_rows", lambda self, sql, con=None, quiet=False: statements.append(sql) or rows(self, sql, con, quiet))
    built = engine.built()
    assert {k: str(v) if v else v for k, v in built.items()} == {**{n: BUILT for n in ROLLED.rollups}, "orders_by_month": "2026-03-18", "orders_by_day": None}
    # one query of the catalog, then the column of the table without a comment and the table that is not there
    assert len(statements) == 3 and "__as_of" not in statements[0] and all("__as_of" in x for x in statements[1:]), statements


def _uses(c) -> list[tuple[str, str, str]]:
    return [(u.measure, u.rollup, u.verdict) for u in c.rollups]


def test_a_stale_rollup_is_read_up_to_its_day_and_the_rows_after_it_are_added(rolled, con):
    """Built as of 19 March, a rollup does not hold what a request as of 20 March reads: it is read with the fact's rows
    after 19 March added, grouped as it is (Cube's lambda pre-aggregation, Looker's union of fresh data); the answer has
    no note, as the numbers are the same, and the compiled query says it. A request whose dates end by 19 March reads
    the rollup alone; one whose dates start after it reads the rows."""
    c = _check(rolled, con, {"measures": ["revenue", "orders"], "by": ["month"], "as_of": "2026-03-20"},
               f"SELECT {M.format('order_date')}, sum(amount), count(*) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_day",), rows=("orders",),
               old=True)
    assert re.search(r"order_date >= (DATE '|CAST\('|TO_DATE\(')2026-03-20'", c.sql), c.sql   # the rows of the days after it
    # the one that holds the latest whole period is read (the fewest rows added), the smallest of those; the others in the order they are tried
    assert [str(u) for u in c.rollups[:4]] == [
        *(f"revenue: not read from {r}: built as of 2026-03-19, and the request reads up to 2026-03-20" for r in ("orders_by_month", "orders_by_plan")),
        "revenue: read from orders_by_day up to 2026-03-19, and the rows of orders from 2026-03-20",
        "revenue: not read from orders_cohorts: built as of 2026-03-19, and the request reads up to 2026-03-20"]
    c = _check(rolled, con, {"measures": ["revenue", "orders"], "by": ["quarter"], "as_of": "2026-03-20"},       # months: up to February
               "SELECT CAST(date_trunc('quarter', order_date) AS DATE), sum(amount), count(*) FROM orders GROUP BY 1 ORDER BY 1",
               reads=("orders_by_month",), rows=("orders",), built={**OLD, "orders_by_day": None, "orders_cohorts": None}, old=True)
    assert str(c.rollups[0]) == "revenue: read from orders_by_month up to 2026-02-28, and the rows of orders from 2026-03-01"
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["day"], "period": ["2026-03-20", "2026-03-31"], "as_of": "2026-03-31"},
               "SELECT order_date, sum(amount) FROM orders WHERE order_date BETWEEN '2026-03-20' AND '2026-03-31' GROUP BY 1 ORDER BY 1",
               reads=(), rows=("orders",), old=True)
    assert "revenue: not read from orders_by_day: built as of 2026-03-19, before the first day the request reads, 2026-03-20" in map(str, c.rollups)
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-03-20"},
               f"SELECT {M.format('order_date')}, sum(amount) FROM orders WHERE order_date < '2026-03-01' GROUP BY 1 ORDER BY 1",
               reads=("orders_by_month",), old=True)
    assert _uses(c) == [("revenue", "orders_by_month", "read"),
                        *(("revenue", r, "smaller_read") for r in ("orders_by_plan", "orders_by_day", "orders_cohorts"))]
    assert str(c.rollups[1]) == "revenue: not read from orders_by_plan: orders_by_month answers it too, and is smaller"
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-31"},     # one not built: the next one that fits
               f"SELECT {M.format('order_date')}, sum(amount) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_plan",),
               built={**EVERY, "orders_by_month": None})
    assert str(c.rollups[0]) == "revenue: not read from orders_by_month: not built" and _uses(c)[1] == ("revenue", "orders_by_plan", "read")
    c = _check(rolled, con, {"measures": ["spend"], "by": ["month"], "as_of": "2026-03-20"},
               f"SELECT {M.format('day')}, sum(cost) FROM ad_spend GROUP BY 1 ORDER BY 1", reads=(), rows=("ad_spend",),
               built={**EVERY, "spend_by_day": None})
    assert [str(u) for u in c.rollups] == ["spend: not read from spend_by_day: not built"]
    c, _ = _answer(rolled, {"measures": ["spend"], "by": ["month"], "as_of": "2026-03-20"}, built={"orders_by_day": BUILT})
    assert [str(u) for u in c.rollups] == ["spend: not read from spend_by_day: not among the rollups the engine may read"]
    assert compile_query(ROLLED, {"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-20"}).rollups == ()     # no rollup may be read


def test_a_rollup_built_when_later_rows_were_there_is_read_up_to_its_day(rolled, con):
    """A rollup built as of 19 March may hold the rows of later days that were there when it was built (today's, not
    complete): they are read from the fact with those after them, never twice. The tables ru_ hold every row."""
    _check(rolled, con, {"measures": ["revenue", "orders", "avg_amount"], "by": ["day"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"},
           "SELECT order_date, sum(amount), count(*), avg(amount) FROM orders WHERE order_date BETWEEN '2026-03-01' AND '2026-03-31' GROUP BY 1 ORDER BY 1",
           reads=("orders_by_day",), rows=("orders",), built=OLD)
    _check(rolled, con, {"measures": ["revenue", "orders"], "by": ["month"], "as_of": "2026-03-31"},
           f"SELECT {M.format('order_date')}, sum(amount), count(*) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_month",), rows=("orders",),
           built={**OLD, "orders_by_day": None, "orders_cohorts": None})
    backend, _ = rolled
    assert backend.query("SELECT max(day) FROM ro_orders_by_day")[0][0] == dt.date(2026, 3, 19) < backend.query("SELECT max(day) FROM ru_orders_by_day")[0][0]


def test_cohorts_and_windows_from_a_stale_rollup_and_the_rows_after_it(rolled):
    """Life windows, steps of life, a window over dates and a shift read a rollup built as of 19 March with the rows after it."""
    for query in [{"measures": ["revenue@D7", "new_customers@D7", "arpu@D7"], "by": ["cohort_month"], "as_of": "2026-04-30"},
                  {"measures": ["revenue", "orders"], "by": ["cohort_month", "life_week"], "as_of": "2026-04-30"},
                  {"measures": ["revenue@last(7, day)", "avg_amount@last(30, day)", "revenue@shift(-1, week)"], "by": ["day"],
                   "period": ["2026-03-10", "2026-03-31"], "as_of": "2026-04-30"}]:
        c, got = _answer(rolled, query, old=True)
        plain, want = _answer(rolled, query, built={})
        assert "ro_" in c.sql and any("up to 2026-03-19, and the rows of" in str(u) for u in c.rollups) and "ru_" not in plain.sql and "ro_" not in plain.sql, query
        _same(got, want)
        assert c.notes == plain.notes


def test_the_compiled_query_says_why_a_rollup_does_not_fit(rolled, con):
    """Each reason a rollup that holds the measure is not read, for the rows of the breakdown and for the totals row."""
    c = _check(rolled, con, {"measures": ["revenue", "revenue@no_whales"], "by": ["week"], "filters": {"status": ["completed"]}, "as_of": "2026-03-20",
                             "totals": True},
               """WITH o AS (SELECT *, CAST(date_trunc('week', order_date) AS DATE) AS w FROM orders WHERE status = 'completed'),
                       s AS (SELECT w, customer_id, sum(amount) AS v FROM o GROUP BY 1, 2),
                       q AS (SELECT w, quantile_cont(v, 0.99) AS t FROM s GROUP BY 1),
                       s0 AS (SELECT customer_id, sum(amount) AS v FROM o GROUP BY 1),
                       q0 AS (SELECT quantile_cont(v, 0.99) AS t FROM s0)
                  SELECT o.w, sum(amount), sum(amount) FILTER (WHERE NOT EXISTS (SELECT 1 FROM s JOIN q USING (w)
                         WHERE s.w = o.w AND s.customer_id = o.customer_id AND s.v > q.t)), FALSE FROM o GROUP BY 1
                  UNION ALL
                  SELECT NULL, sum(amount), sum(amount) FILTER (WHERE customer_id NOT IN (SELECT customer_id FROM s0, q0 WHERE s0.v > q0.t)), TRUE FROM o
                  ORDER BY 4, 1""", reads=(), rows=("orders",), notes=1)
    why = {(u.measure, u.rollup, u.rows): u.why for u in c.rollups}
    assert why[("revenue", "orders_by_month", "")] == "it has no status"
    assert why[("revenue", "orders_by_day", "")] == "it ranks the outliers of a trim, which reads the rows"
    assert why[("revenue@no_whales", "orders_by_day", "the totals row")] == "a trim or a cap reads the rows"
    # no rollup has the agency: the totals row comes from the scan of the rows (GROUPING SETS), and no rollup is said to be
    # read for it; where the totals are statements of their own (SQL Server, Oracle: Dialect.one_scan), the totals row is the monthly one's
    one_scan = get_dialect(rolled[0].name).one_scan
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["agency"], "as_of": "2026-03-20", "totals": True},
               """SELECT ag.agency, sum(o.amount), grouping(ag.agency) = 1 t FROM orders o LEFT JOIN campaigns ca USING (campaign_id)
                  LEFT JOIN agencies ag USING (agency_id) GROUP BY ROLLUP (ag.agency) ORDER BY t, 1 NULLS LAST""",
               reads=() if one_scan else ("orders_by_month",), rows=("orders",))
    assert ("GROUPING SETS" in c.sql) == one_scan and any(u.verdict == "read" for u in c.rollups) != one_scan, c.rollups
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["week"], "as_of": "2026-03-20"},
               "SELECT CAST(date_trunc('week', order_date) AS DATE), sum(amount) FROM orders GROUP BY 1 ORDER BY 1", reads=("orders_by_day",))
    assert str(c.rollups[0]) == "revenue: not read from orders_by_month: its grain, month, does not make week"
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "period": ["2026-02-03", "2026-03-31"], "as_of": "2026-04-30"},
               f"SELECT {M.format('order_date')}, sum(amount) FROM orders WHERE order_date BETWEEN '2026-02-03' AND '2026-03-31' GROUP BY 1 ORDER BY 1",
               reads=("orders_by_day",))
    assert str(c.rollups[0]) == "revenue: not read from orders_by_month: its grain is month, and period 2026-02-03 .. 2026-03-31 is not made of whole months"
    c = _check(rolled, con, {"measures": ["revenue"], "by": ["cohort_month"], "anchor": "signup", "as_of": "2026-03-20", "fill": False},
               f"""SELECT {M.format('c.signup_date')}, sum(o.amount) FROM orders o JOIN customers c USING (customer_id)
                   WHERE o.order_date >= c.signup_date GROUP BY 1 ORDER BY 1""", reads=(), rows=("orders",))
    assert [u.why for u in c.rollups] == ["it has no cohort day, and the measure reads the anchor day"] * 3 + [
        "its anchor day is first_order_date, the request's anchor is signup_date"]


def test_check_says_which_rollups_the_saved_requests_and_controls_read(con):
    """Where the model is tuned: `check` lists, for every saved request and control, the rollups that hold its measures,
    read or not and why; and a rollup none of them reads."""
    raw = copy.deepcopy(RAW)
    raw["saved"] = {"monthly": {"request": {"measures": ["revenue", "orders", "spend"], "by": ["month"], "as_of": "2026-03-20"}}}
    raw["controls"] = {k: v for k, v in raw["controls"].items() if k == "arpu_of_the_first_week_by_cohort"}
    model = build(raw)
    built = {**EVERY, "orders_by_month": "2026-03-19", "spend_by_day": None}
    report = Engine(model, con=con, rollups=built).check()
    later = "orders_by_day answers it too, and is smaller"
    stale = "orders_by_month (built as of 2026-03-19, and the request reads up to 2026-03-20)"
    ahead = "orders_by_plan (its grain is month, and built as of 2026-06-30 it holds the days after as_of, 2026-03-20, of the month the request reads up to it)"
    assert report.ok and list(report.notes) == [
        rates_note(con),
        *(f"saved monthly: {m} is read from orders_by_day; not from {stale}, {ahead}, orders_cohorts ({later})" for m in ("revenue", "orders")),
        "saved monthly: spend is read from the rows; not from spend_by_day (not built)",
        "control arpu_of_the_first_week_by_cohort: revenue@D7 is read from orders_cohorts; not from "
        + ", ".join(f"{r} (it has no cohort day, and the measure reads the anchor day)" for r in ("orders_by_month", "orders_by_plan", "orders_by_day")),
        "control arpu_of_the_first_week_by_cohort: new_customers@D7 is read from customers_cohorts",
        *(f"rollup {r}: read by none of the saved requests and controls"
          for r in ("orders_by_month", "spend_by_day", "carts_by_day", "orders_by_plan", "usd_by_day"))]
    # no rollups: nothing to say about them
    assert Engine(build({k: v for k, v in RAW.items() if k != "rollups"}), con=con).check().notes == (rates_note(con),)


def test_a_trimmed_measure_and_its_ranking_read_the_rows(rolled, con):
    """Outliers are entities: their rows are read; the count next to them comes from the rollup."""
    query = {"measures": ["orders", "revenue", "revenue@no_whales"], "by": ["month"], "as_of": "2026-03-31"}
    c, got = _answer(rolled, query)
    _, want = _answer(rolled, query, built={})
    _same(got, want)
    assert _reads(c.sql, "ru_orders_by_month", "r") and _fact(c.sql, "orders")


SAME = [
    {"measures": ["revenue", "new_customers", "arpu", "retention"], "by": ["cohort_month", "life_week"], "as_of": "2026-04-30"},
    {"measures": ["revenue", "orders"], "by": ["month", "stage_month"], "as_of": "2026-04-30"},
    {"measures": ["new_customers@D7", "arpu@D7", "cac"], "by": ["cohort_month", "acq_channel"], "as_of": "2026-03-20", "totals": True},
    {"measures": ["revenue@share(paid)", "revenue@total(channel)", "orders@ignore(country)"], "by": ["month", "channel"],
     "filters": {"country": {"not": ["DE"]}}, "as_of": "2026-04-30"},
    {"measures": ["revenue", "orders"], "by": ["day"], "period": ["2026-02-01", "2026-02-28"], "filters": {"country": {"empty": True}},
     "as_of": "2026-04-30"},
    {"measures": ["revenue", "largest_order"], "by": ["plan_then"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"},
    {"measures": ["revenue", "orders"], "by": ["month", "plan_then"], "filters": {"plan_then": ["pro"]}, "as_of": "2026-04-30"},
    {"formulas": {"ltv": "running(revenue / nullif(new_customers, 0))"}, "measures": ["ltv", "revenue@completed"], "by": ["cohort_month", "life_month"],
     "as_of": "2026-06-30"},
    {"measures": ["revenue", "orders", "spend"], "by": ["year"], "cohort": ["2026-01-01", "2026-01-31"], "as_of": "2026-04-30"},
    {"measures": ["revenue", "orders"], "by": ["channel"], "having": {"orders": {"between": [100, None]}}, "sort": "revenue", "limit": 1, "as_of": "2026-04-30"},
    {"measures": ["avg_amount", "avg_refund", "avg_tip@paid"], "by": ["week", "country"], "as_of": "2026-04-30", "totals": True},
    {"measures": ["revenue@to_date(year)", "avg_amount@last(2, week)", "refunds@last(14, day)"], "by": ["week", "status"],
     "period": ["2026-02-02", "2026-04-26"], "filters": {"country": {"not": ["US"]}}, "as_of": "2026-04-30"},
    {"measures": ["revenue@D7@last(14, day)", "new_customers@D7@last(14, day)"], "by": ["day"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30"},
    {"measures": ["revenue@shift(-1, year)", "revenue@shift(1, quarter)", "orders@shift(-1, month)@to_date(quarter)"], "by": ["month"],
     "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-06-30"},
    {"measures": ["revenue@shift(-1, month)", "spend@shift(-1, month)"], "by": ["day", "channel"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30"},
    {"measures": ["revenue@D30@shift(-1, month)", "new_customers"], "by": ["cohort_month", "acq_channel"], "as_of": "2026-06-30"},
    {"measures": ["revenue", "avg_amount", "orders"], "by": ["month", "channel"], "as_of": "2026-06-30", "min_group": False},
]


@pytest.mark.parametrize("query", SAME, ids=range(len(SAME)))
def test_the_same_rows_with_and_without_rollups(rolled, query):
    """Every request answered from rollups gives the rows of the same request read from the facts (which the other
    tests hold to hand-written SQL)."""
    c, got = _answer(rolled, query)
    plain, want = _answer(rolled, query, built={})
    assert "ru_" in c.sql and "ru_" not in plain.sql
    _same(got, want)
    told = tuple(n for n in said(c.notes, rolled[0]) if not (n.code == "ORPHANS_NOT_COUNTED" and "a rollup answers it" in str(n)))     # SEMANTICS 11
    assert told == said(plain.notes, rolled[0])


def test_small_groups_merged_over_rollups(rolled):
    """The model's minimum group is counted from the rollup too, and the merged row adds up its groups."""
    model = build({**copy.deepcopy(RAW), "min_group": "orders >= 300"})
    query = {"measures": ["revenue", "orders", "buyers"], "by": ["month", "country"], "as_of": "2026-04-30"}
    c, got = _answer(rolled, query, model=model)
    _, want = _answer(rolled, query, built={}, model=model)
    assert "ru_orders_by_day" in c.sql and any(r[-1] for r in got)
    _same(got, want)


def test_the_engine_reads_the_day_a_rollup_was_built_from_the_database(con):
    """A rollup carries the day it was built as of; one whose table is not there is not built."""
    if not con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'ru_orders_by_month'").fetchone()[0]:
        con.execute(f"CREATE TABLE ru_orders_by_month AS {rollup_sql(ROLLED, 'orders_by_month', '2026-03-19')}")
        made = True
    else:
        made = False
    try:
        engine = Engine(ROLLED, tables={"orders_by_month": "ru_orders_by_month", "orders_by_day": "no_such_table"}, con=con)
        built = engine.built()
        assert str(built["orders_by_month"]) in ("2026-03-19", BUILT) and built["orders_by_day"] is None
        r = engine.run({"measures": ["revenue"], "by": ["quarter"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-03-18"})
        assert "ru_orders_by_month AS r" in r.sql and not r.notes
        assert "ru_" not in Engine(ROLLED, con=con, rollups={}).sql({"measures": ["revenue"], "by": ["month"]})
    finally:
        if made:
            con.execute("DROP TABLE ru_orders_by_month")


def test_rollup_sql_holds_the_day_it_is_built_as_of(con):
    rows = con.execute(f"SELECT DISTINCT __as_of FROM ({rollup_sql(ROLLED, 'carts_by_day', '2026-05-01')})").fetchall()
    assert [str(r[0]) for r in rows] == ["2026-05-01"]
    with pytest.raises(QueryError, match="unknown rollup 'orders_daily'; did you mean orders_by_day"):
        rollup_sql(ROLLED, "orders_daily")


def test_a_rollup_holds_no_row_after_the_day_it_is_built_as_of(con):
    """Built as of 19 March over tables that hold later rows (today's, a backfill): the rollup stops on that day, as an
    answer as of it does; its month of March is the 19 days."""
    days = con.execute(f"SELECT max(day), sum(revenue), sum(orders) FROM ({rollup_sql(ROLLED, 'orders_by_day', STALE)})").fetchone()
    month = con.execute(f"SELECT max(month), sum(revenue) FILTER (WHERE month = DATE '2026-03-01') FROM ({rollup_sql(ROLLED, 'orders_by_month', STALE)})").fetchone()
    want = con.execute(f"""SELECT max(order_date), sum(amount), count(*), sum(amount) FILTER (WHERE order_date >= DATE '2026-03-01')
                           FROM orders WHERE order_date <= DATE '{STALE}'""").fetchone()
    assert days[0] == want[0] == dt.date(2026, 3, 19) and days[1:] == pytest.approx(want[1:3])
    assert month[0] == dt.date(2026, 3, 1) and month[1] == pytest.approx(want[3])
    assert con.execute(f"SELECT count(*) FROM orders WHERE order_date > DATE '{STALE}'").fetchone()[0] > 0


def test_the_command_line_prints_the_sql_of_a_rollup(tmp_path, capsys):
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(RAW, allow_unicode=True, sort_keys=False), encoding="utf-8")
    assert main(["rollup-sql", str(path), "orders_by_month", "--as-of", "2026-03-19"]) == 0
    assert capsys.readouterr().out.strip() == rollup_sql(ROLLED, "orders_by_month", "2026-03-19", dialect=Engine(ROLLED).dialect)
    assert main(["rollup-sql", str(path), "orders_by_month", "--dialect", "clickhouse"]) == 0
    assert "SETTINGS join_use_nulls" in capsys.readouterr().out
    assert main(["rollup-sql", str(path), "nope"]) == 2
    assert main(["rollup-sql", str(path), "orders_by_month", "--as-of", "2026-03-19", "--comment", "--dialect", "postgres"]) == 0
    assert capsys.readouterr().out.strip() == "COMMENT ON TABLE orders_by_month IS '__as_of=2026-03-19'"


@pytest.mark.parametrize("rollup, error", [
    ({"measures": ["buyers"]}, "buyers is a count_distinct, whose parts do not add up again"),
    ({"measures": ["revenue", "spend"]}, "measures of orders, spend: a rollup holds the measures of one fact"),
    ({"measures": ["revenue"], "cohort": True, "grain": "month"}, "grain must be day"),
    ({"measures": ["spend"], "cohort": True}, "spend has no entity"),
    ({"measures": ["spend"], "dimensions": ["country"]}, "spend has no link to country"),
    ({"measures": ["revenue"], "dimensions": ["contry"]}, "unknown dimension contry, did you mean country?"),
    ({"measures": ["mrr"], "grain": "month"}, "subscriptions is a fact of intervals: its rollup holds what is held on each day"),
    ({"measures": ["aov"]}, "aov is not a base measure"),
    ({"measures": ["revenue"], "table": "orders"}, "table orders is a table of the model"),
    ({"measures": ["revenue"], "grain": "hour"}, "grain must be one of"),
    ({"measures": ["revenue"], "dimension": ["channel"]}, "unknown key 'dimension', did you mean dimensions?"),
    ({"measures": ["per_young_order"]}, r"per_young_order reads {orders_d7}, a measure's value that changes with as_of"),
    # through a bridge: a row of the fact would be counted once per value, and the rollup's rows add up to more than the fact
    ({"measures": ["carts"], "dimensions": ["category"]}, "category has several values per row of events"),
    ({"measures": ["revenue"], "dimensions": ["segment"]}, "segment has several values per row of orders"),
    ({"measures": ["vip_revenue"]}, r"vip_revenue reads {segment}, which has several values per row of orders"),
])
def test_a_rollup_the_engine_could_not_read_right_is_refused(rollup, error):
    raw = copy.deepcopy(RAW)
    raw["measures"]["per_young_order"] = {"fact": "orders", "agg": "sum", "expr": "amount / {orders_d7}"}   # a value through a measure's dimension
    raw["measures"]["vip_revenue"] = {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{segment} = 'vip'"}
    raw["rollups"] = {"r": rollup}
    with pytest.raises(ModelError, match=error.replace("?", r"\?")):
        build(raw)


def test_the_model_schema_takes_rollups_and_refuses_what_loading_refuses():
    from test_model_schema import _plain, _validator
    assert not list(_validator().iter_errors(_plain(RAW)))
    for change in ({"grain": "hour"}, {"cohort": "yes"}, {"measures": []}, {"dimension": ["channel"]}):
        bad = copy.deepcopy(RAW)
        bad["rollups"]["orders_by_day"].update(change)
        assert not _validator().is_valid(_plain(bad)), change
        with pytest.raises(ModelError):
            build(bad)


def test_the_docs_example_of_rollups_loads():
    text = (MODEL.parents[2] / "docs" / "rollups.md").read_text(encoding="utf-8")
    block = text.split("```yaml\nrollups:\n", 1)[1].split("```", 1)[0]
    example = yaml.safe_load("rollups:\n" + block)["rollups"]
    model = build({**copy.deepcopy(RAW), "rollups": example})
    assert set(model.rollups) == {"orders_by_day", "orders_by_month", "orders_cohorts", "new_by_day"}


def test_an_or_over_several_dimensions_is_read_from_a_rollup_that_has_them(rolled, con):
    """A request's `or` is applied to the rollup's rows when the rollup has every dimension it reads: the
    daily one for the status, the cohorts' one for the acquisition channel (the daily one lacks it)."""
    where = {"or": [{"country": "DE", "status": "refunded"}, {"channel": "paid"}]}
    cond = "((cu.country = 'DE' AND o.status = 'refunded') OR ca.channel = 'paid')"
    _check(rolled, con, {"measures": ["revenue", "orders"], "by": ["month"], "as_of": "2026-03-20", "filters": {"and": [where]}},
           f"""SELECT {M.format('o.order_date')} m, sum(o.amount), count(*) FROM orders o LEFT JOIN customers cu USING (customer_id)
               LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id WHERE {cond} GROUP BY 1 ORDER BY 1""",
           reads=("orders_by_day",))
    _check(rolled, con, {"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-20", "filters": {"or": [{"country": "DE"}, {"acq_channel": "paid"}]}},
           f"""SELECT {M.format('o.order_date')} m, sum(o.amount) FROM orders o LEFT JOIN customers cu USING (customer_id)
               LEFT JOIN campaigns aq ON aq.campaign_id = cu.acq_campaign_id WHERE cu.country = 'DE' OR aq.channel = 'paid' GROUP BY 1 ORDER BY 1""",
           reads=("orders_cohorts",))
