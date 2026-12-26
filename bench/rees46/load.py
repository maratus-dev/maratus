"""REES46 Parquet tables (made by prepare.py) -> ClickHouse and PostgreSQL, then a check of both against DuckDB.

    python bench/rees46/load.py DATA_DIR [--clickhouse] [--postgres] [--replace] [--no-check] [--memory 6GB] [--threads N]
                                [--pg "host=127.0.0.1 port=5432 dbname=rees46 user=bench password=bench"]
                                [--ch-host 127.0.0.1] [--ch-port 8123] [--ch-database rees46]

Reads DATA_DIR/parquet (events/*.parquet, purchases, products, users) and, for the check, DATA_DIR/rees46.duckdb.
A table that is already loaded (ClickHouse: same row count; PostgreSQL: the comment written after its indexes) is
skipped; --replace drops and loads it again, and so does a half-loaded one. Use 127.0.0.1, not localhost: on this WSL
setup localhost waits ~3 s per connection. The check (row counts, sums, distinct counts, min/max time) runs at the end
unless --no-check; run with neither --clickhouse nor --postgres to check only what is there.

How:
    ClickHouse  each Parquet file is sent as is over HTTP (clickhouse-connect insert_file, FORMAT Parquet): the server
                parses it with all its threads, nothing is converted in Python. OPTIMIZE ... FINAL at the end, so a bench
                always reads one part per partition, not whatever the background merges left.
    PostgreSQL  DuckDB's postgres extension: CREATE TABLE and INSERT ... SELECT FROM read_parquet in ONE transaction,
                which DuckDB sends as binary COPY. With wal_level = minimal a table created in the same transaction
                skips the WAL. Insertion order is kept, so rows stay sorted by event_time (what the BRIN indexes need).
                Indexes after the load, then VACUUM ANALYZE.

Tables (the same columns and names as the Parquet; ids BIGINT, price DOUBLE, event_time a timestamp, users' dates DATE):
    ClickHouse  MergeTree. Nullable only where the data has NULLs (category_code, brand, user_session, category,
                first_purchase); load checks that the other columns have none. LowCardinality for event_type, brand,
                category_code, category. event_time is DateTime('UTC'): the Parquet holds wall-clock times (as published,
                UTC), and a plain DateTime would show them in the server's time zone.
                events     PARTITION BY month, ORDER BY (event_type, user_id, event_time): a filter on event_type skips
                           the views (most of the rows), user_id keeps a user's events together for cohort joins and makes
                           user_session (the widest column) compress to almost nothing.
                purchases  PARTITION BY month, ORDER BY (user_id, event_time).  products / users  ORDER BY their id.
    PostgreSQL  plain tables, NOT NULL where the data has no NULLs; primary keys on users(user_id) and products(product_id),
                btree on purchases(user_id), BRIN on events(event_time) and purchases(event_time) (rows are in time order).
"""
from __future__ import annotations

import argparse
import datetime as dt
import time
from pathlib import Path

import duckdb

