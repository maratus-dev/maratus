"""Attrition of fiscal 2025 by department, counted row by row in Python."""

import sys
from collections import Counter

from _rows import rows

data = sys.argv[1]
people: Counter = Counter()
for snap in ("202409", "202412", "202503", "202506", "202509"):
    for (department,) in rows(data, "employment", "department_code", f"snapshot_yyyymm = '{snap}'"):
        people[department] += 1
left: Counter = Counter()
moved: Counter = Counter()
for department, month, code in rows(data, "separations", "department_code, personnel_action_effective_date_yyyymm, separation_category_code"):
    if "202410" <= month <= "202509":
        left[department] += 1
        moved[department] += code in ("SA", "SB")
out = []
for department, total in people.items():
    average = total / 5
    if average >= 1000:
        out.append((-round(100 * left[department] / average, 1), department, round(average, 1), left[department], moved[department],
                    round(100 * (left[department] - moved[department]) / average, 1)))
for rate, department, average, separations, transfers, without in sorted(out):
    print(department, average, separations, transfers, -rate, without, sep=" | ")
