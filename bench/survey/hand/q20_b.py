"""Second way for q20: plain Python loop over the week-63 slice."""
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
        "SELECT LONGCOVID, HADCOVIDRV, PWEIGHT "
        f"FROM read_parquet('{data_dir}/pulse_puf.parquet') WHERE WEEK = 63"
    ).fetchall()
    all_adults = 0.0
    infected_valid = 0.0
    long_covid = 0.0
    for long_covid_code, had_covid, w in rows:
        all_adults += w
        if had_covid == 1 and long_covid_code in (1, 2):
            infected_valid += w
            if long_covid_code == 1:
                long_covid += w
    print(
        round(100.0 * long_covid / all_adults, 3),
        round(100.0 * long_covid / infected_valid, 3),
        round(long_covid / 1e6, 2),
        round(infected_valid / 1e6, 2),
    )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
