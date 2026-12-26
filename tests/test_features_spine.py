"""A feature table over a spine (features_spine.py): the spine's keys are rows of the answer of their day, and a key the
measures have no rows of has them over no rows, against SQL written by hand on the raw tables, on every database. Counted from the sign-up (`"anchor": "signup"`),
most customers are customers days before their first order: as of the day before it they have no order, so the
answer has no row of them, and their sums and counts are 0, not empty; a customer who signs up later is not one yet
(empty), and one younger than a life window has no value of it (empty)."""
from __future__ import annotations

import datetime as dt
import re

import pytest
from conftest import said, shop_engine
from test_features import close

from maratus import QueryError

FILLED = {"measures": ["revenue", "orders", "refunds", "aov", "orders@D7", "net", "spend", "revenue@total(customer_id)"], "anchor": "signup",
          "formulas": {"net": "revenue - refunded_amount"}}


def signup_spine(con):
    """(customer, date) pairs of customers who sign up before their first order: the day of the first order (no order
    before it: no row in the answer), the 3rd day after the sign-up for every third (no order, too young for orders@D7),
    the day of the second order for every fifth (a row in the answer); and of customers who sign up after their first
    order, the day of that order (not a customer yet as of the day before)."""
    rows = con.execute("""
        SELECT c.customer_id, c.signup_date, c.first_order_date,
               (SELECT min(o.order_date) FROM orders o WHERE o.customer_id = c.customer_id AND o.order_date > c.first_order_date)
        FROM customers c ORDER BY 1 LIMIT 90""").fetchall()
    pairs = []
    for c, signup, first, second in rows:
        if signup >= first:
            pairs.append([c, first.isoformat()])
        elif c % 5 == 0 and second is not None:
            pairs.append([c, second.isoformat()])
        elif c % 3 == 0 and signup + dt.timedelta(days=3) < first:
            pairs.append([c, (signup + dt.timedelta(days=3)).isoformat()])
        else:
            pairs.append([c, first.isoformat()])
    return pairs


def filled_by_hand(con, pairs, fill=True):
    """Each customer as of the day before its date, counted from the sign-up: its values where it has an order by then;
    else, once it has signed up, 0 for the sums and counts, empty for the ratio, 0 for orders@D7 once it is 7 days old;
    spend (no link to a customer) empty; revenue@total every customer's revenue once it has signed up (it was empty where
    the customer had no row, as not the customer's own value: review of 20 Dec 2026)."""
    con.execute("CREATE OR REPLACE TEMP TABLE sp(customer_id BIGINT, d DATE)")
    con.executemany("INSERT INTO sp VALUES (?, ?)", pairs)
    zero = "0" if fill else "NULL"
    return con.execute(f"""
        WITH x AS (
            SELECT s.d, s.customer_id, c.signup_date AS signup,
                   EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d) AS has,
                   (SELECT sum(amount) FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d) AS rev,
                   (SELECT count(*) FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d) AS n,
                   (SELECT count(*) FROM orders o WHERE o.customer_id = s.customer_id AND o.refunded_on < s.d) AS rf,
                   (SELECT coalesce(sum(amount), 0) FROM orders o WHERE o.customer_id = s.customer_id AND o.refunded_on < s.d) AS rfa,
                   (SELECT count(*) FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d
                      AND o.order_date >= c.signup_date AND o.order_date - c.signup_date < 7) AS d7,
                   (SELECT coalesce(sum(amount), 0) FROM orders o WHERE o.order_date < s.d) AS everyone
            FROM sp s JOIN customers c USING (customer_id))
        SELECT DISTINCT d, d - 1, customer_id,
               CASE WHEN has THEN rev WHEN signup <= d - 1 THEN {zero} END,
               CASE WHEN has THEN n WHEN signup <= d - 1 THEN {zero} END,
               CASE WHEN has THEN rf WHEN signup <= d - 1 THEN {zero} END,
               CASE WHEN has THEN rev / n END,
               CASE WHEN signup <= d - 7 AND (has OR {'TRUE' if fill else 'FALSE'}) THEN d7 END,
               CASE WHEN has THEN rev - rfa WHEN signup <= d - 1 THEN {zero} END,
               CAST(NULL AS DOUBLE),
               CASE WHEN signup <= d - 1 AND (has OR {'TRUE' if fill else 'FALSE'}) THEN everyone END
        FROM x ORDER BY 1, 3""").fetchall()


