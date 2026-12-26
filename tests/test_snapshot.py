"""Answers as of a snapshot of the data: a DuckLake catalog read with time travel (`AT (VERSION => n)`).

The catalog is built in a temporary folder (a DuckDB file for the metadata, Parquet files for the data) from the
synthetic shop; the data changes between two snapshots, and the answers at both are compared with SQL written by hand
against the tables at those snapshots."""
from __future__ import annotations

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL

from maratus import Engine, QueryError, build, rollup_sql

TABLES = ["campaigns", "orders", "customers", "ad_spend"]
M = "CAST(date_trunc('month', {}) AS DATE)"


@pytest.fixture(scope="module")
def lake(tmp_path_factory):
    """A DuckLake catalog `lake` with the shop's tables: snapshot `before` as loaded, then orders of a new customer, a
    corrected amount and deleted refunds; (connection, before, after)."""
    con = duckdb.connect()
    try:
        con.execute("INSTALL ducklake")
        con.execute("LOAD ducklake")
    except duckdb.Error as e:
        con.close()
        pytest.skip(f"the DuckDB extension ducklake cannot be installed or loaded here ({e}); time travel is not tested")
    folder = tmp_path_factory.mktemp("lake")
    con.execute(f"ATTACH 'ducklake:{(folder / 'meta.duckdb').as_posix()}' AS lake (DATA_PATH '{(folder / 'files').as_posix()}')")
    con.execute("CREATE SCHEMA shop")
    con.execute(f"USE memory.shop; {DATA}")          # the synthetic shop in memory, then copied into the lake
    for t in TABLES:
        con.execute(f"CREATE TABLE lake.{t} AS FROM memory.shop.{t}")
    before = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    con.execute("BEGIN")       # one transaction: one snapshot for the whole change
    con.execute("INSERT INTO lake.customers VALUES (9001, DATE '2026-02-03', 1, 'DE', DATE '2026-01-20', TIMESTAMP '2026-01-20 09:30:00')")
    con.execute("""INSERT INTO lake.orders VALUES (90001, 9001, 1, DATE '2026-02-03', 1000.0, 'completed', NULL, 'USD', NULL),
                                                  (90002, 9001, 2, DATE '2026-02-05', 500.0, 'completed', NULL, 'EUR', NULL)""")
    con.execute("UPDATE lake.orders SET amount = amount * 2 WHERE order_id % 7 = 0")
    con.execute("DELETE FROM lake.orders WHERE status = 'refunded' AND order_date >= DATE '2026-03-01'")
    con.execute("COMMIT")
    after = con.execute("SELECT id FROM lake.current_snapshot()").fetchone()[0]
    con.execute("USE memory.main")
    assert after > before
    yield con, before, after
    con.close()


def engine(con) -> Engine:
    return Engine.from_file(MODEL, tables={t: f"lake.{t}" for t in TABLES}, con=con)


