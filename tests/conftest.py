"""Synthetic shop data in an in-memory DuckDB. Nothing here comes from a real system."""
from __future__ import annotations

import os
import threading
from collections import Counter
from decimal import Decimal
from functools import cache
from pathlib import Path

# A maths library's thread pool is not what the tests measure: OpenBLAS with its default 16 threads held 0.5 GB in each
# worker that imported numpy, pandas or pyarrow (22 Dec 2026); with two threads numpy took 0.04 GB, pandas 0.14 GB.
for _threads_var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "POLARS_MAX_THREADS"):
    os.environ.setdefault(_threads_var, "2")

import duckdb
import pytest
from hypothesis import Phase, settings
from xdist_order import DRAWN, SECONDS, dealt, part

from maratus import written_once

written_once.STRICT = True          # a name that is another table after equal CTEs were written once fails the test, where a statement of the engine is left as it was

# DuckDB in the tests gets two threads and a bounded memory, whether the run comes from the queue (which also sets the threads) or not: the default 16 threads per worker took 224 on 16 logical processors, and
# a query's buffers had the machine's memory. A test's own config wins; none of them sets these.
DUCKDB_CONFIG = {"threads": 2, "memory_limit": "2GiB"}
_duckdb_connect = duckdb.connect


def _connect(database=":memory:", read_only=False, config=None):
    return _duckdb_connect(database, read_only=read_only, config={**DUCKDB_CONFIG, **(config or {})})


duckdb.connect = _connect

DUCKDB_SECONDS = int(os.environ.get("MARATUS_DUCKDB_SECONDS", "60"))      # of one statement on the few thousand rows of the tests, as MARATUS_QUERY_TIMEOUT elsewhere


def rows_of(con, sql: str) -> list[tuple]:
    """The rows of a statement on DuckDB, stopped after DUCKDB_SECONDS: such a plan is a defect to repair. Drawn statements ran for half an hour each in
    fourteen workers, spilling to disk, until the machine hung (23 Dec 2026)."""
    late = threading.Event()
    timer = threading.Timer(DUCKDB_SECONDS, lambda: (late.set(), con.interrupt()))
    timer.daemon = True
    timer.start()
    try:
        return con.execute(sql).fetchall()
    except duckdb.InterruptException:
        if not late.is_set():
            raise
        raise AssertionError(f"a statement of more than {DUCKDB_SECONDS} s on DuckDB (a bad plan):\n{sql}") from None
    finally:
        timer.cancel()

NON_DUCKDB_ENV = ("MARATUS_PG", "MARATUS_CH", "MARATUS_MSSQL", "MARATUS_TRINO", "MARATUS_ORACLE", "MARATUS_ORACLE_ADMIN",
                  "MARATUS_ORACLE_PASSWORD", "MARATUS_REQUIRE")


def duckdb_only() -> bool:
    """True when no other database is configured: none of the MARATUS_* variables naming or requiring one is set."""
    return not any(os.environ.get(name, "").strip() for name in NON_DUCKDB_ENV)


# Hypothesis does not shrink a failing request unless DIFFTEST_SHRINK=1 or the nightly profile runs on DuckDB only: on
# seven databases one failure shrunk for minutes, and a full run reports the request as drawn. Set it to narrow one
# failure down.
SHRINK = os.environ.get("DIFFTEST_SHRINK") == "1" or (os.environ.get("DIFFTEST") == "nightly" and duckdb_only())
settings.register_profile("maratus", phases=list(Phase) if SHRINK else [p for p in Phase if p not in (Phase.shrink, Phase.explain)])
settings.load_profile("maratus")

from maratus import NOTE_CODES, Engine, data_profile, nearest
from maratus.dialect import dialect as get_dialect

# Time budgets made for people's databases are not what a test checks: on a loaded machine (two runs of the suite, 28
# workers) a profile's one second was spent before its checks and eight tests failed (21 Dec 2026). Tests that check
# a budget give it explicitly (profile_seconds=0 or 1).
data_profile.SECONDS = 120.0
nearest.SECONDS = 60.0

MODEL = Path(__file__).resolve().parents[1] / "examples" / "shop" / "model.yaml"


