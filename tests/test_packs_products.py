"""The packs of a marketplace, a mobile app and a store's funnels: each on synthetic tables whose names and columns are not
the pack's, mapped to them, and every measure compared with SQL written by hand on those tables. The data tells the right
answer from a plausible wrong one: `lines` has a column `amount` that is not the pack's `amount` (refunds are not netted
in it), buyers return after months (12-month windows differ from a month's), and a funnel's steps come in the wrong order
or too late for some customers."""
from __future__ import annotations

import pytest
from test_packs import same

from maratus import Engine, build
from maratus.extend import packs

DATA = """
CREATE OR REPLACE TABLE shoppers AS
SELECT s AS shopper_no, CAST(NULL AS DATE) AS first_buy FROM range(1, 501) t(s);

-- 515 days of item lines: price in cents, refunded cents (most empty), the fee kept; `amount` is not the price
CREATE OR REPLACE TABLE item_lines AS
SELECT l AS line_no, DATE '2025-01-01' + CAST(hash(l, 1) % 515 AS INTEGER) AS bought,
       1 + CAST(hash(l, 2) % 500 AS INTEGER) AS shopper, 1 + CAST(hash(l, 3) % 40 AS INTEGER) AS stall_no,
       CAST(500 + hash(l, 4) % 9000 AS INTEGER) AS cents,
       CASE WHEN hash(l, 5) % 7 = 0 THEN CAST(hash(l, 6) % 400 AS INTEGER) END AS returned,
       CAST(50 + hash(l, 7) % 900 AS INTEGER) AS cut,
       CAST(99999 AS INTEGER) AS amount, CASE hash(l, 8) % 3 WHEN 0 THEN 'toys' WHEN 1 THEN 'art' ELSE 'home' END AS kind
FROM range(1, 3001) t(l);
CREATE OR REPLACE TABLE shoppers AS
SELECT shopper AS shopper_no, min(bought) AS first_buy FROM item_lines GROUP BY shopper;
CREATE OR REPLACE TABLE stalls AS
SELECT s AS stall_no, CASE WHEN s % 3 = 0 THEN 'DE' ELSE 'FR' END AS land FROM range(1, 41) t(s);

-- an app: people and the day each got it, and their sessions on the days after (day 1 often, later less)
CREATE OR REPLACE TABLE people AS
SELECT p AS uid, DATE '2026-01-01' + CAST(hash(p, 11) % 60 AS INTEGER) AS got_app,
       CASE WHEN p % 3 = 0 THEN 'ios' ELSE 'android' END AS os, CASE WHEN p % 5 = 0 THEN 'DE' ELSE 'US' END AS land
FROM range(1, 301) t(p);
CREATE OR REPLACE TABLE visits AS
SELECT p.uid, CAST(p.got_app + CAST(hash(p.uid, k, 12) % (1 + k * 4) AS INTEGER) AS TIMESTAMP)
              + to_seconds(CAST(hash(p.uid, k, 13) % 86400 AS BIGINT)) AS began,
       CAST(30 + hash(p.uid, k, 14) % 1800 AS INTEGER) AS secs
FROM people p, range(0, 14) r(k) WHERE hash(p.uid, k, 15) % 3 <> 0;

-- a store: customers and their events; a path of steps that may stop, be out of order or take over a day
CREATE OR REPLACE TABLE members AS
SELECT m AS member_no, DATE '2026-01-01' + CAST(hash(m, 21) % 20 AS INTEGER) AS seen FROM range(1, 601) t(m);
CREATE OR REPLACE TABLE clicks AS
SELECT m.member_no AS who, CAST(m.seen AS TIMESTAMP) + INTERVAL 10 HOUR
           + to_minutes(CAST(s.n * (60 + hash(m.member_no, s.n, 22) % 700) AS BIGINT))
           - to_minutes(CASE WHEN hash(m.member_no, s.n, 23) % 11 = 0 THEN 3000 ELSE 0 END) AS moment,
       s.action, CASE WHEN m.member_no % 2 = 0 THEN 'web' ELSE 'app' END AS platform
FROM members m, (VALUES (0, 'view_item'), (1, 'add_to_cart'), (2, 'begin_checkout'), (3, 'purchase')) s(n, action)
WHERE hash(m.member_no, s.n, 24) % (2 + s.n) <> 0;
"""
NAMES = ["shoppers", "item_lines", "stalls", "people", "visits", "members", "clicks"]
MARKET = {"sales": "item_lines", "sales.sold_on": "bought", "sales.buyer_id": "shopper", "sales.seller_id": "stall_no",
          "sales.amount": "cents / 100.0", "sales.refunded": "returned / 100.0", "sales.fee": "cut / 100.0", "sales.category": "kind",
          "buyers": "shoppers", "buyers.buyer_id": "shopper_no", "buyers.first_purchase_on": "first_buy",
          "sellers": "stalls", "sellers.seller_id": "stall_no", "sellers.country": "land"}