REQUEST = {"measures": ["revenue", "buyers", "arpu@D7"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-06-30"}


def by_hand(con, at: str) -> list[tuple]:
    """revenue, buyers by order month and arpu@D7 by cohort month, from the tables as of a snapshot (`at`: the AT clause)."""
    return con.execute(f"""
        WITH o AS (SELECT * FROM lake.orders {at}), c AS (SELECT * FROM lake.customers {at}),
             m AS (SELECT {M.format('order_date')} m, sum(amount) r, count(DISTINCT customer_id) b FROM o
                   WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' GROUP BY 1),
             d7 AS (SELECT {M.format('c.first_order_date')} m, sum(o.amount) r FROM o JOIN c USING (customer_id)
                    WHERE o.order_date - c.first_order_date BETWEEN 0 AND 6 AND c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30'
                    GROUP BY 1),
             n AS (SELECT {M.format('first_order_date')} m, count(*) n FROM c WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' GROUP BY 1)
        SELECT m.m, m.r, m.b, coalesce(d7.r, 0) / n.n FROM m LEFT JOIN d7 USING (m) LEFT JOIN n USING (m) ORDER BY 1""").fetchall()


def same(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got
    for g, w in zip(got, want):
        assert g[0] == w[0]
        assert list(g[1:]) == pytest.approx(list(w[1:]), rel=1e-9)


def test_answers_at_two_snapshots_agree_with_the_tables_at_them(lake):
    """The same request at the snapshot before the change and at the one after it reads the tables as they were then;
    without a snapshot it reads the latest. The answers differ, so reading the wrong snapshot shows."""
    con, before, after = lake
    e = engine(con)
    old, new = e.run({**REQUEST, "snapshot": before}), e.run({**REQUEST, "snapshot": after})
    same(list(old.rows), by_hand(con, f"AT (VERSION => {before})"))
    same(list(new.rows), by_hand(con, f"AT (VERSION => {after})"))
    same(list(e.run(REQUEST).rows), by_hand(con, ""))
    assert old.rows != new.rows
    assert (old.snapshot, new.snapshot) == (before, after)
    assert old.to_dict()["snapshot"] == before and "snapshot" not in e.run(REQUEST).to_dict()
    assert f"AT (VERSION => {before})" in old.sql            # the SQL text names the snapshot: with it, a key for a cache


def test_a_snapshot_reaches_every_table_the_statement_reads(lake):
    """A trim, a totals row and a dimension through the entity read the customers and the orders twice or more: every
    read is at the snapshot."""
    con, before, _ = lake
    e = engine(con)
    q = {"measures": ["revenue@no_whales", "new_customers"], "by": ["acq_channel"], "totals": True, "as_of": "2026-06-30", "snapshot": before}
    sql = e.sql(q)
    assert "lake.orders" in sql and "lake.orders AT" in sql
    assert sql.count("lake.") == sql.count(f"AT (VERSION => {before})")
    # the same request at the old snapshot equals the shop as it was loaded, read without time travel
    plain = Engine.from_file(MODEL, tables={t: f"memory.shop.{t}" for t in TABLES}, con=con)
    want = plain.run({k: v for k, v in q.items() if k != "snapshot"}).rows
    got = e.run(q).rows
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0] and list(g[1:-1]) == pytest.approx(list(w[1:-1]), rel=1e-9) and g[-1] == w[-1]


def test_a_snapshot_reaches_the_inner_statements(lake):
    """A dimension from a formula (each customer's average order, in bins) and a nested measure over a formula are counted
    by inner statements: they read the tables at the snapshot too, so the answer is the shop as it was loaded."""
    con, before, _ = lake
    q = {"measures": ["new_customers", "median_aov"], "by": ["customer_aov"], "as_of": "2026-06-30", "snapshot": before}
    sql = engine(con).sql(q)
    assert sql.count("lake.") == sql.count(f"AT (VERSION => {before})") > 0
    plain = Engine.from_file(MODEL, tables={t: f"memory.shop.{t}" for t in TABLES}, con=con)
    want = plain.run({k: v for k, v in q.items() if k != "snapshot"}).rows
    got = engine(con).run(q).rows
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0] and list(g[1:]) == pytest.approx(list(w[1:]), rel=1e-9)

def test_a_snapshot_reaches_a_dimension_from_a_base_measure(lake):
    """A customer's orders in its first 7 days (a dimension from a base measure, counted per customer) read the orders
    at the snapshot too, not the latest ones (found by the differential test 9 Dec 2026: the customers were read at the
    snapshot, their orders as they are now)."""
    con, before, _ = lake
    q = {"measures": ["new_customers", "revenue"], "by": ["orders_d7"], "as_of": "2026-06-30", "snapshot": before}
    sql = engine(con).sql(q)
    assert sql.count("lake.") == sql.count(f"AT (VERSION => {before})") > 0
    plain = Engine.from_file(MODEL, tables={t: f"memory.shop.{t}" for t in TABLES}, con=con)
    want = plain.run({k: v for k, v in q.items() if k != "snapshot"}).rows
    got = engine(con).run(q).rows
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0] and list(g[1:]) == pytest.approx(list(w[1:]), rel=1e-9)


def test_a_snapshot_reads_no_rollup(lake):
    """A rollup holds the rows as they were when it was built (here: after the change); an answer at the earlier
    snapshot reads the rows at that snapshot instead, and without a snapshot the rollup is read."""
    con, before, _ = lake
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["rollups"] = {"orders_by_day": {"measures": ["revenue"]}}
    model = build(raw)
    tables = {t: f"lake.{t}" for t in TABLES}
    con.execute(f"CREATE OR REPLACE TABLE memory.main.ru_orders AS {rollup_sql(model, 'orders_by_day', '2026-06-30', tables)}")
    e = Engine(model, {**tables, "orders_by_day": "memory.main.ru_orders"}, con, rollups={"orders_by_day": "2026-06-30"})
    q = {"measures": ["revenue"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-06-30"}
    assert "ru_orders" in e.sql(q) and "ru_orders" not in e.sql({**q, "snapshot": before})
    want = [r[:2] for r in by_hand(con, f"AT (VERSION => {before})")]
    same(list(e.run({**q, "snapshot": before}).rows), want)
    same(list(e.run(q).rows), [r[:2] for r in by_hand(con, "")])


@pytest.mark.parametrize("dialect", ["postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_other_databases_refuse_a_snapshot(dialect):
    e = Engine.from_file(MODEL, dialect=dialect)
    with pytest.raises(QueryError, match="cannot read a table as of a snapshot") as caught:
        e.compile({"measures": ["revenue"], "snapshot": 3})
    assert caught.value.code == "CONFLICT"


@pytest.mark.parametrize("value", [-1, 1.5, "3", True])
def test_a_snapshot_is_a_whole_number(value):
    with pytest.raises(QueryError, match="snapshot: expected"):
        Engine.from_file(MODEL).compile({"measures": ["revenue"], "snapshot": value})


def test_a_snapshot_needs_tables_read_by_name():
    e = Engine.from_file(MODEL, tables={"orders": "read_parquet('orders.parquet')"})
    with pytest.raises(QueryError, match="reads a table of a catalog by its name"):
        e.compile({"measures": ["revenue"], "snapshot": 3})
    assert "AT (VERSION => 3)" in Engine.from_file(MODEL, tables={"orders": '"my lake".main.orders'}).sql({"measures": ["revenue"], "snapshot": 3})
