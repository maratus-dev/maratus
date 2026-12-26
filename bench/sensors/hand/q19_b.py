import os
import sys
from datetime import datetime

import duckdb

data = sys.argv[1].replace("\\", "/")
tmp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".slot", "tmp")
os.makedirs(tmp, exist_ok=True)
con = duckdb.connect()
con.execute("SET threads=2")
con.execute("SET memory_limit='2GB'")
con.execute(f"SET temp_directory='{tmp.replace(os.sep, '/')}'")
rows = con.execute(f"""
    SELECT DISTINCT turbine, "Timestamp start", "Timestamp end"
    FROM read_parquet('{data}/status.parquet')
    WHERE Status = 'Stop' AND "Timestamp end" IS NOT NULL
      AND "Timestamp start" < TIMESTAMP '2023-01-01 00:00:00'
      AND "Timestamp end"   > TIMESTAMP '2022-01-01 00:00:00'
""").fetchall()
start = datetime(2022, 1, 1)
end = datetime(2023, 1, 1)
intervals = {}
events = {}
for turbine, s, e in rows:
    s2 = max(s, start)
    e2 = min(e, end)
    intervals.setdefault(turbine, []).append((s2, e2))
    events[turbine] = events.get(turbine, 0) + 1
union_hours = {}
for turbine, ivs in intervals.items():
    ivs.sort()
    total = 0.0
    cur_s, cur_e = ivs[0]
    for s, e in ivs[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
    total += (cur_e - cur_s).total_seconds()
    union_hours[turbine] = total / 3600.0
avail = con.execute(f"""
    SELECT turbine,
           avg("Time-based System Avail."),
           avg("Time-based Contractual Avail."),
           avg("Data Availability")
    FROM read_parquet('{data}/turbine_data.parquet')
    WHERE "# Date and time" >= TIMESTAMP '2022-01-01 00:00:00'
      AND "# Date and time" <  TIMESTAMP '2023-01-01 00:00:00'
    GROUP BY turbine
""").fetchall()
print("turbine|stop_events|stop_hours_union|derived_time_availability|scada_time_system_availability|scada_time_contractual_availability|scada_data_availability")
for turbine, sysa, cona, da in sorted(avail):
    h = union_hours.get(turbine, 0.0)
    print(f"{turbine}|{events.get(turbine, 0)}|{round(h, 2)}|{round(1 - h / 8760.0, 4)}|{round(sysa, 4)}|{round(cona, 4)}|{round(da, 4)}")
