"""A number from outside (docs/design/difference.md, "Stage 3"): another tool's query read as a request of the model, and
the difference from the query's number through its reading to the model's. Numbers against SQL written by hand; the parts
against Shapley's definition, every order of the differences gone through."""
from __future__ import annotations

import datetime as dt
import itertools
import json
import re

import duckdb
import pytest
from conftest import DATA, MODEL, known

from maratus import Engine, QueryError

AS_OF = "2026-04-01"
PAID = """SELECT date_trunc('month', o.order_date) AS m, sum(o.amount) AS rev FROM orders o JOIN campaigns c ON c.campaign_id = o.campaign_id
WHERE o.order_date >= '2026-02-01' AND o.order_date < '2026-04-01' AND o.status = 'completed' AND c.channel = 'paid' GROUP BY 1"""
REQUEST = {"measures": ["revenue@paid"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "as_of": AS_OF}
GAPS = """SELECT sum(o.amount) FROM orders o JOIN campaigns c ON c.campaign_id = o.campaign_id
WHERE o.order_date >= '2026-01-01' AND o.order_date <= '2026-03-31' AND o.amount > 10"""


def by_orders(values: dict[frozenset[int], float], k: int) -> list[float]:
    parts = [0.0] * k
    orders = list(itertools.permutations(range(k)))
    for order in orders:
        done: frozenset[int] = frozenset()
        for i in order:
            parts[i] += (values[done | {i}] - values[done]) / len(orders)
            done |= {i}
    return parts


@pytest.fixture(scope="module")
def engine(con):
    return Engine.from_file(MODEL, con=con)


def test_a_query_read_as_it_is_and_compared_to_the_model(con, engine):
    """A hand-written query of paid completed revenue by month (an inner join to campaigns, which the channel's condition
    reads anyway) is read exactly: the query to its reading is 0. Then to revenue@paid: the reading's filter channel paid
    and the model's @paid count the same rows, so they are no part (the note says so), and the one part is the status
    condition removed; every step written by hand (the model's join keeps orders without a campaign, which the channel's
    condition leaves out)."""
    reading = engine.read_sql(PAID, as_of=AS_OF)
    assert reading.request == {"measures": ["revenue"], "by": ["month"], "filters": {"status": ["completed"], "channel": ["paid"]},
                               "fill": False, "period": ["2026-02-01", "2026-03-31"], "as_of": AS_OF}
    assert reading.gaps == ()
    result = engine.difference_sql(PAID, REQUEST)
    query = dict(con.execute(f"SELECT CAST(m AS DATE), rev FROM ({PAID})").fetchall())

    def step(on: int) -> dict:
        cond = " AND ".join([*(["o.status = 'completed'"] if not on & 1 else []), "c.channel = 'paid'"])
        return dict(con.execute(f"""SELECT CAST(date_trunc('month', o.order_date) AS DATE), sum(o.amount) FILTER (WHERE {cond}) FROM orders o
            LEFT JOIN campaigns c ON c.campaign_id = o.campaign_id WHERE o.order_date BETWEEN '2026-02-01' AND '2026-03-31' GROUP BY 1""").fetchall())
    steps = {on: step(on) for on in range(2)}
    assert len(query) == 2 and {r[0] for r in result.rows} == set(query)
    for month, value in query.items():
        got = [r for r in result.rows if r[0] == month]
        assert [r[1] for r in got] == [0, 1, 2, 3]
        assert [r[2] for r in got] == ["start: the query", "the query -> its reading: nothing the model reads otherwise",
                                       "filters: status in (completed) removed", "end: revenue@paid"]
        assert float(steps[0][month]) == pytest.approx(float(value), rel=1e-12)
        want = [float(value), 0.0, float(steps[1][month] - steps[0][month]), float(steps[1][month])]
        assert [r[3] for r in got] == pytest.approx(want, rel=1e-9, abs=1e-6)
    assert any(n.code == "DIFFERENCE_OUTSIDE" and '"channel": ["paid"]' in n for n in result.notes)
    assert any(n.code == "DIFFERENCE_PAIRED" and "channel in (paid)" in n and "count the same rows" in n for n in result.notes)


def test_what_the_reading_counts_otherwise_is_a_part_named(con):
    """The query keeps orders over 10 (no dimension is the amount) and, by its inner join, only orders whose campaign is
    known (one campaign removed from the data here): both are named, and the query to its reading is the orders the
    query leaves out."""
    own = duckdb.connect()
    own.execute(DATA)
    gone = own.execute("SELECT min(campaign_id) FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31'").fetchone()[0]
    own.execute(f"DELETE FROM campaigns WHERE campaign_id = {gone}")
    engine = Engine.from_file(MODEL, con=own)
    orphans, left_out, whole = own.execute("""SELECT count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM campaigns c WHERE c.campaign_id = o.campaign_id)),
        sum(amount) FILTER (WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' AND NOT (amount > 10
            AND EXISTS (SELECT 1 FROM campaigns c WHERE c.campaign_id = o.campaign_id))),
        sum(amount) FILTER (WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31') FROM orders o""").fetchone()
    assert orphans > 0 and left_out > 0
    reading = engine.read_sql(GAPS)
    assert reading.request == {"measures": ["revenue"], "fill": False, "period": ["2026-01-01", "2026-03-31"]}
    assert reading.gaps == ("the condition orders.amount > 10: no dimension of the model is its column",
                            f"the inner join of campaigns leaves out {orphans:,} rows of orders without a match; the model keeps them")
    result = engine.difference_sql(GAPS)
    assert [r[0] for r in result.rows] == [0, 1, 2]
    assert result.rows[1][1] == "the query -> its reading: " + "; ".join(reading.gaps)
    assert [r[2] for r in result.rows] == pytest.approx([float(whole - left_out), float(left_out), float(whole)], rel=1e-9)


def test_having_is_the_request_s_having(con, engine):
    """HAVING on a measure the query does not show (count(*) > 1000: orders, January's 683 orders make its revenue
    absent) and on a shown one (a month's revenue above 100000: January's 73,023 absent). The request keeps the same
    rows as the query, and the difference over a HAVING names the condition removed when the request has none."""
    period = ["2026-01-01", "2026-03-31"]
    hidden = ("SELECT date_trunc('month', order_date) AS m, sum(amount) AS rev FROM orders "
              "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1 HAVING count(*) > 1000")
    reading = engine.read_sql(hidden, as_of=AS_OF)
    assert reading.request == {"measures": ["revenue"], "by": ["month"], "having": {"orders": {"gt": 1000}}, "fill": False, "period": period, "as_of": AS_OF}
    assert reading.gaps == ()
    want = {k: float(v) for k, v in con.execute(f"SELECT CAST(m AS DATE), rev FROM ({hidden})").fetchall()}
    got = {r[0]: float(r[1]) for r in engine.run(reading.request).rows}
    assert got == pytest.approx(want, rel=1e-12) and set(got) == {dt.date(2026, 2, 1), dt.date(2026, 3, 1)}

    shown = ("SELECT date_trunc('month', order_date) AS m, sum(amount) AS rev FROM orders "
             "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1 HAVING sum(amount) > 100000")
    reading = engine.read_sql(shown, as_of=AS_OF)
    assert reading.request["having"] == {"revenue": {"gt": 100000}}
    want = {k: float(v) for k, v in con.execute(f"SELECT CAST(m AS DATE), rev FROM ({shown})").fetchall()}
    assert {r[0]: float(r[1]) for r in engine.run(reading.request).rows} == pytest.approx(want, rel=1e-12)
    assert set(want) == {dt.date(2026, 2, 1), dt.date(2026, 3, 1)}                   # January is kept out by HAVING

    model = {"measures": ["revenue"], "by": ["month"], "period": period, "as_of": AS_OF}
    result = engine.difference_sql(shown, model)
    january = float(con.execute("SELECT sum(amount) FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-01-31'").fetchone()[0])
    part = "having: revenue > 100000 removed"
    rows = {month: {r[1]: r for r in result.rows if r[0] == month} for month in {r[0] for r in result.rows}}
    assert set(rows) == {dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 1)}
    assert rows[dt.date(2026, 1, 1)][0][3] == 0.0 and rows[dt.date(2026, 1, 1)][2][2] == part
    assert rows[dt.date(2026, 1, 1)][2][3] == pytest.approx(january, rel=1e-9)
    for month, value in want.items():
        assert rows[month][0][3] == pytest.approx(value, rel=1e-9) and rows[month][2][2] == part
        assert rows[month][2][3] == pytest.approx(0.0, abs=1e-9)
    same = engine.difference_sql(shown, {**model, "having": {"revenue": {"gt": 100000}}})
    assert {r[0] for r in same.rows} == set(want) and not any(r[2].startswith("having:") for r in same.rows)