def test_a_key_without_rows_has_its_measures_over_no_rows(con, backend):
    """MetricFlow's fill_nulls_with: 0 (the engine's `fill`): a customer as of the day before its first order has 0
    orders and 0 revenue, not empty; its average order (a ratio of two zeros) is empty, and so is every measure of a
    customer who has not signed up yet. "fill": false gives Feast's empty values."""
    pairs = signup_spine(con)
    engine = shop_engine(backend.name)
    f = engine.compile_features(FILLED, spine=pairs)
    assert [n.code for n in said(f.notes, backend)] == ["SPINE", "NO_LINK"]
    assert "empty there" not in f.notes[0] and f.unfilled == ()
    want = filled_by_hand(con, pairs)
    assert sum(1 for w in want if w[4] == 0) >= 30 and sum(1 for w in want if w[4] is None) >= 10, "the spine must have both kinds"
    assert sum(1 for w in want if w[4] == 0 and w[7] is None) >= 5 and sum(1 for w in want if w[4] == 0 and w[7] == 0) >= 5
    close(backend.query(f.sql), want)
    f = engine.compile_features({**FILLED, "fill": False}, spine=pairs)
    assert '"fill": false' in f.notes[0]
    close(backend.query(f.sql), filled_by_hand(con, pairs, fill=False))


def test_an_entity_is_one_from_its_anchor(con):
    """Counted from the first order (the shop's anchor), a customer as of the day before its first order is not one yet:
    empty, as a dimension from a measure has no value for it; from the sign-up the same customer has 0."""
    engine = shop_engine("duckdb")
    c, first, signup = con.execute("SELECT customer_id, first_order_date, signup_date FROM customers WHERE signup_date < first_order_date "
                                   "ORDER BY 1 LIMIT 1").fetchone()
    pair = [[c, first.isoformat()]]
    got = con.execute(engine.compile_features({"measures": ["orders", "revenue"]}, spine=pair).sql).fetchall()
    assert got == [(first, first - dt.timedelta(days=1), c, None, None)]
    got = con.execute(engine.compile_features({"measures": ["orders", "revenue"], "anchor": "signup"}, spine=pair).sql).fetchall()
    assert got == [(first, first - dt.timedelta(days=1), c, 0, 0)] and signup < first


def test_the_value_over_no_rows_of_each_kind(con):
    """Which value a key without rows gets: a sum, a count, a distinct count and their sums and differences 0; a ratio,
    an average, a quantile, a guarded measure (arppu, buyers >= 20 never holds over no rows) empty; a measure not broken
    down by the key its value (every customer's revenue up to the day: it was empty, so that it hung on whether another
    measure made the row, review of 20 Dec 2026); a calculation over the answer's rows empty, named in the note.
    Customers who signed up days before their first order and have no subscription, as of the day before that order."""
    measures = ["revenue", "buyers", "mrr", "aov", "median_order", "arppu", "revenue@total(customer_id)", "spend", "both", "r"]
    pairs = [[c, first.isoformat()] for c, first in con.execute("""
        SELECT customer_id, first_order_date FROM customers c WHERE signup_date < first_order_date - 2
          AND NOT EXISTS (SELECT 1 FROM subscriptions s WHERE s.customer_id = c.customer_id) ORDER BY 1 LIMIT 3""").fetchall()]
    f = shop_engine("duckdb").compile_features({"measures": measures, "anchor": "signup",
                                                "formulas": {"both": "revenue + 2 * orders", "r": "rank(revenue)"}}, spine=pairs)
    assert f.unfilled == ("r",) and len(pairs) == 3
    days = ", ".join(sorted(str(dt.date.fromisoformat(d) - dt.timedelta(days=1)) for _, d in pairs))   # one note of mrr's day, the three dates in it
    assert [str(n) for n in f.notes if n.code == "STATE_DAY"] == [(f"mrr: a state without a calendar key, read on one day, at the end of one day "
                                                                  f"per date of the table: {days}; break it down by day, week, month... to read it in each")]
    for row in con.execute(f.sql).fetchall():
        (every,) = con.execute("SELECT round(sum(amount), 6) FROM orders WHERE order_date < ?", [row[0]]).fetchone()
        assert every > 0 and round(row[3 + measures.index("revenue@total(customer_id)")], 6) == every
        assert dict(zip(measures, row[3:])) == {"revenue": 0, "buyers": 0, "mrr": 0, "aov": None, "median_order": None, "arppu": None,
                                                "revenue@total(customer_id)": row[3 + measures.index("revenue@total(customer_id)")],
                                                "spend": None, "both": 0, "r": None}


