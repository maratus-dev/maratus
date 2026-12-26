"""Second way for q18: plain Python loop over the week-63 slice and 80 HWEIGHT replicates."""
import math
import sys
import time
from pathlib import Path

import duckdb

REPS = ", ".join(f"r.HWEIGHT{i}" for i in range(1, 81))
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
        "SELECT p.TSPNDFOOD, p.HWEIGHT, " + REPS +
        f" FROM read_parquet('{data_dir}/pulse_puf.parquet') p"
        f" JOIN read_parquet('{data_dir}/pulse_repwgt.parquet') r USING (SCRAM, WEEK)"
        " WHERE p.WEEK = 63"
    ).fetchall()
    total = 0.0
    valid_weight = 0.0
    rep_total = [0.0] * 80
    rep_valid = [0.0] * 80
    for row in rows:
        code = row[0]
        w0 = row[1]
        reps = row[2:]
        if code is not None and 0 <= code <= 900:
            total += w0 * code
            valid_weight += w0
            for i in range(80):
                rep_total[i] += reps[i] * code
                rep_valid[i] += reps[i]
    mean = total / valid_weight
    rep_mean = [rep_total[i] / rep_valid[i] for i in range(80)]
    se_total = math.sqrt(sum((r - total) ** 2 for r in rep_total) / (80 * 0.25))
    se_mean = math.sqrt(sum((r - mean) ** 2 for r in rep_mean) / (80 * 0.25))
    print(
        63,
        round(total / 1e6, 2),
        round(se_total / 1e6, 2),
        round(Z90 * se_total / 1e6, 2),
        round(mean, 2),
        round(se_mean, 2),
        round(Z90 * se_mean, 2),
        round(valid_weight / 1e6, 2),
    )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
