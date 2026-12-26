"""q20 again: quartiles cut by hand."""

from bisect import bisect_left

from _slice import eni, number, rows

figure = {
    (d, y): (n, number(p))
    for d, y, n, p in rows(
        "math_2013_2023",
        "geographic_division, year, number_tested, num_level_3_and_4",
        "report_category = 'School' AND student_category = 'All Students' AND grade = 'All Grades' AND year IN (2019, 2022)",
    )
    if number(p) is not None
}
need = {d: eni(v) for d, v in rows("demographics_2017_2022", "dbn, economic_need_index", "year = '2018-19'")}
schools = sorted((need[d], d) for d, y in figure if y == 2019 and (d, 2022) in figure and d in need)
values = [n for n, _ in schools]


def quarter(value):
    """1 and one more for each quarter of the way (n - 1) that has fewer schools than are below this value: equal values together."""
    return 1 + sum(4 * bisect_left(values, value) > k * (len(values) - 1) for k in (1, 2, 3))


parts = [(str(q), [s for s in schools if quarter(s[0]) == q]) for q in (1, 2, 3, 4)]
for name, part in [*parts, ("all", schools)]:
    n19, p19, n22, p22 = (sum(figure[d, y][i] for _, d in part) for y, i in ((2019, 0), (2019, 1), (2022, 0), (2022, 1)))
    print(name, len(part), part[0][0], part[-1][0], n19, n22, round(100 * p19 / n19, 2), round(100 * p22 / n22, 2), round(100 * p22 / n22 - 100 * p19 / n19, 2))