def test_a_union_all_of_disjoint_conditions_is_one_filter(con, engine):
    """SELECT ... WHERE status = 'completed' UNION ALL SELECT ... WHERE status = 'refunded', by status: one request
    filtered to both values, the query run as it is equal to the reading's rows. A UNION ALL joined to campaigns and
    broken down by channel and month (the branch conditions on campaigns.channel) is read the same way, and the difference
    to a request filtered to completed names the condition changed and leaves the refunded row at 0."""
    period = ["2026-01-01", "2026-03-31"]
    union = ("SELECT status, sum(amount) AS rev FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' "
             "AND status = 'completed' GROUP BY 1 UNION ALL "
             "SELECT status, sum(amount) AS rev FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' "
             "AND status = 'refunded' GROUP BY 1")
    reading = engine.read_sql(union, as_of=AS_OF)
    assert reading.request == {"measures": ["revenue"], "by": ["status"], "filters": {"status": ["completed", "refunded"]},
                               "fill": False, "period": period, "as_of": AS_OF}
    assert reading.gaps == ()
    want = {k: float(v) for k, v in con.execute(f"SELECT status, rev FROM ({union})").fetchall()}
    assert set(want) == {"completed", "refunded"} and all(v > 0 for v in want.values())
    assert {r[0]: float(r[1]) for r in engine.run(reading.request).rows} == pytest.approx(want, rel=1e-12)

    by_channel = ("SELECT c.channel, date_trunc('month', o.order_date) AS m, sum(o.amount) AS rev FROM orders o "
                  "JOIN campaigns c ON c.campaign_id = o.campaign_id WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' "
                  "AND c.channel = 'paid' GROUP BY 1, 2 UNION ALL "
                  "SELECT c.channel, date_trunc('month', o.order_date), sum(o.amount) FROM orders o "
                  "JOIN campaigns c ON c.campaign_id = o.campaign_id WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' "
                  "AND c.channel = 'organic' GROUP BY 1, 2")
    reading = engine.read_sql(by_channel, as_of=AS_OF)
    assert reading.request["filters"] == {"channel": ["organic", "paid"]} and reading.request["by"] == ["channel", "month"]
    want = {(r[0], r[1].date()): float(r[2]) for r in con.execute(by_channel).fetchall()}
    got = {(r[0], r[1]): float(r[2]) for r in engine.run(reading.request).rows}
    assert got == pytest.approx(want, rel=1e-12) and len(want) == 6

    result = engine.difference_sql(union, {"measures": ["revenue"], "by": ["status"], "period": period, "as_of": AS_OF,
                                       "filters": {"status": ["completed"]}})
    completed, refunded = want_status(con, "completed"), want_status(con, "refunded")
    label = "filters: status in (completed, refunded) -> status in (completed)"
    rows = {status: {r[1]: r for r in result.rows if r[0] == status} for status in {r[0] for r in result.rows}}
    assert rows["completed"][2][2] == label and rows["completed"][2][3] == pytest.approx(0.0, abs=1e-9)
    assert rows["completed"][0][3] == pytest.approx(completed, rel=1e-9)
    assert rows["refunded"][0][3] == pytest.approx(refunded, rel=1e-9)
    assert rows["refunded"][2][3] == pytest.approx(-refunded, rel=1e-9) and rows["refunded"][3][3] == 0.0
    assert rows["completed"][3][3] == pytest.approx(completed, rel=1e-9)


