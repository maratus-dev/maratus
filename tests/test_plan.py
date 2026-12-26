"""Plan against fact and the pace of a period: a fact dated ahead (`ahead: true`) and elapsed(...).

A model of its own (the shop's country is on its customers, which a plan by country cannot reach): orders by country
from January 2025 to March 2026, most of each month's revenue after the 20th, so the share of a month gone by its
revenue a year back differs from the share of its days; a monthly plan by country (each row dated on the first day of
its month) and a daily one, both from January to June 2026. The request is as of 15 March 2026, inside a month, with
orders after it that must not count. Every number is compared with SQL written by hand against the raw tables."""
from __future__ import annotations

import duckdb
import pytest
from conftest import NOTE_CODES

from maratus import Engine, ModelError, build
from maratus.compiler import Conflict
from maratus.dialect import DIALECTS

AS_OF = "2026-03-15"
H1 = ["2026-01-01", "2026-06-30"]

MODEL = {
    "name": "plans",
    "tables": {"countries": {"key": "country"}},
    "facts": {
        "orders": {"table": "orders", "date": "order_date", "joins": {"countries": "country"}},
        "plan_month": {"table": "plan_month", "date": "month", "joins": {"countries": "country"}, "ahead": True},
        "plan_day": {"table": "plan_day", "date": "day", "joins": {"countries": "country"}, "ahead": True},
    },
    "dimensions": {"country": {"table": "countries", "expr": "country"}},
    "measures": {
        "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
        "orders": {"fact": "orders", "agg": "count"},
        "revenue_plan": {"fact": "plan_month", "agg": "sum", "expr": "amount"},
        "daily_plan": {"fact": "plan_day", "agg": "sum", "expr": "amount"},
    },
}

DATA = """
CREATE TABLE countries AS SELECT * FROM (VALUES ('DE'), ('FR')) t(country);
CREATE TABLE orders AS
SELECT DATE '2025-01-01' + CAST(i % 455 AS INTEGER) AS order_date, CASE WHEN i % 3 = 0 THEN 'FR' ELSE 'DE' END AS country,
       10 + i % 7 + CASE WHEN day(DATE '2025-01-01' + CAST(i % 455 AS INTEGER)) > 20 THEN 30 ELSE 0 END AS amount
FROM range(0, 6000) t(i);
CREATE TABLE plan_month AS
SELECT CAST(m AS DATE) AS month, c AS country, 1000 + 100 * month(m) + CASE WHEN c = 'FR' THEN 7 ELSE 0 END AS amount
FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH) a(m), (VALUES ('DE'), ('FR')) b(c);
CREATE TABLE plan_day AS
SELECT CAST(d AS DATE) AS day, c AS country, 30 + day(d) + CASE WHEN c = 'FR' THEN 1 ELSE 0 END AS amount
FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 DAY) a(d), (VALUES ('DE'), ('FR')) b(c);
"""


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


def _engine(con: duckdb.DuckDBPyConnection | None = None) -> Engine:
    return Engine(build(MODEL), con=con)


