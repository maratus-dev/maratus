"""The shapes of a query the draft reads since 16 Dec 2026 (docs/design/drafts.md): a view that aggregates (a nested
measure), a subquery in a condition (a semi-join), the fact's table joined to itself by its key (a role), a moving
frame (a window over dates); and the command line's log read from a database. Each read query is a control (the query
itself is the reference); the numbers are also checked against SQL written here, and what is not read says why."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from conftest import DATA

from maratus import Engine
from maratus.__main__ import main
from maratus.drafts import draft

LOG = Path(__file__).resolve().parents[1] / "examples" / "shop" / "queries.jsonl"


@pytest.fixture(scope="module")
def shop_db():
    """A connection of its own: a draft reads the tables a database holds (information_schema), and tests that put their
    own tables into the session's `con` (campaigns_x, chg_*, ...) changed what it drafted, by the order the worker ran them in."""
    c = duckdb.connect()
    c.execute(DATA)
    yield c
    c.close()


@pytest.fixture(scope="module")
def shop(shop_db):
    return draft(LOG, shop_db)


def _draft(shop_db, sqls, author="erin"):
    return draft([{"query": s, "user_name": author} for s in sqls], shop_db)


def _ok(d, n):
    assert d.ok and len(d.model.get("controls") or {}) == n, (dict(d.skipped), str(d.reconciliation), d.dropped)


@pytest.fixture()
def shop2():
    """The shop's tables in a connection of their own, with parcels each pointing at another (a parent parcel) and a
    table of segments one of whose b2b rows has no customer."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("""CREATE TABLE parcels AS SELECT order_id AS parcel_id, CASE WHEN order_id % 3 = 0 THEN order_id - 1 END AS parent_id, order_date, amount,
                                                 status FROM orders;
                 CREATE TABLE loose_segments AS SELECT * FROM customer_segments UNION ALL SELECT NULL, 'b2b';
                 CREATE TABLE payments AS SELECT order_id, order_date, order_date + CAST(order_id % 9 AS INTEGER) AS paid_on, amount, status FROM orders""")
    return c


# a view that aggregates: nested measures

def test_a_view_that_aggregates_is_a_nested_measure(shop, shop_db):
    """erin's average revenue of a customer (query 42 of the shop's log, from a CTE of each customer's sum) is the
    model's nested measure per entity; its control gives the query's number, and the number is the average of the
    customers' sums written here, not the average order (which a reading of the view's rows as orders would give)."""
    assert shop.model["measures"]["avg_customer_revenue"] == {"agg": "avg", "of": "sum_amount", "per": "entity"}
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert outcomes["q42_avg_customer_revenue"].ok
    got = Engine(shop.built, con=shop_db).run({"measures": ["avg_customer_revenue"]}).rows[0][0]
    want, per_order = shop_db.execute("SELECT avg(s), (SELECT avg(amount) FROM orders) FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1)").fetchone()
    assert got == pytest.approx(want, rel=1e-12) and abs(want - per_order) > 1
    assert "read as nested measures per customer_id" in shop.said[("controls", "q42_avg_customer_revenue")].why


def test_a_nested_measure_by_a_key_of_the_view_with_its_conditions_and_a_formula(shop_db):
    """The view's keys the query keeps are the request's `by`, the others its `per`; the view's WHERE is a rule of the
    measure; a view's formula (each customer's average order) is a measure the nested one aggregates; count(*) over the
    view counts its groups; a day of the fact's date is `per: day`."""
    d = _draft(shop_db, [
        ("SELECT country, median(s) AS median_spent, max(s) AS top_spent FROM (SELECT c.country, o.customer_id, sum(o.amount) AS s FROM orders o "
         "JOIN customers c ON c.customer_id = o.customer_id WHERE o.status <> 'refunded' GROUP BY 1, 2) t GROUP BY country"),
        "SELECT count(*) AS active_customers, avg(r) AS customer_aov FROM (SELECT customer_id, sum(amount) / count(*) AS r FROM orders GROUP BY customer_id)",
        "SELECT avg(n) AS orders_per_day FROM (SELECT order_date, count(*) AS n FROM orders WHERE order_date >= DATE '2026-02-01' GROUP BY 1) d",
    ])
    _ok(d, 3)
    m = d.model["measures"]
    assert m["customer_aov"] == {"agg": "avg", "of": "r", "per": "customer_id"} and m["r"] == {"expr": "sum_amount / count_orders"}
    assert m["active_customers"] == {"agg": "count", "of": "count_orders", "per": "customer_id"}
    assert m["orders_per_day"] == {"agg": "avg", "of": "count_orders", "per": "day"}
    assert m["median_spent"] == {"expr": "median_sum_amount_per_customer_id@status_not_refunded"}
    assert d.model["controls"]["q1_median_spent_top_spent"]["request"]["by"] == ["country"]
    e = Engine(d.built, con=shop_db)
    got = sorted(e.run({"measures": ["median_spent"], "by": ["country"]}).rows, key=repr)
    want = sorted(shop_db.execute("""SELECT country, median(s) FROM (SELECT c.country, o.customer_id, sum(o.amount) AS s FROM orders o
                                 JOIN customers c USING (customer_id) WHERE o.status <> 'refunded' GROUP BY 1, 2) GROUP BY 1""").fetchall(), key=repr)
    assert [r[0] for r in got] == [r[0] for r in want] and [r[1] for r in got] == pytest.approx([r[1] for r in want], rel=1e-12)


