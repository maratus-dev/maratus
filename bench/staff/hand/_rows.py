"""Shared by the second ways of counting: stream a few columns of one table as plain rows."""

from collections.abc import Iterator
from pathlib import Path

import duckdb


def rows(data: str, table: str, columns: str, where: str = "true") -> Iterator[tuple]:
    scratch = Path(__file__).resolve().parent.parent / ".slot" / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='3GB'; SET temp_directory='{scratch.as_posix()}'")
    result = con.execute(f"SELECT {columns} FROM read_parquet('{data}/{table}.parquet') WHERE {where}")
    while batch := result.fetchmany(20000):
        yield from batch
    con.close()