def _same(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def _check(db, q: dict, reference: str, notes: list[str] | None = None) -> list[tuple]:
    compiled = _engine(db).compile(q)
    got = db.execute(compiled.sql).fetchall()
    _same(got, db.execute(reference).fetchall())
    if notes is not None:
        assert [n.code for n in compiled.notes] == notes, [n.code for n in compiled.notes]
    assert all(n.code in NOTE_CODES for n in compiled.notes), compiled.notes
    return got


def test_the_data_tells_the_spreads_apart(db):
    """Revenue comes late in each month, so the share of March gone by its revenue a year back (the profile) is far
    from the share of its days, 15 / 31; orders after as_of exist (a cut that forgot them would count them); the plans
    have rows after as_of, each country its own numbers."""
    profile, after, plans = db.execute("""SELECT
        sum(amount) FILTER (WHERE order_date BETWEEN DATE '2025-03-01' AND DATE '2025-03-15') / sum(amount) FILTER (WHERE month(order_date) = 3 AND year(order_date) = 2025),
        count(*) FILTER (WHERE order_date > DATE '2026-03-15'), (SELECT count(*) FROM plan_month WHERE month > DATE '2026-03-15')
        FROM orders""").fetchone()
    assert abs(profile - 15 / 31) > 0.15 and after > 50 and plans == 6


def test_a_plan_is_read_after_as_of(db):
    """By month over the first half of 2026 as of 15 March: the plans have every month, those after as_of too (a plan
    is known before its days), while revenue counts 1-15 March and is empty, not 0, from April. Without `ahead` the plan
    would be cut at as_of: no April to June, and the daily plan of March up to the 15th only."""
    q = {"measures": ["revenue", "revenue_plan", "daily_plan"], "by": ["month"], "period": H1, "as_of": AS_OF}
    got = _check(db, q, """
        WITH m AS (SELECT CAST(d AS DATE) AS month FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH) t(d))
        SELECT m.month,
               CASE WHEN m.month > DATE '2026-03-15' THEN NULL ELSE (SELECT coalesce(sum(amount), 0) FROM orders
                    WHERE date_trunc('month', order_date) = m.month AND order_date <= DATE '2026-03-15') END,
               (SELECT sum(amount) FROM plan_month p WHERE p.month = m.month),
               (SELECT sum(amount) FROM plan_day p WHERE date_trunc('month', p.day) = m.month)
        FROM m ORDER BY 1""", ["AFTER_AS_OF"])
    assert got[5][2] > 0 and got[3][1] is None


def test_a_plan_by_day_past_as_of_without_fill(db):
    """By day across as_of, `fill` off: the daily plan's rows after as_of are rows of the answer, and revenue is
    empty there, not 0, with a note; shifted a month ahead the plan reads April's days; a window over it ends at the end
    of `period`, not at as_of."""
    q = {"measures": ["daily_plan", "revenue", "daily_plan@shift(1, month)", "daily_plan@to_date(month)"], "by": ["day"],
         "period": ["2026-03-13", "2026-03-18"], "as_of": AS_OF, "fill": False}
    _check(db, q, """
        SELECT p.day, sum(p.amount),
               CASE WHEN p.day > DATE '2026-03-15' THEN NULL ELSE (SELECT sum(amount) FROM orders WHERE order_date = p.day) END,
               (SELECT sum(amount) FROM plan_day a WHERE a.day = p.day + INTERVAL 1 MONTH),
               (SELECT sum(amount) FROM plan_day a WHERE a.day BETWEEN DATE '2026-03-01' AND p.day)
        FROM plan_day p WHERE p.day BETWEEN DATE '2026-03-13' AND DATE '2026-03-18' GROUP BY p.day ORDER BY 1""", ["AFTER_AS_OF"])


def test_a_period_after_as_of(db):
    """A period wholly after as_of: the plan is there, revenue empty with its note (nothing is known of April yet)."""
    q = {"measures": ["revenue", "daily_plan", "revenue_plan@delta(-1, month)"], "by": ["country"], "period": ["2026-04-01", "2026-04-30"],
         "as_of": AS_OF}
    _check(db, q, """
        SELECT p.country, NULL, sum(p.amount),
               (SELECT sum(amount) FROM plan_month m WHERE m.country = p.country AND m.month = DATE '2026-04-01')
             - (SELECT sum(amount) FROM plan_month m WHERE m.country = p.country AND m.month = DATE '2026-03-01')
        FROM plan_day p WHERE p.day BETWEEN DATE '2026-04-01' AND DATE '2026-04-30' GROUP BY 1 ORDER BY 1""", ["AFTER_AS_OF"])


# the share of each month of the first quarter gone by 15 March: evenly by day, and by revenue a year back (per country)
SHARES = """
    WITH m AS (SELECT CAST(d AS DATE) AS month, c AS country FROM range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 MONTH) t(d),
                      (VALUES ('DE'), ('FR')) v(c)),
    s AS (SELECT m.*, CASE WHEN m.month > DATE '2026-03-15' THEN 0.0 WHEN last_day(m.month) <= DATE '2026-03-15' THEN 1.0
                           ELSE (DATE '2026-03-15' - m.month + 1) / (last_day(m.month) - m.month + 1) END AS even,
                      CASE WHEN m.month > DATE '2026-03-15' THEN 0.0 WHEN last_day(m.month) <= DATE '2026-03-15' THEN 1.0
                           ELSE (SELECT sum(amount) FROM orders o WHERE o.country = m.country
                                  AND o.order_date BETWEEN m.month - INTERVAL 1 YEAR AND DATE '2026-03-15' - INTERVAL 1 YEAR)
                              / (SELECT sum(amount) FROM orders o WHERE o.country = m.country
                                  AND date_trunc('month', o.order_date) = m.month - INTERVAL 1 YEAR) END AS profile,
                      (SELECT sum(amount) FROM plan_month p WHERE p.month = m.month AND p.country = m.country) AS plan,
                      CASE WHEN m.month > DATE '2026-03-15' THEN NULL ELSE (SELECT coalesce(sum(amount), 0) FROM orders o
                           WHERE o.country = m.country AND date_trunc('month', o.order_date) = m.month AND o.order_date <= DATE '2026-03-15') END AS actual
           FROM m)"""


def test_plan_to_date_pace_and_run_rate(db):
    """By month and country over January to April as of 15 March: the share gone evenly (15 / 31 in March) and by the
    profile of revenue a year back (1-15 March 2025 over all of March 2025, each country its own), the plan to date by
    each, the pace (revenue over the plan to date) and the month's end at the current pace (revenue over the share
    gone): a straight line and the profile's. January and February are gone whole, April not at all."""
    q = {"formulas": {"gone": "elapsed(month)", "gone_p": "elapsed(revenue, month)", "plan_td": "revenue_plan * elapsed(month)",
                      "plan_td_p": "revenue_plan * elapsed(revenue, month)", "done": "revenue / revenue_plan",
                      "pace": "revenue / (revenue_plan * elapsed(month))", "pace_p": "revenue / (revenue_plan * elapsed(revenue, month))",
                      "run_rate": "revenue / elapsed(month)", "run_rate_p": "revenue / elapsed(revenue, month)"},
         "measures": ["revenue", "revenue_plan", "gone", "gone_p", "plan_td", "plan_td_p", "done", "pace", "pace_p", "run_rate", "run_rate_p"],
         "by": ["month", "country"], "period": ["2026-01-01", "2026-04-30"], "as_of": AS_OF}
    got = _check(db, q, SHARES + """
        SELECT month, country, actual, plan, even, profile, plan * even, plan * profile, actual / plan, actual / (plan * even),
               actual / (plan * profile), actual / nullif(even, 0), actual / nullif(profile, 0)
        FROM s ORDER BY 1, 2""", ["AFTER_AS_OF"])
    march = [r for r in got if str(r[0]) == "2026-03-01"]
    assert all(abs(r[4] - r[5]) > 0.15 for r in march)       # the two spreads give different numbers


def test_elapsed_of_a_formula_and_by_quarter(db):
    """A profile over a formula goes down to its measures (revenue per order a year back: each one shifted); by quarter
    the share of the first quarter gone by 15 March is 74 / 90."""
    q = {"formulas": {"gone": "elapsed(quarter)", "gone_p": "elapsed(revenue + orders, quarter)"}, "measures": ["gone", "gone_p"],
         "by": ["quarter"], "period": ["2026-01-01", "2026-06-30"], "as_of": AS_OF}
    _check(db, q, """
        SELECT * FROM (VALUES (DATE '2026-01-01', 74 / 90.0,
            (SELECT sum(amount) + count(*) FROM orders WHERE order_date BETWEEN DATE '2025-01-01' AND DATE '2025-03-15')
          / (SELECT sum(amount) + count(*) FROM orders WHERE order_date BETWEEN DATE '2025-01-01' AND DATE '2025-03-31')),
          (DATE '2026-04-01', 0.0, 0.0)) t ORDER BY 1""", ["AFTER_AS_OF"])


def test_elapsed_in_the_totals_row_and_this_month(db):
    """The totals row has no month to spread over: elapsed is empty there, with a note. "this month" ends on as_of:
    revenue reads the same days as over the whole month, so the run rate needs no whole period."""
    q = {"formulas": {"rr": "revenue / elapsed(month)"}, "measures": ["revenue", "rr"], "by": ["month"], "period": "this month",
         "as_of": AS_OF, "totals": True}
    _check(db, q, """
        WITH r AS (SELECT sum(amount) AS v FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-15')
        SELECT DATE '2026-03-01', v, v / (15 / 31.0), false FROM r UNION ALL SELECT NULL, v, NULL, true FROM r""",
           ["CALC_NOT_IN_TOTALS"])


@pytest.mark.parametrize(("q", "says"), [
    ({"formulas": {"g": "revenue_plan * elapsed(month)"}, "measures": ["g"], "by": ["month"], "period": "this month"},
     "plan_month is dated ahead, and `period` would leave out its rows after 2026-03-15"),
    ({"formulas": {"g": "elapsed(month)"}, "measures": ["revenue", "g"], "by": ["month"], "period": ["2026-03-10", "2026-03-31"]},
     "a measure in the row would count a part of its month"),
    ({"formulas": {"g": "elapsed(country)"}, "measures": ["g"], "by": ["country"]}, "country is not a calendar key"),
    ({"formulas": {"g": "elapsed(month)"}, "measures": ["g"], "by": ["country"]}, "month is not a key of `by`"),
    ({"formulas": {"g": "elapsed(revenue, day)"}, "measures": ["g"], "by": ["day"], "period": H1}, "a day is gone or not"),
    ({"measures": ["daily_plan@last(7, day)"], "by": ["month"]}, "a window over dates ends at the end of `period`"),
])
def test_refused_with_the_reason(q, says):
    with pytest.raises(Conflict) as e:
        _engine().compile({**q, "as_of": AS_OF})
    assert says in str(e.value)


@pytest.mark.parametrize(("fact", "says"), [
    ({"table": "plan_day", "date": "day", "ahead": True, "watermark": True}, "not built with `watermark`"),
    ({"table": "plan_day", "date": "day", "ahead": True, "next": {"next_amount": "amount"}}, "not built with `next`"),
    ({"table": "plan_day", "ahead": True}, "it has no `date`"),
    ({"table": "plan_day", "date": "day", "ahead": "yes"}, "ahead is true"),
])
def test_the_model_refuses(fact, says):
    with pytest.raises(ModelError) as e:
        build({**MODEL, "facts": {**MODEL["facts"], "plan_day": fact}})
    assert says in str(e.value)


def test_a_rollup_of_a_plan_is_refused():
    with pytest.raises(ModelError, match="dated ahead"):
        build({**MODEL, "rollups": {"plan_by_day": {"measures": ["daily_plan"], "dimensions": ["country"]}}})


def test_the_model_watermark_leaves_a_plan_whole(db):
    """`watermark: true` of the model reads every fact up to its own last day of data, but a plan's last row is no such
    day: a fact dated ahead has no watermark."""
    m = build({**MODEL, "watermark": True})
    assert m.facts["plan_day"].watermark is None and m.facts["orders"].watermark is not None


def test_compiled_on_every_dialect():
    """The plan, its pace and the rows after as_of compile on all seven databases."""
    q = {"formulas": {"pace": "revenue / (revenue_plan * elapsed(revenue, month))", "rr": "revenue / elapsed(month)"},
         "measures": ["revenue", "revenue_plan", "pace", "rr", "daily_plan@shift(1, month)", "daily_plan@to_date(month)"],
         "by": ["month", "country"], "period": H1, "as_of": AS_OF, "totals": True}
    for name in DIALECTS:
        assert "SELECT" in Engine(build(MODEL), dialect=name).compile(q).sql
