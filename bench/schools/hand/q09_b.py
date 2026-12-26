"""q09 again: a dictionary per school, days counted as distinct dates."""

from collections import defaultdict

from _slice import rows

school: dict = defaultdict(lambda: [set(), 0, 0])
for dbn, date, present, enrolled in rows("attendance_2018_2019", "school_dbn, date, present, enrolled"):
    school[dbn][0].add(date)
    school[dbn][1] += present
    school[dbn][2] += enrolled
total: dict = defaultdict(lambda: [0, 0.0, 0.0])
for dbn, (days, present, enrolled) in school.items():
    if len(days) >= 90:
        for key in (dbn[:2], "CITY"):
            total[key][0] += 1
            total[key][1] += enrolled / len(days)
            total[key][2] += present / len(days)
for key in sorted(total):
    n, adm, ada = total[key]
    print(key, n, round(adm), round(ada), round(100 * ada / adm, 2))