def in_time(seconds: float) -> float:
    """A limit on the time of work that once took far longer (minutes, or doubling a step): four times as much on GitHub's
    runners (CI is set), whose two shared cores took 11 s for what takes 3 s here."""
    return seconds * (4 if os.environ.get("CI") else 1)


# DuckDB before 2.0 has no distinct count that is near enough: counted exactly there (DuckDB.of_version, tests/test_duckdb_versions.py)
sketched = pytest.mark.skipif(int(duckdb.__version__.split(".")[0]) < 2, reason="DuckDB before 2.0 counts distinct values exactly")

DATA = (MODEL.parent / "data.sql").read_text(encoding="utf-8")       # the synthetic shop, also used by the guide


# the shop's fact tables and the day each row is dated on. Not the customers: the facts `customers` and `signups` read the
# entity's table, which every other fact reads as it is now (a query that counts them cuts them itself)
DATED = {"orders": "order_date", "ad_spend": "day", "events": "event_time", "subscriptions": "started_on", "tickets": "opened_at",
         "wallet": "changed_at", "fx_rates": "day", "price_tags": "seen_at", "calendar": "day",
         "exposures": "exposed_at", "checkouts": "checked_out_at"}


def known(con, day: str | None):
    """A cursor of `con` that reads the shop's fact tables as they stood on the evening of `day`: without the rows
    dated after it (rows without a date stay). `as_of` is the last complete day and no fact's row after it is read
    (SEMANTICS section 2), so a reference query written over the raw tables answers a request as of a day when it is
    asked of the tables of that day; `check` runs it so. A test that runs its own query for a request with `as_of`
    asks it of `known(con, as_of)`. `main.orders` still names the whole table. None: `con` itself."""
    if day is None:
        return con
    schema = f"as_of_{day.replace('-', '')}"
    cur = con.cursor()
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for t, d in DATED.items():
        cur.execute(f"CREATE VIEW IF NOT EXISTS {schema}.{t} AS SELECT * FROM main.{t} WHERE (CAST({d} AS DATE) > DATE '{day}') IS NOT TRUE")
    cur.execute(f"SET search_path = '{schema},main'")
    return cur


def said(notes, backend) -> tuple:
    """The notes of an answer without ORPHANS_NOT_COUNTED on a database that does not count the rows whose key finds no row of a
    joined table inside the statement (ClickHouse, Trino, SQL Server: `counts_orphans`), where every answer that joins says so.
    What the tests of notes compare; test_orphans.py holds the note itself. `backend`: a Backend or a dialect's name."""
    counts = get_dialect(getattr(backend, "name", backend)).counts_orphans
    return tuple(n for n in notes if counts or n.code != "ORPHANS_NOT_COUNTED")


def rates_note(con, model: str = "", tables: dict[str, str] | None = None) -> str:
    """The note of `check` on the shop's orders without a rate in force (GBP has none, EUR none before 5 January), counted
    by hand: no rate of the order's currency dated on or before the order."""
    t = tables or {}
    rows = con.execute(f"SELECT o.currency, count(*) AS n FROM {t.get('orders', 'orders')} o WHERE NOT EXISTS (SELECT 1 FROM "
                       f"{t.get('fx_rates', 'fx_rates')} r WHERE r.currency = o.currency AND r.day <= o.order_date) "
                       "GROUP BY 1 ORDER BY n DESC, 1").fetchall()
    total = sum(n for _, n in rows)
    return (f"dimension usd_rate: {total:,} rows of orders have no row of rates in force for their currency at their time "
            f"({', '.join(f'{c} {n:,}' for c, n in rows)}); revenue_usd{model} has no value there")


@pytest.fixture(scope="session")
def con():
    c = duckdb.connect()
    c.execute(DATA)
    yield c
    c.close()


@pytest.fixture(scope="session")
def engine():
    return Engine.from_file(MODEL)


TABLES = ["campaigns", "orders", "customers", "ad_spend", "events", "subscriptions", "tickets", "wallet", "agencies", "products",
          "product_categories", "categories", "customer_segments", "plans",
          "currencies", "fx_rates", "price_tags", "calendar", "exposures", "checkouts"]
BACKENDS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]