def want_status(con, status: str) -> float:
    return float(con.execute("SELECT sum(amount) FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' "
                             "AND status = ?", [status]).fetchone()[0])


def test_a_window_is_a_running_total_or_a_share_of_a_total(con, engine):
    """A running total along months is the request's formula `running(revenue)` (and per channel, restarting on the
    other keys); a share of the total is `revenue / revenue@total`, a share within each month `revenue / revenue@by(month)`.
    The query run as it is has the reading's rows throughout; the running total and the monthly share differ from the
    plain measure and from the whole answer's share on these data. The difference over a window gives the model's number."""
    period = ["2026-01-01", "2026-03-31"]
    running = ("SELECT date_trunc('month', order_date) AS m, "
               "sum(sum(amount)) OVER (ORDER BY date_trunc('month', order_date)) AS running_rev FROM orders "
               "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1")
    reading = engine.read_sql(running, as_of=AS_OF)
    assert reading.request == {"measures": ["running_rev"], "formulas": {"running_rev": "running(revenue)"}, "by": ["month"],
                               "fill": False, "period": period, "as_of": AS_OF} and reading.gaps == () and reading.values == (1,)
    want = {r[0].date(): float(r[1]) for r in con.execute(running).fetchall()}
    got = {r[0]: float(r[1]) for r in engine.run(reading.request).rows}
    assert got == pytest.approx(want, rel=1e-12) and len(got) == 3
    plain = dict(con.execute("SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount) FROM orders "
                             "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1").fetchall())
    assert abs(plain[dt.date(2026, 2, 1)] - want[dt.date(2026, 2, 1)]) > 1000           # a running total, not the month's
    result = engine.difference_sql(running, {"measures": ["revenue"], "by": ["month"], "period": period, "as_of": AS_OF})
    label = "measure: running_rev -> revenue (running(revenue) -> sum of amount of orders)"
    rows = {month: {r[1]: r for r in result.rows if r[0] == month} for month in {r[0] for r in result.rows}}
    assert all(rows[month][2][2] == label for month in rows)
    assert rows[dt.date(2026, 2, 1)][2][3] == pytest.approx(plain[dt.date(2026, 2, 1)] - want[dt.date(2026, 2, 1)], rel=1e-9)

    per_channel = ("SELECT c.channel, date_trunc('month', o.order_date) AS m, "
                   "sum(sum(o.amount)) OVER (PARTITION BY c.channel ORDER BY date_trunc('month', o.order_date)) AS running "
                   "FROM orders o JOIN campaigns c ON c.campaign_id = o.campaign_id "
                   "WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1, 2")
    reading = engine.read_sql(per_channel, as_of=AS_OF)
    assert reading.request["formulas"] == {"running": "running(revenue)"} and reading.request["by"] == ["channel", "month"]
    want = {(r[0], r[1].date()): float(r[2]) for r in con.execute(per_channel).fetchall()}
    got = {(r[0], r[1]): float(r[2]) for r in engine.run(reading.request).rows}
    assert got == pytest.approx(want, rel=1e-12) and len(want) == 6

    share = ("SELECT date_trunc('month', order_date) AS m, sum(amount) AS rev, "
             "sum(amount) / sum(sum(amount)) OVER () AS share FROM orders "
             "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1")
    reading = engine.read_sql(share, as_of=AS_OF)
    assert reading.request == {"measures": ["revenue", "share"], "formulas": {"share": "revenue / revenue@total"}, "by": ["month"],
                               "fill": False, "period": period, "as_of": AS_OF} and reading.values == (1, 2)
    want = {r[0].date(): (float(r[1]), float(r[2])) for r in con.execute(share).fetchall()}
    got = {r[0]: (float(r[1]), float(r[2])) for r in engine.run(reading.request).rows}
    assert set(got) == set(want) and len(got) == 3
    for k in want:
        assert got[k] == pytest.approx(want[k], rel=1e-12)
    assert abs(sum(v[1] for v in want.values()) - 1.0) < 1e-12 and max(v[1] for v in want.values()) < 1.0

    only = ("SELECT date_trunc('month', order_date) AS m, "
            "sum(amount) / sum(sum(amount)) OVER () AS share FROM orders "
            "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1")
    reading = engine.read_sql(only, as_of=AS_OF)
    assert reading.request == {"measures": ["share"], "formulas": {"share": "revenue / revenue@total"}, "by": ["month"],
                               "fill": False, "period": period, "as_of": AS_OF} and reading.values == (1,)
    want = {r[0].date(): float(r[1]) for r in con.execute(only).fetchall()}
    assert {r[0]: float(r[1]) for r in engine.run(reading.request).rows} == pytest.approx(want, rel=1e-12)
    same = engine.difference_sql(only, {"measures": ["share"], "formulas": {"share": "revenue / revenue@total"}, "by": ["month"],
                                    "period": period, "as_of": AS_OF})
    assert not any(r[2].startswith(("measure:", "where:")) for r in same.rows)
    assert {r[0]: float(r[3]) for r in same.rows if r[1] == 2} == pytest.approx(want, rel=1e-9)

    within = ("SELECT c.channel, date_trunc('month', o.order_date) AS m, "
              "sum(o.amount) / sum(sum(o.amount)) OVER (PARTITION BY date_trunc('month', o.order_date)) AS share "
              "FROM orders o JOIN campaigns c ON c.campaign_id = o.campaign_id "
              "WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1, 2")
    reading = engine.read_sql(within, as_of=AS_OF)
    assert reading.request["formulas"] == {"share": "revenue / revenue@by(month)"}
    want = {(r[0], r[1].date()): float(r[2]) for r in con.execute(within).fetchall()}
    got = {(r[0], r[1]): float(r[2]) for r in engine.run(reading.request).rows}
    assert got == pytest.approx(want, rel=1e-12) and len(want) == 6
    assert max(want.values()) > 0.5 and min(want.values()) < 0.5                 # within a month, not of all months


