"""Run the hand-written answers: python hand.py DATA_DIR [q01 q07 q18_b ...].

DATA_DIR holds the parquet files, or a `parquet/` folder with them.
"""

import subprocess
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
MAX_ROWS = 80


def connect() -> duckdb.DuckDBPyConnection:
    tmp = HERE / ".slot" / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='2GB'; SET temp_directory='{tmp.as_posix()}'")
    return con


def main() -> None:
    data = Path(sys.argv[1]).resolve()
    if (data / "parquet").is_dir():
        data = data / "parquet"
    names = sys.argv[2:] or sorted(p.stem if p.suffix == ".sql" else p.name for p in (HERE / "hand").iterdir() if p.suffix in (".sql", ".py"))
    for name in names:
        path = HERE / "hand" / name
        if not path.suffix:
            path = path.with_suffix(".sql")
            if not path.exists():
                path = path.with_suffix(".py")
        print(f"== {path.name}", flush=True)
        start = time.perf_counter()
        if path.suffix == ".py":
            subprocess.run([sys.executable, "-X", "utf8", str(path), str(data)], check=True)
        else:
            con = connect()
            cur = con.execute(path.read_text(encoding="utf-8").replace("{data}", data.as_posix()))
            print(" | ".join(d[0] for d in cur.description))
            rows = cur.fetchall()
            for row in rows[:MAX_ROWS]:
                print(" | ".join("" if v is None else str(v) for v in row))
            print(f"rows: {len(rows)}")
            con.close()
        print(f"seconds: {time.perf_counter() - start:.2f}\n", flush=True)


if __name__ == "__main__":
    main()
