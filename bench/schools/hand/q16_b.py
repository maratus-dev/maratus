"""q16 again: pair the two years in dictionaries."""

from collections import defaultdict

from _slice import number, rows

figure: dict = {}
for dbn, year, grade, tested, proficient in rows(
    "math_2013_2023",
    "geographic_division, year, grade, number_tested, num_level_3_and_4",
    "report_category = 'School' AND student_category = 'All Students' AND year IN (2018, 2019) AND grade IN ('3', '4')",
):
    if number(proficient) is not None:
        figure[dbn, year, grade] = (tested, number(proficient))
total: dict = defaultdict(lambda: [0] * 7)
for dbn, year, grade in figure:
    if (year, grade) != (2018, "3") or (dbn, 2019, "4") not in figure:
        continue
    n3, p3 = figure[dbn, 2018, "3"]
    n4, p4 = figure[dbn, 2019, "4"]
    m4, q4 = figure.get((dbn, 2018, "4"), (0, 0))
    for key in (dbn[:2], "CITY"):
        total[key] = [a + b for a, b in zip(total[key], (1, n3, p3, n4, p4, m4, q4), strict=True)]
for key in sorted(total):
    s, n3, p3, n4, p4, m4, q4 = total[key]
    print(key, s, n3, n4, round(100 * p3 / n3, 2), round(100 * p4 / n4, 2), round(100 * p4 / n4 - 100 * p3 / n3, 2), round(100 * p4 / n4 - 100 * q4 / m4, 2))