def test_a_running_total_over_a_period_without_rows_matches_the_query(tmp_path):
    """With no orders on 10 to 12 March the query has no row for those days: its reading is the same rows, keys and
    number of rows (`fill: false`). Comparing it with a request with the default fill starts each missing day at 0 and
    names the part by the gap, not by another difference."""
    own = duckdb.connect()
    own.execute(DATA)
    own.execute("DELETE FROM orders WHERE order_date BETWEEN DATE '2026-03-10' AND DATE '2026-03-12'")
    engine = Engine.from_file(MODEL, con=own)
    period = ["2026-03-01", "2026-03-15"]
    sql = ("SELECT order_date, sum(sum(amount)) OVER (ORDER BY order_date) AS running_rev FROM orders "
           "WHERE order_date BETWEEN '2026-03-01' AND '2026-03-15' GROUP BY 1")
    reading = engine.read_sql(sql, as_of=AS_OF)
    assert reading.request == {"measures": ["running_rev"], "formulas": {"running_rev": "running(revenue)"}, "by": ["day"],
                               "fill": False, "period": period, "as_of": AS_OF}
    assert reading.gaps == ()
    want = {r[0].date() if isinstance(r[0], dt.datetime) else r[0]: float(r[1]) for r in own.execute(sql).fetchall()}
    got = {r[0]: float(r[1]) for r in engine.run(reading.request).rows}
    assert len(want) == 12 and len(got) == len(want) and set(got) == set(want)
    assert got == pytest.approx(want, rel=1e-12)

    gap = "the model keeps a row for a period without rows"
    result = engine.difference_sql(sql, {"measures": ["running_rev"], "formulas": {"running_rev": "running(revenue)"}, "by": ["day"],
                                     "period": period, "as_of": AS_OF})
    rows = {date: {r[1]: r for r in result.rows if r[0] == date} for date in {r[0] for r in result.rows}}
    missing = {dt.date(2026, 3, 10), dt.date(2026, 3, 11), dt.date(2026, 3, 12)}
    assert set(rows) == set(want) | missing
    for date in missing:
        assert rows[date][0][3] == 0.0
        assert rows[date][1][2] == "the query -> its reading: " + gap
        assert rows[date][1][3] == pytest.approx(want[dt.date(2026, 3, 9)], rel=1e-12)
        assert rows[date][2][2] == "end: running_rev"
    assert not any("no gap explains it" in n for n in result.notes)


