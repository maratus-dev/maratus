"""An engine that outlives a load (docs/design/safe-join.md): the shop of tests/test_safe_join.py with clean keys, its four orders 187 in all; then a campaign is written twice."""
from __future__ import annotations

import copy
import datetime as dt
import time
from dataclasses import replace

import pytest
from test_safe_join import AS_OF, CLEAN, RAW, shop

from maratus import Engine, build, load_profile, save_profile
from maratus.engine import core
from maratus.table_stamps import changed, stamps

ASKED = {"measures": ["revenue", "orders"], "by": ["channel"], "totals": True, "as_of": AS_OF}
AGAIN = "INSERT INTO campaigns VALUES (1, 'paid', 'north', true)"


def _keys(notes):
    return [n.code for n in notes if n.code.startswith("KEY")]


def test_a_key_repeated_by_a_load_after_the_profile_multiplies_nothing():
    c = shop(**CLEAN)
    e = Engine(build(RAW), con=c)
    before = e.run(ASKED)
    assert _keys(before.notes) == [] and before.rows[-1][1:3] == (187, 4)
    c.execute(AGAIN)
    assert c.execute("SELECT sum(amount) FROM orders o LEFT JOIN campaigns k ON k.id = o.campaign").fetchone() == (287,)           # what trusting the morning's check says
    after = e.run(ASKED)
    assert after.rows == before.rows and _keys(after.notes) == ["KEYS_NOT_CHECKED"] and "campaigns was written to since" in str(next(n for n in after.notes if n.code == "KEYS_NOT_CHECKED"))
    assert e.series({"measures": ["revenue"], "by": ["month", "channel"], "as_of": AS_OF}).rows and e.features({"measures": ["revenue"]}, dates=[AS_OF]).rows
    assert sum(r[-1] for r in e.rows(ASKED, {"channel": "paid"}).rows) == 130
    assert e.profile is not None and dict(e.profile.keys)["campaigns"] == 0 and e.model.repeats == {}           # the engine itself is as it was made
    assert "GROUP BY __r." not in e.compile({"measures": ["revenue"], "by": ["country"], "as_of": AS_OF}).sql                 # customers were not written to


def test_a_table_not_written_to_keeps_its_check():
    c = shop(**CLEAN)
    e = Engine(build(RAW), con=c)
    c.execute("CREATE TABLE other(i INTEGER)")
    assert e.as_loaded() is e
    c.execute("INSERT INTO orders VALUES (5, DATE '2026-03-06', 1, 1, 10.0)")                  # a fact, whose key no statement joins by
    assert _keys(e.run(ASKED).notes) == [] and e.run(ASKED).rows[-1][1:3] == (197, 5) and e.as_loaded().model.repeats == {}


