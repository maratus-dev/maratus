"""Second way for q03: plain Python loop over fetched rows."""
import sys
import time
from pathlib import Path

import duckdb


def main() -> None:
    data_dir = Path(sys.argv[1]).resolve().as_posix()
    tmp_dir = (Path(__file__).resolve().parent / ".slot" / "tmp").resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute(f"SET temp_directory='{tmp_dir.as_posix()}'")
    started = time.perf_counter()
    rows = con.execute(
        f"SELECT CURFOODSUF, PWEIGHT FROM read_parquet('{data_dir}/pulse_puf.parquet')"
    ).fetchall()
    numerator = 0.0
    denominator = 0.0
    for code, w in rows:
        if code in (1, 2, 3, 4):
            denominator += w
            if code in (3, 4):
                numerator += w
    print(
        round(100.0 * numerator / denominator, 3),
        round(numerator / 1e6, 3),
        round(denominator / 1e6, 3),
    )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
