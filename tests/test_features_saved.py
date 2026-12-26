"""Feature tables with rollups and saved in the model (features.py, `saved:` with `dates`): a rollup read in a feature
table holds the rows up to each date only, and a saved feature request is written by `materialize` with its dates.
Against SQL written by hand on the raw tables."""
from __future__ import annotations

import datetime as dt
import json

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL
from test_features import close
from test_rollups import BEFORE, ROLLED, STALE

from maratus import Engine, ModelError, build, rollup_sql
from maratus.features import compile_features, step_dates
from maratus.model import PLAIN, DateSteps

BY_CHANNEL = {"measures": ["revenue", "orders"], "by": ["channel"]}
# revenue and orders of each channel up to each date, by hand
HAND = """
    SELECT d.as_of, c.channel, sum(o.amount), count(*)
    FROM (VALUES {dates}) d(as_of) JOIN orders o ON o.order_date <= d.as_of LEFT JOIN campaigns c USING (campaign_id)
    GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST"""


def hand(con, dates):
    return con.execute(HAND.format(dates=", ".join(f"(DATE '{d}')" for d in dates))).fetchall()


@pytest.fixture(scope="module")
def rolled():
    """The shop with every rollup of ROLLED built as of 30 June (after the last row), and as of STALE (from the rows
    known then) under other names."""
    con = duckdb.connect()
    con.execute(DATA)
    for r in ROLLED.rollups.values():
        con.execute(f"CREATE TABLE ru_{r.name} AS {rollup_sql(ROLLED, r.name, '2026-06-30')}")
        con.execute(f"CREATE TABLE ro_{r.name} AS {rollup_sql(ROLLED, r.name, STALE, BEFORE)}")
    yield con
    con.close()


def uses(f, measure="revenue"):
    return {(u.rollup, u.verdict) for u in f.rollups if u.measure == measure}


def test_a_rollup_is_read_in_a_feature_table_up_to_each_date(rolled):
    """A daily rollup is cut by each date; a monthly one is read only for a date that ends its month: within a month its
    row of that month holds the days after the date (read, the feature of 15 February would count the orders of the
    16th to the 28th)."""
    tables = {r.table: f"ru_{r.name}" for r in ROLLED.rollups.values()}
    built = {name: dt.date(2026, 6, 30) for name in ROLLED.rollups}
    dates = ["2026-02-15", "2026-03-31"]
    f = compile_features(ROLLED, BY_CHANNEL, dates, tables, rollups=built)
    assert ("orders_by_day", "read") in uses(f) and ("orders_by_month", "read") in uses(f) and ("orders_by_month", "not_fit") in uses(f)
    why = next(u.why for u in f.rollups if u.rollup == "orders_by_month" and u.verdict == "not_fit")
    assert why == "its grain is month, and built as of 2026-06-30 it holds the days after as_of, 2026-02-15, of the month the request reads up to it"
    assert "ru_orders_by_day" in f.sql and "ru_orders_by_month" in f.sql
    close(rolled.execute(f.sql).fetchall(), hand(rolled, dates))
    assert compile_features(ROLLED, BY_CHANNEL, dates, tables).rollups == ()      # none given: none read, as `compile`


def test_a_rollup_built_before_a_date_has_the_rows_after_it_added(rolled):
    """Built as of 19 March: for 31 March, its days up to the 19th and the orders of the 20th to the 31st (Cube's
    lambda), each cut by the date; for 15 February, its days up to it."""
    tables = {r.table: f"ro_{r.name}" for r in ROLLED.rollups.values()}
    built = {name: dt.date.fromisoformat(STALE) for name in ROLLED.rollups}
    dates = ["2026-02-15", "2026-03-31"]
    f = compile_features(ROLLED, BY_CHANNEL, dates, tables, rollups=built)
    assert ("orders_by_day", "read") in uses(f)
    close(rolled.execute(f.sql).fetchall(), hand(rolled, dates))


def test_the_engine_reads_the_rollups_built(rolled):
    engine = Engine(ROLLED, {r.table: f"ru_{r.name}" for r in ROLLED.rollups.values()}, con=rolled,
                    rollups={name: "2026-06-30" for name in ROLLED.rollups})
    r = engine.features(BY_CHANNEL, ["2026-02-15"])
    close(list(r.rows), hand(rolled, ["2026-02-15"]))
    assert "ru_orders_by_day" in r.sql


