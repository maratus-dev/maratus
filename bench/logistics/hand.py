"""Run the hand-written answers: hand.py DATA_DIR [q01 ...]. DATA_DIR holds the parquet/ tables."""

import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent


def connect() -> duckdb.DuckDBPyConnection:
    tmp = (HERE / ".slot" / "tmp").as_posix()
    Path(tmp).mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='3GB'; SET temp_directory='{tmp}'")
    return con


def data_path(data_dir: str) -> str:
    root = Path(data_dir)
    if (root / "parquet").is_dir():
        root = root / "parquet"
    return root.as_posix()


def main() -> None:
    data = data_path(sys.argv[1])
    wanted = sys.argv[2:] or [f"q{i:02d}" for i in range(1, 21)]
    for name in wanted:
        sql = (HERE / "hand" / f"{name}.sql").read_text(encoding="utf-8").replace("{data}", data)
        con = connect()
        start = time.time()
        result = con.execute(sql)
        columns = [d[0] for d in result.description]
        rows = result.fetchall()
        seconds = time.time() - start
        print(f"== {name}: {len(rows)} rows, {seconds:.1f} s")
        print(" | ".join(columns))
        for row in rows[:40]:
            print(" | ".join(str(v) for v in row))
        con.close()


if __name__ == "__main__":
    main()
