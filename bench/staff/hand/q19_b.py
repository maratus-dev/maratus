"""First-year leaving rate, row by row in Python: under one year when the service date is less than 365.25 days back."""

import sys
from calendar import monthrange
from collections import Counter
from datetime import date

from _rows import rows


def month_end(value: str) -> date:
    year, month = int(value[:4]), int(value[4:])
    return date(year, month, monthrange(year, month)[1])


def bucket(since: str | None, end: date) -> str | None:
    try:
        days = (end - date.fromisoformat(since or "")).days
    except ValueError:
        return None
    return "under 1 year" if days <= 365 else "1 year or more"


data = sys.argv[1]
people: Counter = Counter()
years = {2025: ("202409", "202412", "202503", "202506", "202509"), 2026: ("202509", "202512", "202603", "202606", "202609")}
for fy, snaps in years.items():
    for snap in snaps:
        end = month_end(snap)
        for (since,) in rows(data, "employment", "service_computation_date_leave", f"snapshot_yyyymm = '{snap}'"):
            people[fy, bucket(since, end)] += 1
left: Counter = Counter()
for since, month, code in rows(data, "separations", "service_computation_date_leave, personnel_action_effective_date_yyyymm, separation_category_code"):
    if "202410" <= month <= "202609" and code not in ("SA", "SB"):
        left[2025 if month <= "202509" else 2026, bucket(since, month_end(month))] += 1
for fy in years:
    for service in ("under 1 year", "1 year or more"):
        average = people[fy, service] / 5
        print(fy, service, round(average, 1), left[fy, service], round(100 * left[fy, service] / average, 1), sep=" | ")
