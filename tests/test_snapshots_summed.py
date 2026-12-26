"""A daily snapshot declared as a plain fact and read with `sum`:
the profile finds a fact whose (entity, day) pairs are unique and that has rows on nearly every day of each entity, and
an answer that adds such a sum up over rows of several days gets the note SNAPSHOT_SUMMED. A note, not a refusal: daily
activity looks the same. The answer's numbers stay what SQL written here gives."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
import yaml

from maratus import Engine, build
from maratus.data_profile import _looks_daily

MODEL = """
name: snapshots
tables:
  customers: {key: customer_id}
entity: {table: customers, key: customer_id, anchor: first_day}
facts:
  balances: {table: balances, date: day, entity: customer_id}
  logins: {table: logins, date: day, entity: customer_id}
  customers: {table: customers, date: first_day, entity: customer_id}
measures:
  balance: {fact: balances, agg: sum, expr: amount}           # a snapshot read as a flow: the mistake
  avg_balance: {fact: balances, agg: avg, expr: amount}
  logins: {fact: logins, agg: count}
  new_customers: {fact: customers, agg: count}
"""

START = dt.date(2026, 1, 1)


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INTEGER, first_day DATE)")
    con.execute("CREATE TABLE balances (customer_id INTEGER, day DATE, amount DOUBLE)")
    con.execute("CREATE TABLE logins (customer_id INTEGER, day DATE)")
    con.execute("INSERT INTO customers VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01'), (3, DATE '2026-01-10')")
    days = [START + dt.timedelta(days=d) for d in range(59)]
    rows = [(c, d, float(c * 100 + i % 13)) for c in (1, 2, 3) for i, d in enumerate(days)
            if not (c == 3 and d < dt.date(2026, 1, 10)) and not (c == 2 and d == dt.date(2026, 1, 20))]     # one day missing
    con.executemany("INSERT INTO balances VALUES (?, ?, ?)", rows)
    con.executemany("INSERT INTO logins VALUES (?, ?)", [(c, d) for c in (1, 2) for i, d in enumerate(days) if (i * (c + 2)) % 5 == 0])
    yield con
    con.close()


@pytest.fixture(scope="module")
def engine(con):
    return Engine(build(yaml.safe_load(MODEL)), con=con)


def test_the_profile_finds_the_snapshot(engine):
    """Balances: 167 rows on the 168 days from each customer's first row to its last; logins: a day in five or so."""
    assert engine.profile is not None and engine.profile.snapshots == (("balances", round(167 / 168, 4)),)


def test_a_sum_of_it_by_month_is_noted(engine, con):
    r = engine.run({"measures": ["balance", "avg_balance", "logins"], "by": ["month"], "as_of": "2026-02-28"})
    want = con.execute("""SELECT m, b, a, l FROM (SELECT date_trunc('month', day)::DATE AS m, sum(amount) AS b, avg(amount) AS a FROM balances GROUP BY 1)
                          JOIN (SELECT date_trunc('month', day)::DATE AS m, count(*) AS l FROM logins GROUP BY 1) USING (m) ORDER BY m""").fetchall()
    assert [tuple(row) for row in r.rows] == [(m, b, pytest.approx(a), n) for m, b, a, n in want]
    said = [n for n in r.notes if n.code == "SNAPSHOT_SUMMED"]
    assert len(said) == 1 and said[0].startswith("balance: balances looks like a daily snapshot (one row per customer_id and day, rows on 99%")
    assert "say kind: stock on the measure" in said[0]


@pytest.mark.parametrize("req", [
    {"measures": ["balance"], "by": ["day"]},                                # each row one day: the day's total
    {"measures": ["balance"], "period": ["2026-02-03", "2026-02-03"]},
    {"measures": ["avg_balance", "logins"], "by": ["month"]},              # an average; a fact that is no snapshot
])
def test_no_note_where_nothing_is_added_up_over_days(engine, req):
    r = engine.run({**req, "as_of": "2026-02-28"})
    assert not [n for n in r.notes if n.code == "SNAPSHOT_SUMMED"]


def test_a_window_adds_up_days_too(engine):
    r = engine.run({"measures": ["balance@last(7, day)"], "by": ["day"], "period": ["2026-02-01", "2026-02-02"], "as_of": "2026-02-28"})
    assert [n.split(":")[0] for n in r.notes if n.code == "SNAPSHOT_SUMMED"] == ["balance"]


@pytest.mark.parametrize("args, share", [
    ((10, 10, 10, 10), 1.0),           # every entity on every day of its span
    ((10, 10, 9, 10), 0.9),
    ((10, 10, 8, 10), None),           # a day in five missing: events, not a snapshot
    ((10, 9, 10, 10), None),           # an (entity, day) pair twice
    ((10, 10, 4, 4), None),            # most rows of entities seen on one day only
    ((0, 0, 0, 0), None),
])
def test_what_looks_daily(args, share):
    assert _looks_daily(*args) == share
