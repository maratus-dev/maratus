"""Trailing twelve months separation rate, with explicit windows in Python."""

import sys

from _rows import rows

data = sys.argv[1]
ends = ["202312", "202403", "202406", "202409", "202412", "202503", "202506", "202509", "202512", "202603", "202606", "202609"]
headcount = [sum(1 for _ in rows(data, "employment", "1", f"snapshot_yyyymm = '{end}'")) for end in ends]
months = [m for m, c in rows(data, "separations", "personnel_action_effective_date_yyyymm, separation_category_code") if c not in ("SA", "SB")]
for i in range(4, len(ends)):
    quarter = sum(ends[i - 1] < m <= ends[i] for m in months)
    year = sum(ends[i - 4] < m <= ends[i] for m in months)
    average = sum(headcount[i - 4 : i + 1]) / 5
    two = (headcount[i - 1] + headcount[i]) / 2
    print(ends[i], quarter, year, round(average, 1), round(100 * year / average, 2), round(400 * quarter / two, 2), sep=" | ")
