"""Point-in-time features (features.py): a request as of each date of a list, every fact read up to that date, against
SQL written by hand on the raw tables, on every database. The shop's orders run from January to May, so a customer's
orders, refunds and subscriptions after a date of the list would change the values as of that date: what a naive join
of features computed on all the data reads, and what a feature table must not."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import DATA, MODEL, known, said, shop_engine

from maratus import NOTE_CODES, Engine, QueryError, SpineTable, build

DATES = ["2026-02-15", "2026-03-15"]
SPINE = "d(as_of) AS (VALUES (DATE '2026-02-15'), (DATE '2026-03-15'))"


def close(got, want):
    """Rows equal, numbers within a small tolerance (sums added in another order)."""
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w), (g, w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def features(backend, request, dates=DATES, **kw):
    f = shop_engine(backend.name).compile_features(request, dates, **kw)
    assert all(n.code in NOTE_CODES for n in f.notes)
    return f, backend.query(f.sql)


# each customer as of each date: the customers with a first order on or before it, their orders, revenue and refunds
# up to it, a refund counted on the day of the refund (its own date), not on the day of the order
BY_HAND = f"""
    WITH {SPINE}
    SELECT d.as_of, c.customer_id,
           coalesce((SELECT sum(amount) FROM orders o WHERE o.customer_id = c.customer_id AND o.order_date <= d.as_of), 0),
           (SELECT count(*) FROM orders o WHERE o.customer_id = c.customer_id AND o.order_date <= d.as_of),
           (SELECT count(*) FROM orders o WHERE o.customer_id = c.customer_id AND o.refunded_on <= d.as_of),
           1
    FROM d JOIN customers c ON c.first_order_date <= d.as_of ORDER BY 1, 2"""


def test_features_read_every_fact_up_to_each_date(con, backend):
    f, got = features(backend, {"measures": ["revenue", "orders", "refunds", "new_customers"]})
    assert f.columns == ("as_of", "customer_id", "revenue", "orders", "refunds", "new_customers")
    assert f.keys == ("as_of", "customer_id") and said(f.notes, backend) == ()
    close(got, con.execute(BY_HAND).fetchall())


def test_a_naive_join_leaks_and_features_do_not(con):
    """Features computed once on all the data and joined to each (customer, date), the naive way, read the orders after
    the date. The feature table reads none of them, and neither does the plain request as of the date (since 16 Dec
    2026 as_of cuts every fact, SEMANTICS section 2: a feature is a request as of its date)."""
    want = con.execute(BY_HAND).fetchall()
    naive = con.execute(f"""
        WITH {SPINE}, f AS (SELECT c.customer_id, coalesce(sum(o.amount), 0) r, count(o.order_id) n,
                                   count(o.refunded_on) rf, 1 nc
                            FROM customers c LEFT JOIN orders o USING (customer_id) GROUP BY 1)
        SELECT d.as_of, c.customer_id, f.r, f.n, f.rf, f.nc
        FROM d JOIN customers c ON c.first_order_date <= d.as_of JOIN f USING (customer_id) ORDER BY 1, 2""").fetchall()
    leaked = [(w, n) for w, n in zip(want, naive) if w != n]
    assert len(leaked) > 300, "the data must have orders after the dates, or this test proves nothing"
    engine = shop_engine("duckdb")
    measures = ["revenue", "orders", "refunds", "new_customers"]
    close(con.execute(engine.compile_features({"measures": measures}, DATES).sql).fetchall(), want)
    from maratus.features import entity_key
    model, key = entity_key(engine.model)
    as_of = Engine(model).sql({"measures": measures, "by": [key], "as_of": DATES[0], "min_group": False})
    first = [w for w in want if w[0] == dt.date(2026, 2, 15)]
    rows = {r[0]: r for r in con.execute(as_of).fetchall()}
    close([(w[0], *rows[w[1]]) for w in first], first)                 # a request as of the date reads no order after it either


def test_a_trim_ranks_and_a_state_is_read_as_of_each_date(con, backend):
    """Without `by`, one row per date: the customers above the 0.99 quantile of revenue as it was on the date are left
    out (not those of all time), the subscriptions held at the end of the date are read, those started later are not."""
    f, got = features(backend, {"measures": ["revenue@no_whales", "mrr", "buyers"], "by": []})
    assert [n.code for n in f.notes] == ["NOT_RANKED", "STATE_DAY"]     # the guests of no_whales: none here
    # one note of the day a state is read on, with the dates of the table, not one per date (review of 20 Dec 2026)
    assert str(f.notes[1]) == ("mrr: a state without a calendar key, read on one day, at the end of one day per date of the table: "
                               "2026-02-15, 2026-03-15; break it down by day, week, month... to read it in each")
    want = con.execute(f"""
        WITH {SPINE},
             per AS (SELECT d.as_of, o.customer_id, sum(o.amount) s FROM d JOIN orders o ON o.order_date <= d.as_of GROUP BY 1, 2),
             q AS (SELECT as_of, quantile_cont(s, 0.99) q FROM per GROUP BY 1)
        SELECT d.as_of,
               (SELECT sum(s) FROM per JOIN q USING (as_of) WHERE per.as_of = d.as_of AND s <= q.q),
               (SELECT sum(mrr) FROM subscriptions WHERE started_on <= d.as_of AND (ended_on IS NULL OR ended_on > d.as_of)),
               (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date <= d.as_of)
        FROM d ORDER BY 1""").fetchall()
    close(got, want)


def test_a_dimension_from_a_measure_and_a_relative_period_count_back_from_each_date(con, backend):
    """By the customer's country, the revenue of the 30 days up to each date (`period` counted back from it) of the
    customers whose average order up to the date (`customer_aov`, in bins) is 100 or more."""
    _, got = features(backend, {"measures": ["revenue", "buyers"], "by": ["country"], "period": "last 30 days",
                                "filters": {"customer_aov": {"between": [100, None]}}})
    want = con.execute(f"""
        WITH {SPINE},
             aov AS (SELECT d.as_of, o.customer_id, sum(o.amount) / count(*) v FROM d JOIN orders o ON o.order_date <= d.as_of GROUP BY 1, 2)
        SELECT d.as_of, c.country, sum(o.amount), count(DISTINCT o.customer_id)
        FROM d JOIN orders o ON o.order_date BETWEEN d.as_of - 29 AND d.as_of JOIN customers c USING (customer_id)
             JOIN aov ON aov.as_of = d.as_of AND aov.customer_id = o.customer_id
        WHERE aov.v >= 100 GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""").fetchall()
    close(got, want)


@pytest.mark.parametrize("request_, why", [
    ({"measures": ["revenue"], "totals": True}, "no total rows"),
    ({"measures": ["revenue"], "as_of": "2026-03-01"}, "the dates are the as_of"),
    ({"measures": ["revenue"], "snapshot": 3}, "`snapshots`"),
    ({"measures": ["revenue"], "sample": 0.5}, "each entity's own values"),
])
def test_what_would_read_past_a_date_is_refused(engine, request_, why):
    with pytest.raises(QueryError, match=why):
        engine.compile_features(request_, DATES)


def test_dates_are_checked(engine):
    for dates, why in [([], "a list of dates"), ("2026-03-01", "a list of dates"), (["2026-13-01"], "expected dates"),
                       ([f"2026-01-{d:02}" for d in range(1, 32)] * 5 + [f"2026-02-{d:02}" for d in range(1, 29)] +
                        [f"2026-03-{d:02}" for d in range(1, 32)] + [f"2026-04-{d:02}" for d in range(1, 31)] +
                        [f"2026-05-{d:02}" for d in range(1, 32)], "at most 120")]:
        with pytest.raises(QueryError, match=why):
            engine.compile_features({"measures": ["revenue"]}, dates)
    f = engine.compile_features({"measures": ["revenue"]}, ["2026-03-15", "2026-02-15", dt.date(2026, 2, 15)])
    assert f.dates == (dt.date(2026, 2, 15), dt.date(2026, 3, 15))


def test_a_shift_forward_reads_no_row_after_a_date(con, backend):
    """By country and month, the revenue of the month after (`shift(1, month)`): as of 15 March, February's row is 1-15
    March, March's is empty; by a dimension from such a measure, each customer's revenue a week later so far. The orders
    after a date change nothing: the same answer on the tables as they stood on it (until 22 Dec 2026 both were refused)."""
    _, got = features(backend, {"measures": ["revenue@shift(1, month)", "revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "fill": False})
    want = con.execute(f"""
        WITH {SPINE}, m AS (SELECT d.as_of, CAST(date_trunc('month', o.order_date) AS DATE) m, sum(o.amount) v FROM d JOIN orders o ON o.order_date <= d.as_of GROUP BY 1, 2)
        SELECT m.as_of, m.m, n.v, m.v FROM m LEFT JOIN m n ON n.as_of = m.as_of AND n.m = m.m + INTERVAL 1 MONTH ORDER BY 1, 2""").fetchall()
    close(got, want)
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["spent_later"] = {"measure": "revenue@shift(1, week)", "bins": [100, 300]}
    engine = Engine(build(raw))
    for day in DATES:
        f = engine.compile_features({"measures": ["buyers", "revenue@D7@shift(1, month)"], "by": ["spent_later"]}, [day])
        rows = con.execute(f.sql).fetchall()
        close(rows, known(con, day).execute(f.sql).fetchall())
        close([r[:3] for r in rows], con.execute(f"""
            WITH s AS (SELECT c.customer_id, sum(o.amount) v FROM customers c JOIN orders o USING (customer_id) WHERE o.order_date <= DATE '{day}' GROUP BY 1)
            SELECT DATE '{day}', b, count(*) FROM (SELECT CASE WHEN v < 100 THEN -CAST('inf' AS DOUBLE) WHEN v < 300 THEN 100 ELSE 300 END b FROM s) GROUP BY 2 ORDER BY 2""").fetchall())


def test_a_value_of_the_next_row_is_the_one_there_by_each_date(con):
    """`next`: the next order of a customer is empty until it is there: as of each date, the amounts of the orders
    with a next one by the date; an order after the date changes nothing (until 22 Dec 2026 a feature request refused it)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["repeats"] = {"table": "orders", "date": "order_date", "time": "order_id", "entity": "customer_id",
                               "next": {"next_amount": "amount"}}
    raw["measures"]["next_spend"] = {"fact": "repeats", "agg": "sum", "expr": "next_amount"}
    f = Engine(build(raw)).compile_features({"measures": ["revenue", "next_spend"], "by": ["country"]}, DATES)
    want = con.execute(f"""
        WITH {SPINE}, o AS (SELECT d.as_of, customer_id, amount, lead(amount) OVER (PARTITION BY d.as_of, customer_id ORDER BY order_date, order_id) n
                            FROM d JOIN orders ON order_date <= d.as_of)
        SELECT as_of, country, sum(amount), sum(n) FROM o JOIN customers USING (customer_id) GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""").fetchall()
    close(con.execute(f.sql).fetchall(), want)
    late = Engine(build(raw)).compile_features({"measures": ["next_spend"], "by": ["country"]}, DATES[1:])
    close(con.execute(late.sql).fetchall(), known(con, DATES[1]).execute(late.sql).fetchall())


