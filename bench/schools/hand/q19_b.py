"""q19 again: two dictionaries and set operations."""

import re
from collections import defaultdict

from _slice import rows


def year(table: str, y: str) -> dict:
    return {d: (re.sub("[^a-z0-9]", "", name.lower()), n) for d, name, n in rows(table, "dbn, school_name, total_enrollment", f"year = '{y}'")}


a = {**year("demographics_2011_2016", "2013-14"), **year("demographics_2013_2018", "2013-14")}
b = year("demographics_2017_2022", "2021-22")
total: dict = defaultdict(lambda: [0, 0, 0])
for dbn in a.keys() | b.keys():
    sector = "charter" if dbn.startswith("84") else "district"
    status = "gone" if dbn not in b else "new" if dbn not in a else "kept, renamed" if a[dbn][0] != b[dbn][0] else "kept, same name"
    acc = total[sector, status]
    acc[0] += 1
    acc[1] += a[dbn][1] if dbn in a else 0
    acc[2] += b[dbn][1] if dbn in b else 0
for key in sorted(total):
    print(*key, *total[key])
