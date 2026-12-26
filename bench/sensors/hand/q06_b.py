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
    SELECT td.turbine, td."Energy Export (kWh)", td."Energy Budget - Default (kWh)", t."Rated power (kW)"
    FROM read_parquet('{data}/turbine_data.parquet') td
    JOIN read_parquet('{data}/turbines.parquet') t ON t.Title = td.turbine
    WHERE td."# Date and time" >= TIMESTAMP '2022-03-14 00:00:00'
      AND td."# Date and time" <  TIMESTAMP '2022-03-21 00:00:00'
""").fetchall()
actual = {}
budget = {}
rated = {}
for turbine, e, b, r in rows:
    actual[turbine] = actual.get(turbine, 0.0) + (e or 0.0)
    budget[turbine] = budget.get(turbine, 0.0) + (b or 0.0)
    rated[turbine] = r
print("turbine|actual_kwh|budget_kwh|variance_kwh|variance_pct|capacity_factor")
for t in sorted(actual):
    a, b = actual[t], budget[t]
    print(f"{t}|{round(a, 1)}|{round(b, 1)}|{round(a - b, 1)}|{round(100 * (a / b - 1), 2)}|{round(a / (rated[t] * 168.0), 4)}")
ta, tb, tr = sum(actual.values()), sum(budget.values()), sum(rated.values())
print(f"Kelmarsh farm|{round(ta, 1)}|{round(tb, 1)}|{round(ta - tb, 1)}|{round(100 * (ta / tb - 1), 2)}|{round(ta / (tr * 168.0), 4)}")
