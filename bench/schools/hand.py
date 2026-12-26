"""Run the hand-written answers: python hand.py DATA_DIR [q01 ...]. DATA_DIR holds parquet/ (or is that folder)."""

import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='3GB'")
    tmp = HERE / ".slot" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET temp_directory='{tmp.as_posix()}'")
    return con


def data_dir(arg: str) -> str:
    path = Path(arg)
    return (path / "parquet" if (path / "parquet").is_dir() else path).as_posix()


def main() -> None:
    data = data_dir(sys.argv[1])
    wanted = sys.argv[2:] or [f"q{n:02d}" for n in range(1, 21)]
    for name in wanted:
        sql = (HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data)
        con = connect()
        start = time.perf_counter()
        cursor = con.execute(sql)
        rows = cursor.fetchall()
        seconds = time.perf_counter() - start
        print(f"== {name}: {len(rows)} rows, {seconds:.2f} s")
        print(" | ".join(d[0] for d in cursor.description))
        for row in rows:
            print(" | ".join("" if v is None else str(v) for v in row))
        con.close()


if __name__ == "__main__":
    main()