def test_a_measure_that_reads_other_rows_has_its_own_value_for_a_key_without_rows(con, backend):
    """The spine's keys are rows of the day's answer, so each measure has its own value for them, as DAX evaluates each
    measure for each row of the axis. Under a filter on refunded orders the rows are those of orders@paid: the organic
    channel has none. Its tips of the year to date, its orders whatever their status (the filter ignored) and its
    average order of the last 14 days read other rows and have their values; they were the values over no rows (0, 0,
    empty)."""
    pairs = [["paid", "2026-03-02"], ["organic", "2026-03-02"], ["organic", "2026-02-10"], ["paid", "2026-02-10"], ["nobody", "2026-02-10"]]
    f = shop_engine(backend.name).compile_features({"measures": ["orders@paid", "tips@to_date(year)", "orders@ignore(status)", "aov@last(14, day)"],
                                                     "by": ["channel"], "filters": {"status": ["refunded"]}}, spine=pairs)
    assert f.unfilled == ()
    con.execute("CREATE OR REPLACE TEMP TABLE sp(channel VARCHAR, d DATE)")
    con.executemany("INSERT INTO sp VALUES (?, ?)", pairs)
    want = con.execute("""
        WITH o AS (SELECT o.*, c.channel FROM orders o JOIN campaigns c USING (campaign_id))
        SELECT s.d, s.d - 1, s.channel,
               (SELECT count(*) FROM o WHERE o.channel = s.channel AND s.channel = 'paid' AND o.status = 'refunded' AND o.order_date < s.d),
               (SELECT sum(o.tip) FROM o WHERE o.channel = s.channel AND o.status = 'refunded' AND o.order_date BETWEEN DATE '2026-01-01' AND s.d - 1),
               (SELECT count(*) FROM o WHERE o.channel = s.channel AND o.order_date < s.d),
               (SELECT sum(o.amount) / count(*) FROM o WHERE o.channel = s.channel AND o.status = 'refunded' AND o.order_date BETWEEN s.d - 14 AND s.d - 1)
        FROM sp s WHERE s.channel IN (SELECT channel FROM campaigns) ORDER BY 1, 3""").fetchall()
    assert len(want) == 4 and all(w[3] == 0 and w[4] > 0 and w[5] > 500 and w[6] > 0 for w in want if w[2] == "organic")
    close(backend.query(f.sql), want)


def test_an_entity_its_own_conditions_leave_out_is_empty(con, backend):
    """As for a dimension from a measure (DAX's BLANK): a condition on the entity's own dimensions (the request's filter
    on the country, the modifier de) leaves the customer out: empty, not 0; a condition on the rows (the order's paid
    channel) leaves rows out, not the customer: 0."""
    pairs = [[c, first.isoformat()] for c, first in con.execute(
        "SELECT customer_id, first_order_date FROM customers WHERE signup_date < first_order_date ORDER BY 1 LIMIT 80").fetchall()]
    f = shop_engine(backend.name).compile_features({"measures": ["revenue@de", "orders@paid", "orders"], "anchor": "signup",
                                                     "filters": {"country": ["DE", "FR"]}}, spine=pairs)
    con.execute("CREATE OR REPLACE TEMP TABLE sp(customer_id BIGINT, d DATE)")
    con.executemany("INSERT INTO sp VALUES (?, ?)", pairs)
    want = con.execute("""
        SELECT s.d, s.d - 1, s.customer_id,
               CASE WHEN c.country = 'DE' THEN 0 END,
               CASE WHEN c.country IN ('DE', 'FR') THEN 0 END,
               CASE WHEN c.country IN ('DE', 'FR') THEN 0 END
        FROM sp s JOIN customers c USING (customer_id) ORDER BY 1, 3""").fetchall()
    assert {w[3] for w in want} == {0, None} and sum(1 for w in want if w[3] is None and w[4] == 0) >= 5
    assert sum(1 for w in want if w[4] is None) >= 5
    close(backend.query(f.sql), want)


