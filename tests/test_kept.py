"""Statements that outlive the check of their keys (docs/design/safe-join.md, "A statement kept"): a rollup's SELECT, a saved view. Counted by hand on the shop of
tests/test_safe_join.py with clean keys: orders of 100 and 30 for campaigns 1 and 3 (paid), 50 for campaign 2 (organic), 7 for none; 187 in all. Campaign 1 written
twice, a plain join counts the order of 100 twice: paid 230, 287 in all."""
from __future__ import annotations

import copy
import datetime as dt
import json

import pytest
from test_join_types import SHOP, _shop
from test_safe_join import AS_OF, CLEAN, RAW, shop

from maratus import Engine, build, compile_query, rollup_comment_sql, rollup_sql
from maratus.compiler import rollup_built
from maratus.dialect import dialect as get_dialect
from maratus.kept import kept

AGAIN = "INSERT INTO campaigns VALUES (1, 'paid', 'north', true)"
OTHER = "INSERT INTO campaigns VALUES (1, 'social', 'north', true)"
ASKED = {"measures": ["revenue", "orders"], "by": ["channel"], "totals": True, "as_of": AS_OF}
RIGHT = {"paid": (130, 2), "organic": (50, 1), None: (7, 1)}
DAY = dt.date.fromisoformat(AS_OF)


def _raw(**more):
    raw = copy.deepcopy(RAW)
    raw["rollups"] = {"daily": {"measures": ["revenue", "orders"], "dimensions": ["channel"]}}
    return raw | more


def _plain(raw):
    """The SELECT of a rollup as it was written before keys were read one row per value."""
    return rollup_built(build(raw), "daily", AS_OF, None, get_dialect("duckdb"))[0]


def _read(engine, asked=ASKED):
    r = engine.run(asked)
    return {row[0]: row[1:3] for row in r.rows if not row[-1]}, r.rows[-1][1:3], {n.code: str(n) for n in r.notes if n.code.startswith("KEY")}, engine.compile(asked).rollups[0]


def test_a_rollup_filled_without_a_connection_counts_no_order_twice():
    c = shop(**CLEAN)
    c.execute(AGAIN)
    bare = Engine(build(_raw()))
    c.execute(f"CREATE TABLE daily AS {bare.rollup_sql('daily', AS_OF)}")
    assert c.execute("SELECT sum(revenue), sum(orders) FROM daily").fetchone() == (187, 4) and c.execute(f"SELECT sum(revenue) FROM ({_plain(_raw())})").fetchone() == (287,)
    # its comment not written, nothing tells how it was built: the rows are read, and the reason is beside the answer
    rows, total, notes, use = _read(Engine(build(_raw()), con=c))
    assert (rows, total, use.verdict) == (RIGHT, (187, 4), "not_fit") and "joins on campaigns.id (1 repeated)" in use.why
    comment = bare.rollup_comment_sql("daily", AS_OF)
    assert comment == f"COMMENT ON TABLE daily IS '__as_of={AS_OF} __one_row_per=campaigns.id'" == rollup_comment_sql(build(_raw()), "daily", AS_OF)
    c.execute(comment)
    rows, total, notes, use = _read(Engine(build(_raw()), con=c))
    assert (rows, total, use.verdict, list(notes)) == (RIGHT, (187, 4), "read", ["KEY_READ_ONCE"])
    assert _read(Engine(build(_raw()), con=c, check_keys=False))[2] == {}                       # built safely: no key is relied on, checked or not
    assert _read(Engine(build(_raw()), con=c, profile_seconds=0))[3].verdict == "read"


def test_a_rollup_filled_by_a_plain_join_is_not_read_over_a_key_that_repeats():
    c = shop(**CLEAN)
    c.execute(f"{AGAIN}; CREATE TABLE daily AS {_plain(_raw())}; COMMENT ON TABLE daily IS '__as_of={AS_OF}'")
    for given in ({}, {"rollups": {"daily": DAY}}, {"profile_seconds": 0}):
        rows, total, _, use = _read(Engine(build(_raw()), con=c, **given))
        assert (rows, total, use.verdict) == (RIGHT, (187, 4), "not_fit"), given
    # nobody looked at the keys: read, and told as of a join
    rows, total, notes, use = _read(Engine(build(_raw()), con=c, check_keys=False))
    assert (total, use.verdict) == ((287, 5), "read") and "the keys of campaigns were not checked" in notes["KEYS_NOT_CHECKED"]
    # and over clean keys it is read as ever, with nothing to say; so is it by features and a difference
    c = shop(**CLEAN)
    c.execute(f"CREATE TABLE daily AS {_plain(_raw())}")
    e = Engine(build(_raw()), con=c)
    assert _read(e)[1:] == ((187, 4), {}, e.compile(ASKED).rollups[0]) and e.compile(ASKED).rollups[0].verdict == "read"
    c.execute(AGAIN)
    asked = {"measures": ["revenue"], "by": ["channel"]}
    assert {row[1]: row[2] for row in e.features(asked, dates=[AS_OF]).rows} == {"paid": 130, "organic": 50, None: 7}         # written to since: not trusted
    assert e.compile_features(asked, dates=[AS_OF]).rollups[0].verdict == "not_fit"


