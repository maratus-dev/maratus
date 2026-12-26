"""The two decisions about orphan rows of 20 Dec 2026 (orphans.py, docs/design/data-profile.md): a database that does not
count them inside the answer's statement says so (ORPHANS_NOT_COUNTED, from compiling); and a join gets orphan flags only
when the answer reads a dimension through it, each count against SQL written by hand over the dirty shop (orders with a
campaign key campaigns does not hold)."""
from __future__ import annotations

from dataclasses import replace

import duckdb
import pytest
from conftest import DATA, MODEL

from maratus import Engine
from maratus.model import load


@pytest.fixture(scope="module")
def dirty():
    """The shop's data with the differential test's dirt: order 90004 (12 Feb 2026, 55) has campaign 99, which campaigns
    does not hold; the ad spend 77 of 2 Feb has campaign 77, which it does not hold either."""
    from test_differential import DIRT
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(DIRT)
    yield c
    c.close()


def _one(con, sql):
    return con.execute(sql).fetchone()[0]


# --- 1. no count on ClickHouse, Trino, SQL Server: say so

@pytest.mark.parametrize("dialect", ["clickhouse", "trino", "mssql"])
def test_a_database_that_does_not_count_orphans_says_so(dialect):
    """Compiling for a database that cannot count orphans inside the statement gives the note ORPHANS_NOT_COUNTED, naming
    each fact and the table it joins whose orphans are not accepted; one note per answer."""
    engine = Engine.from_file(MODEL, dialect=dialect)
    c = engine.compile({"measures": ["revenue", "spend"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]})
    said = [n for n in c.notes if n.code == "ORPHANS_NOT_COUNTED"]
    assert [str(n) for n in said] == [
        (f"orders -> campaigns, spend -> campaigns: nobody counted whether there are rows whose key finds no row of the joined tables (this database, "
         f"{dialect}, does not count them inside the statement); if there are, they fall into the empty group of what is read through them")]
    one = engine.compile({"measures": ["revenue"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]})
    assert [str(n) for n in one.notes if n.code == "ORPHANS_NOT_COUNTED"] == [
        (f"orders -> campaigns: nobody counted whether there are rows whose key finds no row of the joined table (this database, {dialect}, "
         "does not count them inside the statement); if there are, they fall into the empty group of what is read through it")]
    assert "__orph" not in c.sql and "__orph" not in (c.probe.sql if c.probe is not None else "")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "oracle"])
def test_a_database_that_counts_orphans_has_no_such_note(dialect):
    """DuckDB, PostgreSQL, pg_duckdb and Oracle count orphans inside the statement: no ORPHANS_NOT_COUNTED."""
    engine = Engine.from_file(MODEL, dialect=dialect)
    c = engine.compile({"measures": ["revenue", "spend"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]})
    assert not [n for n in c.notes if n.code == "ORPHANS_NOT_COUNTED"]
    assert "__orph0" in c.sql


@pytest.mark.parametrize("dialect", ["clickhouse", "trino", "mssql"])
def test_no_note_without_joins_or_with_only_accepted_joins(dialect):
    """A request that joins no table, or joins only tables whose orphans the model accepts (`orphans: accept`), has no
    ORPHANS_NOT_COUNTED note."""
    engine = Engine.from_file(MODEL, dialect=dialect)
    plain = engine.compile({"measures": ["revenue"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"]})
    assert not [n for n in plain.notes if n.code == "ORPHANS_NOT_COUNTED"]
    m = load(MODEL)
    accepted = Engine(replace(m, orphans={**m.orphans, "campaigns": "accept"}), dialect=dialect)
    got = accepted.compile({"measures": ["revenue", "spend"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]})
    assert not [n for n in got.notes if n.code == "ORPHANS_NOT_COUNTED"]


# --- 2. flags only for joins the answer reads a dimension through

def test_a_breakdown_by_a_campaign_dimension_counts_the_orphans(dirty):
    """revenue by channel reads channel through orders -> campaigns: the answer has ORPHAN_ROWS with the count of a
    hand-written query, and its statement counts the flag."""
    engine = Engine.from_file(MODEL, con=dirty)
    req = {"measures": ["revenue"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]}
    got = engine.run(req)
    n = _one(dirty, """SELECT count(*) FROM orders o WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'
                       AND o.campaign_id IS NOT NULL AND o.campaign_id NOT IN (SELECT campaign_id FROM campaigns)""")
    assert n == 1
    assert [str(x) for x in got.notes if x.code == "ORPHAN_ROWS"] == [
        (f"orders: {n} row the answer reads has a campaign_id that finds no row of campaigns: every value read through campaigns is empty "
         "for it, so it is in the empty group of channel")]
    compiled = engine.compile(req)
    assert compiled.probe is not None and "__orph0" in compiled.probe.sql and "__probe_o0" in compiled.probe.sql


def test_no_flag_for_a_join_no_dimension_is_read_through(dirty):
    """revenue by month joins no table at all; revenue@D7 by month joins customers only for the anchor (a cohort key is no
    dimension): neither has a flag column in its SQL (`__orph`) nor ORPHAN_ROWS."""
    engine = Engine.from_file(MODEL, con=dirty)
    plain = {"measures": ["revenue"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"]}
    c = engine.compile(plain)
    assert "__orph" not in c.sql and (c.probe is None or "__orph" not in c.probe.sql)
    assert not [x for x in engine.run(plain).notes if x.code == "ORPHAN_ROWS"]
    life = {"measures": ["revenue@D7"], "by": ["month"], "as_of": "2026-03-31"}
    c = engine.compile(life)
    assert "LEFT JOIN customers AS customers" in c.sql          # the join is there, for the anchor only
    assert "__orph" not in c.sql and (c.probe is None or "__orph" not in c.probe.sql)
    assert not [x for x in engine.run(life).notes if x.code == "ORPHAN_ROWS"]


def test_a_filter_on_a_campaign_dimension_still_counts(dirty):
    """A filter on channel (not in `by`) reads channel through orders -> campaigns: the flag is there and ORPHAN_ROWS has
    the count of a hand-written query (`not` keeps the rows without a campaign's channel: the orphan order is read)."""
    engine = Engine.from_file(MODEL, con=dirty)
    req = {"measures": ["revenue"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"], "filters": {"channel": {"not": ["paid"]}}}
    got = engine.run(req)
    n = _one(dirty, """SELECT count(*) FROM orders o LEFT JOIN campaigns ca USING (campaign_id)
                       WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND o.campaign_id IS NOT NULL
                       AND ca.campaign_id IS NULL AND (ca.channel IS NULL OR ca.channel NOT IN ('paid'))""")
    assert n == 1
    said = [str(x) for x in got.notes if x.code == "ORPHAN_ROWS"]
    assert len(said) == 1 and said[0].startswith(f"orders: {n} row the answer reads has a campaign_id that finds no row of campaigns")
    assert "__orph0" in engine.compile(req).probe.sql


def test_a_condition_of_a_measure_on_a_campaign_dimension_still_counts(dirty):
    """revenue@paid by month: the measure's filter on channel reads channel through orders -> campaigns, so the join has
    its flag (the filter keeps no row without a channel: the orphan order is left out, and no ORPHAN_ROWS is said)."""
    engine = Engine.from_file(MODEL, con=dirty)
    req = {"measures": ["revenue@paid"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"]}
    c = engine.compile(req)
    assert c.probe is not None and "__orph0" in c.probe.sql and "__probe_o0" in c.probe.sql
    assert not [x for x in engine.run(req).notes if x.code == "ORPHAN_ROWS"]