def products_spine():
    """(product, date) pairs: before the first event (no row: 0), in the middle of the events, a product two dates, and a
    product no event is about (left out)."""
    return [[1, "2026-01-01"], [2, "2026-01-01"], [1, "2026-02-10"], [3, "2026-02-10"], [4, "2026-03-20"], [5, "2026-04-02"],
            [2, "2026-04-30"], [99, "2026-02-10"]]


def test_a_spine_of_products(con, backend):
    """A spine of another key than the entity's: each product as of the day before its date, its carts up to that day
    and in the 7 days before it, 0 for a product without carts by then; buyers (orders reach no product) empty with a
    note, not 0; the product no event is about left out."""
    pairs = products_spine()
    f = shop_engine(backend.name).compile_features({"measures": ["carts", "carts@last(7, day)", "buyers"], "by": ["product"]}, spine=pairs)
    assert f.columns == ("spine_date", "as_of", "product", "carts", "carts@last(7, day)", "buyers") and f.by == ("product",)
    assert [n.code for n in said(f.notes, backend)] == ["SPINE", "NO_LINK"] and "once the entity is one" not in f.notes[0]
    con.execute("CREATE OR REPLACE TEMP TABLE sp(product_id BIGINT, d DATE)")
    con.executemany("INSERT INTO sp VALUES (?, ?)", pairs)
    want = con.execute("""
        SELECT s.d, s.d - 1, s.product_id,
               (SELECT count(*) FROM events e WHERE e.product_id = s.product_id AND e.event_type = 'cart' AND CAST(e.event_time AS DATE) < s.d),
               (SELECT count(*) FROM events e WHERE e.product_id = s.product_id AND e.event_type = 'cart'
                  AND CAST(e.event_time AS DATE) BETWEEN s.d - 7 AND s.d - 1),
               CAST(NULL AS BIGINT)
        FROM sp s WHERE s.product_id IN (SELECT product_id FROM events) ORDER BY 1, 3""").fetchall()
    assert len(want) == len(pairs) - 1 and sum(1 for w in want if w[3] == 0) >= 2 and sum(1 for w in want if w[3] > 0) >= 4
    assert sum(1 for w in want if w[4] == 0 and w[3] > 0) >= 1
    close(backend.query(f.sql), want)


def test_a_name_longer_than_the_database_allows_is_read_as_the_days_statement_writes_it(con):
    """PostgreSQL cuts a name over 63 bytes, so the day's statement names such a column by its first bytes and a hash
    (dialect_names.short_names). The text around it reads the column by that name (17 Dec 2026: by the full one, which
    PostgreSQL cut to another name, "column s.… does not exist"); the feature table's columns keep the full names,
    and DuckDB, which has no limit, the full name everywhere."""
    long = "tips@to_date(year)@ignore(status)@after(2026-01-05)@before(2026-04-30)"
    assert len(long) > 63
    request = {"measures": [long, "orders"], "by": ["channel"]}
    pairs = [["paid", "2026-03-01"], ["organic", "2026-03-01"]]
    for dialect in ("postgres", "pg_duckdb"):
        f = shop_engine(dialect).compile_features(request, spine=pairs)
        short = re.findall(r'AS "(tips@to_date[^"]*)"', f.sql)
        assert len(set(short)) == 1 and len(short[0]) == 63 and long not in f.sql, short
        assert f's."{short[0]}"' in f.sql and f.columns == ("spine_date", "as_of", "channel", long, "orders")
    f = shop_engine("duckdb").compile_features(request, spine=pairs)
    assert f's."{long}"' in f.sql and [r[2] for r in con.execute(f.sql).fetchall()] == ["organic", "paid"]