@pytest.mark.parametrize(("sql", "why"), [
    ("SELECT avg(s) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t WHERE s > 100", "a measure of the view"),
    ("SELECT avg(s * 2) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t", "an aggregate of an expression"),
    ("SELECT count(DISTINCT s) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t", "a nested measure takes"),
    ("SELECT customer_id, avg(s) AS a FROM (SELECT customer_id, sum(amount) AS s FROM orders GROUP BY 1) t GROUP BY 1", "nothing to aggregate over"),
    (("SELECT avg(s) AS a FROM (SELECT g.agency, sum(o.amount) AS s FROM orders o JOIN campaigns k ON k.campaign_id = o.campaign_id "
      "LEFT JOIN agencies g ON g.agency_id = k.agency_id GROUP BY 1) t"), "LEFT JOIN"),
    ("SELECT avg(s) AS a FROM (SELECT refunded_on, sum(amount) AS s FROM orders GROUP BY 1) t", "has empty values"),
])
def test_what_a_nested_measure_does_not_read(shop_db, sql, why):
    """A condition on the view's measure is its HAVING; an empty key is a group in SQL and in none of a nested measure
    (orders mostly have no refund day): each named, not read."""
    d = _draft(shop_db, [sql])
    assert not d.model.get("controls") and why in dict(d.skipped)[1], dict(d.skipped)


# a subquery in a condition: semi-joins

def test_a_semi_join_is_a_join_and_a_filter(shop_db):
    """IN of a table keyed by the column (customers of Germany) is a filter on its dimension; EXISTS through a bridge (a
    customer in several segments) passes when one of the rows passes; IN of the bridge alone asks for a row of it."""
    d = _draft(shop_db, [
        "SELECT count(*) AS orders FROM orders WHERE customer_id IN (SELECT customer_id FROM customers WHERE country = 'DE')",
        "SELECT status, sum(amount) AS revenue FROM orders o WHERE EXISTS (SELECT 1 FROM customer_segments s WHERE s.customer_id = o.customer_id AND s.segment = 'vip') GROUP BY 1",
        "SELECT count(*) AS orders FROM orders WHERE customer_id IN (SELECT customer_id FROM customer_segments)",
    ])
    _ok(d, 3)
    controls = {n: c["request"] for n, c in d.model["controls"].items()}
    assert controls["q1_orders"]["filters"] == {"country": ["DE"]}
    assert controls["q3_orders"]["filters"] == {"customer_id": {"empty": False}}
    assert d.model["tables"]["customer_segments"] == {"bridge": "customer_id"}
    got = dict(Engine(d.built, con=shop_db).run({"measures": ["revenue"], "by": ["status"]}).rows)
    want = dict(shop_db.execute("""SELECT status, sum(amount) FROM orders WHERE customer_id IN (SELECT customer_id FROM customer_segments WHERE segment = 'vip')
                               GROUP BY 1""").fetchall())
    assert got == pytest.approx(want, rel=1e-12)


def test_not_in_through_a_bridge_is_none_of_the_rows(shop, shop_db):
    """erin's buyers outside b2b (query 31): customers none of whose segments is b2b, also those in none; the modifier
    is `{not: [b2b], every: true}` and the customer present. Without `every` a customer in b2b and in vip would count:
    on these data that is another number, so the reading is told from the plausible wrong one."""
    assert shop.model["modifiers"]["segment_not_b2b"] == {"filters": {"segment": {"not": ["b2b"], "every": True}, "customer_id": {"empty": False}}}
    assert shop.model["measures"]["buyers_not_b2b"] == {"expr": "buyers@segment_not_b2b"}
    assert {o.name: o for o in shop.reconciliation.outcomes}["q31_buyers_not_b2b"].ok
    right, wrong = shop_db.execute("""SELECT
        (SELECT count(DISTINCT customer_id) FROM orders WHERE customer_id NOT IN (SELECT customer_id FROM customer_segments WHERE segment = 'b2b')),
        (SELECT count(DISTINCT o.customer_id) FROM orders o LEFT JOIN customer_segments s USING (customer_id) WHERE s.segment IS DISTINCT FROM 'b2b')""").fetchone()
    assert right != wrong
    e = Engine(shop.built, con=shop_db)
    assert e.run({"measures": ["buyers"], "filters": {"segment": {"not": ["b2b"]}}}).rows[0][0] == wrong
    assert e.run({"measures": ["buyers_not_b2b"]}).rows[0][0] == right


