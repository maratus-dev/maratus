"""Average length of service by department, row by row in Python (the median is left to the SQL)."""

import sys
from calendar import monthrange
from collections import defaultdict
from datetime import date

from _rows import rows

data = sys.argv[1]
sums: dict = defaultdict(lambda: [0.0, 0])
heads: dict = defaultdict(int)
for snap in ("202509", "202609"):
    year, month = int(snap[:4]), int(snap[4:])
    end = date(year, month, monthrange(year, month)[1])
    for department, since in rows(data, "employment", "department_code, service_computation_date_leave", f"snapshot_yyyymm = '{snap}'"):
        for key in (department, "TOTAL"):
            if snap == "202609":
                heads[key] += 1
            try:
                years = (end - date.fromisoformat(since)).days / 365.25
            except (TypeError, ValueError):
                continue
            sums[key, snap][0] += years
            sums[key, snap][1] += 1
for key in sorted((k for k, n in heads.items() if n >= 5000), key=lambda k: (k != "TOTAL", -heads[k], k)):
    print(key, heads[key], *(round(sums[key, s][0] / sums[key, s][1], 2) for s in ("202509", "202609")), sep=" | ")