def test_an_answer_from_a_rollup_says_of_a_key_what_the_rows_say():
    """Campaign 1 is paid in one row and social in the other: its order of 100 has no channel, in the rollup too, and a filter on paid is short of it."""
    c = shop(**CLEAN)
    c.execute(OTHER)
    bare = Engine(build(_raw()))
    c.execute(f"CREATE TABLE daily AS {bare.rollup_sql('daily', AS_OF)}")
    c.execute(bare.rollup_comment_sql("daily", AS_OF))
    rolled, rows = Engine(build(_raw()), con=c), Engine(build(RAW), con=c)
    for asked in (ASKED, {"measures": ["revenue"], "filters": {"channel": ["paid"]}, "as_of": AS_OF}):
        a, b = rolled.run(asked), rows.run(asked)
        assert rolled.compile(asked).rollups[0].verdict == "read" and a.rows == b.rows and a.notes == b.notes and "KEY_ROWS_DIFFER" in [n.code for n in a.notes]
    assert a.rows == ((30,),)


def test_a_rollup_over_a_key_that_repeats_as_the_join_compares_it():
    """Store ids '1' and '01' beside a number (tests/test_join_types.py): two keys as text, one store as the join has it; 187 of sales, 337 by a plain join. Without a
    connection the types are not known, so the SELECT keeps them two and its comment does not name them as compared; an engine that knows them writes both."""
    raw = {**SHOP, "rollups": {"daily": {"measures": ["revenue", "n"], "dimensions": ["city"]}}}
    c, asked = _shop(), {"measures": ["revenue", "n"], "by": ["city"], "totals": True, "as_of": "2026-01-31"}
    for e, read in ((Engine(build(raw)), "not_fit"), (Engine(build(raw), con=c), "read")):
        c.execute(f"CREATE OR REPLACE TABLE daily AS {e.rollup_sql('daily', '2026-01-31')}")
        c.execute(e.rollup_comment_sql("daily", "2026-01-31"))
        _, total, _, use = _read(Engine(build(raw), con=c), asked)
        assert (total, use.verdict) == ((187, 4), read)


def test_a_saved_view_reads_a_key_repeated_by_a_later_load_once():
    asked = {"measures": ["revenue", "orders"], "by": ["channel"], "as_of": AS_OF}
    c = shop(**CLEAN)
    e = Engine(build({**RAW, "saved": {"seen": {"request": asked, "as": "view"}, "written": {"request": asked, "as": "table"}, "each_day": {
        "request": {"measures": ["revenue"], "by": ["channel"]}, "dates": [AS_OF], "as": "view"}}}), con=c)
    e.materialize(c)

    def seen(name):
        return {r[0]: r[1:] for r in c.execute(f"SELECT channel, revenue, orders FROM {name}").fetchall()}
    assert seen("seen") == RIGHT == seen("written")
    c.execute(AGAIN)
    assert seen("seen") == RIGHT == seen("written")                     # as the statement stood: paid 230 of 3
    said = {n: json.loads(x) for n, x in c.execute("SELECT view_name, comment FROM duckdb_views() WHERE NOT internal UNION ALL SELECT table_name, comment FROM duckdb_tables() WHERE comment IS NOT NULL").fetchall()}
    assert said["seen"]["one_row_per_key"] == ["campaigns.id"] == said["each_day"]["one_row_per_key"] and "relies_on_unique" not in said["seen"]
    assert said["written"]["relies_on_unique"] == ["campaigns.id"] and not [n for n in said["seen"]["notes"] if n["code"].startswith("KEY")]
    # a key the database keeps unique is joined as it stands, and not named
    c.execute("CREATE TABLE owned (id INTEGER PRIMARY KEY, channel VARCHAR, agency VARCHAR, active BOOLEAN); INSERT INTO owned SELECT DISTINCT * FROM campaigns")
    e = Engine(e.model, {"campaigns": "owned", "acq": "owned"}, con=c)
    e.materialize(c, only="seen")
    sql, comment = c.execute("SELECT sql, comment FROM duckdb_views() WHERE view_name = 'seen'").fetchone()
    assert "GROUP BY __r." not in sql and json.loads(comment).keys() == {"notes", "as_of", "request"}


@pytest.mark.parametrize("dialect", ["postgres", "pg_duckdb", "clickhouse", "mssql", "oracle", "trino"])
def test_a_rollup_of_another_database_names_the_keys_it_relies_on(dialect):
    """Without the types of the columns no maximum is taken of them (true and false have none on PostgreSQL), so the keys are joined as they stand and named; with them, as the
    profile of a connection gives, one row per key."""
    model = build(_raw())
    sql = rollup_sql(model, "daily", AS_OF, dialect=dialect)
    assert sql.startswith("/* relies on unique keys nobody checked: campaigns.id. ") and "__one_row_per" not in rollup_comment_sql(model, "daily", AS_OF, dialect=dialect)
    types = [(t, column, "varchar") for t in ("campaigns", "acq", "agencies") for column in ("id", "channel", "agency", "code", "manager")]
    knows = kept(model, str, dialect, types=types)
    sql = rollup_sql(knows, "daily", AS_OF, dialect=dialect)
    assert not sql.startswith("/*") and "GROUP BY" in sql and "__r.id" in sql.replace('"', "") and "__one_row_per=campaigns.id" in rollup_comment_sql(knows, "daily", AS_OF, dialect=dialect)


def test_a_statement_that_is_not_kept_is_the_plain_one():
    e = Engine(build(_raw()), con=shop(**CLEAN))
    assert e.compile(ASKED).sql == compile_query(build(_raw()), ASKED).sql