def test_what_the_profile_read_is_not_said_of_a_fact_written_to_since():
    """The four orders end on 5 March. One of 20 March for 10 is written: 197 in March, and the data does not end on 5 March; nor is a status first written then one no row has."""
    c = shop(**CLEAN)
    c.execute("ALTER TABLE orders ADD COLUMN status VARCHAR; UPDATE orders SET status = 'paid'")
    raw = copy.deepcopy(RAW)
    raw["dimensions"]["status"] = {"table": "orders"}
    e = Engine(build(raw), con=c)
    march = {"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF}

    def said(engine, **more):
        r = engine.run({**march, **more})
        return r.rows, {n.code: str(n) for n in r.notes}
    rows, notes = said(e)
    assert rows == ((187,),) and "its data ends on 2026-03-05" in notes["DATA_ENDS"] and "SNAPSHOT_SUMMED" in notes and "FILTER_MATCHED_NOTHING" in said(e, filters={"status": ["lost"]})[1]
    c.execute("INSERT INTO orders VALUES (5, DATE '2026-03-20', 1, 1, 10.0, 'lost')")
    rows, notes = said(e)
    assert rows == ((197,),) and "DATA_ENDS" not in notes and "orders was written to since the data profile read it" in notes["PROFILE_NOT_CHECKED"]
    assert "SNAPSHOT_SUMMED" in notes                     # what the rows look like is not undone by one more: the guard of a sum stays
    rows, notes = said(e, filters={"status": ["lost"]})
    assert rows == ((10,),) and "FILTER_MATCHED_NOTHING" not in notes and "FILTER_MATCHED_NOTHING" in said(e, filters={"status": ["never"]})[1]
    rows, notes = said(e.renewed())
    assert rows == ((197,),) and "its data ends on 2026-03-20" in notes["DATA_ENDS"] and "PROFILE_NOT_CHECKED" not in notes
    # a profile kept in a file from before the facts had stamps, and a table without one: said as it was read
    old = replace(e.profile, stamps=tuple(x for x in e.profile.stamps if x[0] != "orders"), sizes=())
    assert "DATA_ENDS" in said(Engine(build(raw), con=c, profile=old))[1]


def test_a_key_the_database_keeps_unique_stays_so_after_a_load():
    c = shop(**CLEAN)
    c.execute("CREATE TABLE owned (id INTEGER PRIMARY KEY, channel VARCHAR, agency VARCHAR, active BOOLEAN); INSERT INTO owned SELECT * FROM campaigns")
    e = Engine(build(RAW), {"campaigns": "owned", "acq": "owned"}, con=c)
    assert "FILTER_MATCHED_NOTHING" in [n.code for n in e.run({**ASKED, "filters": {"channel": ["radio"]}}).notes]
    c.execute("INSERT INTO owned VALUES (4, 'radio', 'north', true); INSERT INTO orders VALUES (5, DATE '2026-03-06', 1, 4, 10.0)")
    r = e.run({**ASKED, "filters": {"channel": ["radio"]}, "totals": False})
    assert r.rows == (("radio", 10, 1),) and _keys(r.notes) == [] and "FILTER_MATCHED_NOTHING" not in [n.code for n in r.notes]
    assert e.run(ASKED).sql == Engine(build(RAW), {"campaigns": "owned", "acq": "owned"}, con=c).run(ASKED).sql                 # no key is read more carefully than it need be


def test_a_profile_written_to_a_file_knows_of_a_load_since(tmp_path):
    c = shop(**CLEAN)
    save_profile(Engine(build(RAW), con=c).read_profile(), tmp_path / "p.json")
    c.execute("UPDATE campaigns SET channel = 'paid' WHERE id = 3; CREATE OR REPLACE TABLE agencies AS SELECT * FROM (VALUES ('north', 'Ann'), ('north', 'Eve')) t(code, manager)")
    e = Engine(build(RAW), con=c, profile=load_profile(tmp_path / "p.json"))           # as many rows as before, another table
    r = e.run({"measures": ["revenue"], "by": ["manager"], "as_of": AS_OF, "totals": True})
    assert r.rows[-1][1] == 187 and "KEYS_NOT_CHECKED" in _keys(r.notes)


def test_a_server_reads_the_profile_again_and_not_at_every_question(monkeypatch):
    c = shop(**CLEAN)
    e = Engine(build(RAW), con=c)
    assert e.renewed() is e
    c.execute(AGAIN)
    new = e.renewed()
    assert new is not e and _keys(new.run(ASKED).notes) == ["KEY_READ_ONCE"] and new.renewed() is new
    c.execute("INSERT INTO campaigns VALUES (9, 'paid', 'north', true)")
    assert new.renewed() is new and new.run(ASKED).rows[-1][1:3] == (187, 4)                # too soon: the same number, read safely
    monkeypatch.setattr(core, "RENEWED_AFTER", 0.0)
    assert new.renewed() is not new


def test_files_have_a_stamp_and_a_view_none(tmp_path):
    c = shop(**CLEAN)
    path = (tmp_path / "campaigns.parquet").as_posix()
    c.execute(f"COPY campaigns TO '{path}'")
    e = Engine(build(RAW), {"campaigns": f"read_parquet('{path}')", "acq": f"read_parquet('{path}')"}, con=c)
    assert _keys(e.run(ASKED).notes) == []
    c.execute(f"COPY (SELECT * FROM campaigns UNION ALL SELECT 1, 'paid', 'north', true) TO '{path}'")
    r = e.run(ASKED)
    assert r.rows[-1][1:3] == (187, 4) and _keys(r.notes) == ["KEYS_NOT_CHECKED"]
    c.execute("CREATE VIEW seen AS SELECT * FROM campaigns")
    assert stamps("duckdb", {"v": "seen", "far": "read_parquet('s3://bucket/x.parquet')", "t": "main.campaigns"}, lambda s: c.execute(s).fetchall()).keys() == {"t"}


def test_a_check_of_a_table_without_a_stamp_counts_for_a_day():
    """Oracle, Trino, a view: nothing tells of a load, so after a day the key is read as one nobody checked."""
    at = dt.datetime(2026, 12, 24, 12, tzinfo=dt.UTC)
    assert changed({}, "2026-12-23T13:00:00+00:00", {}, ["regions"], at) == {} and "over a day ago" in changed({}, "2026-12-23T11:00:00+00:00", {}, ["regions"], at)["regions"]
    c = shop(**CLEAN)
    e = Engine(build(RAW), con=c)
    old = Engine(build(RAW), con=c, profile=replace(e.profile, stamps=(), read_at="2026-12-01T00:00:00+00:00"))
    assert _keys(old.run(ASKED).notes) == ["KEYS_NOT_CHECKED"] and old.run(ASKED).rows == e.run(ASKED).rows


@pytest.mark.parametrize("dialect", ["postgres", "pg_duckdb", "clickhouse", "mssql", "oracle", "trino"])
def test_one_statement_asks_for_all_the_tables(dialect):
    sent = []
    got = stamps(dialect, {"a": "Orders", "b": "customers", "c": "(SELECT 1)"}, lambda s: (sent.append(s), [("orders", 5, 2)])[1])
    assert (len(sent), got) == ((0, {}) if dialect in ("oracle", "trino") else (1, {"a": "5|2"}))


@pytest.fixture()
def clickhouse():
    from backends import connect
    if (b := connect("clickhouse")) is None:
        pytest.skip("clickhouse is not reachable")
    names = [f"stamped_{x}" for x in ("regions", "other", "small")]
    for n in names:
        b.client.command(f"DROP TABLE IF EXISTS {n} SYNC")
    yield b
    for n in names:
        b.client.command(f"DROP TABLE IF EXISTS {n} SYNC")


@pytest.mark.database
def test_a_merge_writes_nothing_on_clickhouse(clickhouse):
    """The parts of a table are merged in the background: their time, number and data version change and its rows do not. Each write does change the stamp, one into a
    partition whose blocks are below the largest too, and one that leaves as many rows."""
    from maratus.profile_db import table_version
    do, t = clickhouse.client.command, "stamped_regions"
    sync = "SETTINGS mutations_sync = 1"
    do(f"CREATE TABLE {t} (p Int32, k Int32, v Int32) ENGINE = MergeTree ORDER BY k PARTITION BY p")

    def seen():
        return stamps("clickhouse", {"r": t}, clickhouse.query)["r"], table_version("clickhouse", t, t, clickhouse.query)
    now = seen()
    for sql, writes in ((f"INSERT INTO {t} VALUES (1, 1, 0)", True), (f"INSERT INTO {t} VALUES (1, 2, 0)", True), (f"INSERT INTO {t} VALUES (2, 3, 0)", True), (f"OPTIMIZE TABLE {t} FINAL", False),
                        (f"INSERT INTO {t} VALUES (1, 4, 0)", True), (f"ALTER TABLE {t} UPDATE v = 1 WHERE k = 1 {sync}", True), (f"ALTER TABLE {t} DELETE WHERE k = 2 {sync}", True),
                        (f"OPTIMIZE TABLE {t} FINAL", False), (f"CREATE TABLE stamped_other AS {t}", False), ("INSERT INTO stamped_other VALUES (2, 3, 0)", False),
                        (f"ALTER TABLE {t} REPLACE PARTITION 2 FROM stamped_other", True), (f"ALTER TABLE {t} DROP PARTITION 1", True), (f"EXCHANGE TABLES {t} AND stamped_other", True),
                        (f"OPTIMIZE TABLE {t} FINAL", False)):
        do(sql)
        before, now = now, seen()
        assert [a != b for a, b in zip(before, now, strict=True)] == [writes, writes], (sql, before, now)
    do("CREATE TABLE stamped_small (i Int32) ENGINE = Memory")
    assert stamps("clickhouse", {"s": "stamped_small"}, clickhouse.query) == {}               # nothing tells of a write to it: a check counts for a day


@pytest.mark.database
def test_a_write_changes_the_stamp_on_sql_server_and_a_reading_does_not():
    """By the catalog and the usage of the indexes: rows as many as before are told by the time of the write."""
    from backends import connect
    if (b := connect("mssql")) is None:
        pytest.skip("mssql is not reachable")
    do = b.con.cursor().execute
    do("DROP TABLE IF EXISTS stamped_regions")
    try:
        do("CREATE TABLE stamped_regions (k INT PRIMARY KEY, v INT)")
        now = stamps("mssql", {"r": "Stamped_Regions"}, b.query)
        for sql, writes in (("INSERT INTO stamped_regions VALUES (1, 1), (2, 2)", True), ("SELECT count(*) FROM stamped_regions", False), ("UPDATE stamped_regions SET v = 5 WHERE k = 1", True),
                            ("DELETE FROM stamped_regions WHERE k = 2", True), ("TRUNCATE TABLE stamped_regions", True)):
            time.sleep(0.02)            # the time of the last write is kept to 3 ms
            do(sql)
            before, now = now, stamps("mssql", {"r": "Stamped_Regions"}, b.query)
            assert (before != now) == writes, (sql, before, now)
    finally:
        do("DROP TABLE IF EXISTS stamped_regions")