TABLES = ("events", "purchases", "products", "users")
# name, DuckDB type, nullable (as in the data: load refuses to go on if a NOT NULL column has a NULL in the Parquet)
COLUMNS = {
    "events": [("event_time", "TIMESTAMP", False), ("event_type", "VARCHAR", False), ("product_id", "BIGINT", False),
               ("category_id", "BIGINT", False), ("category_code", "VARCHAR", True), ("brand", "VARCHAR", True),
               ("price", "DOUBLE", False), ("user_id", "BIGINT", False), ("user_session", "VARCHAR", True)],
    "purchases": [("event_time", "TIMESTAMP", False), ("product_id", "BIGINT", False), ("price", "DOUBLE", False),
                  ("user_id", "BIGINT", False), ("user_session", "VARCHAR", True)],
    "products": [("product_id", "BIGINT", False), ("category_id", "BIGINT", False), ("category_code", "VARCHAR", True),
                 ("category", "VARCHAR", True), ("brand", "VARCHAR", True)],
    "users": [("user_id", "BIGINT", False), ("first_seen", "DATE", False), ("first_purchase", "DATE", True),
              ("first_product_id", "BIGINT", False)],
}
CH_TYPES = {"TIMESTAMP": "DateTime('UTC')", "VARCHAR": "String", "BIGINT": "Int64", "DOUBLE": "Float64", "DATE": "Date"}
CH_LOW_CARDINALITY = {"event_type", "brand", "category_code", "category"}
CH_ENGINE = {
    "events": "PARTITION BY toYYYYMM(event_time) ORDER BY (event_type, user_id, event_time)",
    "purchases": "PARTITION BY toYYYYMM(event_time) ORDER BY (user_id, event_time)",
    "products": "ORDER BY product_id",
    "users": "ORDER BY user_id",
}
CH_INSERT = {"input_format_parquet_local_time_as_utc": 1, "input_format_null_as_default": 0}
PG_AFTER = {
    "events": ["CREATE INDEX events_event_time_brin ON events USING brin (event_time)"],
    "purchases": ["CREATE INDEX purchases_user_id ON purchases (user_id)",
                  "CREATE INDEX purchases_event_time_brin ON purchases USING brin (event_time)"],
    "products": ["ALTER TABLE products ADD PRIMARY KEY (product_id)"],
    "users": ["ALTER TABLE users ADD PRIMARY KEY (user_id)"],
}
# one scan of each table per database; events' row count is the sum over event types
CHECKS = {
    "events": "SELECT event_type, count(*), min(event_time), max(event_time) FROM events GROUP BY event_type",
    "purchases": "SELECT count(*), sum(price), count(DISTINCT user_id) FROM purchases",
    "products": "SELECT count(*) FROM products",
    "users": "SELECT count(*), count(*) FILTER (WHERE first_purchase IS NOT NULL) FROM users",
}
CH_CHECKS = CHECKS | {"users": "SELECT count(*), countIf(first_purchase IS NOT NULL) FROM users"}


def q(s: object) -> str:
    return "'" + (s.as_posix() if isinstance(s, Path) else str(s)).replace("'", "''") + "'"


def timed(name: str, fn, *args, rows: int | None = None, **kw):
    t = time.perf_counter()
    out = fn(*args, **kw)
    d = time.perf_counter() - t
    rate = f"  ({rows / d / 1e6:.2f} M rows/s)" if rows else ""
    print(f"{d:7.1f} s  {name}{rate}", flush=True)
    return out


def files(parquet: Path, table: str) -> list[Path]:
    return sorted((parquet / "events").glob("*.parquet")) if table == "events" else [parquet / f"{table}.parquet"]


def parquet_rows(con: duckdb.DuckDBPyConnection, parquet: Path) -> dict[str, dict[Path, int]]:
    """Rows per file (from the footers) and a check that the columns declared NOT NULL have no NULLs."""
    out = {}
    for t in TABLES:
        out[t] = {}
        for f in files(parquet, t):
            out[t][f] = con.execute(f"SELECT sum(num_rows) FROM parquet_file_metadata({q(f)})").fetchone()[0]
            names = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet({q(f)})").fetchall()]
            if names != [c[0] for c in COLUMNS[t]]:
                raise SystemExit(f"{f}: columns {names}, expected {[c[0] for c in COLUMNS[t]]}")
        not_null = [c for c, _, nullable in COLUMNS[t] if not nullable]
        nulls = con.execute(f"""SELECT path_in_schema, sum(coalesce(stats_null_count, 1)) FROM parquet_metadata([{', '.join(map(q, files(parquet, t)))}])
                                WHERE path_in_schema IN ({', '.join(map(q, not_null))}) GROUP BY ALL HAVING sum(coalesce(stats_null_count, 1)) > 0""").fetchall()
        if nulls:
            raise SystemExit(f"{t}: NULLs (or no statistics) in columns declared NOT NULL: {nulls}")
    return out


# ---------------------------------------------------------------- ClickHouse

def ch_client(a):
    import clickhouse_connect
    return clickhouse_connect.get_client(host=a.ch_host, port=a.ch_port, username="default", password="", database=a.ch_database,
                                         send_receive_timeout=4 * 3600)


def ch_ddl(t: str) -> str:
    cols = []
    for name, typ, nullable in COLUMNS[t]:
        ch = f"Nullable({CH_TYPES[typ]})" if nullable else CH_TYPES[typ]
        cols.append(f"{name} {f'LowCardinality({ch})' if name in CH_LOW_CARDINALITY else ch}")
    return f"CREATE TABLE {t} ({', '.join(cols)}) ENGINE = MergeTree {CH_ENGINE[t]}"


