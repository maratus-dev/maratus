"""Rollups rebuilt a month at a time (`partition: month`): each month is held up to the day it was built as of, the rest
read from the fact's rows. The whole table is built in the middle of February, March later (complete), May later still
(in part), so February's end, April and May's end are in no partition; every answer is compared with SQL by hand."""
from __future__ import annotations

import copy
import datetime as dt
import re

import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, QueryError, build, compile_query, rollup_sql

WHOLE = "2026-02-10"
MARCH = "2026-04-02"            # March built after it ended
MAY = "2026-05-05"              # May built early
AS_OF = "2026-05-09"            # the last day of the shop's orders
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["rollups"] = {
    "orders_daily": {"measures": ["revenue", "orders"], "dimensions": ["country"], "partition": "month"},
    "orders_monthly": {"measures": ["revenue", "orders"], "grain": "month", "partition": "month"},
    "subs_daily": {"measures": ["mrr", "subscription_days"], "dimensions": ["plan"], "partition": "month"},
}
ROLLED = build(RAW)


def _facts(day: str) -> dict[str, str]:
    """The facts as they stood on the evening of `day`."""
    return {"orders": f"(SELECT * FROM orders WHERE order_date <= DATE '{day}')",
            "subscriptions": f"(SELECT subscription_id, customer_id, plan, mrr, started_on, "
                             f"CASE WHEN ended_on <= DATE '{day}' THEN ended_on END AS ended_on FROM subscriptions WHERE started_on <= DATE '{day}')"}


@pytest.fixture(scope="module")
def built(con):
    """The tables `p_<name>`: built whole as of WHOLE, then March and May put in place of their months."""
    for name in ROLLED.rollups:
        con.execute(f"CREATE OR REPLACE TABLE p_{name} AS {rollup_sql(ROLLED, name, WHOLE, _facts(WHOLE))}")
        grain = ROLLED.rollups[name].grain
        for month, day in (("2026-03", MARCH), ("2026-05", MAY)):
            con.execute(f"DELETE FROM p_{name} WHERE date_trunc('month', \"{grain}\") = DATE '{month}-01'")
            con.execute(f"INSERT INTO p_{name} {rollup_sql(ROLLED, name, day, _facts(day), month=month)}")
    return {name: f"p_{name}" for name in ROLLED.rollups}


def _engine(con, built, use: str | None = None) -> Engine:
    """The engine reading only the rollup `use` (all when None), its days read from the tables themselves."""
    raw = copy.deepcopy(RAW)
    if use is not None:
        raw["rollups"] = {use: raw["rollups"][use]}
    return Engine(build(raw), built, con)


def _same(got, want) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}\n{got[:5]}\n{want[:5]}"
    for g, w in zip(got, want):
        for a, b in zip(g, w, strict=True):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def test_the_days_of_each_partition_are_read_from_its_rows(con, built):
    """The oldest day under the rollup's name (the months without a partition of their own are held as of it), and the
    later partitions each under their month."""
    days = _engine(con, built, "orders_daily").built()
    assert days == {"orders_daily": dt.date(2026, 2, 10), "orders_daily@2026-03": dt.date(2026, 4, 2), "orders_daily@2026-05": dt.date(2026, 5, 5)}


@pytest.mark.parametrize("use", ["orders_daily", "orders_monthly"])
def test_an_answer_reads_each_month_up_to_its_day_and_the_rest_from_the_rows(con, built, use):
    engine = _engine(con, built, use)
    c = engine.compile({"measures": ["revenue", "orders"], "by": ["month"], "as_of": AS_OF})
    want = known(con, AS_OF).execute("SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount), count(*) FROM orders GROUP BY 1 ORDER BY 1").fetchall()
    _same(con.execute(c.sql).fetchall(), want)
    assert re.search(rf"\bp_{use}(?: AS)? r\b", c.sql) and re.search(r"\bFROM orders(?: AS)? orders\b", c.sql), c.sql
    assert [u.verdict for u in c.rollups] == ["read", "read"], [str(u) for u in c.rollups]


