"""The fiscal 2025 bridge by department, counted row by row in Python."""

import sys
from collections import Counter, defaultdict

from _rows import rows

KIND = {"AA": "transfers_in", "AB": "transfers_in", "AC": "new_hires", "AD": "new_hires", "AE": "new_hires",
        "SA": "transfers_out", "SB": "transfers_out", "SC": "quits", "SD": "retirements", "SE": "retirements", "SG": "retirements",
        "SH": "other", "SJ": "other", "SL": "other"}
data = sys.argv[1]
bridge: dict = defaultdict(Counter)
for snap, name in (("202409", "start"), ("202509", "end")):
    for (department,) in rows(data, "employment", "department_code", f"snapshot_yyyymm = '{snap}'"):
        bridge[department][name] += 1
for table, column in (("accessions", "accession_category_code"), ("separations", "separation_category_code")):
    for department, month, code in rows(data, table, f"department_code, personnel_action_effective_date_yyyymm, {column}"):
        if "202410" <= month <= "202509":
            bridge[department][KIND[code]] += 1
total: Counter = Counter()
for counts in bridge.values():
    total.update(counts)
bridge["TOTAL"] = total
for key in sorted((k for k, c in bridge.items() if c["start"] >= 5000), key=lambda k: (k != "TOTAL", -bridge[k]["start"], k)):
    c = bridge[key]
    implied = c["start"] + c["new_hires"] + c["transfers_in"] - c["quits"] - c["retirements"] - c["other"] - c["transfers_out"]
    print(key, c["start"], c["new_hires"], c["transfers_in"], c["quits"], c["retirements"], c["other"], c["transfers_out"], c["end"], c["end"] - implied, sep=" | ")
