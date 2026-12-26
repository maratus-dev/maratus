"""Organisation changes by comparing two dictionaries of codes built in Python."""

import sys
from collections import Counter

from _rows import rows

data = sys.argv[1]
units = {}
for snap in ("202409", "202609"):
    counts: Counter = Counter()
    names: dict = {}
    for code, name in rows(data, "employment", "agency_subelement_code, agency_subelement", f"snapshot_yyyymm = '{snap}'"):
        counts[code] += 1
        names[code] = max(name, names.get(code, name))
    units[snap] = (counts, names)
(old_n, old_name), (new_n, new_name) = units["202409"], units["202609"]
out = []
for code in set(old_n) | set(new_n):
    status = "gone" if code not in new_n else "new" if code not in old_n else "renamed"
    if old_name.get(code) != new_name.get(code):
        out.append((status, -max(old_n[code], new_n[code]), code, old_n[code], new_n[code]))
for status, _, code, before, after in sorted(out):
    print(status, code, before, after, sep=" | ")
