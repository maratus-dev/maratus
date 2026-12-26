"""A feature table by the entity's key (`features`, a spine): a customer's row holds the customer's own value of each
measure, whatever measures stand next to it (review of 20 Dec 2026, SEMANTICS section 13). The rules of an entity hold
in every row, not only in the rows a spine added: empty until the customer is one, too young for a life window, left out
by a condition on its own dimensions or by a trim. A trim ranks every customer of the day, as in an answer without the
customer's key, not each customer alone in its row (it left no one out); a trim per order still ranks the orders of each
customer. Against SQL written by hand on the raw tables, and a measure asked alone against the same measure asked
beside others."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from conftest import shop_engine
from hypothesis import HealthCheck, example, given, reject, settings
from hypothesis import strategies as st
from reference import Data, with_roles
from test_differential import EXAMPLES, dirty  # noqa: F401  (a fixture used below)
from test_features import close
from test_spine_differential import SPINE_MODEL, SPINE_REF, SpineEvaluator
from test_trims_per import raw_model

from maratus import Engine, QueryError, build
from maratus.features import compile_features

DAY = "2026-02-28"
MEASURES = ["orders@D7", "orders", "revenue@de", "revenue@no_whales", "revenue@no_top1", "revenue@capped", "revenue@no_top1@last(30, day)"]
# each customer with an order up to DAY (orders makes those rows; no other measure makes more), each measure its own:
# orders@D7 empty while the first order is less than 7 days old, revenue@de empty outside Germany, a trim's outliers among
# every customer's revenue up to the day empty, a cap at the 95th percentile of every customer's, the top customer of
# the last 30 days empty in the window's measure (0 for a customer without orders in it)
BY_HAND = f"""
    WITH o AS (SELECT * FROM orders WHERE order_date <= DATE '{DAY}'),
         per AS (SELECT customer_id, count(*) AS n, sum(amount) AS s FROM o GROUP BY 1),
         w AS (SELECT customer_id, sum(amount) AS s FROM o WHERE order_date > DATE '{DAY}' - 30 GROUP BY 1),
         th AS (SELECT quantile_cont(s, 0.99) AS q99, quantile_cont(s, 0.95) AS q95, max(s) AS top, (SELECT max(s) FROM w) AS wtop FROM per)
    SELECT DATE '{DAY}', p.customer_id,
           CASE WHEN c.first_order_date <= DATE '{DAY}' - 6 THEN (SELECT count(*) FROM o WHERE o.customer_id = p.customer_id
                AND o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6) END,
           p.n, CASE WHEN c.country = 'DE' THEN p.s END, CASE WHEN p.s <= th.q99 THEN p.s END, CASE WHEN p.s < th.top THEN p.s END,
           least(p.s, th.q95), CASE WHEN w.s = th.wtop THEN NULL ELSE coalesce(w.s, 0) END
    FROM per p JOIN customers c USING (customer_id) LEFT JOIN w USING (customer_id), th ORDER BY 2"""


def test_each_customer_s_row_holds_its_own_values(con):
    """Customer 11 ordered first on 23 Feb: orders@D7 is empty as of 28 Feb, as it is asked alone; it was the count of
    its orders beside `orders`, which made the row. A customer outside Germany: revenue@de empty, not 0. The trims left
    no customer out (each ranked alone in its row) and the cap capped no one."""
    want = con.execute(BY_HAND).fetchall()
    assert sum(w[2] is None for w in want) >= 20 and sum(w[4] is None for w in want) >= 100     # too young, outside Germany
    assert [sum(w[i] is None for w in want) for i in (5, 6, 8)] == [3, 1, 1] and sum(w[7] != w[5] for w in want if w[5] is not None) > 5
    assert next(w for w in want if w[1] == 11)[2:4] == (None, 3)
    f = shop_engine("duckdb").compile_features({"measures": MEASURES}, dates=[DAY])
    close(con.execute(f.sql).fetchall(), want)


def test_a_spine_of_every_customer_holds_the_same_values(con):
    """The same as of the day after DAY over a spine of every customer: a customer without orders up to DAY is no entity
    yet, every measure empty; the others hold what the table by dates holds."""
    customers = [c for (c,) in con.execute("SELECT customer_id FROM customers ORDER BY 1").fetchall()]
    f = shop_engine("duckdb").compile_features({"measures": MEASURES}, spine=[[c, "2026-03-01"] for c in customers])
    got = {r[2]: r for r in con.execute(f.sql).fetchall()}
    want = {w[1]: w for w in con.execute(BY_HAND).fetchall()}
    assert sorted(got) == customers and len(want) < len(customers)
    close([got[c][2:] for c in want], [w[1:] for w in want.values()])
    later = {c for (c,) in con.execute(f"SELECT customer_id FROM customers WHERE (first_order_date <= DATE '{DAY}') IS NOT TRUE").fetchall()}
    assert later == set(got) - set(want) and all(got[c][3:] == (None,) * len(MEASURES) for c in later)


def test_a_trim_per_order_ranks_the_orders_of_each_customer(con):
    """`per: order` ranks orders, within each row of the answer as by month: in a customer's row, the customer's own
    orders, the largest tenth of them left out. Not the orders of every customer together."""
    engine = Engine(build(raw_model()), dialect="duckdb")
    f = engine.compile_features({"measures": ["revenue@no_big_orders", "orders@no_big_orders"]}, dates=[DAY])
    def hand(part: str) -> list[tuple]:
        return con.execute(f"""
            WITH o AS (SELECT * FROM orders WHERE order_date <= DATE '{DAY}'),
                 q AS (SELECT customer_id, order_id, amount, quantile_cont(amount, 0.9) OVER ({part}) AS h FROM o)
            SELECT DATE '{DAY}', customer_id, sum(amount) FILTER (WHERE amount <= h), count(*) FILTER (WHERE amount <= h)
            FROM q GROUP BY 2 ORDER BY 2""").fetchall()
    want = hand("PARTITION BY customer_id")
    assert want != hand("")
    close(con.execute(f.sql).fetchall(), want)


# the reviewer's measures (review of 20 Dec 2026): 77 pairs of them differed, together and alone
ALONE = ["revenue", "orders", "signed_up", "new_customers", "aov", "orders@D7", "revenue@last(7, day)", "median_order", "subscribers", "open_tickets",
         "tickets_opened", "carts", "revenue@no_top1", "revenue@total", "revenue@paid", "revenue@ignore(country)", "balance", "revenue@shift(-1, month)",
         "median_customer", "refunds", "buyers", "conversion", "revenue@de", "purchase.viewed", "spend", "calendar_days", "revenue@to_date(month)",
         "subscribed", "new_subscriptions"]
CONTEXTS = [{}, {"anchor": "signup"}, {"filters": {"country": ["DE"]}}, {"period": "last 30 day"}]


def _table(ms: list[str], extra: dict, dates: list[str] | None, spine: list | None, con) -> dict:
    f = shop_engine("duckdb").compile_features({"measures": ms, **extra}, dates=dates, spine=spine)
    width = len(ms)
    return {tuple(r[:-width]): r[-width:] for r in con.execute(f.sql).fetchall()}


@settings(max_examples=max(EXAMPLES // 5, 5), deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(ms=st.lists(st.sampled_from(ALONE), min_size=2, max_size=5, unique=True), extra=st.sampled_from(CONTEXTS), spine=st.booleans(),
       day=st.sampled_from(["2026-01-15", "2026-02-28", "2026-03-20"]))
@example(ms=["orders@D7", "orders"], extra={}, spine=True, day="2026-02-28")       # customer 11: its orders, not empty
@example(ms=["revenue@de", "revenue"], extra={}, spine=False, day="2026-02-28")    # a customer outside Germany: 0, not empty
@example(ms=["revenue@no_top1", "orders"], extra={"anchor": "signup"}, spine=True, day="2026-03-20")
def test_a_measure_has_the_same_values_alone_and_beside_others(con, ms, extra, spine, day):
    """Each measure's value in a customer's row is the same asked alone: a row another measure makes shows it as the
    customer's own (as of a date, by the table's dates or a spine of every customer). The row of a customer no measure
    makes is not compared in a table by dates: a measure alone has no row there."""
    if spine:
        customers = [c for (c,) in con.execute("SELECT customer_id FROM customers ORDER BY 1").fetchall()]
        dates, pairs = None, [[c, day] for c in customers]
    else:
        dates, pairs = [day], None
    try:
        together = _table(ms, extra, dates, pairs, con)
    except QueryError:
        reject()
    for j, m in enumerate(ms):
        alone = _table([m], extra, dates, pairs, con)
        assert not spine or alone.keys() == together.keys()
        for key, values in together.items():
            if key in alone:
                assert _same(values[j], alone[key][0]), (m, key, values[j], alone[key][0])


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return bool(a == pytest.approx(b, rel=1e-9, abs=1e-9))


NO_ENTITY = build({
    "name": "no_entity",
    "tables": {"customers": {"key": "customer_id"}},
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order"},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer_id"},
              "customers": {"table": "customers", "date": "first_order", "entity": "customer_id"}},      # the reference reads the entities by it
    "dimensions": {"country": {"table": "customers"}, "customer_id": {"table": "customers"}},
    "measures": {"orders": {"fact": "orders", "agg": "count"},
                 "german": {"fact": "orders", "agg": "count", "where": "{country} = 'DE'"},
                 "german_sum": {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{country} = 'DE'"},
                 "german_max": {"fact": "orders", "agg": "max", "expr": "amount", "where": "{country} = 'DE'"}},
    "modifiers": {"de": {"where": "{country} = 'DE'"}},
})
GERMAN = ["orders", "german", "german_sum", "german_max", "orders@de"]


@pytest.mark.parametrize("country", ["DE", "FR"])
def test_the_row_without_an_entity_does_not_depend_on_the_entities(country):
    """Three orders of 10 on 5 January: of customer 1 (French), of customer 2 (from `country`), of nobody. The order of nobody has no
    country, so in its row 1 order, 0 German ones, their sum 0 and their largest empty, whether customer 2 is German or not: the row of
    the empty key of the plain request by the customer. It was empty where no customer was German (22 Dec 2026)."""
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE customers AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 'FR'), (2, DATE '2026-01-01', '{country}'))
                    t(customer_id, first_order, country)""")
    con.execute("""CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 10.0), (2, DATE '2026-01-05', 10.0), (NULL, DATE '2026-01-05', 10.0))
                   t(customer_id, day, amount)""")
    nobody = (None, 1, 0, 0, None, 0)
    french, german = (1, None, None, None, None), (1, 1, 10, 10, 1)       # a French customer is left out by the condition: empty, not 0
    rows = [(1, *french), (2, *(german if country == "DE" else french)), nobody]
    plain = {"measures": GERMAN, "by": ["customer_id"], "as_of": "2026-02-01", "min_group": False}
    assert Engine(NO_ENTITY, con=con).run(plain).rows[-1] == nobody
    ev = SpineEvaluator(with_roles(NO_ENTITY), con, Data(with_roles(NO_ENTITY), con))        # the reference, by the entity's key
    ev.entity, ev.entity_rows = True, "customer_id"
    assert ev.answer(plain) == rows
    for days, one_scan in ((["2026-02-01"], True), (["2026-01-20", "2026-02-01"], True), (["2026-01-20", "2026-02-01"], False)):
        f = compile_features(NO_ENTITY, {"measures": GERMAN}, days, one_scan=one_scan)
        assert f.one_scan is (one_scan and len(days) > 1)
        close(con.execute(f.sql).fetchall(), [(dt.date.fromisoformat(day), *row) for day in days for row in rows])


def test_the_row_without_an_entity_agrees_with_the_reference(dirty):  # noqa: F811  (the fixture imported above)
    """The same row where orders have no customer, or one the customer table does not hold: under a condition on the customer, a trim
    (ranked among every customer), a cap, a life window and a window over dates, with a filter or without."""
    data = Data(SPINE_REF, dirty)
    for extra in ({}, {"filters": {"or": [{"country": ["DE"]}, {"status": ["completed"]}]}}):
        for mod in ("", "@de", "@outside_de", "@no_top1", "@capped", "@D7", "@de@last(1, month)"):
            req = {"measures": ["last_order_day", *(f"{name}{mod}" for name in ("revenue", "orders", "buyers", "max_order"))], **extra}
            ev = SpineEvaluator(SPINE_REF, dirty, data)
            ev.entity, ev.entity_rows = True, "customer_id"
            rows = ev.answer({**req, "by": ["customer_id"], "as_of": "2026-03-15", "min_group": False})
            got = dirty.execute(compile_features(SPINE_MODEL, req, ["2026-03-15"]).sql).fetchall()
            want = [r for r in rows if r[0] is None]
            assert len(want) == 1
            close([r[1:] for r in got if r[1] is None], want)