class Backend:
    """Where the engine's SQL runs: DuckDB itself, or PostgreSQL / ClickHouse holding copies of the same tables."""

    def __init__(self, name: str, duck, other=None):
        self.name, self.duck, self.other = name, duck, other

    def load(self, tables: list[str], prefix: str = "") -> dict[str, str]:
        """Copy DuckDB tables (already prefixed there) into the backend; model table -> the name to read."""
        if self.other is not None:
            self.other.load(self.duck, [prefix + t for t in tables])
        return {t: prefix + t for t in tables} if prefix else {}

    def query(self, sql: str) -> list[tuple]:
        rows = rows_of(self.duck, sql) if self.other is None else self.other.query(sql)
        return [tuple(float(v) if isinstance(v, Decimal) else v for v in r) for r in rows]


@pytest.fixture(scope="session", params=BACKENDS)
def backend(request, con):
    if request.param == "duckdb":
        return Backend("duckdb", con)
    from backends import connect
    other = connect(request.param)
    if other is None and request.param in os.environ.get("MARATUS_REQUIRE", "").split(","):
        pytest.fail(f"{request.param} is not reachable, and MARATUS_REQUIRE says it must be (CI)")
    if other is None:
        pytest.skip(f"{request.param} is not reachable")
    b = Backend(request.param, con, other)
    if hasattr(other, "close"):         # a database of its own, dropped at the end (SQL Server)
        request.addfinalizer(other.close)
    b.load(TABLES)
    return b


@cache
def shop_engine(dialect: str) -> Engine:
    """The shop's engine for a dialect, loaded once per worker (an engine keeps no state between calls)."""
    return Engine.from_file(MODEL, dialect=dialect)


@pytest.fixture()
def check(con, backend):
    """Engine rows (on every backend) == rows of a hand-written reference query in DuckDB (numbers with a small tolerance).
    The reference query reads the tables as they stood on the request's `as_of` (`known`)."""
    engine = shop_engine(backend.name)

    def _check(query: dict, reference: str, notes: int | list[str] = 0):
        """`notes`: the codes of the answer's notes in order, or (in tests written before 16 Dec 2026) their number."""
        compiled = engine.compile(query)
        got = backend.query(compiled.sql)
        want = known(con, query.get("as_of")).execute(reference).fetchall()
        assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
        for g, w in zip(got, want):
            assert len(g) == len(w)
            for a, b in zip(g, w):
                if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                    assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
                else:
                    assert a == b, (g, w)
        told = said(compiled.notes, backend)
        if isinstance(notes, int):
            assert len(told) == notes, compiled.notes
        else:
            assert [n.code for n in told] == notes, compiled.notes
        assert all(n.code in NOTE_CODES for n in compiled.notes), compiled.notes     # every note has a stable code
        return got
    return _check


def pytest_itemcollected(item):
    """Marks the tests that need a database besides DuckDB, by the backend they are given: `-m "not database"` leaves out these alone. Chosen by the names of the databases (`-k`), some 470
    tests that only compile for one were left out too, and three of them failed unseen (26 Dec 2026)."""
    if getattr(getattr(item, "callspec", None), "params", {}).get("backend", "duckdb") != "duckdb":
        item.add_marker(pytest.mark.database)


def _seconds(items) -> list[float]:
    """About how long each test runs, 0 for a short one (xdist_order.SECONDS): the parts of a drawn test share its time."""
    names = [(str(item.fspath), getattr(item, "originalname", item.name), "shard" in getattr(getattr(item, "callspec", None), "params", {})) for item in items]
    parts = Counter(names)
    return [SECONDS.get(name[1], DRAWN if name[2] else 0) / parts[name] for name in names]


@pytest.hookimpl(trylast=True)           # after -k has left tests out and pytest has put the tests of one database together
def pytest_collection_modifyitems(items):
    """TESTS_PART=2/4 leaves the second of four parts of the suite, the same on every machine (.github/workflows/tests.yml). On several workers the long tests are
    dealt over them (xdist_order.py): the order changes, not what runs."""
    if asked := os.environ.get("TESTS_PART"):
        number, of = map(int, asked.split("/"))
        items[:] = [items[i] for i in part([(str(item.fspath), s) for item, s in zip(items, _seconds(items))], number, of)]
    workers = int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1"))
    if workers > 1 and len(items) > workers:
        items[:] = [items[i] for i in dealt([(str(item.fspath), s) for item, s in zip(items, _seconds(items))], workers)]
