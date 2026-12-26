"""Second way for q19: plain Python loop over the week-63 slice and 80 replicates."""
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
        "SELECT p.EST_ST, p.CURFOODSUF, p.PWEIGHT, " + REPS +
        f" FROM read_parquet('{data_dir}/pulse_puf.parquet') p"
        f" JOIN read_parquet('{data_dir}/pulse_repwgt.parquet') r USING (SCRAM, WEEK)"
        " WHERE p.WEEK = 63"
    ).fetchall()
    areas = {
        "United States": [0.0, 0.0, [0.0] * 80, [0.0] * 80],
        "Georgia": [0.0, 0.0, [0.0] * 80, [0.0] * 80],
        "Wyoming": [0.0, 0.0, [0.0] * 80, [0.0] * 80],
    }
    for row in rows:
        state, code, w0 = row[:3]
        reps = row[3:]
        if code not in (1, 2, 3, 4):
            continue
        targets = ["United States"]
        if state == "13":
            targets.append("Georgia")
        if state == "56":
            targets.append("Wyoming")
        is_case = code in (3, 4)
        for name in targets:
            num, den, rn, rd = areas[name]
            den += w0
            if is_case:
                num += w0
            for i in range(80):
                rd[i] += reps[i]
                if is_case:
                    rn[i] += reps[i]
            areas[name][0] = num
            areas[name][1] = den
    for name in ("United States", "Georgia", "Wyoming"):
        num, den, rn, rd = areas[name]
        theta = num / den
        rep_share = [rn[i] / rd[i] for i in range(80)]
        se = math.sqrt(sum((r - theta) ** 2 for r in rep_share) / (80 * 0.25))
        print(
            name,
            round(100 * theta, 3),
            round(100 * se, 4),
            round(100 * Z90 * se, 4),
            round(100 * (theta - Z90 * se), 2),
            round(100 * (theta + Z90 * se), 2),
        )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