APP = {"sessions": "visits", "sessions.user_id": "uid", "sessions.started_at": "began", "sessions.duration_seconds": "secs",
       "users": "people", "users.user_id": "uid", "users.installed_on": "got_app", "users.platform": "os", "users.country": "land"}
STORE = {"events": "clicks", "events.customer_id": "who", "events.event_time": "moment", "events.event_name": "action",
         "customers": "members", "customers.customer_id": "member_no", "customers.first_seen_on": "seen"}
MONTHS = """WITH m AS (SELECT CAST(x AS DATE) AS m, CAST(x + INTERVAL 1 MONTH AS DATE) - 1 AS e
                       FROM range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 MONTH) t(x))"""
PERIOD = ["2026-01-01", "2026-04-30"]
AS_OF = "2026-05-31"


@pytest.fixture()
def run(con, backend):
    """The rows of a request to a model on the pack tables, on every database that is reachable."""
    con.execute(DATA)
    tables = backend.load(NAMES)

    def _run(model, request: dict) -> list[tuple]:
        return backend.query(Engine(model, tables, dialect=backend.name).sql(request))
    return _run


def test_the_packs_ship_with_the_library():
    assert {"marketplace", "mobile_app", "store_funnels"} <= set(packs())


def test_the_marketplace_pack_by_month(run, con):
    """GMS nets refunds and reads the price, not the column `amount`; active buyers are of the 12 months up to the month's
    end, not the month's."""
    model = build({"extends": "marketplace", "map": MARKET})
    got = run(model, {"measures": ["gmv", "marketplace_revenue", "take_rate", "items_sold", "buyers", "sellers", "active_buyers",
                                   "active_sellers", "gmv_per_buyer", "new_buyers"], "by": ["month"], "period": PERIOD, "as_of": AS_OF})
    want = con.execute(MONTHS + """,
        s AS (SELECT m.m, sum(cents / 100.0 - coalesce(returned / 100.0, 0)) g, sum(cut / 100.0) f, count(*) n,
                     count(DISTINCT shopper) b, count(DISTINCT stall_no) st
              FROM m JOIN item_lines ON bought BETWEEN m.m AND m.e GROUP BY 1),
        y AS (SELECT m.m, count(DISTINCT shopper) b, count(DISTINCT stall_no) st FROM m
              JOIN item_lines ON bought > m.e - INTERVAL 12 MONTH AND bought <= m.e GROUP BY 1),
        c AS (SELECT CAST(date_trunc('month', first_buy) AS DATE) m, count(*) n FROM shoppers GROUP BY 1)
        SELECT s.m, s.g, s.f, s.f / s.g, s.n, s.b, s.st, y.b, y.st, s.g / s.b, coalesce(c.n, 0)
        FROM s JOIN y USING (m) LEFT JOIN c ON c.m = s.m""").fetchall()
    assert all(r[7] > r[5] for r in want), want      # the year's buyers are more than the month's
    same(got, want)


def test_the_marketplace_pack_by_the_seller_s_country_and_category(run, con):
    model = build({"extends": "marketplace", "map": MARKET})
    got = run(model, {"measures": ["gmv", "take_rate"], "by": ["seller_country", "category"], "period": PERIOD, "as_of": AS_OF})
    want = con.execute("""SELECT land, kind, sum(cents / 100.0 - coalesce(returned / 100.0, 0)),
                                 sum(cut / 100.0) / sum(cents / 100.0 - coalesce(returned / 100.0, 0))
                          FROM item_lines JOIN stalls USING (stall_no) WHERE bought BETWEEN DATE '2026-01-01' AND DATE '2026-04-30'
                          GROUP BY 1, 2""").fetchall()
    same(got, want)


def test_the_mobile_app_pack_by_day(run, con):
    """DAU, WAU, MAU and DAU/MAU of the day, installs and sessions per user, per day."""
    model = build({"extends": "mobile_app", "map": APP})
    got = run(model, {"measures": ["active_users", "wau", "mau", "stickiness", "sessions", "sessions_per_user", "session_seconds", "installs"],
                      "by": ["day"], "period": ["2026-02-10", "2026-02-20"], "as_of": AS_OF})
    want = con.execute("""
        WITH d AS (SELECT CAST(x AS DATE) d FROM range(DATE '2026-02-10', DATE '2026-02-21', INTERVAL 1 DAY) t(x))
        SELECT d.d,
          (SELECT count(DISTINCT uid) FROM visits WHERE CAST(began AS DATE) = d.d),
          (SELECT count(DISTINCT uid) FROM visits WHERE CAST(began AS DATE) BETWEEN d.d - 6 AND d.d),
          (SELECT count(DISTINCT uid) FROM visits WHERE CAST(began AS DATE) BETWEEN d.d - 29 AND d.d),
          (SELECT count(DISTINCT uid) FROM visits WHERE CAST(began AS DATE) = d.d)
            / (SELECT count(DISTINCT uid) FROM visits WHERE CAST(began AS DATE) BETWEEN d.d - 29 AND d.d),
          (SELECT count(*) FROM visits WHERE CAST(began AS DATE) = d.d),
          (SELECT count(*) / count(DISTINCT uid) FROM visits WHERE CAST(began AS DATE) = d.d),
          (SELECT avg(secs) FROM visits WHERE CAST(began AS DATE) = d.d),
          (SELECT count(*) FROM people WHERE got_app = d.d)
        FROM d""").fetchall()
    same(got, want)


