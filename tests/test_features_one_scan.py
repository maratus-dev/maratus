"""A feature table whose dates are a key of one scan of each fact (features_scan.py), instead of an answer per date stacked.

The rows, the columns and the notes are those of the stacked form, whichever is read. First an example counted by hand on
nine orders, over a list of dates and over a spine; then drawn requests, the two forms compared on the differential test's
data (nulls, rows without a date, refunds before their order) and on the same model with watermarks."""
from __future__ import annotations

import datetime as dt
from collections import Counter
from copy import deepcopy

import compile_diff
import duckdb
import pytest
from hypothesis import HealthCheck, event, example, given, reject, settings
from hypothesis import strategies as st
from test_differential import EXAMPLES, dirty  # noqa: F401  (a fixture used below)
from test_spine_differential import HELD, SPINE_RAW

from maratus import QueryError, SpineTable, build
from maratus.features import compile_features

SMALL = build({
    "name": "nine_orders",
    "tables": {"customers": {"key": "customer_id"}},
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order"},
    "facts": {"orders": {"table": "orders", "date": "day", "dates": {"refunded": "refunded_on"}, "entity": "customer_id"}},
    "dimensions": {"channel": {"table": "orders"}},
    "measures": {
        "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
        "orders": {"fact": "orders", "agg": "count"},
        "refunds": {"fact": "orders", "date": "refunded", "agg": "count", "where": "refunded_on IS NOT NULL"},
        "channels": {"fact": "orders", "agg": "count_distinct", "expr": "channel"},
        "largest": {"fact": "orders", "agg": "max", "expr": "amount"},
        "aov": {"expr": "revenue / nullif(orders, 0)"},
    },
})
MEASURES = ["revenue", "orders", "refunds", "channels", "largest", "aov", "revenue@D7", "revenue@last(7, day)", "refunds@last(7, day)"]
JAN = {n: dt.date(2026, 1, n) for n in range(1, 32)}


