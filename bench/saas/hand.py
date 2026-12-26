"""Run the hand-written answers: python -X utf8 hand.py DATA_DIR [qNN ...]

DATA_DIR is the folder of the data set (with parquet/ in it) or the parquet folder itself.
"""

import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent


def parquet_dir(data_dir: str) -> str:
    path = Path(data_dir)
    return (path / "parquet" if (path / "parquet").is_dir() else path).as_posix()


def connect() -> duckdb.DuckDBPyConnection:
    tmp = HERE / ".slot" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='2GB'; SET temp_directory='{tmp.as_posix()}'")
    return con


def run(con: duckdb.DuckDBPyConnection, data_dir: str, name: str) -> tuple[list[str], list[tuple]]:
    sql = (HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", parquet_dir(data_dir))
    cursor = con.execute(sql)
    return [column[0] for column in cursor.description], cursor.fetchall()


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    names = sys.argv[2:] or [f"q{number:02d}" for number in range(1, 21)]
    con = connect()
    for name in names:
        start = time.perf_counter()
        columns, rows = run(con, sys.argv[1], name)
        print(f"== {name}: {len(rows)} rows, {time.perf_counter() - start:.2f} s")
        print(" | ".join(columns))
        for row in rows:
            print(" | ".join("" if value is None else str(value) for value in row))


if __name__ == "__main__":
    main()