def test_a_country_without_orders_in_a_month_is_the_same_rows_as_the_query():
    """A country with no orders in March has no March row in the query, while fill would keep one for it; the reading
    has the query's rows with their running total."""
    own = duckdb.connect()
    own.execute(DATA)
    country = own.execute("SELECT c.country FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
                          "WHERE o.order_date BETWEEN '2026-03-01' AND '2026-03-31' GROUP BY 1 HAVING count(*) > 100 ORDER BY 1 LIMIT 1").fetchone()[0]
    own.execute("DELETE FROM orders WHERE customer_id IN (SELECT customer_id FROM customers WHERE country = ?) "
                "AND order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'", [country])
    engine = Engine.from_file(MODEL, con=own)
    sql = ("SELECT c.country, date_trunc('month', o.order_date) AS m, "
           "sum(sum(o.amount)) OVER (PARTITION BY c.country ORDER BY date_trunc('month', o.order_date)) AS running "
           "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
           "WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1, 2")
    reading = engine.read_sql(sql, as_of=AS_OF)
    assert reading.request["fill"] is False and reading.request["formulas"] == {"running": "running(revenue)"}
    want = {(r[0], r[1].date() if isinstance(r[1], dt.datetime) else r[1]): float(r[2]) for r in own.execute(sql).fetchall()}
    got = {(r[0], r[1]): float(r[2]) for r in engine.run(reading.request).rows}
    assert len(got) == len(want) and set(got) == set(want) and got == pytest.approx(want, rel=1e-12)
    assert (country, dt.date(2026, 3, 1)) not in want
    filled = engine.run({**reading.request, "fill": True})
    assert (country, dt.date(2026, 3, 1)) in {r[:2] for r in filled.rows}
    result = engine.difference_sql(sql, {**reading.request, "fill": True})
    gaps = {r[3] for r in result.rows if (r[0], r[1]) == (country, dt.date(2026, 3, 1)) and r[2] == 1}
    assert gaps == {"the query -> its reading: the model keeps a row for a period without rows"}


@pytest.mark.parametrize(("expr", "named"), [
    ("sum(amount) // count(*)", "//"),
    ("sum(amount) || 'x'", "||"),
    ("sum(amount) IS NULL", "IS NULL"),
    ("sum(amount) IN (1, 2)", "IN ("),
    ("sum(amount) LIKE 'a%'", "LIKE"),
    ("CAST(sum(amount) AS DOUBLE)", "CAST"),
    ("FLOOR(sum(amount))", "FLOOR"),
    ("CEIL(sum(amount))", "CEIL"),
    ("SIGN(sum(amount))", "SIGN"),
    ("IFF(count(*) > 0, sum(amount), 0)", "IFF"),
    ("HASH(sum(amount))", "HASH"),
    ("CONCAT('a', sum(amount))", "CONCAT"),
    ("LOWER('a') + sum(amount)", "LOWER"),
    ("NULLIFZERO(sum(amount))", "NULLIFZERO"),
    ("sum(amount) + INTERVAL 1 DAY", "INTERVAL"),
    ("cast(sum(amount) AS INTEGER)", "CAST"),
])
def test_a_formula_form_the_reader_does_not_take_to_with_formulas_is_refused_named(engine, expr, named):
    """Every operator or function the drafts reader allows but a request's formula (`with_formulas`) refuses is
    refused by the reader, with its name, not read into a request that fails when run."""
    sql = f"SELECT {expr} AS v FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31'"
    with pytest.raises(QueryError, match=re.escape(named)):
        engine.read_sql(sql, as_of=AS_OF)


@pytest.mark.parametrize("expr", [
    "sum(amount) + count(*)", "sum(amount) - count(*)", "sum(amount) * count(*)", "sum(amount) / count(*)",
    "sum(amount) % 2", "-sum(amount)", "sum(amount) = 1", "sum(amount) <> 1", "sum(amount) < 1", "sum(amount) <= 1",
    "sum(amount) > 1", "sum(amount) >= 1", "sum(amount) > 1 AND count(*) > 2", "sum(amount) > 1 OR count(*) > 2",
    "NOT (sum(amount) > 1)", "sum(amount) BETWEEN 1 AND 2", "nullif(count(*), 0)", "coalesce(sum(amount), 0)",
    "greatest(sum(amount), 1)", "least(sum(amount), 1)", "abs(sum(amount))", "round(sum(amount), 2)", "sqrt(sum(amount))", "power(sum(amount), 2)",
    "CASE WHEN count(*) > 0 THEN sum(amount) ELSE 0 END", "IF(count(*) > 0, sum(amount), 0)", "ifnull(sum(amount), 0)",
    "sum(amount) + 1.5", "sum(amount) + NULL", "CASE WHEN count(*) > 0 THEN true ELSE false END",
])
def test_every_formula_form_the_reader_takes_runs_as_written(engine, con, expr):
    """Each operator and function the reader accepts in a select item's formula is run as the request it read."""
    sql = f"SELECT {expr} AS v FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31'"
    reading = engine.read_sql(sql, as_of=AS_OF)
    got = engine.run(reading.request).rows[0][0]
    want = con.execute(sql).fetchone()[0]
    assert got == want if isinstance(got, (bool, type(None), str)) or isinstance(want, (bool, type(None), str)) else got == pytest.approx(want, rel=1e-12)