def test_not_exists_and_the_traps_of_not_in(shop2):
    """NOT EXISTS of the bridge alone: the orders of customers in no segment; NOT IN of a list with an empty value keeps
    no row in SQL, and is refused with the reason; a NOT IN whose condition is not one column equal to values is named."""
    d = _draft(shop2, [
        "SELECT count(*) AS orders FROM orders o WHERE NOT EXISTS (SELECT 1 FROM customer_segments s WHERE s.customer_id = o.customer_id)",
        "SELECT count(*) AS orders_b FROM orders WHERE customer_id NOT IN (SELECT customer_id FROM loose_segments WHERE segment = 'b2b')",
        "SELECT count(*) AS orders_c FROM orders WHERE customer_id NOT IN (SELECT customer_id FROM customer_segments WHERE segment <> 'b2b')",
        "SELECT count(*) AS orders_d FROM orders WHERE customer_id IN (SELECT customer_id FROM customers WHERE country = 'DE') OR amount > 100",
        "SELECT count(*) AS orders_e FROM orders o WHERE EXISTS (SELECT 1 FROM orders p WHERE p.customer_id = o.customer_id AND p.order_date < o.order_date)",
    ])
    _ok(d, 1)
    assert [m["filters"] for m in d.model["modifiers"].values()] == [{"customer_id": {"empty": True}}]     # the one query of orders: a rule of it
    assert shop2.execute("SELECT count(*) FROM orders WHERE customer_id NOT IN (SELECT customer_id FROM loose_segments WHERE segment = 'b2b')").fetchone()[0] == 0
    why = dict(d.skipped)
    assert "the subquery gives an empty customer_id" in why[2] and "one column equal to values" in why[3]
    assert "a subquery inside a condition" in why[4] and "a row against other rows" in why[5]


# the fact's table joined to itself

def test_the_fact_s_table_joined_to_itself_by_its_key_is_a_role(shop2):
    """A parcel and the parcel it belongs to: a role of the table (`parent_parcels`), the parcels counted keeping the
    table's name; a self-join by a column that is no key relates a row to other rows, and is named."""
    d = _draft(shop2, [
        "SELECT p.status AS parent_status, count(*) AS parcels, sum(o.amount) AS amount FROM parcels o LEFT JOIN parcels p ON p.parcel_id = o.parent_id GROUP BY 1",
        "SELECT count(*) AS n FROM parcels o JOIN parcels p ON p.status = o.status",
    ])
    _ok(d, 1)
    assert d.model["tables"]["parent_parcels"] == {"table": "parcels", "key": "parcel_id"}
    assert d.model["facts"]["parcels"]["joins"] == {"parent_parcels": "parent_id"}
    assert d.model["dimensions"]["parent_status"] == {"table": "parent_parcels", "expr": "status"}
    got = sorted(Engine(d.built, con=shop2).run({"measures": ["parcels", "amount"], "by": ["parent_status"]}).rows, key=repr)
    want = sorted(shop2.execute("SELECT p.status, count(*), sum(o.amount) FROM parcels o LEFT JOIN parcels p ON p.parcel_id = o.parent_id GROUP BY 1").fetchall(), key=repr)
    assert [r[:2] for r in got] == [r[:2] for r in want] and [r[2] for r in got] == pytest.approx([r[2] for r in want], rel=1e-12)
    assert "unique on neither side" in dict(d.skipped)[2]


# a moving frame

def test_a_moving_frame_is_a_window_over_dates(shop_db):
    """A range of 7 days up to each day: the sum of a count is `orders@last(7, day)`, the average of a day's revenue the
    nested measure per day over the window; 3 months of rows (consecutive months) per status: the nested maximum per
    month over the window. Each control gives the query's numbers."""
    d = _draft(shop_db, [
        ("SELECT order_date, sum(amount) AS revenue, avg(sum(amount)) OVER (ORDER BY order_date RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW) AS avg_7d, "
         "sum(count(*)) OVER (ORDER BY order_date RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW) AS orders_7d FROM orders GROUP BY 1"),
        ("SELECT date_trunc('month', order_date) AS month, status, count(*) AS orders, max(count(*)) OVER (PARTITION BY status ORDER BY date_trunc('month', order_date) "
         "ROWS 2 PRECEDING) AS best_3m FROM orders GROUP BY 1, 2"),
    ])
    _ok(d, 2)
    controls = {n: c["request"] for n, c in d.model["controls"].items()}
    assert controls["q1_revenue"]["formulas"] == {"avg_7d": "avg_sum_amount_per_day@last(7, day)", "orders_7d": "orders@last(7, day)"}
    assert controls["q2_orders"]["formulas"] == {"best_3m": "max_count_orders_per_month@last(3, month)"}
    assert d.model["measures"]["avg_sum_amount_per_day"] == {"agg": "avg", "of": "revenue", "per": "day"}