def test_a_month_held_after_a_gap_is_read_from_the_rollup_alone(con, built):
    """March, built after it ended: a request of March reads no row of the fact, though February's end before it is missing."""
    engine = _engine(con, built, "orders_daily")
    query = {"measures": ["revenue", "orders"], "by": ["day"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF}
    c = engine.compile(query)
    want = known(con, AS_OF).execute("""SELECT order_date, sum(amount), count(*) FROM orders
                                        WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
    _same(con.execute(c.sql).fetchall(), want)
    assert not re.search(r"\bFROM orders(?: AS)? orders\b", c.sql), c.sql
    # April is in no partition: the rows
    c = engine.compile({**query, "period": ["2026-04-01", "2026-04-30"]})
    assert re.search(r"\bFROM orders(?: AS)? orders\b", c.sql), c.sql


def test_the_gaps_between_partitions_are_read_once(con, built):
    """The answer is the rows' one by day too: a day read twice (by a partition and by the rows) or not at all would show."""
    engine = _engine(con, built, "orders_daily")
    for query in ({"measures": ["revenue"], "by": ["day", "country"], "as_of": AS_OF},
                  {"measures": ["orders@last(7, day)"], "by": ["day"], "period": ["2026-02-20", "2026-04-10"], "as_of": AS_OF},
                  {"measures": ["revenue@shift(-1, month)"], "by": ["month"], "as_of": AS_OF},
                  {"measures": ["revenue"], "as_of": "2026-03-20"}):
        plain = compile_query(ROLLED, query, rollups={})
        _same(con.execute(engine.compile(query).sql).fetchall(), con.execute(plain.sql).fetchall())


def test_states_read_each_month_of_their_snapshot_up_to_its_day(con, built):
    engine = _engine(con, built, "subs_daily")
    query = {"measures": ["mrr", "subscription_days"], "by": ["month", "plan"], "as_of": AS_OF}
    c = engine.compile(query)
    _same(con.execute(c.sql).fetchall(), con.execute(compile_query(ROLLED, query, rollups={}).sql).fetchall())
    assert "p_subs_daily" in c.sql and c.rollups[0].verdict == "read"


def test_days_given_to_the_engine_for_the_partitions(con, built):
    days = {"orders_daily": WHOLE, "orders_daily@2026-03": MARCH, "orders_daily@2026-05": MAY}
    engine = Engine(build({**copy.deepcopy(RAW), "rollups": {"orders_daily": RAW["rollups"]["orders_daily"]}}), built, con, rollups=days)
    query = {"measures": ["revenue"], "by": ["month"], "as_of": AS_OF}
    _same(con.execute(engine.compile(query).sql).fetchall(), con.execute(compile_query(ROLLED, query, rollups={}).sql).fetchall())


@pytest.mark.parametrize("rollup, error", [
    ({"measures": ["revenue"], "grain": "week", "partition": "month"}, "a month is not made of whole weeks"),
    ({"measures": ["revenue"], "grain": "quarter", "partition": "month"}, "grain must be day or month"),
    ({"measures": ["revenue"], "partition": "week"}, "partition must be month"),
])
def test_a_partition_the_engine_could_not_read_right_is_refused(rollup, error):
    raw = copy.deepcopy(RAW)
    raw["rollups"] = {"bad": rollup}
    with pytest.raises(ModelError, match=error):
        build(raw)


def test_a_month_of_a_rollup_without_partition_is_refused():
    raw = copy.deepcopy(RAW)
    raw["rollups"] = {"whole": {"measures": ["revenue"]}}
    with pytest.raises(QueryError, match="it is built whole"):
        rollup_sql(build(raw), "whole", MARCH, month="2026-03")
    with pytest.raises(QueryError, match="expected a month"):
        rollup_sql(ROLLED, "orders_daily", MARCH, month="March")