def load_clickhouse(a, rows: dict[str, dict[Path, int]]) -> None:
    from clickhouse_connect.driver.tools import insert_file
    c = ch_client(a)
    for t in TABLES:
        want = sum(rows[t].values())
        have = c.command(f"SELECT count() FROM system.tables WHERE database = currentDatabase() AND name = {q(t)}")
        if have and not a.replace and c.command(f"SELECT count() FROM {t}") == want:
            print(f"   skip  clickhouse {t}: {want:,} rows already there")
            continue
        c.command(f"DROP TABLE IF EXISTS {t} SYNC")
        c.command(ch_ddl(t))
        for f, n in rows[t].items():
            timed(f"clickhouse {t} <- {f.name} {n:,} rows", insert_file, c, t, str(f), fmt="Parquet", settings=CH_INSERT, rows=n)
        timed(f"clickhouse {t}: OPTIMIZE FINAL", c.command, f"OPTIMIZE TABLE {t} FINAL")


def ch_sizes(a) -> None:
    c = ch_client(a)
    print("ClickHouse, active parts:   table      rows   parts  on disk GB  uncompressed GB")
    for t, n, parts, disk, raw in c.query("""SELECT table, sum(rows), count(), sum(bytes_on_disk), sum(data_uncompressed_bytes) FROM system.parts
                                             WHERE database = currentDatabase() AND active GROUP BY table ORDER BY sum(rows) DESC""").result_rows:
        print(f"{t:>36} {n:>13,} {parts:>5} {disk / 1e9:11.2f} {raw / 1e9:16.2f}")


# ---------------------------------------------------------------- PostgreSQL

def marker(n: int) -> str:
    return f"loaded by bench/rees46/load.py: {n} rows"


def load_postgres(a, con: duckdb.DuckDBPyConnection, rows: dict[str, dict[Path, int]]) -> None:
    import psycopg
    con.execute("INSTALL postgres; LOAD postgres")
    con.execute(f"ATTACH {q(a.pg)} AS pg (TYPE postgres)")
    with psycopg.connect(a.pg, autocommit=True) as pg:
        for t in TABLES:
            want = sum(rows[t].values())
            done = pg.execute(f"SELECT obj_description(to_regclass('public.{t}'), 'pg_class')").fetchone()[0]
            if done == marker(want) and not a.replace:
                print(f"   skip  postgres {t}: {want:,} rows already there")
                continue
            cols = ", ".join(f"{name} {typ}{'' if nullable else ' NOT NULL'}" for name, typ, nullable in COLUMNS[t])
            names = ", ".join(c[0] for c in COLUMNS[t])
            con.execute("BEGIN")
            con.execute(f"DROP TABLE IF EXISTS pg.public.{t}")
            con.execute(f"CREATE TABLE pg.public.{t} ({cols})")
            for f, n in rows[t].items():
                timed(f"postgres {t} <- {f.name} {n:,} rows", con.execute, f"INSERT INTO pg.public.{t} SELECT {names} FROM read_parquet({q(f)})", rows=n)
            timed(f"postgres {t}: commit", con.execute, "COMMIT")
            for sql in PG_AFTER[t]:
                timed(f"postgres {sql}", pg.execute, sql)
            timed(f"postgres VACUUM ANALYZE {t}", pg.execute, f"VACUUM ANALYZE {t}")
            pg.execute(f"COMMENT ON TABLE {t} IS {q(marker(want))}")
    con.execute("DETACH pg")


def pg_sizes(a) -> None:
    import psycopg
    with psycopg.connect(a.pg) as pg:
        print("PostgreSQL:                 table      rows  table GB  indexes GB    total GB")
        for t, n, heap, idx, total in pg.execute(f"""
                SELECT relname, reltuples::bigint, pg_table_size(oid), pg_indexes_size(oid), pg_total_relation_size(oid) FROM pg_class
                WHERE relnamespace = 'public'::regnamespace AND relname IN ({', '.join(map(q, TABLES))}) ORDER BY 5 DESC""").fetchall():
            print(f"{t:>36} {n:>13,} {heap / 1e9:9.2f} {idx / 1e9:11.2f} {total / 1e9:11.2f}")


# ---------------------------------------------------------------- check

def norm(v):
    if isinstance(v, dt.datetime):
        return (v.astimezone(dt.UTC).replace(tzinfo=None) if v.tzinfo else v).isoformat(" ")
    return v


