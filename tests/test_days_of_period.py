"""The days of a row's period as a measure (a retailer's days of supply, average daily sales by store and product): a fact
over a calendar table with `unlinked: whole` is not cut by a breakdown or a filter it cannot reach (DAX's date table,
which a filter on products does not reach), so `calendar_days` holds the days of the row's period by product or country
too, where a fact without the key would be empty (NO_LINK). Every engine test compares with SQL written by hand."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build

AS_OF = "2026-04-30"
PERIOD = ["2026-01-10", "2026-03-31"]
# the months of the period and their days in it: January from the 10th (22 days), February 28, March 31
MONTHS = """(SELECT CAST(date_trunc('month', day) AS DATE) AS m, count(*) AS n FROM calendar
             WHERE day BETWEEN DATE '2026-01-10' AND DATE '2026-03-31' GROUP BY 1)"""


def _raw(facts: dict | None = None, measures: dict | None = None) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for name, f in (facts or {}).items():
        raw["facts"][name] = {**raw["facts"].get(name, {}), **f}
    raw["measures"].update(measures or {})
    return raw


def _rows(backend, raw: dict | None, q: dict):
    engine = Engine(build(raw), dialect=backend.name) if raw is not None else Engine.from_file(MODEL, dialect=backend.name)
    compiled = engine.compile(q)
    return backend.query(compiled.sql), compiled.notes


def test_carts_per_day_by_product_and_month(con, backend):
    """Carts per day of the period by product and month: the days of each month in the period, for every product."""
    got, notes = _rows(backend, None, {"measures": ["carts", "calendar_days", "carts_per_day"], "by": ["product_name", "month"],
                                       "period": PERIOD, "as_of": AS_OF})
    want = con.execute(f"""SELECT p.product_name, mo.m, count(*), mo.n, count(*) / mo.n
                           FROM events e JOIN products p USING (product_id)
                           JOIN {MONTHS} mo ON mo.m = CAST(date_trunc('month', e.event_time) AS DATE)
                           WHERE e.event_type = 'cart' AND CAST(e.event_time AS DATE) BETWEEN DATE '2026-01-10' AND DATE '2026-03-31'
                           GROUP BY 1, 2, mo.n ORDER BY 1, 2""").fetchall()
    assert not [n for n in notes if n.code == "NO_LINK"]
    assert [(g[0], g[1], g[2], g[3], pytest.approx(g[4])) for g in got] == [tuple(w) for w in want]
    assert {w[3] for w in want} == {22, 28, 31}      # the days of the row's month in the period, not of the whole month


def test_a_filter_it_cannot_reach_does_not_cut_it(con, backend):
    """Revenue of paid orders per day of the period by country: the calendar reaches neither the channel nor the country,
    so every row divides by the period's 81 days."""
    got, _ = _rows(backend, None, {"measures": ["calendar_days", "revenue_per_day"], "by": ["country"], "filters": {"channel": ["paid"]},
                                   "period": PERIOD, "as_of": AS_OF})
    want = con.execute("""SELECT c.country, 81, sum(o.amount) / 81 FROM orders o JOIN customers c USING (customer_id)
                          JOIN campaigns k ON k.campaign_id = o.campaign_id
                          WHERE k.channel = 'paid' AND o.order_date BETWEEN DATE '2026-01-10' AND DATE '2026-03-31'
                          GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert [(g[0], g[1], pytest.approx(g[2])) for g in got] == [tuple(w) for w in want] and len(want) >= 3


def test_only_what_it_cannot_reach_is_left_whole(con, backend):
    """Ad spend with `unlinked: whole` next to revenue by channel and country: split by the campaign's channel (spend
    reaches it; organic campaigns spend nothing), the same in every country (it does not reach the customer's)."""
    raw = _raw({"spend": {"unlinked": "whole"}})
    got, notes = _rows(backend, raw, {"measures": ["spend", "revenue"], "by": ["channel", "country"], "period": PERIOD, "as_of": AS_OF})
    want = con.execute("""WITH s AS (SELECT k.channel, sum(a.cost) AS cost FROM ad_spend a JOIN campaigns k USING (campaign_id)
                                     WHERE a.day BETWEEN DATE '2026-01-10' AND DATE '2026-03-31' GROUP BY 1),
                               r AS (SELECT k.channel, c.country, sum(o.amount) AS revenue FROM orders o LEFT JOIN customers c USING (customer_id)
                                     LEFT JOIN campaigns k ON k.campaign_id = o.campaign_id
                                     WHERE o.order_date BETWEEN DATE '2026-01-10' AND DATE '2026-03-31' GROUP BY 1, 2)
                          SELECT r.channel, r.country, coalesce(s.cost, 0), r.revenue FROM r LEFT JOIN s USING (channel)
                          ORDER BY 1, 2 NULLS LAST""").fetchall()
    assert [(g[0], g[1], pytest.approx(float(g[2])), pytest.approx(g[3])) for g in got] == [(w[0], w[1], float(w[2]), w[3]) for w in want]
    assert len({w[2] for w in want}) >= 2 and len({w[1] for w in want}) >= 3
    assert not [n for n in notes if n.code == "NO_LINK"]


def test_without_it_the_measure_is_empty(con, backend):
    """The same calendar without `unlinked: whole`: empty by product, with NO_LINK (what the change fixes)."""
    raw = _raw({"days": {"unlinked": "empty"}})
    got, notes = _rows(backend, raw, {"measures": ["carts", "calendar_days"], "by": ["product_name"], "period": PERIOD, "as_of": AS_OF})
    assert got and all(g[2] is None for g in got)
    assert [n for n in notes if n.code == "NO_LINK"]


def _whole(notes) -> list[str]:
    return [str(n) for n in notes if n.code == "WHOLE_TABLE"]


def test_a_daily_average_without_a_period_says_which_days_it_divides_by(con, backend):
    """Without `period` every day of the calendar up to as_of is counted, the days before the first order too: the
    average is lower than per day since the first order, and the note says so."""
    q = {"measures": ["revenue_per_day", "calendar_days"], "by": ["country"], "as_of": AS_OF}
    got, notes = _rows(backend, None, q)
    days, since = con.execute(f"""SELECT count(*), count(*) FILTER (WHERE day >= (SELECT min(order_date) FROM orders))
                                  FROM calendar WHERE day <= DATE '{AS_OF}'""").fetchone()
    want = con.execute(f"""SELECT c.country, sum(o.amount) / {days}, {days} FROM orders o JOIN customers c USING (customer_id)
                           WHERE o.order_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert days > since                                     # the plausible wrong divisor is another number
    assert [(g[0], pytest.approx(g[1]), g[2]) for g in got] == [tuple(w) for w in want]
    (said,) = _whole(notes)
    assert said.startswith("calendar_days")
    assert f"every row of days up to {AS_OF} is counted" in said and "give `period`" in said


@pytest.mark.parametrize(("change", "said"), [
    ({"period": PERIOD}, False),                            # the period's days: the usual average
    ({"by": ["month"]}, False),                             # the days of each month
    ({"measures": ["revenue"]}, False),                     # nothing of the calendar is read
    ({"measures": ["calendar_days@last(30, day)"]}, False),
    ({"measures": ["calendar_days@after(2026-03-01)"]}, False),
    ({"measures": ["calendar_days@ignore(period)"], "period": PERIOD}, True),      # the period lifted
])
def test_when_the_note_is_said(con, change, said):
    q = {"measures": ["revenue_per_day"], "by": ["country"], "as_of": AS_OF, **change}
    assert bool(_whole(Engine.from_file(MODEL).compile(q).notes)) is said


def test_the_calendars_days_after_as_of_are_not_counted(con):
    """A calendar table reaches years ahead: its days after as_of are in no average (and more of them change nothing)."""
    sql = Engine.from_file(MODEL).compile({"measures": ["revenue_per_day", "calendar_days"], "by": ["country"], "as_of": AS_OF}).sql
    before = con.execute(sql).fetchall()
    con.execute("BEGIN")
    try:
        con.execute("INSERT INTO calendar SELECT CAST(range AS DATE) FROM range(DATE '2030-01-01', DATE '2031-01-01', INTERVAL 1 DAY)")
        assert con.execute(sql).fetchall() == before
    finally:
        con.execute("ROLLBACK")


def test_unlinked_takes_empty_or_whole():
    with pytest.raises(ModelError, match="unlinked is one of empty, whole"):
        build(_raw({"days": {"unlinked": "all"}}))


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_compiles_on_every_dialect(dialect):
    engine = Engine.from_file(MODEL, dialect=dialect)
    for q in [{"measures": ["carts_per_day"], "by": ["product_name", "month"], "period": PERIOD, "as_of": AS_OF},
              {"measures": ["revenue_per_day"], "by": ["country"], "filters": {"channel": ["paid"]}, "period": PERIOD, "as_of": AS_OF}]:
        assert "calendar" in engine.compile(q).sql