@pytest.mark.parametrize("every, last, as_of, want", [
    ("month", 3, "2026-03-15", ["2025-12-31", "2026-01-31", "2026-02-28"]),
    ("month", 2, "2026-03-31", ["2026-02-28", "2026-03-31"]),
    ("day", 3, "2026-03-01", ["2026-02-27", "2026-02-28", "2026-03-01"]),
    ("week", 2, "2026-03-18", ["2026-03-08", "2026-03-15"]),          # weeks from Monday: Sundays
    ("quarter", 2, "2026-05-01", ["2025-12-31", "2026-03-31"]),
    ("year", 1, "2026-12-31", ["2026-12-31"]),
])
def test_moving_dates_are_the_last_period_ends(every, last, as_of, want):
    want = [dt.date.fromisoformat(w) for w in want]
    assert step_dates(DateSteps(every, last), dt.date.fromisoformat(as_of), PLAIN) == tuple(want)


def saved(spec):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["saved"] = {"features": spec}
    return build(raw)


def test_a_saved_feature_request_is_written_with_its_dates(tmp_path):
    """`dates` makes a saved request a feature table: a view (its comment the dates and the notes), a Parquet file; with
    {every, last}, the last period ends as of today minus the model's as_of_lag (all of them after the shop's rows
    here: the totals of all orders)."""
    con = duckdb.connect()
    con.execute(DATA)
    model = saved({"request": BY_CHANNEL, "dates": ["2026-02-15", dt.date(2026, 3, 31)]})
    assert model.saved["features"].dates == (dt.date(2026, 2, 15), dt.date(2026, 3, 31))
    lines = Engine(model, con=con).materialize()
    assert lines == ["view features: as of 2026-02-15 .. 2026-03-31, 2 dates"]
    close(con.execute("SELECT * FROM features").fetchall(), hand(con, ["2026-02-15", "2026-03-31"]))
    meta = json.loads(con.execute("SELECT comment FROM duckdb_views() WHERE view_name = 'features'").fetchone()[0])
    assert meta["dates"] == ["2026-02-15", "2026-03-31"] and meta["request"] == BY_CHANNEL
    pq = pytest.importorskip("pyarrow.parquet")
    model = saved({"request": BY_CHANNEL, "dates": {"every": "month", "last": 2}, "as": "parquet"})
    assert model.saved["features"].dates == DateSteps("month", 2)
    lines = Engine(model, con=con).materialize(out=tmp_path)
    days = step_dates(DateSteps("month", 2), model.default_as_of(), model.calendar)
    assert lines[0] == f"parquet {tmp_path / 'features.parquet'}: 4 rows, as of {days[0]} .. {days[1]}, 2 dates"
    table = pq.read_table(tmp_path / "features.parquet")
    assert table.column_names == ["as_of", "channel", "revenue", "orders"]
    close(sorted(tuple(r.values()) for r in table.to_pylist()), hand(con, [d.isoformat() for d in days]))


@pytest.mark.parametrize("spec, why", [
    ({"request": BY_CHANNEL, "dates": "2026-03-31"}, "expected a list of dates"),
    ({"request": BY_CHANNEL, "dates": []}, "expected a list of dates"),
    ({"request": BY_CHANNEL, "dates": ["March"]}, "expected dates"),
    ({"request": BY_CHANNEL, "dates": {"every": "fortnight", "last": 2}}, "every must be one of day, week, month"),
    ({"request": BY_CHANNEL, "dates": {"every": "month", "last": 0}}, "last must be a whole number from 1 to 120"),
    ({"request": BY_CHANNEL, "dates": {"every": "month", "last": 2, "from": 1}}, "unknown key 'from'"),
    ({"request": {**BY_CHANNEL, "totals": True}, "dates": ["2026-03-31"]}, "no total rows"),
])
def test_a_saved_feature_request_is_checked_when_the_model_is_loaded(spec, why):
    with pytest.raises(ModelError, match=why):
        saved(spec)
