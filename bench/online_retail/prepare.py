"""UCI "Online Retail II" (a UK online wholesaler of gifts, 2009-12-01 .. 2011-12-09): raw CSV -> typed DuckDB tables.

    python bench/online_retail/prepare.py DATA_DIR [--threads 4] [--memory 6GB]

DATA_DIR/raw/online_retail_II.csv is the dataset as published (UCI ML repository, id 502; the CSV export joins its two
yearly sheets): Invoice, StockCode, Description, Quantity, InvoiceDate, Price, Customer ID, Country.
The data never goes into this repository. Written: DATA_DIR/online_retail.duckdb with

    lines        one row per invoice line of a sale (invoice not starting with C or A, quantity > 0) or of a
                 cancellation (C..., quantity < 0: a return): invoice, line_no, kind ('sale' | 'return'), stock_code,
                 quantity, price, amount (= quantity * price, negative for a return), customer_id (NULL: guest),
                 country (of the invoice), invoiced_at (the invoice's first timestamp)
    invoices     one row per invoice of lines: invoice, kind, customer_id, country, invoiced_at, lines, units, amount,
                 order_number (1: the customer's first sale invoice), days_since_previous (since their previous one)
    customers    customer_id -> country (where most of their lines were shipped; ties: the later one),
                 first_order_date, first_order_at (first sale invoice; NULL for a customer who only cancelled), last_order_at
    products     stock_code -> description (the most frequent one), is_merch (false for postage, fees,
                 manual lines, discounts, samples, bad debt, tests and gift vouchers)
    adjustments  what is neither a sale nor a return: stock write-offs (negative quantity outside C invoices,
                 price 0) and bad-debt invoices (A...): invoice, stock_code, description, quantity, price, adjusted_at

Oddities handled here:
- the two yearly sheets overlap on 2010-12-01 .. 2010-12-09: every line of those days is in the CSV twice
  (2k times for a line that is k times in an invoice); half of the copies are dropped;
- other exact duplicate lines (same invoice, item, price and minute) are kept: they are real repeated scans;
- the customer id is a float string ("13085.0") -> BIGINT; an invoice may span two minutes -> its first timestamp.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import duckdb

NON_MERCH = ("POST", "DOT", "C2", "C3", "M", "m", "D", "S", "B", "BANK CHARGES", "AMAZONFEE", "CRUK",
             "ADJUST", "ADJUST2", "TEST001", "TEST002", "GIFT")


def step(name: str, con: duckdb.DuckDBPyConnection, sql: str) -> None:
    t = time.perf_counter()
    con.execute(sql)
    print(f"{time.perf_counter() - t:6.1f} s  {name}", flush=True)


def q(p: Path) -> str:
    return "'" + p.as_posix().replace("'", "''") + "'"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--memory", default="6GB")
    a = ap.parse_args()
    db = a.data / "online_retail.duckdb"
    db.unlink(missing_ok=True)
    con = duckdb.connect(str(db))
    con.execute(f"SET threads = {a.threads}; SET memory_limit = '{a.memory}'")
    non_merch = ", ".join("'" + c + "'" for c in NON_MERCH)

    step("raw (typed, numbered in file order)", con, f"""
        CREATE TEMP TABLE raw AS
        SELECT row_number() OVER () AS rownum, Invoice AS invoice, StockCode AS stock_code, Description AS description,
               Quantity::INTEGER AS quantity, Price::DECIMAL(18, 3) AS price, InvoiceDate::TIMESTAMP AS ts,
               "Customer ID"::DOUBLE::BIGINT AS customer_id, Country AS country
        FROM read_csv({q(a.data / 'raw' / 'online_retail_II.csv')}, header = true, all_varchar = true)""")
    # the sheet overlap: within a group of identical lines of 2010-12-01 .. 09 keep the first half
    step("src (sheet overlap halved)", con, """
        CREATE TEMP TABLE src AS
        SELECT * EXCLUDE (k, n) FROM (
            SELECT *, row_number() OVER (w ORDER BY rownum) AS k, count(*) OVER w AS n FROM raw
            WINDOW w AS (PARTITION BY invoice, stock_code, description, quantity, price, ts, customer_id, country))
        WHERE NOT (ts >= TIMESTAMP '2010-12-01' AND ts < TIMESTAMP '2010-12-10') OR k <= n / 2""")
    step("invoice_at", con, "CREATE TEMP TABLE invoice_at AS SELECT invoice, min(ts) AS ts FROM src GROUP BY invoice")
    step("lines", con, """
        CREATE TABLE lines AS
        SELECT s.invoice, row_number() OVER (PARTITION BY s.invoice ORDER BY s.rownum)::INTEGER AS line_no,
               CASE WHEN s.invoice LIKE 'C%' THEN 'return' ELSE 'sale' END AS kind,
               s.stock_code, s.quantity, s.price, (s.quantity * s.price)::DECIMAL(18, 3) AS amount,
               s.customer_id, s.country, i.ts AS invoiced_at
        FROM src s JOIN invoice_at i USING (invoice)
        WHERE s.invoice LIKE 'C%' OR (s.invoice NOT LIKE 'A%' AND s.quantity > 0)
        ORDER BY i.ts, s.invoice, s.rownum""")
    step("adjustments", con, """
        CREATE TABLE adjustments AS
        SELECT invoice, stock_code, description, quantity, price, ts AS adjusted_at FROM src
        WHERE invoice LIKE 'A%' OR (invoice NOT LIKE 'C%' AND quantity <= 0) ORDER BY adjusted_at""")
    step("invoices", con, """
        CREATE TABLE invoices AS
        SELECT invoice, any_value(kind) AS kind, any_value(customer_id) AS customer_id, any_value(country) AS country,
               any_value(invoiced_at) AS invoiced_at, count(*)::INTEGER AS lines, sum(quantity)::BIGINT AS units, sum(amount) AS amount
        FROM lines GROUP BY invoice ORDER BY invoiced_at, invoice""")
    # what a dbt model would add to orders: the number of a customer's sale invoice and the days since the previous one
    step("invoices: order_number, days_since_previous", con, """
        CREATE OR REPLACE TABLE invoices AS
        SELECT i.*, o.order_number, o.days_since_previous FROM invoices i LEFT JOIN (
            SELECT invoice, row_number() OVER w::INTEGER AS order_number,
                   date_diff('day', lag(invoiced_at) OVER w, invoiced_at)::INTEGER AS days_since_previous
            FROM invoices WHERE kind = 'sale' AND customer_id IS NOT NULL
            WINDOW w AS (PARTITION BY customer_id ORDER BY invoiced_at, invoice)) o USING (invoice)
        ORDER BY i.invoiced_at, i.invoice""")
    step("customers", con, """
        CREATE TABLE customers AS
        WITH c AS (
            SELECT customer_id, country, count(*) AS n, max(ts) AS last_at FROM src
            WHERE customer_id IS NOT NULL GROUP BY ALL),
        home AS (SELECT customer_id, arg_max(country, (n, last_at)) AS country FROM c GROUP BY customer_id),
        o AS (SELECT customer_id, min(invoiced_at) AS first_order_at, max(invoiced_at) AS last_order_at
              FROM invoices WHERE kind = 'sale' AND customer_id IS NOT NULL GROUP BY customer_id)
        SELECT home.customer_id, home.country, CAST(o.first_order_at AS DATE) AS first_order_date, o.first_order_at, o.last_order_at
        FROM home LEFT JOIN o USING (customer_id) ORDER BY customer_id""")
    step("products", con, f"""
        CREATE TABLE products AS
        WITH d AS (SELECT stock_code, description, count(*) AS n, max(ts) AS last_at FROM src
                   WHERE description IS NOT NULL AND quantity > 0 GROUP BY ALL),
        s AS (SELECT DISTINCT stock_code FROM src)
        SELECT s.stock_code, (SELECT arg_max(description, (n, last_at)) FROM d WHERE d.stock_code = s.stock_code) AS description,
               s.stock_code NOT IN ({non_merch}) AND s.stock_code NOT LIKE 'gift%' AS is_merch
        FROM s ORDER BY s.stock_code""")
    for t in ("lines", "invoices", "customers", "products", "adjustments"):
        print(f"{t:12} {con.execute(f'SELECT count(*) FROM {t}').fetchone()[0]:>9,} rows")
    con.close()


if __name__ == "__main__":
    main()
