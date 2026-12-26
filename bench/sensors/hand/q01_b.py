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
    SELECT td.turbine, td."Energy Export (kWh)", td."Power (kW)", t."Rated power (kW)"
    FROM read_parquet('{data}/turbine_data.parquet') td
    JOIN read_parquet('{data}/turbines.parquet') t ON t.Title = td.turbine
    WHERE td."# Date and time" >= TIMESTAMP '2022-03-15 00:00:00'
      AND td."# Date and time" <  TIMESTAMP '2022-03-16 00:00:00'
""").fetchall()
energy = {}
rated = {}
for turbine, e, p, r in rows:
    energy[turbine] = energy.get(turbine, 0.0) + (e or 0.0)
    rated[turbine] = r
print("turbine|energy_kwh|capacity_factor")
for t in sorted(energy):
    print(f"{t}|{round(energy[t], 1)}|{round(energy[t] / (rated[t] * 24.0), 4)}")
tot_e = sum(energy.values())
tot_r = sum(rated.values())
print(f"Kelmarsh farm|{round(tot_e, 1)}|{round(tot_e / (tot_r * 24.0), 4)}")
