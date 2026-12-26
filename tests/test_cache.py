"""The result cache: the caller's object, keyed by the statement and the data version the caller gives."""
from __future__ import annotations

import threading

import duckdb
import pytest
from conftest import DATA, MODEL

from maratus import Cache, Engine

REQUEST = {"measures": ["revenue", "buyers"], "by": ["country"], "as_of": "2026-04-01"}


class Counting:
    """A DuckDB connection that counts the statements run on it."""

    def __init__(self, con):
        self.con, self.runs = con, 0

    def cursor(self):
        self.runs += 1
        return self.con.cursor()


@pytest.fixture()
def db():
    c = duckdb.connect()
    c.execute(DATA)
    return Counting(c)


def test_the_same_statement_on_the_same_data_is_answered_without_the_database(db):
    version = [1]
    cache = Cache(version=lambda: version[0])
    engine = Engine.from_file(MODEL, con=db, cache=cache)
    made = db.runs                                                   # the data profile, read once when the engine was made
    first = engine.run(REQUEST)
    again = engine.run({**REQUEST, "by": ["country"]})              # another dict, the same statement
    assert db.runs - made == 2 and again.rows == first.rows and again.request == {**REQUEST, "by": ["country"]}   # the answer once, and once a version the catalog: which tables were written to
    assert cache.info().hits == 1 and cache.info().misses == 1
    version[0] = 2                                                   # a new load: the old answer is not reachable
    db.con.execute("UPDATE orders SET amount = amount * 2")
    fresh = engine.run(REQUEST)
    assert db.runs - made == 4 and fresh.rows != first.rows          # the profile is not read again: it is the engine's
    assert engine.run({**REQUEST, "by": ["channel"]}).rows and db.runs - made == 5       # another statement


def test_without_a_cache_every_request_runs(db):
    engine = Engine.from_file(MODEL, con=db)
    made = db.runs                      # the data profile, once, when the engine was made
    engine.run(REQUEST)
    engine.run(REQUEST)
    assert db.runs - made == 4          # each the answer, and the catalog before it (table_stamps.py)


def test_bounded_by_entries_and_rows(db):
    cache = Cache(version=lambda: 0, max_entries=2, max_rows=4)
    engine = Engine.from_file(MODEL, con=db, cache=cache)
    made = db.runs                      # the data profile, once, when the engine was made
    for by in ("country", "channel", "status"):
        engine.run({**REQUEST, "by": [by]})
    assert cache.info().entries == 2
    engine.run({**REQUEST, "by": ["status"]})
    assert db.runs - made == 4          # the catalog once, for one version of the data
    engine.run({**REQUEST, "by": ["country"]})                        # the least recently used left first
    assert db.runs - made == 5
    engine.run({"measures": ["revenue"], "by": ["day"], "as_of": "2026-04-01"})   # 90 rows: not kept
    engine.run({"measures": ["revenue"], "by": ["day"], "as_of": "2026-04-01"})
    assert db.runs - made == 7 and cache.info().entries == 2


def test_safe_for_threads(db):
    cache = Cache(version=lambda: 0)
    engine = Engine.from_file(MODEL, con=db.con, cache=cache)
    want = engine.run(REQUEST).rows
    out: list = []
    threads = [threading.Thread(target=lambda by=by: out.append(engine.run({**REQUEST, "by": [by]}).rows))
               for by in ["country", "channel"] * 8]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(out) == 16 and out.count(want) == 8 and cache.info().entries == 2


def test_the_rows_behind_a_cell_and_the_changes_are_cached_too(db):
    cache = Cache(version=lambda: 0)
    engine = Engine.from_file(MODEL, con=db, cache=cache)
    made = db.runs                      # the data profile, once, when the engine was made
    for _ in range(2):
        engine.rows(REQUEST, {"country": "DE"}, limit=5)
        engine.change_by({"measures": ["revenue"], "period": "last 1 month", "as_of": "2026-04-01"}, "country")
    assert db.runs - made == 3 and cache.info().hits == 2


def test_a_version_is_a_function():
    with pytest.raises(TypeError, match="a function"):
        Cache(version=3)          # type: ignore[arg-type]
    with pytest.raises(ValueError, match="max_entries"):
        Cache(version=lambda: 0, max_entries=0)