def test_the_engine_counts_the_keys_a_table_does_not_hold(con):
    from conftest import MODEL

    from maratus import Engine
    r = Engine.from_file(MODEL, con=con).features({"measures": ["carts"], "by": ["product"]}, spine=products_spine())
    assert [n.code for n in r.notes] == ["SPINE", "SPINE_LEFT_OUT"]
    assert "1 of the spine's 8 (key, date) pairs have a key the table events (the values of product) does not hold" in r.notes[1]


def test_a_spine_of_a_dimension_of_another_table(con):
    """The products' names (a dimension of the table products, reached from the events through their product): the
    names that table holds."""
    pairs = [["Lamp", "2026-02-10"], ["Kite", "2026-02-10"], ["Atlas", "2026-01-01"], ["Nothing", "2026-02-10"]]
    got = con.execute(shop_engine("duckdb").compile_features({"measures": ["carts"], "by": ["product_name"]}, spine=pairs).sql).fetchall()
    want = con.execute("""
        SELECT s.d, s.d - 1, s.n, (SELECT count(*) FROM events e JOIN products p USING (product_id)
                                   WHERE p.product_name = s.n AND e.event_type = 'cart' AND CAST(e.event_time AS DATE) < s.d)
        FROM (VALUES ('Lamp', DATE '2026-02-10'), ('Kite', DATE '2026-02-10'), ('Atlas', DATE '2026-01-01')) s(n, d) ORDER BY 1, 3""").fetchall()
    assert want[0][3] == 0 and got == want


@pytest.mark.parametrize("by, why", [
    (["customer_id", "country"], "one key"),
    (["month"], "a calendar key"),
    (["cohort_month"], "cohort date"),
    (["life_week"], "a step of life"),
    (["account_day"], "a time axis"),
    (["orders_d7"], "a dimension from a measure"),
    (["plan_then"], "a dimension of a state"),
    (["nothing"], "unknown dimension"),
])
def test_a_spine_key_is_a_value_a_table_holds(engine, by, why):
    with pytest.raises(QueryError, match=why):
        engine.compile_features({"measures": ["revenue"], "by": by}, spine=[[1, "2026-03-01"]])


def test_a_spine_leaves_no_row_out(engine):
    """`having` and a merge of small groups would take a key's row out of the answer of its day, and the key would read
    as one without rows (0): refused."""
    for request_, why in [({"measures": ["revenue"], "having": {"revenue": {"gt": 100}}}, "having"),
                          ({"measures": ["revenue"], "min_group": True}, "min_group")]:
        with pytest.raises(QueryError, match=why):
            engine.compile_features(request_, spine=[[1, "2026-03-01"]])
    engine.compile_features({"measures": ["revenue"], "min_group": False}, spine=[[1, "2026-03-01"]])


