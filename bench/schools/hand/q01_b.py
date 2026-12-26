"""q01 again: school-by-school loop."""

from collections import defaultdict

from _slice import rows

total: dict = defaultdict(lambda: [0, 0])
for date, dbn, present, absent in rows("attendance_2018_2019", "date, school_dbn, present, absent", "date IN (20190124, 20190131)"):
    for borough in (dbn[2], "CITY"):
        total[borough, date][0] += present
        total[borough, date][1] += present + absent
for borough in ("K", "M", "Q", "R", "X", "CITY"):
    now, before = (100 * total[borough, d][0] / total[borough, d][1] for d in (20190131, 20190124))
    print(borough, round(now, 2), round(before, 2), round(now - before, 2))
