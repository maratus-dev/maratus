"""Run the hand-written answers of the staff questions.

Usage: python hand.py DATA_DIR [qNN ...]
DATA_DIR holds employment.parquet, accessions.parquet, separations.parquet.
"""

import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent


def connect() -> duckdb.DuckDBPyConnection:
    scratch = HERE / ".slot" / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='3GB'; SET temp_directory='{scratch.as_posix()}'")
    return con


def sql_of(name: str, data: str) -> str:
    return (HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data)


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    data = Path(sys.argv[1]).resolve().as_posix()
    names = sys.argv[2:] or [f"q{n:02d}" for n in range(1, 21)]
    for name in names:
        con = connect()
        started = time.perf_counter()
        result = con.execute(sql_of(name, data))
        header = [d[0] for d in result.description]
        rows = result.fetchall()
        print(f"== {name}: {len(rows)} rows, {time.perf_counter() - started:.1f} s")
        print(" | ".join(header))
        for row in rows:
            print(" | ".join("" if v is None else str(v) for v in row))
        con.close()


if __name__ == "__main__":
    main()
