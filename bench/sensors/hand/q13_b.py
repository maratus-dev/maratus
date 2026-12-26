import os
import sys

import duckdb

data = sys.argv[1].replace("\\", "/")
tmp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".slot", "tmp")
os.makedirs(tmp, exist_ok=True)
con = duckdb.connect()
con.execute("SET threads=2")
con.execute("SET memory_limit='2GB'")
con.execute(f"SET temp_directory='{tmp.replace(os.sep, '/')}'")
rows = con.execute(f"""
    SELECT turbine, "Wind speed (m/s)"
    FROM read_parquet('{data}/turbine_data.parquet')
    WHERE "# Date and time" >= TIMESTAMP '2021-08-09 00:00:00'
      AND "# Date and time" <  TIMESTAMP '2021-08-16 00:00:00'
""").fetchall()
sum_valid = {}
n_valid = {}
n_all = {}
for turbine, wind in rows:
    n_all[turbine] = n_all.get(turbine, 0) + 1
    if wind is not None:
        sum_valid[turbine] = sum_valid.get(turbine, 0.0) + wind
        n_valid[turbine] = n_valid.get(turbine, 0) + 1
print("turbine|intervals|valid_readings|mean_wind_valid_ms|mean_wind_zerofill_ms|zerofill_bias_ms")
for t in sorted(n_all):
    valid_mean = sum_valid[t] / n_valid[t]
    zero_mean = sum_valid[t] / n_all[t]
    print(f"{t}|{n_all[t]}|{n_valid[t]}|{round(valid_mean, 2)}|{round(zero_mean, 2)}|{round(valid_mean - zero_mean, 2)}")
