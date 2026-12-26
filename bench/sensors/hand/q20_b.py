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
daily = con.execute(f"""
    SELECT turbine,
           date_trunc('day', "# Date and time") AS d,
           sum("Energy Export (kWh)"),
           sum("Power (kW)") * 10 / 60.0,
           count(*) FILTER (WHERE "Energy Export (kWh)" > 342),
           sum(CASE WHEN "Energy Export (kWh)" > 342 THEN "Energy Export (kWh)" ELSE 0 END)
    FROM read_parquet('{data}/turbine_data.parquet')
    WHERE "# Date and time" >= TIMESTAMP '2022-01-01 00:00:00'
      AND "# Date and time" <  TIMESTAMP '2023-01-01 00:00:00'
    GROUP BY 1, 2
""").fetchall()
totals = {}
for turbine, d, e, ep, nhi, ehi in daily:
    acc = totals.setdefault(turbine, [0.0, 0.0, 0, 0.0])
    acc[0] += e or 0.0
    acc[1] += ep or 0.0
    acc[2] += nhi or 0
    acc[3] += ehi or 0.0
ends = con.execute(f"""
    SELECT turbine,
           max(CASE WHEN "# Date and time" = TIMESTAMP '2022-12-31 23:50:00' THEN "Energy Export counter (kWh)" END),
           max(CASE WHEN "# Date and time" = TIMESTAMP '2021-12-31 23:50:00' THEN "Energy Export counter (kWh)" END)
    FROM read_parquet('{data}/turbine_data.parquet')
    WHERE "# Date and time" >= TIMESTAMP '2021-12-31 23:50:00'
      AND "# Date and time" <= TIMESTAMP '2022-12-31 23:50:00'
    GROUP BY turbine
""").fetchall()
counter = {t: cend - cstart for t, cend, cstart in ends}
print("turbine|interval_export_kwh|counter_difference_kwh|export_minus_counter_kwh|power_integral_kwh|power_minus_export_kwh|power_diff_pct|rows_over_342|kwh_reported_over_342")
for t in sorted(totals):
    e, ep, nhi, ehi = totals[t]
    cd = counter[t]
    print(f"{t}|{round(e, 1)}|{round(cd, 1)}|{round(e - cd, 1)}|{round(ep, 1)}|{round(ep - e, 1)}|{round(100 * (ep - e) / e, 3)}|{nhi}|{round(ehi, 1)}")
