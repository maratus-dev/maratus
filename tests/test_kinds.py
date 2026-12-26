"""A measure's kind: a stock is a level on a
day, never added up over days; a rate is a value per unit, never added up. A daily snapshot of balances declared as a plain
fact, `kind: stock`: by day its sum is the day's total; over a month it would be the sum of 31 totals, refused with the
way out. Each number is checked against SQL written here over the raw rows."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, QueryError, build

MODEL = """
name: kinds
tables:
  customers: {key: customer_id}
entity: {table: customers, key: customer_id, anchor: first_day}
facts:
  # a periodic snapshot: one row per customer and day, the balance at the end of the day
  balances: {table: balances, date: day, entity: customer_id}
  # the same rows as a fact of intervals: a balance holds until the customer's next one
  wallet: {table: balances, from: day, until_next: customer_id, entity: customer_id}
  orders: {table: orders, date: order_date, entity: customer_id}
  customers: {table: customers, date: first_day, entity: customer_id}
measures:
  balance: {fact: balances, agg: sum, expr: amount, kind: stock}
  accounts: {fact: balances, agg: count, kind: stock}
  avg_balance: {fact: balances, agg: avg, expr: amount, kind: stock}
  top_balance: {fact: balances, agg: max, expr: amount, kind: stock}
  held: {fact: wallet, agg: sum, expr: amount}
  held_days: {fact: wallet, agg: sum, expr: amount, read: each_day}
  revenue: {fact: orders, agg: sum, expr: amount}
  price: {fact: orders, agg: avg, expr: price, kind: rate}
  new_customers: {fact: customers, agg: count}
  daily_balance: {agg: avg, of: balance, per: day, description: the average of the days' totals}
  balance_days: {agg: sum, of: balance, per: day, description: stock-days}
  customer_balance: {agg: median, of: balance, per: entity}
"""

START = dt.date(2026, 1, 1)
DAYS = 59                                   # 1 January to 28 February


def _amount(c: int, d: int) -> float:
    return float(c * 100 + (d * 7 + c * 3) % 23)          # a balance that changes from day to day


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INTEGER, first_day DATE)")
    con.execute("CREATE TABLE balances (customer_id INTEGER, day DATE, amount DOUBLE)")
    con.execute("CREATE TABLE orders (customer_id INTEGER, order_date DATE, amount DOUBLE, price DOUBLE)")
    con.execute("INSERT INTO customers VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01'), (3, DATE '2026-01-10')")
    rows = [(c, START + dt.timedelta(days=d), _amount(c, d)) for c in (1, 2, 3) for d in range(DAYS) if not (c == 3 and d < 9)]
    con.executemany("INSERT INTO balances VALUES (?, ?, ?)", rows)
    con.executemany("INSERT INTO orders VALUES (?, CAST(? AS DATE), ?, ?)",
                    [(1, "2026-01-05", 30.0, 10.0), (2, "2026-01-20", 50.0, 25.0), (1, "2026-02-03", 12.0, 4.0), (3, "2026-02-10", 9.0, 3.0)])
    yield con
    con.close()


@pytest.fixture(scope="module")
def engine(con):
    return Engine(build(yaml.safe_load(MODEL)), con=con, check_keys=False)


def _model(**measures: dict) -> dict:
    raw = yaml.safe_load(MODEL)
    raw["measures"].update(measures)
    return raw


def _sql(con, sql: str) -> list[tuple]:
    return [tuple(r) for r in con.execute(sql).fetchall()]


AS_OF = "2026-02-28"


# --- loading

def test_kinds_at_load():
    """flow by default; a state read closing (opening, average) is a stock, one read each_day a flow; a declared kind is kept."""
    m = build(yaml.safe_load(MODEL))
    assert [m.measures[n].kind for n in ("revenue", "balance", "held", "held_days", "price")] == ["flow", "stock", "stock", "flow", "rate"]


@pytest.mark.parametrize("entry, says", [
    ({"fact": "orders", "agg": "sum", "expr": "price", "kind": "rate"}, "kind: rate with agg: sum: a rate"),
    ({"fact": "orders", "agg": "sum", "expr": "amount", "kind": "level"}, "kind must be one of flow, stock, rate"),
    ({"fact": "wallet", "agg": "sum", "expr": "amount", "kind": "flow"}, "kind: flow, but read: closing reads the rows held on a day"),
    ({"fact": "wallet", "agg": "sum", "expr": "amount", "read": "each_day", "kind": "stock"}, "kind: stock, but read: each_day adds up the days"),
    ({"agg": "sum", "of": "balance", "per": "month"}, "a sum of balance, a stock (kind: stock: a level on a day), per month"),
    ({"agg": "sum", "of": "held", "per": "week"}, "a sum of held, a stock (read: closing: a level on a day), per week"),
    ({"agg": "sum", "of": "price", "per": "entity"}, "a sum of price, a rate"),
    ({"expr": "revenue", "kind": "flow"}, "unknown key"),          # only a base measure says its kind
])
def test_what_loading_refuses(entry, says):
    with pytest.raises(ModelError) as e:
        build(_model(x=entry))
    assert says in str(e.value)


def test_what_loading_takes():
    """A stock summed over entities, or per day (stock-days), averaged or maxed per month: each means something."""
    m = build(_model(a={"agg": "sum", "of": "balance", "per": "entity"}, b={"agg": "avg", "of": "held", "per": "month"},
                     c={"agg": "max", "of": "balance", "per": "month"}, d={"agg": "sum", "of": "held", "per": "day"},
                     e={"fact": "wallet", "agg": "avg", "expr": "amount", "kind": "rate"}))
    assert {"a", "b", "c", "d", "e"} <= set(m.measures)


# --- a request

def test_a_stock_by_day_is_the_days_total(engine, con):
    r = engine.run({"measures": ["balance", "accounts"], "by": ["day"], "period": ["2026-01-08", "2026-01-11"], "as_of": AS_OF})
    want = _sql(con, "SELECT day, sum(amount), count(*) FROM balances WHERE day BETWEEN '2026-01-08' AND '2026-01-11' GROUP BY 1 ORDER BY 1")
    assert [tuple(row) for row in r.rows] == want
    assert want[1][2] == 2 and want[2][2] == 3          # customer 3 comes on 10 January


def test_a_stock_of_one_day_without_a_key(engine, con):
    r = engine.run({"measures": ["balance"], "period": ["2026-02-14", "2026-02-14"], "as_of": AS_OF})
    assert r.rows[0][0] == _sql(con, "SELECT sum(amount) FROM balances WHERE day = '2026-02-14'")[0][0]


@pytest.mark.parametrize("req, where", [
    ({"measures": ["balance"], "by": ["month"]}, "a row of the answer holds several days"),
    ({"measures": ["accounts"], "by": ["week"]}, "its count would add up"),
    ({"measures": ["balance"], "period": ["2026-01-01", "2026-01-31"]}, "a row of the answer holds several days"),
    ({"measures": ["balance"], "by": ["day"], "period": ["2026-01-01", "2026-01-03"], "totals": True}, "the totals row holds several days"),
    ({"measures": ["balance@D7"], "by": ["cohort_month"]}, "a row of the answer holds several days"),
    ({"measures": ["customer_balance"], "by": ["month"]}, "a row of the answer holds several days"),     # each customer's sum over the month
])
def test_a_stock_summed_over_days_is_refused(engine, req, where):
    with pytest.raises(QueryError) as e:
        engine.run({**req, "as_of": AS_OF})
    assert "balance is a stock (kind: stock" in str(e.value) or "accounts is a stock (kind: stock" in str(e.value)
    assert where in str(e.value)
    assert "Break it down by day, take avg, min or max of it" in str(e.value) and "with read: closing" in str(e.value)
    assert "has one date per week, month or year, say so (`grain: year`" in str(e.value)


def test_what_the_refusal_advises_gives_the_level(engine, con):
    """By month: the average and the largest level of the days, the average of the days' totals (nested per day: each
    group one day), the stock-days, and the level on the month's last day read through the fact of intervals."""
    r = engine.run({"measures": ["avg_balance", "top_balance", "daily_balance", "balance_days", "held", "held_days"], "by": ["month"],
                    "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF})
    want = _sql(con, """
        WITH d AS (SELECT date_trunc('month', day)::DATE AS m, day, sum(amount) AS t FROM balances GROUP BY 1, 2),
             l AS (SELECT m, max(day) AS last FROM d GROUP BY 1)
        SELECT b.m, b.a, b.x, (SELECT avg(t) FROM d WHERE d.m = b.m), (SELECT sum(t) FROM d WHERE d.m = b.m),
               (SELECT t FROM d JOIN l ON d.day = l.last WHERE l.m = b.m), b.s
        FROM (SELECT date_trunc('month', day)::DATE AS m, avg(amount) AS a, max(amount) AS x, sum(amount) AS s FROM balances GROUP BY 1) b
        ORDER BY 1""")
    assert [tuple(row) for row in r.rows] == [tuple(pytest.approx(v) if isinstance(v, float) else v for v in w) for w in want]
    assert want[0][4] > 20 * want[0][5]                 # a month of totals is not the level: what a sum by month would have given


def test_a_window_over_a_stock_is_refused(engine):
    with pytest.raises(QueryError) as e:
        engine.run({"measures": ["balance@last(7, day)"], "by": ["day"], "as_of": AS_OF})
    assert "balance@last(7, day): a window adds up a stock's days; balance is a stock (kind: stock" in str(e.value)
    engine.run({"measures": ["avg_balance@last(7, day)"], "by": ["day"], "period": ["2026-02-01", "2026-02-02"], "as_of": AS_OF})


@pytest.mark.parametrize("formula, along", [("running(balance)", "day"), ("running(held)", "month"), ("payback(held, 1000)", "month"),
                                            ("running(daily_balance + 0)", "month")])
def test_a_running_sum_of_a_stock_is_refused(engine, formula, along):
    with pytest.raises(QueryError) as e:
        engine.run({"measures": ["f"], "formulas": {"f": formula}, "by": [along], "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF})
    assert "(...): adds up" in str(e.value) and f"along {along}" in str(e.value) and "is a stock (" in str(e.value)


def test_a_running_sum_of_a_flow_is_taken(engine, con):
    r = engine.run({"measures": ["f"], "formulas": {"f": "running(revenue)"}, "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF})
    assert [row[1] for row in r.rows] == [80.0, 101.0]


def test_a_definition_of_the_request_is_checked_as_the_model_is(engine):
    with pytest.raises(QueryError) as e:
        engine.run({"measures": ["x"], "define": {"x": {"agg": "sum", "of": "balance", "per": "month"}}, "by": ["quarter"], "as_of": AS_OF})
    assert "a sum of balance, a stock (kind: stock: a level on a day), per month" in str(e.value)
