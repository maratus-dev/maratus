"""Run the hand-written DuckDB answers for the sensors field.

Usage:
    python hand.py DATA_DIR [qNN ...]

DATA_DIR is the folder that holds turbine_data.parquet, status.parquet, etc.
With no qNN arguments, q01.sql ... q20.sql are run in order.
Pass qNN_b (for example q16_b) to run the alternative answer instead.
"""
import os
import subprocess
import sys
import time

import duckdb


def main(argv):
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    data_dir = os.path.abspath(argv[1]).replace("\\", "/")
    base = os.path.dirname(os.path.abspath(__file__))
    hand_dir = os.path.join(base, "hand")
    tmp_dir = os.path.join(base, ".slot", "tmp")
    os.makedirs(tmp_dir, exist_ok=True)

    items = argv[2:] or [f"q{i:02d}" for i in range(1, 21)]
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute("SET memory_limit='2GB'")
    con.execute("SET temp_directory='" + tmp_dir.replace("\\", "/") + "'")

    failed = False
    for item in items:
        sql_path = os.path.join(hand_dir, item + ".sql")
        py_path = os.path.join(hand_dir, item + ".py")
        print(f"\n== {item} ==")
        t0 = time.perf_counter()
        try:
            if os.path.exists(sql_path):
                with open(sql_path, "r", encoding="utf-8") as fh:
                    sql = fh.read().replace("{data}", data_dir)
                cur = con.execute(sql)
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                print(" | ".join(cols))
                for row in rows:
                    print(" | ".join("NULL" if v is None else str(v) for v in row))
            elif os.path.exists(py_path):
                proc = subprocess.run(
                    [sys.executable, "-X", "utf8", py_path, data_dir],
                    capture_output=True, text=True, encoding="utf-8", check=False,
                )
                if proc.stdout:
                    print(proc.stdout.rstrip())
                if proc.returncode != 0:
                    print(proc.stderr.rstrip(), file=sys.stderr)
                    failed = True
            else:
                print(f"missing file for {item}", file=sys.stderr)
                failed = True
                continue
            print(f"seconds: {time.perf_counter() - t0:.3f}")
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR in {item}: {exc}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