def test_a_moving_frame_of_rows_over_missing_days_or_after_a_period_start_is_named(shop, shop_db):
    """erin's moving average of 7 rows (query 40): the shop has a day without orders, so 7 rows are 8 days there; a frame
    that starts with the query's period reads no day before it, the model's window does."""
    gaps = shop_db.execute("""SELECT count(*) FROM (SELECT order_date d, lag(order_date) OVER (ORDER BY order_date) p FROM (SELECT DISTINCT order_date FROM orders))
                          WHERE d <> p + 1""").fetchone()[0]
    assert gaps == 1 and "1 row of the query comes after a day without rows" in dict(shop.skipped)[40]
    d = _draft(shop_db, [("SELECT order_date, count(*) AS n, sum(count(*)) OVER (ORDER BY order_date RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW) "
                      "AS n7 FROM orders WHERE order_date >= DATE '2026-02-01' GROUP BY 1")])
    assert "reads the days before the period" in dict(d.skipped)[1]
    # the model's window has a row on the day without orders too (0 of them, the week's sum): without count(*) nothing leaves it out
    d = _draft(shop_db, [("SELECT order_date, sum(amount) AS a, sum(sum(amount)) OVER (ORDER BY order_date RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW) "
                          "AS a7 FROM orders GROUP BY 1")])
    assert "a moving frame in a query without count(*)" in dict(d.skipped)[1]


# the command line

def test_the_command_line_reads_a_log_from_a_database(tmp_path, monkeypatch):
    """`draft DATABASE --history postgres=...`: the log through the connection the option names, the tables from the
    DuckDB file; the connection here answers as pg_stat_statements does."""
    import maratus.__main__ as cli
    db = tmp_path / "shop.duckdb"
    c = duckdb.connect(str(db))
    c.execute(DATA)
    c.close()

    class Log:
        def __init__(self):
            self.sql = []
            self.description = [("query",), ("rolname",), ("calls",), ("queryid",)]

        def cursor(self):
            return self

        def execute(self, sql):
            self.sql.append(sql)

        def fetchall(self):
            return [("SELECT status, count(*) AS orders FROM orders GROUP BY status", "ann", 40, "-12")]
    seen: list[tuple[str, str]] = []
    log = Log()
    monkeypatch.setattr(cli, "_history_connection", lambda source, where: seen.append((source, where)) or log)
    out = tmp_path / "draft"
    assert main(["draft", str(db), "--history", "postgres=host=127.0.0.1 dbname=shop", "--out", str(out)]) == 0
    assert seen == [("postgres", "host=127.0.0.1 dbname=shop")] and "pg_stat_statements" in log.sql[0]
    assert "q1_orders" in (out / "model.yaml").read_text(encoding="utf-8")
    assert main(["draft", str(db), "--history", "mysql=x"]) == 2
    assert main(["draft", "log.jsonl", str(db), "--history", "postgres=x"]) == 2


# other readings of one query

def test_other_readings_of_one_query_are_computed_never_verified(shop2):
    """Net revenue of February by the order's day: the draft also computes it without its rule (gross) and dated by the
    other date of the table (paid), each against SQL by hand and each another number on these data; they are in the
    report only, not in the model and not controls."""
    feb = "BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'"
    d = _draft(shop2, [f"SELECT sum(amount) AS revenue FROM payments WHERE status <> 'refunded' AND order_date {feb}"])
    _ok(d, 1)
    (r,) = d.readings

    def hand(where):
        return shop2.execute(f"SELECT sum(amount) FROM payments WHERE {where}").fetchone()[0]
    net, gross, paid = hand(f"status <> 'refunded' AND order_date {feb}"), hand(f"order_date {feb}"), hand(f"status <> 'refunded' AND paid_on {feb}")
    assert len({round(net, 2), round(gross, 2), round(paid, 2)}) == 3
    others = dict(r.others)
    (rule,) = [k for k in others if k.startswith("without the rule")]
    assert r.value == pytest.approx(net, rel=1e-12) and others[rule] == pytest.approx(gross, rel=1e-12)
    assert others["dated by `paid_on`"] == pytest.approx(paid, rel=1e-12)
    assert "## Other readings" in d.report() and "dated by `paid_on`" in d.report()
    assert "paid_on" not in d.yaml() and len(d.model["controls"]) == 1
