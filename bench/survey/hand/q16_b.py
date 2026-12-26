"""Second way for q16: plain Python loop over the week-63 slice and 80 replicates."""
import math
import sys
import time
from pathlib import Path

import duckdb

REPS = ", ".join(f"r.PWEIGHT{i}" for i in range(1, 81))
Z90 = 1.6448536269514722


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
        "SELECT p.CURFOODSUF, p.PWEIGHT, " + REPS +
        f" FROM read_parquet('{data_dir}/pulse_puf.parquet') p"
        f" JOIN read_parquet('{data_dir}/pulse_repwgt.parquet') r USING (SCRAM, WEEK)"
        " WHERE p.WEEK = 63"
    ).fetchall()
    num = 0.0
    den = 0.0
    rep_num = [0.0] * 80
    rep_den = [0.0] * 80
    for row in rows:
        code = row[0]
        w0 = row[1]
        reps = row[2:]
        if code in (1, 2, 3, 4):
            den += w0
            is_case = code in (3, 4)
            if is_case:
                num += w0
            for i in range(80):
                rep_den[i] += reps[i]
                if is_case:
                    rep_num[i] += reps[i]
    theta = num / den
    rep_share = [rep_num[i] / rep_den[i] for i in range(80)]
    se = math.sqrt(sum((r - theta) ** 2 for r in rep_share) / (80 * 0.25))
    # se for the count uses replicate numerator counts; denominator is not needed
    se_num = math.sqrt(sum((r - num) ** 2 for r in rep_num) / (80 * 0.25))
    print(
        63,
        round(100 * theta, 3),
        round(100 * se, 4),
        round(100 * Z90 * se, 4),
        round(100 * (theta - Z90 * se), 3),
        round(100 * (theta + Z90 * se), 3),
        round(num / 1e6, 3),
        round(se_num / 1e6, 4),
        round(Z90 * se_num / 1e6, 4),
    )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
