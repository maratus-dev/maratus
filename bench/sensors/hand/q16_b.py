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
    SELECT year("# Date and time") AS y, turbine,
           sum("Energy Export (kWh)"),
           sum("Energy Theoretical (kWh)"),
           sum("Lost Production to Downtime (kWh)"),
           sum("Lost Production to Performance (kWh)"),
           sum("Lost Production to Curtailment (Total) (kWh)"),
           sum("Lost Production Total (kWh)")
    FROM read_parquet('{data}/turbine_data.parquet')
    GROUP BY 1, 2
""").fetchall()
by_year = {}
for y, turbine, e, th, lpd, lpp, lpc, lpt in rows:
    acc = by_year.setdefault(y, [0.0] * 6)
    acc[0] += e or 0.0
    acc[1] += th or 0.0
    acc[2] += lpd or 0.0
    acc[3] += lpp or 0.0
    acc[4] += lpc or 0.0
    acc[5] += lpt or 0.0
print("year|actual_kwh|theoretical_kwh|lost_downtime_kwh|lost_performance_kwh|lost_curtailment_kwh|lost_total_kwh|reconciliation_gap_kwh|net_loss_pct_of_theoretical")
for y in sorted(by_year):
    e, th, lpd, lpp, lpc, lpt = by_year[y]
    print(f"{y}|{round(e, 0)}|{round(th, 0)}|{round(lpd, 0)}|{round(lpp, 0)}|{round(lpc, 0)}|{round(lpt, 0)}|{round(e + lpt - th, 0)}|{round(100 * lpt / th, 3)}")
