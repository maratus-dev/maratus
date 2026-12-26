"""Headcount change against flows, quarter by quarter, counted row by row in Python."""

import itertools
import sys
from collections import Counter

from _rows import rows

data = sys.argv[1]
ends = [f"{year}{month:02d}" for year in (2023, 2024, 2025, 2026) for month in (3, 6, 9, 12)]
ends = [end for end in ends if "202312" <= end <= "202609"]
headcount = {end: sum(1 for _ in rows(data, "employment", "1", f"snapshot_yyyymm = '{end}'")) for end in ends}
flows: dict[str, Counter] = {}
for table in ("accessions", "separations"):
    flows[table] = Counter()
    for (month,) in rows(data, table, "personnel_action_effective_date_yyyymm"):
        for before, end in itertools.pairwise(ends):
            if before < month <= end:
                flows[table][end] += 1
for before, end in itertools.pairwise(ends):
    actual = headcount[end] - headcount[before]
    implied = flows["accessions"][end] - flows["separations"][end]
    print(end, headcount[before], flows["accessions"][end], flows["separations"][end], headcount[end], actual, implied, actual - implied, sep=" | ")
