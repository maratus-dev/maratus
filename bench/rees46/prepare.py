"""REES46 multi-category store (Oct 2019 - Apr 2020, ~411 million events): raw CSV -> Parquet tables for the engine.

    python bench/rees46/prepare.py DATA_DIR [--duckdb] [--threads N] [--memory 20GB]

DATA_DIR/raw holds the monthly files as published by REES46 (2019-Oct.csv.gz ... 2020-Apr.csv.gz):
    https://data.rees46.com/datasets/marketplace/<month>.csv.gz
They are also described at https://www.kaggle.com/mkechinov/ecommerce-behavior-data-from-multi-category-store
(free to use with attribution to REES46). The data never goes into this repository.

Written to DATA_DIR/parquet:
    events/<yyyy-mm>.parquet  every event, as published, typed: event_time, event_type, product_id, category_id,
                              category_code, brand, price, user_id, user_session
    purchases.parquet         the purchase events only (the "orders" fact; a session's purchases are one order)
    products.parquet          product_id -> category_id, category_code, category (first level), brand
    users.parquet             user_id -> first_seen (the anchor), first_purchase, first_product_id (what they saw first)
With --duckdb the same tables are also loaded into DATA_DIR/rees46.duckdb.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import duckdb

MONTHS = ["2019-Oct", "2019-Nov", "2019-Dec", "2020-Jan", "2020-Feb", "2020-Mar", "2020-Apr"]
NUM = {"Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04", "Oct": "10", "Nov": "11", "Dec": "12"}
COLUMNS = ("{'event_time': 'VARCHAR', 'event_type': 'VARCHAR', 'product_id': 'BIGINT', 'category_id': 'BIGINT', "
           "'category_code': 'VARCHAR', 'brand': 'VARCHAR', 'price': 'DOUBLE', 'user_id': 'BIGINT', 'user_session': 'VARCHAR'}")
PARQUET = "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 1000000)"


def step(name: str, con: duckdb.DuckDBPyConnection, sql: str) -> None:
    t = time.perf_counter()
    con.execute(sql)
    print(f"{time.perf_counter() - t:7.1f} s  {name}", flush=True)


def q(p: Path) -> str:
    return "'" + p.as_posix().replace("'", "''") + "'"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--duckdb", action="store_true", help="also load the tables into DATA/rees46.duckdb")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--memory", default="20GB")
    a = ap.parse_args()
    raw, out = a.data / "raw", a.data / "parquet"
    (out / "events").mkdir(parents=True, exist_ok=True)
    (a.data / "tmp").mkdir(exist_ok=True)

    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{a.memory}'; SET temp_directory = {q(a.data / 'tmp')}; SET preserve_insertion_order = false")
    if a.threads:
        con.execute(f"SET threads = {a.threads}")

    # 1. events: one file per month, typed, sorted by time (row groups then skip whole periods)
    for m in MONTHS:
        src, dst = raw / f"{m}.csv.gz", out / "events" / f"{m[:4]}-{NUM[m[5:]]}.parquet"
        if dst.exists():
            print(f"   skip  {dst.name} exists")
            continue
        step(f"events {m}", con, f"""
            COPY (SELECT strptime(event_time, '%Y-%m-%d %H:%M:%S UTC') AS event_time, event_type, product_id, category_id,
                         category_code, brand, price, user_id, nullif(user_session, '') AS user_session
                  FROM read_csv({q(src)}, header = true, columns = {COLUMNS})
                  ORDER BY event_time) TO {q(dst)} {PARQUET}""")
    events = f"read_parquet({q(out / 'events' / '*.parquet')})"

    # 2. products: their attributes live on every event; a product keeps the last non-empty value it was seen with
    if not (out / "products.parquet").exists():
        step("products", con, f"""
            COPY (SELECT product_id, arg_max(category_id, event_time) AS category_id,
                         arg_max(category_code, event_time) FILTER (WHERE category_code IS NOT NULL) AS category_code,
                         split_part(arg_max(category_code, event_time) FILTER (WHERE category_code IS NOT NULL), '.', 1) AS category,
                         arg_max(brand, event_time) FILTER (WHERE brand IS NOT NULL) AS brand
                  FROM {events} GROUP BY product_id ORDER BY product_id) TO {q(out / 'products.parquet')} {PARQUET}""")

    # 3. purchases: the orders fact
    if not (out / "purchases.parquet").exists():
        step("purchases", con, f"""
            COPY (SELECT event_time, product_id, price, user_id, user_session FROM {events} WHERE event_type = 'purchase' ORDER BY event_time)
            TO {q(out / 'purchases.parquet')} {PARQUET}""")

    # 4. users: the entity; its life starts on the day it is first seen
    if not (out / "users.parquet").exists():
        step("users", con, f"""
            COPY (SELECT user_id, CAST(min(event_time) AS DATE) AS first_seen,
                         CAST(min(event_time) FILTER (WHERE event_type = 'purchase') AS DATE) AS first_purchase,
                         arg_min(product_id, event_time) AS first_product_id
                  FROM {events} GROUP BY user_id ORDER BY first_seen, user_id) TO {q(out / 'users.parquet')} {PARQUET}""")

    for t in ("events", "purchases", "products", "users"):
        path = out / "events" / "*.parquet" if t == "events" else out / f"{t}.parquet"
        n = con.execute(f"SELECT count(*) FROM read_parquet({q(path)})").fetchone()[0]
        print(f"{n:>15,}  {t}")
    print(f"{sum(f.stat().st_size for f in out.rglob('*.parquet')) / 1e9:.1f} GB of Parquet in {out}")

    if a.duckdb:
        db = a.data / "rees46.duckdb"
        con.execute(f"ATTACH {q(db)} AS db")
        for t in ("events", "purchases", "products", "users"):
            path = out / "events" / "*.parquet" if t == "events" else out / f"{t}.parquet"
            step(f"rees46.duckdb: {t}", con, f"CREATE OR REPLACE TABLE db.{t} AS SELECT * FROM read_parquet({q(path)})")
        con.execute("DETACH db")
        print(f"{db.stat().st_size / 1e9:.1f} GB in {db}")


if __name__ == "__main__":
    main()
