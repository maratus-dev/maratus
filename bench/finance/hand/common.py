"""Rows of a parquet file as dictionaries, for the second ways written as plain loops."""

from typing import Any

import duckdb


def rows(data: str, table: str, columns: str, where: str = "true") -> list[dict[str, Any]]:
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='2GB'")
    cur = con.execute(f"select {columns} from read_parquet('{data}/{table}.parquet') where {where}")
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


MONTHS = ["July", "August", "September", "October", "November", "December",
          "January", "February", "March", "April", "May", "June"]