@pytest.fixture(scope="module")
def nine():
    """Nine orders of three customers. Customer 1 starts on 1 Jan, customer 2 on 5 Jan, customer 3 on 20 Jan."""
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE customers AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-05'), (3, DATE '2026-01-20')) t(customer_id, first_order);
        CREATE TABLE orders AS SELECT * FROM (VALUES
            (1, 1, DATE '2026-01-01',  10.0, NULL,              'ads'),
            (2, 1, DATE '2026-01-07',  20.0, DATE '2026-01-12', 'ads'),    -- the seventh day of life; refunded five days later
            (3, 1, DATE '2026-01-08',  60.0, NULL,              'mail'),   -- the day after the first date of the table; the eighth day of life
            (4, 2, DATE '2026-01-05',  NULL, NULL,              'ads'),    -- an order without an amount
            (5, 2, DATE '2026-01-11',   5.0, DATE '2026-01-11', 'mail'),
            (6, 3, DATE '2026-01-20', 100.0, NULL,              'ads'),
            (7, 1, DATE '2026-01-14',  30.0, DATE '2026-01-10', 'ads'),    -- refunded before it was made: known on 14 Jan, not on 10 Jan
            (8, 1, DATE '2026-01-22', 500.0, NULL,              'post'),   -- after every date of the table
            (9, 2, NULL,              NULL,  NULL,              'ads')     -- without a date: a row of every date
        ) t(order_id, customer_id, day, amount, refunded_on, channel)""")
    yield con
    con.close()


# Counted on paper from the nine orders. The columns: revenue, orders, refunds, channels, largest, aov, revenue@D7,
# revenue@last(7, day), refunds@last(7, day). What a plausible mistake would show instead:
# - 7 Jan, customer 1: revenue 90 with the order of 8 Jan (the day after the date);
# - 7 and 8 Jan, customer 2: revenue 0 for only empty amounts (it is empty, as in any answer); D7 0, not empty (the customer is 3 days old);
# - 13 Jan, customer 1: 2 refunds with that of the order of 14 Jan, whose refund is dated 10 Jan;
# - 14 Jan, customer 1: 3 channels when 'ads' is counted again on the date it comes back;
# - 21 Jan, customers 1 and 2: the last 7 days as they were on 14 Jan, not 0: the rows a window has lost.
E = None
BY_HAND = {
    (7, 1): (30, 2, 0, 1, 20, 15, 30, 30, 0),
    (7, 2): (E, 2, 0, 1, E, E, E, E, 0),
    (8, 1): (90, 3, 0, 2, 60, 30, 30, 80, 0),
    (8, 2): (E, 2, 0, 1, E, E, E, E, 0),
    (13, 1): (90, 3, 1, 2, 60, 30, 30, 80, 1),
    (13, 2): (5, 3, 1, 2, 5, 5 / 3, 5, 5, 1),
    (14, 1): (120, 4, 2, 2, 60, 30, 30, 90, 2),
    (14, 2): (5, 3, 1, 2, 5, 5 / 3, 5, 5, 1),
    (21, 1): (120, 4, 2, 2, 60, 30, 30, 0, 0),
    (21, 2): (5, 3, 1, 2, 5, 5 / 3, 5, 0, 0),
    (21, 3): (100, 1, 0, 1, 100, 100, E, 100, 0),
}


def alike(a, b) -> bool:
    if a is None or b is None or isinstance(a, (str, dt.date)):
        return a == b
    return a == pytest.approx(b, rel=1e-9, abs=1e-9)


def equal(got, want) -> None:
    assert len(got) == len(want), f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w) and all(alike(a, b) for a, b in zip(g, w)), (g, w)


@pytest.mark.parametrize("one_scan", [True, False])
def test_nine_orders_counted_by_hand(nine, one_scan):
    f = compile_features(SMALL, {"measures": MEASURES}, [JAN[n] for n in (7, 8, 13, 14, 21)], one_scan=one_scan)
    assert f.one_scan is one_scan and f.columns == ("as_of", "customer_id", *MEASURES)
    equal(nine.execute(f.sql).fetchall(), [(JAN[n], c, *values) for (n, c), values in BY_HAND.items()])


@pytest.mark.parametrize("one_scan", [True, False])
def test_a_spine_of_the_nine_orders_counted_by_hand(nine, one_scan):
    """Each pair as of the day before its date; customer 3 is no customer yet on 13 Jan: a row, every value empty (0 orders
    would say it was one who ordered nothing); customer 9 is in no table: no row."""
    pairs = [(1, 8), (2, 8), (1, 14), (3, 14), (1, 15), (2, 22), (3, 22), (9, 22)]
    want = [(JAN[n], JAN[n - 1], c, *(BY_HAND.get((n - 1, c)) or [None] * len(MEASURES))) for c, n in pairs if c != 9]
    f = compile_features(SMALL, {"measures": MEASURES}, spine=[(c, JAN[n]) for c, n in pairs], one_scan=one_scan)
    assert f.one_scan is one_scan
    equal(nine.execute(f.sql).fetchall(), want)


@pytest.mark.parametrize(("request_", "one_scan"), [
    ({"measures": ["revenue", "aov@paid", "buyers", "max_order", "refunds@last(2, week)", "orders@D7"]}, True),
    ({"measures": ["revenue"], "by": ["channel", "country"], "filters": {"or": [{"channel": ["paid"]}, {"country": ["DE"]}]}}, True),
    ({"measures": ["revenue", "median_order"]}, False),              # a quantile of a date is not made of those before it
    ({"measures": ["revenue", "revenue@no_whales"]}, False),         # a trim ranks the rows of each date again
    ({"measures": ["revenue", "mrr"]}, False),                       # a state is read on the day itself
    ({"measures": ["revenue@shift(-1, month)"]}, False),
    ({"measures": ["revenue", "late_orders"]}, False),               # a condition that counts back from {as_of}
    ({"measures": ["revenue"], "period": "last 30 days"}, False),    # another period for each date
    ({"measures": ["revenue"], "by": ["month"]}, False),
    ({"measures": ["revenue"], "by": ["lifecycle_week"]}, False),
    ({"measures": ["carts"], "by": ["category"]}, False),            # through a bridge
])
def test_which_requests_one_scan_answers(request_, one_scan):
    model = build(deepcopy(SPINE_RAW))
    assert compile_features(model, request_, ["2026-02-15", "2026-03-15"]).one_scan is one_scan
    assert compile_features(model, request_, ["2026-02-15"]).one_scan is False          # one date: its answer is one scan


def test_one_scan_reads_each_fact_once():
    """What the dates cost: the statement of twelve dates reads the orders as often as that of two."""
    model = build(deepcopy(SPINE_RAW))
    days = [dt.date(2026, 1, 31) + dt.timedelta(weeks=k) for k in range(12)]
    req = {"measures": ["revenue", "orders", "revenue@D7", "revenue@last(28, day)"]}
    reads = [compile_features(model, req, days[:n]).sql.count("FROM orders AS orders") for n in (2, 12)]
    assert reads == [1, 1]


# ---- drawn requests: one scan against the answers stacked

MARKED = deepcopy(SPINE_RAW)
MARKED["facts"]["orders"]["watermark"] = "max(order_date) - INTERVAL 45 DAY"
MARKED["facts"]["events"]["watermark"] = True
MODELS = {False: build(deepcopy(SPINE_RAW)), True: build(MARKED)}
PLAIN = ["revenue", "orders", "buyers", "tips", "refunds", "refunded_amount", "campaigns_used", "carts", "avg_order", "last_order_day", "late_orders",
         "max_order", "big_orders", "events_n", "viewers", "new_customers", "signed_up", "checkouts", "checkout_value",
         "tz_events", "aov", "arppu", "conversion"]
OTHER = ["mrr", "median_order", "revenue@no_whales", "revenue_usd", "revenue@shift(-1, week)"]       # stacked: the choice between the two
FILTERS = ["paid", "acq_paid", "de", "outside_de", "completed", "refunded", "eu", "big", "eur"]
SPANS = ["D7", "D30", "D14", "DAY0", "DAY29+", "life(4, 8)", "last(7, day)", "last(1, month)", "last(2, week)", "last(1, quarter)",
         "to_date(month)", "to_date(fiscal_year)"]
KEYS = ["country", "channel", "status", "acq_channel", "product", "currency"]
DAYS = st.dates(dt.date(2025, 12, 28), dt.date(2026, 6, 20))


@st.composite
def requests(draw):
    """(the request, its dates or its spine, whether the model has watermarks)."""
    def measure() -> str:
        name = draw(st.sampled_from(PLAIN))
        filters = draw(st.lists(st.sampled_from(FILTERS), max_size=1))
        span = draw(st.one_of(st.none(), st.sampled_from(SPANS)))
        return "@".join([name, *filters, *([span] if span else [])])
    req = {"measures": list(dict.fromkeys(measure() for _ in range(draw(st.integers(1, 4)))))}
    if draw(st.integers(0, 14)) == 7:         # not an end of the range: Hypothesis favours those
        req["measures"].append(draw(st.sampled_from(OTHER)))
    by = draw(st.sampled_from([None, None, 1, 2]))
    over = draw(st.booleans())
    if by:
        req["by"] = draw(st.lists(st.sampled_from(KEYS), min_size=1, max_size=1 if over else by, unique=True))
    if draw(st.booleans()):
        name = draw(st.sampled_from(["country", "channel", "status", "acq_channel"]))
        values = HELD["channel"] if name.endswith("channel") else HELD[name]
        cond = {name: draw(st.lists(st.sampled_from(values), min_size=1, max_size=2, unique=True))}
        req |= {"filters": cond} if draw(st.booleans()) else {"filters": {"or": [cond, {"country": ["US"]}]}}
    if draw(st.booleans()):
        req["anchor"] = draw(st.sampled_from(["signup", "first_order"]))
    if draw(st.integers(0, 3)) == 0:
        req["fill"] = False
    days = draw(st.lists(DAYS, min_size=2, max_size=6, unique=True))
    if not over:
        return req, {"dates": [d.isoformat() for d in days]}, draw(st.booleans())
    if "by" in req:
        keys = HELD.get(req["by"][0], HELD["channel"])
        keys = [*keys, "no such value" if isinstance(keys[0], str) else 999]
    else:
        keys = [*draw(st.lists(st.integers(1, 410), min_size=1, max_size=8, unique=True)), 9001]
    pairs = [[k, d.isoformat()] for d in days for k in keys if draw(st.integers(0, 4)) != 2]
    return req, {"spine": pairs or [[keys[0], days[0].isoformat()]]}, draw(st.booleans())


def forms(model, req, when):
    """The two forms of a feature table: read from one scan where it can be, and stacked."""
    try:
        stacked = compile_features(model, req, one_scan=False, **when)
    except QueryError:
        reject()
    return compile_features(model, req, **when), stacked


def test_the_requests_drawn_reach_the_one_scan():
    """The comparison below proves nothing of a form it does not meet: about half of what is drawn is read from one scan, some of it over
    a spine, by other keys and with watermarks, and some is stacked. A seed does not fix the draws: Hypothesis mixes in constants of
    the modules loaded so far, so they differ with the files a run collects; the floors stand well below what four seeds reach."""
    seen: Counter[str] = Counter()
    asked = {repr(x): x for seed in (1, 2, 3, 4) for x in compile_diff._draw(requests(), 40, seed)}
    for req, when, marked in asked.values():
        try:
            one = compile_features(MODELS[marked], req, **when).one_scan
        except QueryError:
            continue
        seen.update(["one scan" if one else "stacked", *(name for name, there in (("spine", "spine" in when), ("keys", "by" in req), ("marked", marked)) if one and there)])
    assert seen["one scan"] >= len(asked) / 3 and seen["stacked"] >= 3 and min(seen["spine"], seen["keys"], seen["marked"]) >= 5, (seen, len(asked))


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(drawn=requests())
# a window over a refund's own date: a refund whose order is later was in the windows of every other date (22 Dec 2026)
@example(drawn=({"measures": ["refunds@last(1, month)", "refunds"]}, {"dates": ["2026-01-08", "2026-02-15", "2026-06-01"]}, False))
# {as_of} in a measure's condition was the last date for every date: 0 for a customer with 2 such orders as of 7 January (22 Dec 2026)
@example(drawn=({"measures": ["late_orders", "late_orders@to_date(month)"]}, {"dates": ["2026-01-08", "2026-02-15", "2026-06-01"]}, False))
@example(drawn=({"measures": ["revenue@D30", "orders", "carts@D7"], "anchor": "signup"}, {"dates": ["2026-03-01", "2026-04-20", "2026-06-15"]}, True))
def test_one_scan_answers_as_the_dates_stacked(dirty, drawn):  # noqa: F811  (the fixture imported above)
    req, when, marked = drawn
    one, stacked = forms(MODELS[marked], req, when)
    form = "one scan" if one.one_scan else "stacked"
    event(form)
    event(f"{'a spine' if 'spine' in when else 'dates'}, {'by the entity' if 'by' not in req else 'by other keys'}: {form}")
    if marked:
        event(f"watermarks: {form}")
    assert (one.columns, one.keys, one.notes, one.dates, one.held, one.unfilled) == (
        stacked.columns, stacked.keys, stacked.notes, stacked.dates, stacked.held, stacked.unfilled)
    if one.one_scan:
        equal(dirty.execute(one.sql).fetchall(), dirty.execute(stacked.sql).fetchall())


def test_a_table_of_a_spine_is_read_once(dirty):  # noqa: F811  (the fixture imported above)
    """A spine kept in a table (its dates with their hours, a key twice, one the customers do not hold): the same rows."""
    dirty.execute("""CREATE OR REPLACE TEMP TABLE one_scan_labels AS
        SELECT customer_id AS cid, DATE '2026-01-20' + CAST(customer_id * 7 % 6 * 13 AS INTEGER) + INTERVAL 5 HOUR AS label_at FROM customers
        UNION ALL SELECT * FROM (VALUES (17, TIMESTAMP '2026-01-20 23:00:00'), (17, TIMESTAMP '2026-01-20 05:00:00'),
                                        (9999, TIMESTAMP '2026-01-20 05:00:00'))""")
    spine = SpineTable("one_scan_labels", "cid", "label_at")
    days = [d for (d,) in dirty.execute("SELECT DISTINCT CAST(label_at AS DATE) FROM one_scan_labels ORDER BY 1").fetchall()]
    for marked, model in MODELS.items():
        one, stacked = forms(model, {"measures": ["revenue", "orders@D7", "buyers@last(30, day)", "refunds"]}, {"spine": spine, "dates": days})
        assert one.one_scan and one.sql.count("one_scan_labels") == 1, marked
        got = dirty.execute(one.sql).fetchall()
        assert len(got) > 300
        equal(got, dirty.execute(stacked.sql).fetchall())


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_one_scan_is_written_for_every_database(dialect):
    model = MODELS[True]
    for when in ({"dates": ["2026-02-15", "2026-03-15"]}, {"spine": [[1, "2026-02-15"], [2, "2026-03-15"]]}):
        f = compile_features(model, {"measures": ["revenue", "aov", "buyers", "max_order", "orders@D7", "refunds@last(1, month)"]}, dialect=dialect, **when)
        assert f.one_scan and f.sql