def checksums(run, checks: dict[str, str]) -> dict[str, object]:
    out = {}
    ev = run(checks["events"])
    out["events: rows"] = sum(r[1] for r in ev)
    for e, n, _, _ in sorted(ev, key=lambda r: r[0]):
        out[f"events: {e}"] = n
    out["events: min(event_time)"] = min(norm(r[2]) for r in ev)
    out["events: max(event_time)"] = max(norm(r[3]) for r in ev)
    (n, s, u), = run(checks["purchases"])
    out |= {"purchases: rows": n, "purchases: sum(price)": s, "purchases: count(DISTINCT user_id)": u}
    out["products: rows"] = run(checks["products"])[0][0]
    (n, fp), = run(checks["users"])
    out |= {"users: rows": n, "users: first_purchase IS NOT NULL": fp}
    return out


def same(x, y) -> bool:
    if isinstance(x, float) or isinstance(y, float):
        return x is not None and y is not None and abs(x - y) <= 1e-9 * max(abs(x), abs(y))
    return x == y


def check(a, rows: dict[str, dict[Path, int]]) -> bool:
    db = a.data / "rees46.duckdb"
    results = {}
    with duckdb.connect(db, read_only=True) as con:
        con.execute(f"SET memory_limit = '{a.memory}'")
        results["duckdb"] = timed("check duckdb", checksums, lambda sql: con.execute(sql).fetchall(), CHECKS)
    if a.clickhouse or not a.postgres:
        c = ch_client(a)
        results["clickhouse"] = timed("check clickhouse", checksums, lambda sql: c.query(sql).result_rows, CH_CHECKS)
    if a.postgres or not a.clickhouse:
        import psycopg
        with psycopg.connect(a.pg) as pg:
            results["postgres"] = timed("check postgres", checksums, lambda sql: pg.execute(sql).fetchall(), CHECKS)
    expected = {f"{t}: rows": sum(rows[t].values()) for t in TABLES}
    names = list(results)
    ok = True
    print(f"{'':38}{'parquet':>14}" + "".join(f"{n:>22}" for n in names))
    keys = list(results["duckdb"])
    keys += [k for r in results.values() for k in r if k not in keys]
    for key in keys:
        vals = [results[n].get(key) for n in names]
        ref = expected.get(key, vals[0])
        good = all(same(v, ref) for v in vals)
        ok &= good
        show = [f"{v:,.4f}" if isinstance(v, float) else f"{v:,}" if isinstance(v, int) else str(v) for v in vals]
        print(f"{key:38}{f'{expected[key]:,}' if key in expected else '':>14}" + "".join(f"{s:>22}" for s in show) + ("" if good else "  <-- DIFFERS"))
    print("all checks agree" if ok else "SOME CHECKS DIFFER")
    return ok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("--clickhouse", action="store_true", help="load the tables into ClickHouse")
    ap.add_argument("--postgres", action="store_true", help="load the tables into PostgreSQL")
    ap.add_argument("--replace", action="store_true", help="load again even the tables that are already there")
    ap.add_argument("--no-check", action="store_true", help="skip the check against rees46.duckdb")
    ap.add_argument("--memory", default="6GB", help="DuckDB memory limit (the databases need the rest)")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--pg", default="host=127.0.0.1 port=5432 dbname=rees46 user=bench password=bench")
    ap.add_argument("--ch-host", default="127.0.0.1")
    ap.add_argument("--ch-port", type=int, default=8123)
    ap.add_argument("--ch-database", default="rees46")
    a = ap.parse_args()
    parquet = a.data / "parquet"

    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{a.memory}'")
    if a.threads:
        con.execute(f"SET threads = {a.threads}")
    rows = parquet_rows(con, parquet)
    for t in TABLES:
        print(f"{sum(rows[t].values()):>15,}  {t} in {len(rows[t])} Parquet file(s)")

    t0 = time.perf_counter()
    if a.clickhouse:
        load_clickhouse(a, rows)
        print(f"{time.perf_counter() - t0:7.1f} s  ClickHouse in all", flush=True)
    t1 = time.perf_counter()
    if a.postgres:
        load_postgres(a, con, rows)
        print(f"{time.perf_counter() - t1:7.1f} s  PostgreSQL in all", flush=True)
    con.close()

    ok = True if a.no_check else check(a, rows)
    if a.clickhouse or not a.postgres:
        ch_sizes(a)
    if a.postgres or not a.clickhouse:
        pg_sizes(a)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
