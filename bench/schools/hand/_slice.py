"""Read a narrow slice of one table as Python tuples; the second counts below do everything else in plain loops."""

import sys
from collections.abc import Sequence
from pathlib import Path

import duckdb


def rows(table: str, columns: str, where: str = "true") -> Sequence[tuple]:
    data = Path(sys.argv[1])
    if (data / "parquet").is_dir():
        data = data / "parquet"
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='3GB'")
    con.execute(f"SET temp_directory='{(Path(__file__).resolve().parents[1] / '.slot' / 'tmp').as_posix()}'")
    return con.execute(f"SELECT {columns} FROM read_parquet('{(data / (table + '.parquet')).as_posix()}') WHERE {where}").fetchall()


def number(text: str | None) -> int | None:
    return int(text) if text is not None and text.isdigit() else None


def eni(text: str) -> float:
    return 95.0 if text.startswith("Above") else float(text.rstrip("%"))