def test_an_integer_division_in_a_window_formula_is_refused_named(engine):
    """`count(*) // sum(count(*)) OVER ()` would read as `orders // orders@total`, which the engine refuses; the reader
    refuses it first, naming the operator and the formula, instead of returning a request that fails when run."""
    sql = ("SELECT date_trunc('month', order_date) AS m, count(*) // sum(count(*)) OVER () AS share FROM orders "
           "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1")
    with pytest.raises(QueryError, match=r"formula share.*//.*is not allowed"):
        engine.read_sql(sql, as_of=AS_OF)
    with pytest.raises(QueryError, match=r"formula share.*//.*is not allowed"):
        engine.difference_sql(sql, {"measures": ["share"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF})


@pytest.mark.parametrize(("sql_agg", "agg"), [
    ("sum(s)", "sum"), ("count(*)", "count"), ("min(s)", "min"), ("max(s)", "max"), ("avg(s)", "avg"),
    ("median(s)", "median"), ("stddev(s)", "stddev"), ("quantile_cont(s, 0.9)", "quantile(0.9)"),
])
def test_every_nested_aggregate_the_reader_defines_runs_as_written(engine, con, sql_agg, agg):
    """Each aggregate over a view's measure that the reader turns into a nested `define` is accepted and run."""
    sql = (f"SELECT {sql_agg} AS n FROM (SELECT customer_id, sum(amount) AS s FROM orders "
           "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1) t")
    reading = engine.read_sql(sql, as_of=AS_OF)
    if "define" in reading.request:
        assert reading.request["define"]["n"]["agg"] == agg
    else:
        assert reading.request["measures"] == ["median_customer"] or reading.request["measures"] == ["n"]
    assert engine.run(reading.request).rows[0][0] == pytest.approx(con.execute(sql).fetchone()[0], rel=1e-12)


def test_a_view_that_aggregates_is_a_nested_measure(con, engine):
    """An average of each day's sum is the model's nested measure per day (`daily_revenue`), and an average of each
    customer's sum is defined in the request per the entity (`define`: the model has no such measure). The query run
    as it is has the reading's rows: a day's average of orders or an order's average would be other numbers on these
    data; the difference from the defined one to the model's median per customer names both definitions."""
    period = ["2026-01-01", "2026-03-31"]
    daily = ("SELECT avg(s) AS daily_rev FROM (SELECT order_date, sum(amount) AS s FROM orders "
             "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1) t")
    reading = engine.read_sql(daily, as_of=AS_OF)
    assert reading.request == {"measures": ["daily_revenue"], "fill": False, "period": period, "as_of": AS_OF} and reading.gaps == ()
    want = float(con.execute(daily).fetchone()[0])
    got = engine.run(reading.request).rows[0][0]
    assert got == pytest.approx(want, rel=1e-12)
    by_order = float(con.execute("SELECT avg(amount) FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31'").fetchone()[0])
    assert abs(by_order - want) > 1000                                     # an order's average, not a day's average of sums
    result = engine.difference_sql(daily, {"measures": ["daily_revenue"], "period": period, "as_of": AS_OF})
    assert [r[1] for r in result.rows] == ["start: the query", "the query -> its reading: nothing the model reads otherwise", "end: daily_revenue"]
    assert [r[2] for r in result.rows] == pytest.approx([want, 0.0, want], rel=1e-9)

    by_country = ("SELECT country, avg(s) AS avg_customer_revenue FROM (SELECT o.customer_id, c.country, sum(o.amount) AS s "
                  "FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE o.order_date BETWEEN '2026-01-01' AND '2026-03-31' "
                  "GROUP BY 1, 2) t GROUP BY 1")
    reading = engine.read_sql(by_country, as_of=AS_OF)
    assert reading.request == {"measures": ["avg_customer_revenue"],
                               "define": {"avg_customer_revenue": {"agg": "avg", "of": "revenue", "per": "entity"}},
                               "by": ["country"], "fill": False, "period": period, "as_of": AS_OF} and reading.gaps == ()
    want = {r[0]: float(r[1]) for r in con.execute(by_country).fetchall()}
    got = {r[0]: float(r[1]) for r in engine.run(reading.request).rows}
    assert got == pytest.approx(want, rel=1e-12) and None in want and len(want) == 4
    result = engine.difference_sql(by_country, {"measures": ["median_customer"], "by": ["country"], "period": period, "as_of": AS_OF})
    parts = {r[2] for r in result.rows if r[1] == 2}
    assert parts == {"measure: avg_customer_revenue -> median_customer (avg per entity of revenue -> median per entity of revenue)"}
    assert any(n.code == "DEFINED" for n in result.notes)

    counts = ("SELECT count(*) AS active FROM (SELECT customer_id, sum(amount) AS s FROM orders "
              "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1) t")
    reading = engine.read_sql(counts, as_of=AS_OF)
    assert reading.request["define"] == {"active": {"agg": "count", "of": "orders", "per": "entity"}}
    assert engine.run(reading.request).rows[0][0] == con.execute(counts).fetchone()[0]


def test_a_formula_of_aggregates_and_a_filtered_count(engine, con):
    """sum / count is a formula of the request over revenue and orders, compared to aov (its nullif changes nothing);
    count(*) FILTER (WHERE event_type = 'cart') is the model's carts, whose condition is the same."""
    sql = "SELECT sum(amount) / count(*) AS avg_order FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31'"
    reading = engine.read_sql(sql)
    assert reading.request["formulas"] == {"avg_order": "revenue / orders"} and reading.request["measures"] == ["avg_order"]
    result = engine.difference_sql(sql, {"measures": ["aov"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF})
    want = float(con.execute(sql).fetchone()[0])
    assert [r[2] for r in result.rows] == pytest.approx([want, 0, 0, want], rel=1e-9, abs=1e-9)
    assert engine.read_sql("SELECT count(*) FILTER (WHERE event_type = 'cart') FROM events").request == {"measures": ["carts"], "fill": False}


def test_a_query_in_another_dialect(engine, con):
    """Snowflake's SQL, grouped by a select alias: read, and run as sqlglot writes it in DuckDB."""
    sql = "SELECT DATE_TRUNC('MONTH', order_date) AS m, SUM(amount) AS s FROM orders WHERE order_date >= '2026-01-01' AND order_date <= '2026-03-31' GROUP BY m"
    result = engine.difference_sql(sql, {"measures": ["revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}, dialect="snowflake")
    want = dict(con.execute("SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount) FROM orders "
                            "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' GROUP BY 1").fetchall())
    assert {r[0]: r[3] for r in result.rows if r[1] == 0} == pytest.approx({k: float(v) for k, v in want.items()})
    assert all(r[3] == 0 for r in result.rows if r[1] == 1)


@pytest.mark.parametrize(("sql", "request_", "said"), [
    ("SELECT count(*) FROM orders LIMIT 3", None, "the query is not read: LIMIT"),
    ("WITH a AS (SELECT 1) SELECT * FROM a", None, "the view a reads no table by name"),
    ("SELECT avg(s) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t WHERE s > 100", None, "a measure of the view"),
    ("SELECT avg(s * 2) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t", None, "an aggregate of an expression over the view"),
    ("SELECT avg(s) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t HAVING avg(s) > 1", None, "HAVING over the view"),
    ("SELECT avg(s) AS a FROM (SELECT refunded_on, sum(amount) AS s FROM orders GROUP BY 1) t", None, "has empty values"),
    ("SELECT status, sum(amount) FROM orders GROUP BY 1 HAVING sum(amount) > 10 OR sum(amount) < 5", None, "HAVING SUM(amount) > 10 OR SUM(amount) < 5: a condition of one measure against numbers"),
    ("SELECT status, sum(amount) FROM orders GROUP BY 1 HAVING status = 'completed'", None, "HAVING status = 'completed': status is no measure of the query"),
    ("SELECT date_trunc('month', order_date), rank() OVER (ORDER BY sum(amount) DESC) FROM orders GROUP BY 1", None,
     "the window function rank (a calculation over the query's rows): a difference reads a running total"),
    ("SELECT date_trunc('month', order_date), lag(sum(amount)) OVER (ORDER BY date_trunc('month', order_date)) FROM orders GROUP BY 1", None,
     "the window function lag"),
    ("SELECT order_date, sum(sum(amount)) OVER (ORDER BY order_date RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW) FROM orders GROUP BY 1",
     None, "the window function a moving frame"),
    ("SELECT status, sum(sum(amount)) OVER (ORDER BY status) FROM orders GROUP BY 1", None, "a running total in a query with no date key"),
    (("SELECT c.channel, date_trunc('month', o.order_date), sum(sum(o.amount)) OVER (ORDER BY date_trunc('month', o.order_date)) "
      "FROM orders o JOIN campaigns c ON c.campaign_id = o.campaign_id GROUP BY 1, 2"),
     None, "a running total ordered by other than the query's date key (month) or not restarting on each of its other grouping columns"),
    ("SELECT date_trunc('month', order_date), sum(sum(amount)) OVER (ORDER BY 1) FROM orders GROUP BY 1", None,
     "ORDER BY 1, which is not a grouping column of the query"),
    (("SELECT date_trunc('month', order_date), CAST(sum(amount) AS DECIMAL(18, 2)) / sum(sum(amount)) OVER () "
      "FROM orders GROUP BY 1"), None, "a cast in a window calculation"),
    ("SELECT sum(amount) FROM orders UNION ALL SELECT sum(amount) FROM orders", None, "a UNION ALL without a grouping key gives one row per branch"),
    ("SELECT status, sum(amount) FROM orders WHERE status = 'completed' GROUP BY 1 UNION SELECT status, sum(amount) FROM orders GROUP BY 1",
     None, "a UNION (not UNION ALL)"),
    (("SELECT date_trunc('month', order_date), sum(amount) FROM orders WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' "
      "AND status = 'completed' GROUP BY 1 UNION ALL SELECT date_trunc('month', order_date), sum(amount) FROM orders "
      "WHERE order_date BETWEEN '2026-01-01' AND '2026-03-31' AND status = 'refunded' GROUP BY 1"),
     None, "the branches of the UNION ALL give more than one row for 3 keys"),
    (("SELECT status, sum(amount) FROM orders WHERE status IN ('completed', 'refunded') GROUP BY 1 UNION ALL "
      "SELECT status, sum(amount) FROM orders WHERE status = 'refunded' GROUP BY 1"),
     None, "the branches of the UNION ALL are not disjoint"),
    (("SELECT status, sum(amount) FROM orders WHERE status = 'completed' GROUP BY 1 UNION ALL "
      "SELECT status, count(*) FROM orders WHERE status = 'refunded' GROUP BY 1"),
     None, "the branches of the UNION ALL do not select the same rows and measures"),
    ("SELECT status, sum(amount) FROM orders GROUP BY 1 UNION ALL SELECT status, sum(amount) FROM orders GROUP BY 1 LIMIT 3",
     None, "LIMIT (the query keeps only some of its rows)"),
    ("WITH x AS (SELECT * FROM secret_table) SELECT sum(amount) FROM orders", None, "the table secret_table is not in the database"),
    ("WITH x AS (SELECT * FROM read_csv('x.csv')) SELECT sum(amount) FROM orders", None, "a table function"),
    ("SELECT sum(amount * 2) FROM orders", None, "no measure of the model is sum(amount * 2) of orders"),
    ("SELECT amount, count(*) FROM orders GROUP BY amount", None, "the query's rows are by amount of orders, which no dimension of the model is"),
    ("SELECT sum(amount), count(*) FROM orders", None, "the query gives 2 numbers; a difference explains one"),
    ("SELECT sum(amount) FROM orders", {"measures": ["revenue"], "by": ["country"], "as_of": AS_OF}, "the query's rows are by nothing, the request's by country"),
    ("SELECT sum(amount) FROM orders", {"measures": ["revenue"], "totals": True, "as_of": AS_OF}, "the model's request takes no totals"),
    ("SELECT sum(x) FROM nowhere", None, "the table nowhere is not in the database"),
])
def test_what_is_refused_is_named(engine, sql, request_, said):
    with pytest.raises(QueryError, match=said.replace("(", r"\(").replace(")", r"\)").replace("*", r"\*")):
        engine.difference_sql(sql, request_)


@pytest.mark.parametrize(("sql", "hand"), [
    ("WITH done AS (SELECT order_date, amount FROM orders WHERE status = 'completed') SELECT date_trunc('month', order_date) AS m, sum(amount) FROM done GROUP BY 1",
     "SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount) FROM orders WHERE status = 'completed' GROUP BY 1"),
    ("SELECT date_trunc('month', order_date), sum(amount) FROM (SELECT * FROM orders WHERE status = 'completed') t GROUP BY 1",
     "SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount) FROM orders WHERE status = 'completed' GROUP BY 1"),
    ("SELECT date_trunc('month', order_date), sum(amount) FROM orders WHERE customer_id IN (SELECT customer_id FROM customers WHERE country = 'DE') GROUP BY 1",
     "SELECT CAST(date_trunc('month', o.order_date) AS DATE), sum(o.amount) FROM orders o JOIN customers c USING (customer_id) WHERE c.country = 'DE' GROUP BY 1"),
])
def test_a_view_or_a_semi_join_is_read_as_the_drafts_read_it(engine, con, sql, hand):
    """A CTE or a subquery of FROM that only filters, and IN (SELECT ...) of a table keyed by the column: read as the
    drafts read them (a view, a semi-join), the query's numbers compared to the model's; the narrow reader (`extended`
    false, the MCP tool's) refuses them."""
    reading = engine.read_sql(sql)
    assert not reading.gaps and reading.request["measures"] == ["revenue"] and reading.request["by"] == ["month"]
    result = engine.difference_sql(sql, {**reading.request, "as_of": AS_OF})
    want = {k: float(v) for k, v in con.execute(hand).fetchall()}
    cut = {k: float(v) for k, v in known(con, AS_OF).execute(hand).fetchall()}
    assert {r[0]: r[3] for r in result.rows if r[1] == 0} == pytest.approx(want, rel=1e-12)
    assert {r[0]: r[3] for r in result.rows if r[1] == 2} == pytest.approx({k: cut.get(k, 0.0) for k in want}, rel=1e-12)
    # the query has no last day: the rows after as_of, which the model does not read, are a gap with a name, in the first part
    assert len(cut) < len(want) and {r[0]: r[3] for r in result.rows if r[1] == 1} == pytest.approx({k: cut.get(k, 0.0) - v for k, v in want.items()}, abs=1e-6)
    assert any("the query counts the rows of orders dated after as_of, 2026-04-01 (up to " in n for n in result.notes)
    assert not any("no gap explains it" in n for n in result.notes)
    with pytest.raises(QueryError, match="not read in this stage"):
        engine.read_sql(sql, extended=False)


def test_another_database_is_refused():
    with pytest.raises(QueryError, match="needs a DuckDB engine"):
        Engine.from_file(MODEL, dialect="postgres").read_sql("SELECT sum(amount) FROM orders")


def test_the_command_line(con, tmp_path, capsys):
    from maratus.__main__ import main
    path = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in ("orders", "campaigns", "customers"):
        con.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    con.execute("DETACH f")
    (tmp_path / "q.sql").write_text(PAID, encoding="utf-8")
    assert main(["difference-sql", str(MODEL), str(path), "--sql", str(tmp_path / "q.sql"), "--request", json.dumps(REQUEST)]) == 0
    out = capsys.readouterr().out
    assert "start: the query" in out and "filters: status in (completed) removed" in out