def test_the_mobile_app_pack_average_daily_users_and_retention_by_cohort(run, con):
    model = build({"extends": "mobile_app", "map": APP})
    got = run(model, {"measures": ["average_dau"], "by": ["month"], "period": PERIOD, "as_of": AS_OF})
    want = con.execute("""SELECT CAST(date_trunc('month', d) AS DATE), avg(n) FROM
        (SELECT CAST(began AS DATE) d, count(DISTINCT uid) n FROM visits WHERE CAST(began AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-04-30'
         GROUP BY 1) GROUP BY 1""").fetchall()
    same(got, want)
    got = run(model, {"measures": ["installs", "retention@DAY1", "retention@DAY7"], "by": ["cohort_month"], "cohort": ["2026-01-01", "2026-02-28"],
                      "as_of": AS_OF})
    want = con.execute("""
        WITH c AS (SELECT uid, got_app, CAST(date_trunc('month', got_app) AS DATE) m FROM people WHERE got_app <= DATE '2026-02-28'),
             a AS (SELECT DISTINCT uid, CAST(began AS DATE) - got_app AS age FROM visits JOIN c USING (uid))
        SELECT c.m, count(*),
          (SELECT count(*) FROM a JOIN c k USING (uid) WHERE k.m = c.m AND age = 1) / count(*),
          (SELECT count(*) FROM a JOIN c k USING (uid) WHERE k.m = c.m AND age = 7) / count(*)
        FROM c GROUP BY 1""").fetchall()
    assert all(r[2] > r[3] > 0 for r in want), want
    same(got, want)


def _reached(n: int, within: str = "INTERVAL 1 DAY") -> str:
    """Customers who reached step n of the funnel, in order within a day of a first step, by hand."""
    steps = ["view_item", "add_to_cart", "begin_checkout", "purchase"]
    joins = "".join(f" JOIN clicks e{k} ON e{k}.who = e1.who AND e{k}.action = '{steps[k - 1]}' AND e{k}.moment >= e{k - 1}.moment "
                    f"AND e{k}.moment <= e1.moment + {within}" for k in range(2, n + 1))
    return f"(SELECT count(DISTINCT e1.who) FROM clicks e1{joins} WHERE e1.action = 'view_item')"


def test_the_store_funnels_pack(run, con):
    model = build({"extends": "store_funnels", "map": STORE})
    got = run(model, {"measures": ["visitors", "buying.viewed", "buying.added", "buying.began_checkout", "buying.purchased", "conversion_rate",
                                   "add_to_cart_rate", "checkout_rate", "checkout_completion_rate", "cart_abandonment_rate"], "as_of": AS_OF})
    carts = """(SELECT count(DISTINCT who) FROM clicks WHERE action = 'add_to_cart')"""
    bought = """(SELECT count(DISTINCT a.who) FROM clicks a JOIN clicks p ON p.who = a.who AND p.action = 'purchase'
                 AND p.moment >= a.moment AND p.moment <= a.moment + INTERVAL 1 DAY WHERE a.action = 'add_to_cart')"""
    want = con.execute(f"""SELECT (SELECT count(DISTINCT who) FROM clicks), {_reached(1)}, {_reached(2)}, {_reached(3)}, {_reached(4)},
        {_reached(4)} / {_reached(1)}, {_reached(2)} / {_reached(1)}, {_reached(3)} / {_reached(2)}, {_reached(4)} / {_reached(3)},
        1 - {bought} / {carts}""").fetchall()
    w = want[0]
    assert w[1] > w[2] > w[3] > w[4] > 0 and 0 < w[9] < 1, w
    same(got, want)


@pytest.mark.parametrize("pack", ["marketplace", "mobile_app", "store_funnels"])
def test_every_measure_of_a_product_pack_runs_on_mapped_tables(run, pack):
    model = build({"extends": pack, "map": {"marketplace": MARKET, "mobile_app": APP, "store_funnels": STORE}[pack]})
    names = [m for m in model.measures if "." not in m]
    rows = run(model, {"measures": names, "by": ["month"], "period": PERIOD, "as_of": AS_OF})
    assert rows and all(len(r) == len(names) + 1 for r in rows)
