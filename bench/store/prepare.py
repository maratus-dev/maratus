"""The store model's tables built upstream (as a dbt project would build them) from the REES46 events.

    python bench/store/prepare.py REES46_DIR [--months 2019-11 ...] [--threads N] [--memory 12GB]

REES46_DIR/parquet/events/<yyyy-mm>.parquet are the published events, typed by bench/rees46/prepare.py. Without
--months all seven months are read (a heavy job: run it in a bench window); with --months only those, an extract to
iterate on, in which "the data" is those months alone (a user is first seen in them, a product's price starts in them).

Written to REES46_DIR/store/<full | the months joined by '_'>/:
    store.duckdb   the view `events` over the Parquet files of the months (every event as published, duplicates kept)
                   and the tables below, which run.py reads (read only)
Each table is one documented step.

    users      user_id -> first_seen (the day of the user's earliest event of any type: the anchor, a cohort),
               first_purchase (the day of the earliest purchase, empty without one: the second anchor),
               first_product_id (the product of the earliest event; of several at that moment, the smallest id).
               Every model with an entity needs this table: the engine reads an anchor from a column of the entity's
               table, it does not find the first event itself.
    products   product_id -> category_code, category (its first level, the text before the first '.'), brand: the value
               of the product's latest event with a non-empty value (of several at that moment, the greatest), empty
               when it never has one. A dimension table, as in any store's warehouse: the events repeat the attributes.
    purchases  the purchase events (event_time, product_id, price, user_id, user_session), duplicates kept: the orders
               fact. The same rows as `events` where event_type = 'purchase'; a copy 70 times smaller, for speed only.
    prices     a product's price over time: one row per change (product_id, valid_from, price, previous_price). The
               price of a product at a moment is the highest price above 0 among its events at that moment (any event
               type); a row starts at each moment whose price differs from the product's price at its previous moment
               with a price (the first such moment too, previous_price empty). Not read by the model since 15 Dec
               2026: its `prices` is a fact of changes the engine derives from `events` by the same rule; the table
               is kept to compare the two.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import duckdb

MONTHS = ["2019-10", "2019-11", "2019-12", "2020-01", "2020-02", "2020-03", "2020-04"]


def q(p: Path) -> str:
    return "'" + p.as_posix().replace("'", "''") + "'"


def step(con: duckdb.DuckDBPyConnection, name: str, sql: str) -> None:
    t = time.perf_counter()
    con.execute(sql)
    print(f"{time.perf_counter() - t:7.1f} s  {name}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path, help="the REES46 directory (with parquet/events)")
    ap.add_argument("--months", nargs="+", choices=MONTHS, help="an extract of these months; all seven when absent")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--memory", default="12GB")
    a = ap.parse_args()
    months = sorted(a.months or MONTHS)
    out = a.data / "store" / ("full" if months == MONTHS else "_".join(months))
    out.mkdir(parents=True, exist_ok=True)
    tmp = a.data / "store" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    db = out / "store.duckdb"
    db.unlink(missing_ok=True)
    paths = [a.data / "parquet" / "events" / f"{m}.parquet" for m in months]
    files = ", ".join(q(p) for p in paths)

    con = duckdb.connect(str(db))
    con.execute(f"SET memory_limit = '{a.memory}'; SET temp_directory = {q(tmp)}; SET preserve_insertion_order = false")
    if a.threads:
        con.execute(f"SET threads = {a.threads}")
    step(con, "events (a view)", f"CREATE VIEW events AS SELECT * FROM read_parquet([{files}])")

    # users: the entity, its anchors and the product it saw first
    step(con, "users", """
        CREATE TABLE users AS
        WITH f AS (SELECT user_id, min(event_time) AS t0, min(event_time) FILTER (WHERE event_type = 'purchase') AS p0
                   FROM events GROUP BY user_id)
        SELECT f.user_id, CAST(any_value(f.t0) AS DATE) AS first_seen, CAST(any_value(f.p0) AS DATE) AS first_purchase,
               min(e.product_id) AS first_product_id
        FROM f JOIN events e ON e.user_id = f.user_id AND e.event_time = f.t0
        GROUP BY f.user_id ORDER BY first_seen, user_id""")

    # products: the attributes of each product's latest event that has them. One aggregation per product: the struct
    # (time, value) is greatest at the latest moment, and of several values at that moment at the greatest one.
    step(con, "products", """
        CREATE TABLE products AS
        WITH a AS (SELECT product_id,
                          arg_max(category_code, struct_pack(t := event_time, v := category_code))
                              FILTER (WHERE category_code IS NOT NULL) AS category_code,
                          arg_max(brand, struct_pack(t := event_time, v := brand)) FILTER (WHERE brand IS NOT NULL) AS brand
                   FROM events GROUP BY product_id)
        SELECT product_id, category_code, split_part(category_code, '.', 1) AS category, brand FROM a ORDER BY product_id""")

    # purchases: the orders fact
    step(con, "purchases", """
        CREATE TABLE purchases AS
        SELECT event_time, product_id, price, user_id, user_session FROM events WHERE event_type = 'purchase' ORDER BY event_time""")

    # prices: one row per change of a product's price, one month at a time (a moment lies in one month's file). Each
    # month's price-bearing moments are compared with the product's previous moment, which for its first moment in
    # the month is the last moment of the months before (the table `carried`).
    t0 = time.perf_counter()
    con.execute("CREATE TABLE prices (product_id BIGINT, valid_from TIMESTAMP, price DOUBLE, previous_price DOUBLE)")
    con.execute("CREATE TEMP TABLE carried (product_id BIGINT, valid_from TIMESTAMP, price DOUBLE)")
    for m, f in zip(months, paths, strict=True):
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE moments AS
            SELECT product_id, event_time AS valid_from, max(price) AS price FROM read_parquet({q(f)}) WHERE price > 0
            GROUP BY product_id, event_time""")
        con.execute("""
            INSERT INTO prices
            WITH u AS (SELECT *, false AS was_carried FROM moments UNION ALL SELECT *, true FROM carried),
                 l AS (SELECT *, lag(price) OVER (PARTITION BY product_id ORDER BY valid_from) AS previous_price FROM u)
            SELECT product_id, valid_from, price, previous_price FROM l
            WHERE NOT was_carried AND (previous_price IS NULL OR previous_price <> price) ORDER BY valid_from, product_id""")
        con.execute("""
            CREATE OR REPLACE TEMP TABLE carried AS
            SELECT product_id, max(valid_from) AS valid_from, arg_max(price, valid_from) AS price
            FROM (SELECT * FROM carried UNION ALL SELECT * FROM moments) GROUP BY product_id""")
        print(f"{time.perf_counter() - t0:7.1f} s  prices {m}", flush=True)

    for t in ("events", "users", "products", "purchases", "prices"):
        print(f"{con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]:>15,}  {t}")
    con.close()
    print(f"{db.stat().st_size / 1e9:.2f} GB in {db}")


if __name__ == "__main__":
    main()
