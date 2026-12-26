"""The cohort report of README.md with this library, and the shop's data for MetricFlow and Cube.

    python bench/compare/ours.py [AS_OF] [--data DIR]

Writes the tables of examples/shop/data.sql as Parquet files into DIR (default: data/shop next to the repository, where
metricflow/ and cube/ read them; SHOP_DATA overrides it there) and prints the report for AS_OF (default 2026-03-20).
The data is made here, with this repository's DuckDB: data.sql uses hash(), whose values differ between DuckDB versions,
so the other tools must read these files rather than run data.sql with their own DuckDB.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine

TABLES = ["campaigns", "orders", "customers", "ad_spend", "events"]
REQUEST = {"measures": ["new_customers", "arpu@D7", "arpu@D30", "arpu@D30@no_whales", "retention@DAY29"],
           "by": ["cohort_month"], "period": ["2026-01-01", "2026-03-31"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("as_of", nargs="?", default="2026-03-20")
    ap.add_argument("--data", type=Path, default=ROOT.parent / "data" / "shop")
    a = ap.parse_args()
    con = duckdb.connect()
    con.execute((ROOT / "examples" / "shop" / "data.sql").read_text(encoding="utf-8"))
    a.data.mkdir(parents=True, exist_ok=True)
    for t in TABLES:
        con.execute(f"COPY {t} TO '{(a.data / f'{t}.parquet').as_posix()}' (FORMAT parquet)")
    print(Engine.from_file(ROOT / "examples" / "shop" / "model.yaml").run({**REQUEST, "as_of": a.as_of}, con))


if __name__ == "__main__":
    main()
