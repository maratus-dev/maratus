"""Second way for q17: plain Python loop over the weeks 52 and 63 slices."""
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
        "SELECT p.WEEK, p.CURFOODSUF, p.PWEIGHT, " + REPS +
        f" FROM read_parquet('{data_dir}/pulse_puf.parquet') p"
        f" JOIN read_parquet('{data_dir}/pulse_repwgt.parquet') r USING (SCRAM, WEEK)"
        " WHERE p.WEEK IN (52, 63)"
    ).fetchall()
    num = {52: 0.0, 63: 0.0}
    den = {52: 0.0, 63: 0.0}
    rep_num = {52: [0.0] * 80, 63: [0.0] * 80}
    rep_den = {52: [0.0] * 80, 63: [0.0] * 80}
    for row in rows:
        week, code, w0 = row[:3]
        reps = row[3:]
        if code in (1, 2, 3, 4):
            den[week] += w0
            is_case = code in (3, 4)
            if is_case:
                num[week] += w0
            rn = rep_num[week]
            rd = rep_den[week]
            for i in range(80):
                rd[i] += reps[i]
                if is_case:
                    rn[i] += reps[i]
    theta52 = num[52] / den[52]
    theta63 = num[63] / den[63]
    rep_share52 = [rep_num[52][i] / rep_den[52][i] for i in range(80)]
    rep_share63 = [rep_num[63][i] / rep_den[63][i] for i in range(80)]
    se52 = math.sqrt(sum((r - theta52) ** 2 for r in rep_share52) / (80 * 0.25))
    se63 = math.sqrt(sum((r - theta63) ** 2 for r in rep_share63) / (80 * 0.25))
    diff = theta63 - theta52
    se_diff = math.sqrt(se52 * se52 + se63 * se63)
    moe = Z90 * se_diff
    verdict = "significant at 90%" if abs(diff) > moe else "not significant at 90%"
    print(
        52,
        63,
        round(100 * theta52, 3),
        round(100 * theta63, 3),
        round(100 * diff, 3),
        round(100 * se_diff, 4),
        round(100 * moe, 4),
        round(100 * (diff - moe), 3),
        round(100 * (diff + moe), 3),
        round(diff / se_diff, 3),
        verdict,
    )
    print("seconds", round(time.perf_counter() - started, 3))


if __name__ == "__main__":
    main()
