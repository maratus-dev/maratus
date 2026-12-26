"""Rate and mix effects of General Schedule pay, row by row in Python."""

import sys
from collections import defaultdict

from _rows import rows

data = sys.argv[1]
cells: dict = defaultdict(lambda: [0, 0.0])
where = "pay_plan_code = 'GS' AND work_schedule_code = 'F' AND snapshot_yyyymm IN ('202509', '202609')"
for snap, grade, pay in rows(data, "employment", "snapshot_yyyymm, grade, annualized_adjusted_basic_pay", where):
    if grade is None or not grade.isdigit():
        continue
    try:
        value = float(pay)
    except (TypeError, ValueError):
        continue
    if value > 0:
        cell = cells[snap, int(grade)]
        cell[0] += 1
        cell[1] += value
grades = sorted({g for _, g in cells})
n0, n1 = (sum(cells[s, g][0] for g in grades) for s in ("202509", "202609"))
a0, a1 = (sum(cells[s, g][1] for g in grades) / n for s, n in (("202509", n0), ("202609", n1)))
rate = mix = 0.0
lines = []
for g in grades:
    (c0, t0), (c1, t1) = cells["202509", g], cells["202609", g]
    p0, p1 = t0 / c0, t1 / c1
    s0, s1 = c0 / n0, c1 / n1
    r, m = (p1 - p0) * (s0 + s1) / 2, (s1 - s0) * ((p0 + p1) / 2 - (a0 + a1) / 2)      # Kitagawa: each at the mean of the other
    rate, mix = rate + r, mix + m
    lines.append((f"{g:02d}", c0, c1, round(p0, 2), round(p1, 2), round(p1 - p0, 2), round(r, 2), round(m, 2)))
print("ALL", n0, n1, round(a0, 2), round(a1, 2), round(a1 - a0, 2), round(rate, 2), round(mix, 2), sep=" | ")
for line in lines:
    print(*line, sep=" | ")
