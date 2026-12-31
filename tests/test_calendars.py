"""The model's calendar (`calendar:`) and the date a measure follows (`date:`).

The shop's fiscal year starts in February, so a fiscal quarter (Feb-Apr) is not a calendar quarter; its retail calendar
is the NRF's 4-5-4 (weeks from Sunday, the year ending on the Saturday nearest 31 January), so a retail month starts on
a Sunday in another place than the month, and the retail year 2025 ends inside the data (31 January 2026). The
references below write the retail calendar by hand from the NRF's published year starts. Refunds are dated 1 to 45 days
after their order, so a refund is in another month than its order for many: a measure that follows the order date
gives other numbers than one that follows the refund date. Every engine test compares with SQL written by hand."""
from __future__ import annotations

import datetime as dt
import re

import pytest
import yaml
from conftest import MODEL, NOTE_CODES
from test_engine import read_xlsx

from maratus import Engine, ModelError, QueryError, build, compile_query, rollup_sql
from maratus import sqltree as t
from maratus.compiler import Conflict, UnknownDimension
from maratus.dates import _start, splits
from maratus.dialect import dialect
from maratus.key_labels import PeriodLabels
from maratus.model import Calendar, Retail, Shift

AS_OF = "2026-06-30"
FQ = "CAST(date_trunc('quarter', {} - INTERVAL 1 MONTH) + INTERVAL 1 MONTH AS DATE)"     # fiscal year from February
FY = "CAST(date_trunc('year', {} - INTERVAL 1 MONTH) + INTERVAL 1 MONTH AS DATE)"
M = "CAST(date_trunc('month', {}) AS DATE)"
# The NRF 4-5-4 calendar written out: the first days of the retail years 2024-2027 (published by the NRF), each day's
# week of its year (0-52), and the first day of its retail week, month (weeks 0, 4, 9 of each quarter of 13 weeks; the
# 53rd week in the last month), quarter and year.
RETAIL = """years(ys) AS (VALUES (DATE '2024-02-04'), (DATE '2025-02-02'), (DATE '2026-02-01'), (DATE '2027-01-31'), (DATE '2028-01-30')),
    rdays AS (SELECT CAST(d AS DATE) AS day FROM range(DATE '2024-02-04', DATE '2028-01-30', INTERVAL 1 DAY) t(d)),
    ry AS (SELECT day, (SELECT max(ys) FROM years WHERE ys <= day) AS ys FROM rdays),
    rw AS (SELECT day, ys, CAST((day - ys) // 7 AS INTEGER) AS w FROM ry),
    rq AS (SELECT day, ys, w, least(w // 13, 3) AS q FROM rw),
    rc AS (SELECT day, CAST(ys + 7 * w AS DATE) AS retail_week,
                  CAST(ys + 7 * (13 * q + CASE WHEN w - 13 * q < 4 THEN 0 WHEN w - 13 * q < 9 THEN 4 ELSE 9 END) AS DATE) AS retail_month,
                  CAST(ys + 7 * 13 * q AS DATE) AS retail_quarter, ys AS retail_year FROM rq)"""


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def _same(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def test_the_data_tells_the_calendars_apart(con):
    """Orders in every month of a fiscal quarter that is not a calendar quarter (January is in the fiscal quarter of
    November, February in that of May's predecessor), in the retail year 2025 and 2026, and refunds in another month
    than their order (and refunds with no day recorded)."""
    jan, feb_apr, other_month, undated, retail_2025 = con.execute(
        "SELECT count(*) FILTER (WHERE month(order_date) = 1), count(*) FILTER (WHERE month(order_date) BETWEEN 2 AND 4), "
        "count(*) FILTER (WHERE date_trunc('month', refunded_on) <> date_trunc('month', order_date)), "
        "count(*) FILTER (WHERE status = 'refunded' AND refunded_on IS NULL), "
        "count(*) FILTER (WHERE order_date < DATE '2026-02-01') FROM orders").fetchone()
    assert jan > 100 and feb_apr > 1000 and other_month > 100 and undated > 10 and retail_2025 > 100
    # a retail month that starts in the middle of a calendar month, with orders on both sides of its first day
    assert con.execute("SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-04-01' AND DATE '2026-04-04'").fetchone()[0] > 50


def test_fiscal_quarters_and_years(check):
    """Orders and revenue by fiscal quarter (from February: November-January, February-April, May-July) and by fiscal
    year and country; a calendar quarter would split January from February and put April with May."""
    got = check({"measures": ["orders", "revenue"], "by": ["fiscal_quarter"], "as_of": AS_OF},
                f"SELECT {FQ.format('order_date')} q, count(*), sum(amount) FROM orders GROUP BY 1 ORDER BY 1")
    assert [str(r[0]) for r in got] == ["2025-11-01", "2026-02-01", "2026-05-01"]
    check({"measures": ["orders", "new_customers"], "by": ["fiscal_year", "country"], "as_of": AS_OF},
          f"""WITH o AS (SELECT {FY.format('o.order_date')} y, c.country, count(*) n FROM orders o JOIN customers c USING (customer_id) GROUP BY 1, 2),
                   n AS (SELECT {FY.format('first_order_date')} y, country, count(*) n FROM customers GROUP BY 1, 2)
              SELECT coalesce(o.y, n.y), coalesce(o.country, n.country), coalesce(o.n, 0), coalesce(n.n, 0)
              FROM o FULL JOIN n ON n.y = o.y AND n.country IS NOT DISTINCT FROM o.country ORDER BY 1, 2 NULLS LAST""")


def test_the_spine_of_fill_in_fiscal_quarters(check):
    """With `fill`, every fiscal quarter of the period has a row: the quarters before and after the data are 0."""
    check({"measures": ["orders"], "by": ["fiscal_quarter"], "period": ["2025-09-15", "2026-10-31"], "as_of": "2026-12-31"},
          f"""WITH q(q) AS (VALUES (DATE '2025-08-01'), (DATE '2025-11-01'), (DATE '2026-02-01'), (DATE '2026-05-01'), (DATE '2026-08-01')),
                   o AS (SELECT {FQ.format('order_date')} q, count(*) n FROM orders WHERE order_date BETWEEN DATE '2025-09-15' AND DATE '2026-10-31' GROUP BY 1)
              SELECT q, coalesce(n, 0) FROM q LEFT JOIN o USING (q) ORDER BY 1""")


def test_retail_weeks_months_quarters_and_years(check):
    """The NRF calendar: retail months start on Sundays (4, 5 and 4 weeks), the retail year 2026 on 1 February 2026."""
    for key in ("retail_month", "retail_quarter", "retail_year"):
        check({"measures": ["orders", "revenue"], "by": [key], "as_of": AS_OF},
              f"WITH {RETAIL} SELECT rc.{key}, count(*), sum(amount) FROM orders o JOIN rc ON rc.day = o.order_date GROUP BY 1 ORDER BY 1")
    got = check({"measures": ["buyers"], "by": ["retail_week", "channel"], "period": ["2026-01-21", "2026-02-11"], "as_of": AS_OF},
                f"""WITH {RETAIL} SELECT rc.retail_week, ca.channel, count(DISTINCT o.customer_id) FROM orders o JOIN rc ON rc.day = o.order_date
                    JOIN campaigns ca USING (campaign_id) WHERE o.order_date BETWEEN DATE '2026-01-21' AND DATE '2026-02-11' GROUP BY 1, 2 ORDER BY 1, 2""")
    assert {str(r[0]) for r in got} == {"2026-01-18", "2026-01-25", "2026-02-01", "2026-02-08"}


@pytest.mark.parametrize("retail", [Retail(), Retail(weeks=(4, 4, 5), year_end=12, week_start=0, year_ends="last"),
                                    Retail(weeks=(5, 4, 4), year_end=6, week_start=3, year_ends="nearest")], ids=["nrf", "445-december-last", "544-june"])
def test_retail_periods_start_where_the_calendar_says_on_every_database(backend, retail):
    """The SQL of a retail month's, quarter's and year's start (Dialect.trunc, a month's first week read from a table of
    the weeks of the year) on every day of four years, on three calendars, against the Python of the same calendar
    (dates._start, which the reference evaluator reads); the end of each period (period_last) is the day before the
    start of the next. Three calendars, so that a table written for the NRF's 4-5-4 alone would not pass."""
    cal = Calendar(retail=retail)
    d = dialect(backend.name).with_calendar(cal)
    grains = ("retail_month", "retail_quarter", "retail_year")
    cols = [t.col("x"), *(t.alias(d.trunc_t(g, t.col("x")), f"s{n}") for n, g in enumerate(grains)),
            *(t.alias(d.period_last_t(d.trunc_t(g, t.col("x")), g), f"e{n}") for n, g in enumerate(grains))]
    days = t.select([t.alias(d.plus_t(d.date_t(dt.date(2023, 1, 1)), t.minus(t.col("n", "s"), t.lit(1))), "x")], t.subquery(d.sequence_t(t.lit(1461)), "s"))
    rows = sorted(tuple(v.date() if isinstance(v, dt.datetime) else v for v in r) for r in backend.query(d.finish(t.select(cols, t.subquery(days, "t")))))
    assert len(rows) == 1461
    starts = {g: [_start(g, r[0], cal) for r in rows] for g in grains}
    last = {g: {s: x for (x, *_), s in zip(rows, starts[g])} for g in grains}     # the last day of the four years in each period
    for n, (x, *got) in enumerate(rows):
        assert got[:3] == [starts[g][n] for g in grains], (x, got)
        for k, g in enumerate(grains):
            if last[g][starts[g][n]] < rows[-1][0]:            # a period that ends inside the four years
                assert got[3 + k] == last[g][starts[g][n]], (x, g, got)


def test_the_spine_of_fill_in_retail_months(check):
    """Every retail month of the period has a row, those without orders 0 (the months from May 2026 have none)."""
    got = check({"measures": ["orders"], "by": ["retail_month"], "period": ["2026-03-15", "2026-09-30"], "as_of": "2026-12-31"},
                f"""WITH {RETAIL}, m AS (SELECT DISTINCT retail_month FROM rc WHERE day BETWEEN DATE '2026-03-15' AND DATE '2026-09-30'),
                         o AS (SELECT rc.retail_month, count(*) n FROM orders JOIN rc ON rc.day = order_date
                               WHERE order_date BETWEEN DATE '2026-03-15' AND DATE '2026-09-30' GROUP BY 1)
                    SELECT retail_month, coalesce(n, 0) FROM m LEFT JOIN o USING (retail_month) ORDER BY 1""")
    assert len(got) == 7 and got[-1][1] == 0


@pytest.mark.parametrize(("text", "start", "end"), [
    ("last 2 fiscal quarters", "2025-11-01", "2026-04-30"),       # as_of 30 June: May-July is not complete
    ("this fiscal_year", "2026-02-01", AS_OF),
    ("last retail_quarter", "2026-02-01", "2026-05-02"),
    ("this retail_month", "2026-05-31", AS_OF),
    ("last 3 retail weeks", "2026-06-07", "2026-06-27"),          # 30 June is a Tuesday: its week is not complete
])
def test_relative_periods_in_calendar_units(check, text, start, end):
    check({"measures": ["orders", "refunds"], "period": text, "as_of": AS_OF},
          f"""SELECT count(*) FILTER (WHERE order_date BETWEEN DATE '{start}' AND DATE '{end}'),
                     count(*) FILTER (WHERE refunded_on BETWEEN DATE '{start}' AND DATE '{end}') FROM orders""")


def test_a_shift_by_a_fiscal_quarter(check):
    """orders@shift(-1, fiscal_quarter): the previous fiscal quarter in the row of each one, three months back in the row
    of each month (the fiscal quarter's length, whatever the months it is cut into)."""
    check({"measures": ["orders", "orders@shift(-1, fiscal_quarter)"], "by": ["fiscal_quarter"], "period": ["2025-11-01", "2026-10-31"], "as_of": "2026-12-31"},
          f"""WITH q(q) AS (VALUES (DATE '2025-11-01'), (DATE '2026-02-01'), (DATE '2026-05-01'), (DATE '2026-08-01')),
                   o AS (SELECT {FQ.format('order_date')} q, count(*) n FROM orders GROUP BY 1)
              SELECT q.q, coalesce(o.n, 0), coalesce(p.n, 0) FROM q LEFT JOIN o USING (q) LEFT JOIN o p ON p.q = CAST(q.q - INTERVAL 3 MONTH AS DATE) ORDER BY 1""")
    check({"measures": ["revenue@shift(-1, fiscal_quarter)"], "by": ["month"], "period": ["2026-04-01", "2026-07-31"], "as_of": "2026-12-31"},
          f"""WITH m(m) AS (VALUES (DATE '2026-04-01'), (DATE '2026-05-01'), (DATE '2026-06-01'), (DATE '2026-07-01')),
                   o AS (SELECT {M.format('order_date')} m, sum(amount) s FROM orders GROUP BY 1)
              SELECT m.m, coalesce(o.s, 0) FROM m LEFT JOIN o ON o.m = CAST(m.m - INTERVAL 3 MONTH AS DATE) ORDER BY 1""")


def test_a_shift_by_a_retail_year(check):
    """orders@shift(-1, retail_year) by retail week in January 2027: the same week of the retail year 2025 (January
    2026), 364 days back, not the calendar year's 365."""
    got = check({"measures": ["orders", "orders@shift(-1, retail_year)", "orders@shift(-1, year)"], "by": ["retail_week"],
                 "period": ["2027-01-03", "2027-01-30"], "as_of": "2027-03-31"},
                f"""WITH {RETAIL}, w AS (SELECT DISTINCT retail_week, retail_year FROM rc WHERE day BETWEEN DATE '2027-01-03' AND DATE '2027-01-30'),
                         prev AS (SELECT w.retail_week, count(o.order_id) n FROM w JOIN rc p ON p.day BETWEEN w.retail_week - 364 AND w.retail_week - 358
                                  LEFT JOIN orders o ON o.order_date = p.day GROUP BY 1),
                         cal AS (SELECT w.retail_week, count(o.order_id) n FROM w LEFT JOIN orders o
                                 ON o.order_date BETWEEN CAST(w.retail_week - INTERVAL 1 YEAR AS DATE) AND CAST(w.retail_week - INTERVAL 1 YEAR AS DATE) + 6 GROUP BY 1)
                    SELECT retail_week, 0, prev.n, cal.n FROM w JOIN prev USING (retail_week) JOIN cal USING (retail_week) ORDER BY 1""")
    assert any(r[2] != r[3] for r in got)
    # by day: the same day of the retail year before (the SQL that finds it holds a least() of dates, not of numbers)
    check({"measures": ["orders@shift(-1, retail_year)"], "by": ["day"], "period": ["2027-01-25", "2027-02-05"], "as_of": "2027-03-31"},
          f"""WITH {RETAIL} SELECT rc.day, (SELECT count(*) FROM orders WHERE order_date = rc.day - 364) FROM rc
              WHERE rc.day BETWEEN DATE '2027-01-25' AND DATE '2027-02-05' ORDER BY 1""")


def test_to_date_and_last_in_calendar_units(check):
    """orders@to_date(fiscal_year): from 1 February (or the February before) up to the row's last day; buyers@to_date(retail_quarter)
    by day; revenue@last(1, fiscal_quarter): the three months up to the row's last day. June has no order, and is a row: its windows hold some."""
    check({"measures": ["orders@to_date(fiscal_year)", "revenue@last(1, fiscal_quarter)"], "by": ["month"], "as_of": AS_OF},
          f"""WITH m AS (SELECT CAST(d AS DATE) m FROM range(DATE '2026-01-01', DATE '2026-06-02', INTERVAL 1 MONTH) t(d)), e AS (SELECT m, CAST(m + INTERVAL 1 MONTH AS DATE) - 1 e FROM m)
              SELECT m, (SELECT count(*) FROM orders WHERE order_date BETWEEN {FY.format('e')} AND e),
                     (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date BETWEEN CAST(e + 1 - INTERVAL 3 MONTH AS DATE) AND e) FROM e ORDER BY 1""")
    check({"measures": ["buyers@to_date(retail_quarter)"], "by": ["day"], "period": ["2026-04-25", "2026-05-06"], "as_of": AS_OF},
          f"""WITH {RETAIL} SELECT rc.day, (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date BETWEEN rc.retail_quarter AND rc.day)
              FROM rc WHERE rc.day BETWEEN DATE '2026-04-25' AND DATE '2026-05-06' ORDER BY 1""")


def test_cohorts_and_stages_in_calendar_units(check):
    """Cohorts by fiscal quarter, new or returning in the retail month of the first order."""
    check({"measures": ["new_customers", "revenue@D30"], "by": ["cohort_fiscal_quarter"], "as_of": AS_OF},
          f"""WITH c AS (SELECT *, {FQ.format('first_order_date')} q FROM customers),
                   r AS (SELECT c.q, sum(o.amount) s FROM orders o JOIN c USING (customer_id)
                         WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 30 AND c.first_order_date <= DATE '{AS_OF}' - 29 GROUP BY 1)
              SELECT q, count(*), coalesce(any_value(r.s), 0) FROM c LEFT JOIN r USING (q) GROUP BY q ORDER BY 1""", notes=2)
    check({"measures": ["revenue"], "by": ["retail_month", "stage_retail_month"], "period": ["2026-02-01", "2026-05-02"], "as_of": AS_OF},
          f"""WITH {RETAIL} SELECT r.retail_month, CASE WHEN r.retail_month = a.retail_month THEN 'new' ELSE 'returning' END, sum(o.amount)
              FROM orders o JOIN customers c USING (customer_id) JOIN rc r ON r.day = o.order_date JOIN rc a ON a.day = c.first_order_date
              WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-05-02' GROUP BY 1, 2 ORDER BY 1, 2""")


def test_the_first_day_of_the_week(backend, con):
    """calendar: {week_start: sunday}: `week`, its spine, a shift by weeks, to_date(week) and `last 2 weeks` start on
    Sunday (Monday-based weeks would cut each one in two)."""
    raw = _raw()
    raw["calendar"]["week_start"] = "sunday"
    engine = Engine(build(raw), dialect=backend.name)
    week = "CAST(o.order_date - CAST(dayofweek(o.order_date) AS INTEGER) AS DATE)"      # DuckDB: 0 is Sunday
    req = {"measures": ["orders", "orders@shift(-1, week)", "buyers@to_date(week)"], "by": ["week"], "period": ["2026-02-01", "2026-03-07"], "as_of": AS_OF}
    _same(backend.query(engine.sql(req)), con.execute(
        f"""WITH w AS (SELECT {week} w, count(*) n, count(DISTINCT customer_id) b FROM orders o GROUP BY 1)
            SELECT w.w, w.n, p.n, w.b FROM w JOIN w p ON p.w = w.w - 7 WHERE w.w BETWEEN DATE '2026-02-01' AND DATE '2026-03-01' ORDER BY 1""").fetchall())
    _same(backend.query(engine.sql({"measures": ["orders"], "period": "last 2 weeks", "as_of": "2026-03-11"})),     # a Wednesday
          con.execute("SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-02-22' AND DATE '2026-03-07'").fetchall())


def test_a_measure_follows_another_date_of_its_fact(check):
    """refunds and refunded_amount follow the refund date: in the month of the refund, next to the orders of each month
    (two dates of one fact in one statement); orders@refunded counts the same rows in the month of the order."""
    got = check({"measures": ["orders", "refunds", "refunded_amount", "orders@refunded"], "by": ["month"], "as_of": "2026-08-31"},
                f"""WITH o AS (SELECT {M.format('order_date')} m, count(*) n, count(*) FILTER (WHERE status = 'refunded') r FROM orders GROUP BY 1),
                         f AS (SELECT {M.format('refunded_on')} m, count(*) n, sum(amount) s FROM orders WHERE refunded_on IS NOT NULL GROUP BY 1)
                    SELECT m, coalesce(o.n, 0), coalesce(f.n, 0), coalesce(f.s, 0), coalesce(o.r, 0) FROM o FULL JOIN f USING (m) ORDER BY 1""")
    assert any(r[2] != r[4] for r in got)
    check({"measures": ["refunds"], "by": ["channel", "fiscal_quarter"], "period": ["2026-02-01", "2026-04-30"], "as_of": AS_OF},
          f"""SELECT ca.channel, {FQ.format('o.refunded_on')}, count(*) FROM orders o JOIN campaigns ca USING (campaign_id)
              WHERE o.refunded_on BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' GROUP BY 1, 2 ORDER BY 1, 2""")


def test_a_measure_on_another_date_in_life_windows_and_shifts(check):
    """The life window of a refund is counted from its customer's first order to the day of the refund; a shift moves
    the refund dates."""
    check({"measures": ["refunds@D30"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""WITH c AS (SELECT *, {M.format('first_order_date')} m FROM customers WHERE first_order_date <= DATE '{AS_OF}' - 29),
                   r AS (SELECT c.m, count(*) n FROM orders o JOIN c USING (customer_id)
                         WHERE o.refunded_on IS NOT NULL AND date_diff('day', c.first_order_date, o.refunded_on) + 1 <= 30 GROUP BY 1)
              SELECT m, coalesce(any_value(r.n), 0) FROM c LEFT JOIN r USING (m) GROUP BY m ORDER BY 1""", notes=1)
    check({"measures": ["refunded_amount@shift(-1, month)"], "by": ["month"], "period": ["2026-03-01", "2026-06-30"], "as_of": AS_OF},
          f"""WITH m(m) AS (VALUES (DATE '2026-03-01'), (DATE '2026-04-01'), (DATE '2026-05-01'), (DATE '2026-06-01')),
                   f AS (SELECT {M.format('refunded_on')} m, sum(amount) s FROM orders WHERE refunded_on IS NOT NULL GROUP BY 1)
              SELECT m.m, coalesce(f.s, 0) FROM m LEFT JOIN f ON f.m = CAST(m.m - INTERVAL 1 MONTH AS DATE) ORDER BY 1""")


def test_units_of_a_calendar_the_model_has_not():
    """Without a fiscal year or a retail calendar their keys and units are refused, with the key that adds them."""
    raw = _raw()
    del raw["calendar"]
    engine = Engine(build(raw))
    for req, error, words in [
        ({"measures": ["orders"], "by": ["fiscal_quarter"]}, UnknownDimension, "no fiscal year"),
        ({"measures": ["orders"], "by": ["cohort_retail_month"]}, UnknownDimension, "no retail calendar"),
        ({"measures": ["orders@shift(-1, fiscal_year)"]}, QueryError, "no fiscal year"),
        ({"measures": ["orders@last(2, retail_week)"], "by": ["day"]}, QueryError, "no retail calendar"),
        ({"measures": ["orders"], "period": "last 2 fiscal quarters"}, QueryError, "no fiscal year"),
    ]:
        with pytest.raises(error, match=words):
            engine.compile(req)
    assert "fiscal_quarter" not in engine.catalog()["calendar"]


def test_shifts_by_retail_months_and_quarters_are_refused(engine):
    """A retail month or quarter has 4 or 5 weeks (13 or 14): a shift or a window by them is refused, by weeks it is not."""
    for ref in ("orders@shift(-1, retail_month)", "orders@last(2, retail_quarter)"):
        with pytest.raises(Conflict, match="retail"):
            engine.compile({"measures": [ref], "by": ["retail_month"]})
    engine.compile({"measures": ["orders@shift(-4, retail_week)", "orders@to_date(retail_month)"], "by": ["retail_month"]})


@pytest.mark.parametrize(("change", "words"), [
    (lambda r: r["calendar"].update(week_start="sun"), "a day of the week"),
    (lambda r: r["calendar"].update(fiscal_year_start=13), "a month"),
    (lambda r: r["calendar"]["retail"].update(weeks="4-4-4"), "4-4-5, 4-5-4, 5-4-4"),
    (lambda r: r["calendar"]["retail"].update(year_ends="first"), "nearest"),
    (lambda r: r["calendar"].update(week_starts="monday"), "unknown key 'week_starts'"),
    (lambda r: r["dimensions"].update(fiscal_quarter={"table": "orders", "expr": "status"}), "reserved for calendar"),
    (lambda r: r["dimensions"].update(stage_retail_week={"table": "orders", "expr": "status"}), "reserved for calendar"),
    (lambda r: r["measures"]["refunds"].update(date="returned"), "one of the dates of orders: refunded"),
    (lambda r: r["measures"]["revenue"].update(date="refunded", fact="spend"), "spend has no other dates"),
    (lambda r: r["measures"]["revenue"].update(fact="orders__refunded"), "date: refunded"),
    (lambda r: r["facts"]["orders"].update(dates={"ordered": "order_date"}), "the fact's own date"),
    (lambda r: r["facts"]["tickets"].update(dates={"closed": "closed_at"}), "a fact of intervals"),
])
def test_model_errors(change, words):
    raw = _raw()
    change(raw)
    with pytest.raises(ModelError, match=re.escape(words)):
        build(raw)


def test_the_catalog_and_explain_name_the_calendar_and_the_date(engine):
    cat = engine.catalog()
    assert {"fiscal_quarter", "cohort_retail_month", "stage_fiscal_year", "retail_week"} <= set(cat["calendar"])
    refunds = next(m for m in cat["measures"] if m["name"] == "refunds")
    assert (refunds["fact"], refunds["date"]) == ("orders", "refunded")
    assert all(not f.endswith("__refunded") for d in cat["dimensions"] for f in d["facts"])
    assert "dated by its refunded date (refunded_on)" in engine.explain("refunds")
    text = engine.describe()
    assert "The fiscal year starts on 1 February" in text and "in orders by its refunded date" in text
    schema = engine.request_schema()
    pattern = re.compile(schema["properties"]["period"]["anyOf"][1]["pattern"].removeprefix("(?i)"), re.IGNORECASE)
    assert pattern.match("last 2 fiscal quarters") and pattern.match("this retail_month") and not pattern.match("this fiscal day")
    assert NOTE_CODES


def test_a_fiscal_period_is_named_by_the_year_it_ends_in(con):
    """The year from February 2026 to January 2027 is FY2027 (Power BI's samples, dbt's fiscal calendar), and FY2026 with `year_named: start` (Looker):
    2026-02-01 starts its first quarter, 2025-11-01 the fourth of the year before. A year from January has one name either way."""
    request = {"measures": ["orders"], "by": ["fiscal_quarter"], "as_of": AS_OF, "totals": True}
    raw = _raw()
    got = Engine(build(raw), con=con).run(request)
    assert [(str(d), name) for d, name in got.labels["fiscal_quarter"]] == [("2025-11-01", "FY2026-Q4"), ("2026-02-01", "FY2027-Q1"), ("2026-05-01", "FY2027-Q2")]
    assert got.rows[1][0] == dt.date(2026, 2, 1) and "2026-02-01 FY2027-Q1" in got.text()
    assert got.to_dict()["columns"][0]["labels"][1] == {"value": "2026-02-01", "label": "FY2027-Q1"}
    raw["calendar"]["year_named"] = "start"
    named = Engine(build(raw), con=con).run(request)
    assert [name for _, name in named.labels["fiscal_quarter"]] == ["FY2025-Q4", "FY2026-Q1", "FY2026-Q2"] and named.rows == got.rows
    for how in (None, "start", "end"):
        assert PeriodLabels("fiscal_quarter", Calendar(fiscal_start=1, named=how)).label(dt.date(2026, 4, 1)) == "FY2026-Q2"


def test_a_retail_period_is_named_as_the_nrf_names_it():
    """The NRF's 2026 starts on 1 February 2026: weeks 0-3, 4-8, 9-12 are its months P01-P03, and P04 starts on 3 May (91 days later), its second week on 10 May. Its 2023
    has 53 weeks: the last starts on 28 January 2024 and is the fifth of P12. A year ending in December 2025 nearest the end starts on 29 December 2025: it is 2026, not
    the year of its first day."""
    nrf = Calendar(retail=Retail())
    def name(unit, day, cal=nrf):
        return PeriodLabels(unit, cal).label(dt.date.fromisoformat(day))
    assert [name("retail_week", d) for d in ("2026-02-01", "2026-05-03", "2026-05-10", "2024-01-28")] == ["2026 P01 W1", "2026 P04 W1", "2026 P04 W2", "2023 P12 W5"]
    assert (name("retail_month", "2026-05-03"), name("retail_quarter", "2026-05-03"), name("retail_year", "2026-02-01")) == ("2026 P04", "2026 Q2", "2026")
    assert name("retail_week", "2026-05-10", Calendar(retail=Retail(), named="end")) == "2027 P04 W2"
    december = Retail(weeks=(4, 4, 5), year_end=12, week_start=0)
    assert name("retail_year", "2025-12-29", Calendar(retail=december)) == name("retail_year", "2025-12-29", Calendar(retail=december, named="end")) == "2026"


def test_a_filter_takes_the_label_of_a_period(con):
    """`FY2027-Q1` is the rows of `2026-02-01`; a label of another shape is refused, naming how one is written."""
    engine = Engine(build(_raw()), con=con)
    def orders(**filters):
        return engine.run({"measures": ["orders"], "filters": filters, "as_of": AS_OF}).rows
    assert orders(fiscal_quarter="FY2027-Q1") == orders(fiscal_quarter="2026-02-01") == tuple(con.execute(
        "SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30'").fetchall())
    assert orders(retail_month={"between": ["2026 P01", "2026 P02"]}) == tuple(con.execute(
        "SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-04'").fetchall())
    with pytest.raises(QueryError, match=r"its label \(FY2027-Q2\)"):
        orders(fiscal_quarter="2026-Q1")


def test_the_name_of_a_year_is_checked_at_load():
    for calendar, why in (({"fiscal_year_start": "april", "year_named": "middle"}, "end .* or start"), ({"week_start": "sunday", "year_named": "end"}, "has neither")):
        with pytest.raises(ModelError, match=why):
            build({**_raw(), "calendar": calendar})


def test_a_period_in_a_workbook_is_a_date_with_its_name(con, tmp_path):
    """The cell stays the date, 1 February 2026, shown as 2026-02-01 FY2027-Q1 by its number format."""
    Engine(build(_raw()), con=con).run({"measures": ["orders"], "by": ["fiscal_quarter"], "as_of": AS_OF}).to_xlsx(tmp_path / "answer.xlsx")
    cell = read_xlsx(tmp_path / "answer.xlsx")["answer"][2][0]
    assert cell[:2] == ((dt.date(2026, 2, 1) - dt.date(1899, 12, 30)).days, 'yyyy-mm-dd "FY2027-Q1"')


NESTED = {"quarter_revenue": {"agg": "avg", "of": "revenue", "per": "fiscal_quarter"}, "month_buyers": {"agg": "avg", "of": "buyers", "per": "retail_month"},
          "cohort_buyers": {"agg": "avg", "of": "buyers", "per": "cohort_fiscal_quarter"}, "best_week": {"agg": "max", "of": "orders", "per": "retail_week"}}


def test_a_nested_measure_per_a_fiscal_or_retail_period(con):
    """The average revenue of a fiscal quarter is over the three quarters with orders, 73,023.32, 843,032.04 and 11,085.74: 309,047.03 (per calendar quarter there
    are two, and the average is another number); the buyers of a retail month are over the NRF's months, those of a cohort over the fiscal quarters of the first orders."""
    engine = Engine(build({**_raw(), "measures": {**_raw()["measures"], **NESTED}}), con=con)
    def ask(measure, *by):
        return list(engine.run({"measures": [measure], "by": list(by), "as_of": AS_OF, "fill": False}).rows)
    _same(ask("quarter_revenue"), con.execute(f"SELECT avg(r) FROM (SELECT sum(amount) r FROM orders GROUP BY {FQ.format('order_date')})").fetchall())
    assert ask("quarter_revenue")[0][0] == pytest.approx(309047.0333333)
    assert con.execute("SELECT avg(r) FROM (SELECT sum(amount) r FROM orders GROUP BY date_trunc('quarter', order_date))").fetchone()[0] != pytest.approx(309047.0333333)
    _same(ask("month_buyers", "retail_quarter"), con.execute(f"""WITH {RETAIL} SELECT q, avg(n) FROM (SELECT rc.retail_quarter q, count(DISTINCT customer_id) n
        FROM orders JOIN rc ON rc.day = order_date GROUP BY 1, rc.retail_month) GROUP BY 1 ORDER BY 1""").fetchall())
    _same(ask("cohort_buyers"), con.execute(f"""SELECT avg(n) FROM (SELECT count(DISTINCT customer_id) n FROM orders JOIN customers USING (customer_id)
        GROUP BY {FQ.format('first_order_date')})""").fetchall())


def test_the_groups_of_a_shifted_retail_week_are_the_weeks_before_the_shift(con):
    """`best_week@shift(-1, month)` in March is the busiest retail week of February's days: a shift by a month cuts weeks, so the groups are those of the rows' own dates;
    by 7 days a week moves whole."""
    engine = Engine(build({**_raw(), "measures": {**_raw()["measures"], **NESTED}}), con=con)
    want = con.execute(f"""WITH {RETAIL} SELECT max(n) FROM (SELECT count(*) n FROM orders JOIN rc ON rc.day = order_date
        WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' GROUP BY rc.retail_week)""").fetchall()
    assert list(engine.run({"measures": ["best_week@shift(-1, month)"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF}).rows) == want
    assert not splits("retail_week", Shift(-14, "day")) and not splits("fiscal_quarter", Shift(-1, "quarter"))
    assert splits("retail_week", Shift(-3, "day")) and splits("fiscal_quarter", Shift(-1, "month")) and splits("retail_month", Shift(-1, "month"))


def test_per_a_calendar_the_model_has_not_is_refused_with_its_key():
    raw = _raw()
    raw["calendar"] = {"week_start": "monday"}
    for per, why in (("fiscal_quarter", "fiscal_year_start"), ("cohort_retail_month", "retail:")):
        with pytest.raises(ModelError, match=why):
            build({**raw, "measures": {**raw["measures"], "x": {"agg": "avg", "of": "orders", "per": per}}})
    for grain, why in (("fiscal_year", "fiscal_year_start"), ("decade", "must be one of day, week")):
        with pytest.raises(ModelError, match=why):
            build({**raw, "rollups": {"r": {"measures": ["orders"], "grain": grain}}})


@pytest.mark.parametrize(("grain", "made", "cut"), [("fiscal_quarter", "fiscal_year", "quarter"), ("retail_week", "retail_month", "week"), ("retail_month", "retail_year", "fiscal_quarter")])
def test_a_rollup_of_a_fiscal_or_retail_grain(con, grain, made, cut):
    """Its rows answer a period made of whole ones with the numbers of the orders; a period that cuts one (a calendar quarter, a week from Monday) is read from the orders.
    Built as of 19 March, it is read for the whole periods before that day, with the orders of those after it."""
    raw = {**_raw(), "rollups": {"by_period": {"measures": ["orders", "revenue"], "dimensions": ["channel"], "grain": grain}}}
    model, plain = build(raw), build(_raw())
    for day in (AS_OF, "2026-03-19"):
        con.execute(f"CREATE OR REPLACE TEMP TABLE by_period AS {rollup_sql(model, 'by_period', day, {'orders': f'(SELECT * FROM orders WHERE order_date <= DATE {day!r})'})}")
        for key, read in ((made, True), (grain, True), (cut, False)):
            query = {"measures": ["orders", "revenue"], "by": [key, "channel"], "as_of": AS_OF}
            compiled = compile_query(model, query, None, "duckdb", {"by_period": dt.date.fromisoformat(day)})
            assert ("by_period AS r" in compiled.sql) is read, compiled.rollups
            _same(con.execute(compiled.sql).fetchall(), con.execute(compile_query(plain, query).sql).fetchall())
    con.execute("DROP TABLE by_period")