# weekly revenue and orders of each country from the 1st of February, as of a Wednesday: the week as_of cuts through
# (16-22 March) is left out, each series starts at its first week with orders; the country's revenue of the whole
# period, a covariate, counts the orders up to as_of only (not those of 19-22 March)
SERIES = {"measures": ["revenue", "orders", "revenue@total(week)"], "by": ["country", "week"], "period": ["2026-02-02", "2026-03-22"], "as_of": "2026-03-18"}


def test_series_are_long_and_end_on_the_last_complete_period(con, backend):
    s = shop_engine(backend.name).compile_series(SERIES)
    from maratus.features import series_rows
    columns, rows, notes = series_rows(s, backend.query(s.sql))
    assert columns == ("item_id", "timestamp", "revenue", "orders", "revenue@total(week)")
    assert [n.code for n in said(notes, backend)] == ["SERIES_CUT"] and "2026-03-16" in said(notes, backend)[0]
    want = con.execute("""
        WITH whole AS (SELECT c.country, sum(o.amount) s FROM orders o JOIN customers c USING (customer_id)
                       WHERE o.order_date BETWEEN DATE '2026-02-02' AND DATE '2026-03-18' GROUP BY 1)
        SELECT coalesce(c.country, '—'), CAST(date_trunc('week', o.order_date) AS DATE) w, sum(o.amount), count(*), any_value(whole.s)
        FROM orders o JOIN customers c USING (customer_id) JOIN whole ON whole.country IS NOT DISTINCT FROM c.country
        WHERE o.order_date BETWEEN DATE '2026-02-02' AND DATE '2026-03-15' GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    close(list(rows), want)


def test_a_series_keeps_the_whole_periods_only(con, backend):
    """A series is what a model is trained on, so a part of a period is left out wherever it comes from, with a note:
    `revenue@D30` by month as of 30 April ends in March (April counts the cohort of one day, the only one that has
    lived 30 days), and weekly orders of a `period` that starts on a Wednesday start with the next week."""
    from maratus.features import series_rows
    s = shop_engine(backend.name).compile_series({"measures": ["revenue@D30"], "by": ["month"], "as_of": "2026-04-30", "period": ["2026-01-01", "2026-04-30"]})
    _, rows, notes = series_rows(s, backend.query(s.sql))
    want = con.execute("""SELECT 'all', CAST(date_trunc('month', c.first_order_date) AS DATE) m, sum(o.amount)
                          FROM customers c JOIN orders o USING (customer_id)
                          WHERE c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND o.order_date - c.first_order_date < 30
                            AND o.order_date <= DATE '2026-04-30' GROUP BY 2 ORDER BY 2""").fetchall()
    close(list(rows), want)
    assert [n for n in notes if n.code == "SERIES_CUT" and "2026-04-01" in n] and len(rows) == 3
    s = shop_engine(backend.name).compile_series({"measures": ["orders"], "by": ["week"], "as_of": "2026-03-15", "period": ["2026-02-04", "2026-03-15"]})
    _, rows, notes = series_rows(s, backend.query(s.sql))
    want = con.execute("""SELECT 'all', CAST(date_trunc('week', order_date) AS DATE) w, count(*) FROM orders
                          WHERE order_date BETWEEN DATE '2026-02-09' AND DATE '2026-03-15' GROUP BY 2 ORDER BY 2""").fetchall()
    close(list(rows), want)
    assert [n.code for n in said(notes, backend)] == ["SERIES_CUT"] and "2026-02-02" in said(notes, backend)[0]


def test_a_series_starts_at_its_first_value(con):
    """A customer's weekly orders: the weeks before its first order are not zeros of the series (fill makes them)."""
    engine = shop_engine("duckdb")
    r = engine.series({"measures": ["orders"], "by": ["week", "country"], "as_of": "2026-03-15", "filters": {"country": ["DE"]},
                       "period": ["2026-01-05", "2026-03-15"]}, con)
    assert r.columns == ("item_id", "timestamp", "orders") and [n.code for n in r.notes] == ["KEYS_NOT_CHECKED"]   # an engine without a profile
    first = con.execute("""SELECT min(CAST(date_trunc('week', o.order_date) AS DATE)) FROM orders o JOIN customers c USING (customer_id)
                           WHERE c.country = 'DE' AND o.order_date >= DATE '2026-01-05'""").fetchone()[0]
    assert r.rows[0][:2] == ("DE", first) and len(r.rows) == (dt.date(2026, 3, 9) - first).days // 7 + 1
    one = engine.series({"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-31"}, con)
    assert [x[:2] for x in one.rows] == [("all", dt.date(2026, m, 1)) for m in (1, 2, 3)] and one.notes == ()
    with pytest.raises(QueryError, match="one calendar key"):
        engine.series({"measures": ["revenue"], "by": ["country"]}, con)


def test_snapshots_read_every_table_as_it_was_on_each_date(tmp_path):
    """A DuckLake catalog changed after a date: with a snapshot per date, a feature reads the tables of that snapshot
    (an amount corrected later is not read as of the earlier date)."""
    import duckdb
    con = duckdb.connect()
    try:
        con.execute("INSTALL ducklake")
        con.execute("LOAD ducklake")
    except duckdb.Error as e:
        pytest.skip(f"the DuckDB extension ducklake cannot be installed or loaded here ({e})")
    con.execute(f"ATTACH 'ducklake:{(tmp_path / 'meta.duckdb').as_posix()}' AS lake (DATA_PATH '{(tmp_path / 'files').as_posix()}')")
    con.execute(f"CREATE SCHEMA shop; USE memory.shop; {DATA}")
    tables = ["orders", "customers", "campaigns"]
    for t in tables:
        con.execute(f"CREATE TABLE lake.{t} AS FROM memory.shop.{t}")
    con.execute("USE memory.main")
    before = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    con.execute("UPDATE lake.orders SET amount = amount * 2 WHERE order_id % 7 = 0")
    after = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    engine = Engine.from_file(MODEL, tables={t: f"lake.{t}" for t in tables}, con=con)
    r = engine.features({"measures": ["revenue"], "by": []}, DATES, snapshots={"2026-02-15": before, "2026-03-15": after})
    want = [con.execute(f"SELECT DATE '{d}', sum(amount) FROM lake.orders AT (VERSION => {v}) WHERE order_date <= DATE '{d}'").fetchone()
            for d, v in zip(DATES, (before, after))]
    close(list(r.rows), want)
    assert r.request["snapshots"] == {"2026-02-15": before, "2026-03-15": after}
    with pytest.raises(QueryError, match="no snapshot for 2026-03-15"):
        engine.compile_features({"measures": ["revenue"]}, DATES, snapshots={"2026-02-15": before})
    today = dt.date.today()
    assert engine.lake_snapshots("lake", [today + dt.timedelta(days=1)]) == {today + dt.timedelta(days=1): after}
    with pytest.raises(QueryError, match="before the first snapshot"):
        engine.lake_snapshots("lake", ["2000-01-01"])


def test_the_command_writes_parquet_with_the_notes(tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    db = tmp_path / "shop.duckdb"
    import duckdb
    duckdb.connect(str(db)).execute(DATA).close()
    root = Path(__file__).resolve().parents[1]
    run = [sys.executable, str(root / "tests" / "command.py")]
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    out = tmp_path / "features.parquet"
    p = subprocess.run([*run, "features", str(MODEL), str(db), "--request", json.dumps({"measures": ["revenue", "mrr"], "by": []}),
                        "--dates", ",".join(DATES), "--out", str(out)], check=False, capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    table = pq.read_table(out)
    assert table.column_names == ["as_of", "revenue", "mrr"] and table.num_rows == 2
    meta = json.loads(table.schema.metadata[b"maratus"])
    assert [n["code"] for n in meta["notes"]] == ["STATE_DAY"] and meta["keys"] == ["as_of"]
    out = tmp_path / "series.parquet"
    p = subprocess.run([*run, "series", str(MODEL), str(db), "--request", json.dumps(SERIES), "--out", str(out)], check=False, capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    table = pq.read_table(out)
    assert table.column_names == ["item_id", "timestamp", "revenue", "orders", "revenue@total(week)"]
    assert [n["code"] for n in json.loads(table.schema.metadata[b"maratus"])["notes"]] == ["SERIES_CUT"]


def shop_spine(con):
    """(customer, date) pairs, each customer with its own date: the day of its second order (that order on the label's
    day, so a table that read the day itself would count it), the day of its first order for every fifth customer (no
    order before it: its measures empty), a pair given twice and a key the entity table does not hold."""
    rows = con.execute("""
        SELECT customer_id, min(order_date) FILTER (WHERE n = 2), min(order_date)
        FROM (SELECT customer_id, order_date, row_number() OVER (PARTITION BY customer_id ORDER BY order_date, order_id) n FROM orders)
        GROUP BY 1 HAVING count(*) >= 2 ORDER BY 1 LIMIT 60""").fetchall()
    pairs = [[c, (first if c % 5 == 0 else second).isoformat()] for c, second, first in rows]
    return [*pairs, pairs[3], [10 ** 6, pairs[0][1]]]


def spine_by_hand(con, pairs):
    """The rows of a spine's feature table, by hand: each known customer as of the day before its date."""
    con.execute("CREATE OR REPLACE TEMP TABLE sp(customer_id BIGINT, d DATE)")
    con.executemany("INSERT INTO sp VALUES (?, ?)", pairs)
    return con.execute("""
        SELECT DISTINCT s.d, s.d - 1, s.customer_id,
               (SELECT sum(amount) FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d),
               (SELECT nullif(count(*), 0) FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d),
               CASE WHEN EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = s.customer_id AND o.order_date < s.d)
                    THEN (SELECT count(*) FROM orders o WHERE o.customer_id = s.customer_id AND o.refunded_on < s.d) END
        FROM sp s JOIN customers c USING (customer_id) ORDER BY 1, 3""").fetchall()


SPINE_MEASURES = {"measures": ["revenue", "orders", "refunds"]}


def test_a_spine_reads_each_entity_as_of_the_day_before_its_own_date(con, backend):
    """Feast's point-in-time join: a row per known pair of the spine, nothing of the label's day read (the order on that
    day is not counted), measures empty where the customer has no order before it, the unknown key left out and counted
    in a note; the same values as the feature table of the day before each date."""
    pairs = shop_spine(con)
    engine = shop_engine(backend.name)
    f = engine.compile_features(SPINE_MEASURES, spine=pairs)
    assert f.columns == ("spine_date", "as_of", "customer_id", "revenue", "orders", "refunds")
    assert f.keys == ("spine_date", "as_of", "customer_id") and [n.code for n in said(f.notes, backend)] == ["SPINE"]
    got = backend.query(f.sql)
    want = spine_by_hand(con, pairs)
    assert len(want) == len(pairs) - 2 and sum(1 for w in want if w[3] is None) >= 10
    close(got, want)
    days = sorted({dt.date.fromisoformat(d) - dt.timedelta(days=1) for _, d in pairs})
    every = {(r[0], r[1]): r[2:] for r in backend.query(engine.compile_features(SPINE_MEASURES, days).sql)}
    for g in got:
        assert every.get((g[1], g[2]), (None, None, None)) == tuple(g[3:]), g
    on_the_day = con.execute(f"""SELECT count(*) FROM orders o JOIN sp USING (customer_id) WHERE o.order_date = sp.d
                                 AND customer_id <> {10 ** 6}""").fetchone()[0]
    assert on_the_day >= 40, "orders on the label's day must exist, or this test proves nothing about leakage"


def test_the_engine_notes_a_spine_and_its_unknown_keys(con):
    pairs = shop_spine(con)
    r = Engine.from_file(MODEL, con=con).features(SPINE_MEASURES, spine=pairs)
    assert [n.code for n in r.notes] == ["SPINE", "SPINE_LEFT_OUT"] and "1 of the spine's 61 (entity, date) pairs" in r.notes[1]
    assert r.request["spine"][-1] == [10 ** 6, pairs[0][1]] and "dates" not in r.request
    assert [n.code for n in Engine.from_file(MODEL, con=con).features(SPINE_MEASURES, spine=pairs[:5]).notes] == ["SPINE"]


def test_a_spine_table_is_read_by_the_database(con):
    """The spine as a table: its dates read first, a timestamp read as its day (any time of it), the same rows as the
    pairs give; its names checked, never a request's."""
    pairs = shop_spine(con)
    want = spine_by_hand(con, pairs)
    con.execute("CREATE OR REPLACE TABLE labels AS SELECT customer_id AS cid, d + INTERVAL 13 HOUR AS at FROM sp")
    engine = Engine.from_file(MODEL, con=con)
    r = engine.features(SPINE_MEASURES, spine=SpineTable("labels", "cid", "at"))
    close(list(r.rows), want)
    assert [n.code for n in r.notes] == ["SPINE", "SPINE_LEFT_OUT"] and r.request["spine"] == {"table": "labels", "key": "cid", "date": "at"}
    for bad in [("labels; DROP TABLE orders", "cid", "at"), ("labels", "cid at", "at"), ("labels", "cid", "")]:
        with pytest.raises(QueryError, match="not a plain name"):
            SpineTable(*bad)
    with pytest.raises(QueryError, match="read from it first"):
        engine.compile_features(SPINE_MEASURES, spine=SpineTable("labels", "cid", "at"))


@pytest.mark.parametrize("spine, why", [
    ([], "pairs"),
    ("1,2026-03-01", "pairs"),
    ([[1]], "a pair"),
    ([[1.5, "2026-03-01"]], "whole number or a text"),
    ([[True, "2026-03-01"]], "whole number or a text"),
    ([[1, "March"]], "expected a date"),
    ([[1, "2026-03-01"]] * 10_001, "at most 10000 pairs"),
    ([[1, (dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat()] for i in range(121)], "at most 120"),
])
def test_a_spine_is_checked(engine, spine, why):
    with pytest.raises(QueryError, match=why):
        engine.compile_features(SPINE_MEASURES, spine=spine)


def test_a_spine_takes_one_key_of_a_table(engine):
    for request_, why in [({"measures": ["revenue"], "by": ["customer_id", "country"]}, "one key"),
                          ({"measures": ["revenue"], "by": ["month"]}, "a calendar key"),
                          ({"measures": ["revenue"], "sample": 0.5}, "each entity's own values"),
                          ({"measures": ["revenue"], "as_of": "2026-03-01"}, "the dates are the as_of")]:
        with pytest.raises(QueryError, match=why):
            engine.compile_features(request_, spine=[[1, "2026-03-01"]])
    with pytest.raises(QueryError, match="not both"):
        engine.compile_features(SPINE_MEASURES, DATES, spine=[[1, "2026-03-01"]])
    with pytest.raises(QueryError, match="or a spine"):
        engine.compile_features(SPINE_MEASURES)
    assert engine.compile_features({**SPINE_MEASURES, "by": ["customer_id"]}, spine=[[1, "2026-03-01"]]).dates == (dt.date(2026, 3, 1),)


def test_the_command_reads_a_spine_table(tmp_path):
    db = tmp_path / "shop.duckdb"
    import duckdb
    c = duckdb.connect(str(db))
    c.execute(DATA)
    c.execute("CREATE TABLE labels AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-02')) t(cid, d)")
    c.close()
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    p = subprocess.run([sys.executable, str(root / "tests" / "command.py"), "features", str(MODEL), str(db), "--request", json.dumps(SPINE_MEASURES),
                        "--spine", "labels,cid,d"], check=False, capture_output=True, text=True, env=env)
    assert p.returncode == 0, p.stderr
    assert "spine_date" in p.stdout and "2026-03-01" in p.stdout and "2026-02-28" in p.stdout