def test_a_spine_table_reads_the_snapshot_of_each_day_before(tmp_path):
    """`lake` with a spine table: its days read first, then each answer reads the DuckLake snapshot made last before the
    midnight after its as_of (the day before the spine's date): an amount corrected on 5 March is read as it was by the
    rows as of 4 March, as corrected by those as of 5 March and later."""
    import duckdb
    from conftest import DATA, MODEL

    from maratus import Engine, SpineTable
    con = duckdb.connect()
    try:
        con.execute("INSTALL ducklake")
        con.execute("LOAD ducklake")
    except duckdb.Error as e:
        pytest.skip(f"the DuckDB extension ducklake cannot be installed or loaded here ({e})")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(f"ATTACH 'ducklake:{(tmp_path / 'meta.duckdb').as_posix()}' AS lake (DATA_PATH '{(tmp_path / 'files').as_posix()}')")
    con.execute(f"CREATE SCHEMA shop; USE memory.shop; {DATA}")
    tables = ["orders", "customers", "campaigns"]
    for t in tables:
        con.execute(f"CREATE TABLE lake.{t} AS FROM memory.shop.{t}")
    con.execute("USE memory.main")
    before = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    con.execute("UPDATE lake.orders SET amount = amount * 2 WHERE order_id % 7 = 0")
    after = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    con.execute(f"""UPDATE __ducklake_metadata_lake.ducklake_snapshot SET snapshot_time = CASE WHEN snapshot_id <= {before}
                    THEN TIMESTAMPTZ '2026-01-01 12:00:00+00' ELSE TIMESTAMPTZ '2026-03-05 12:00:00+00' END""")
    con.execute("""CREATE TABLE labels AS SELECT * FROM (VALUES (3, DATE '2026-03-05'), (5, DATE '2026-03-06'), (7, DATE '2026-03-20'),
                   (3, DATE '2026-02-01')) t(cid, d)""")
    engine = Engine.from_file(MODEL, tables={t: f"lake.{t}" for t in tables}, con=con)
    r = engine.features({"measures": ["revenue", "orders"]}, spine=SpineTable("labels", "cid", "d"), lake="lake")
    picked = {"2026-01-31": before, "2026-03-04": before, "2026-03-05": after, "2026-03-19": after}
    assert r.request["snapshots"] == picked and r.request["lake"] == "lake"
    want = [con.execute(f"""SELECT DATE '{d}', DATE '{d}' - 1, {c}, sum(amount), nullif(count(*), 0) FROM lake.orders AT (VERSION => {v})
                            WHERE customer_id = {c} AND order_date < DATE '{d}'""").fetchone()
            for c, d, v in [(3, "2026-02-01", before), (3, "2026-03-05", before), (5, "2026-03-06", after), (7, "2026-03-20", after)]]
    close(list(r.rows), want)
    assert want[0][3] is None and want[1][3] is not None and want[1][3] != con.execute("SELECT sum(amount) FROM lake.orders WHERE customer_id = 3 AND order_date < DATE '2026-03-05'").fetchone()[0], \
        "customer 3 must have an order corrected after 4 March, or this test proves nothing"
    with pytest.raises(QueryError, match="not both"):
        engine.features({"measures": ["revenue"]}, spine=SpineTable("labels", "cid", "d"), lake="lake", snapshots={"2026-03-04": before})
    with pytest.raises(QueryError, match="before the first snapshot"):
        engine.features({"measures": ["revenue"]}, spine=[[3, "2026-01-01"]], lake="lake")


def test_a_measure_trimmed_of_outliers_is_empty_for_an_entity_without_rows(con):
    """A trim leaves its outliers out of the measure (empty for them, as for a dimension from a measure), ranked among
    every customer of the day, not among the answer's rows: a customer without rows of the measure is not an outlier,
    its value is 0 as the untrimmed measure's (it was empty, named in the note, so that it hung on whether another
    measure made the row: review of 20 Dec 2026). Customers with orders but no refund by the day; empty before signup."""
    engine = shop_engine("duckdb")
    pairs = [[c, "2026-04-01"] for (c,) in con.execute("""SELECT customer_id FROM customers c WHERE EXISTS (SELECT 1 FROM orders o
        WHERE o.customer_id = c.customer_id AND o.order_date < DATE '2026-04-01') AND NOT EXISTS (SELECT 1 FROM orders o
        WHERE o.customer_id = c.customer_id AND o.refunded_on < DATE '2026-04-01') ORDER BY 1 LIMIT 20""").fetchall()]
    assert len(pairs) == 20
    f = engine.compile_features({"measures": ["refunds@no_top1", "refunds"], "anchor": "signup"}, spine=pairs)
    assert f.unfilled == () and "empty there" not in f.notes[0]
    signed = {c for (c,) in con.execute("SELECT customer_id FROM customers WHERE signup_date <= DATE '2026-03-31'").fetchall()}
    rows = con.execute(f.sql).fetchall()
    assert len(signed & {c for c, _ in pairs}) < 20
    assert [(r[2], r[3], r[4]) for r in rows] == [(c, 0 if c in signed else None, 0 if c in signed else None) for c, _ in pairs]
