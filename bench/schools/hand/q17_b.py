"""q17 again: sort the candidates for every school in Python."""

from _slice import eni, number, rows

grades: dict = {}
overall: dict = {}
for dbn, grade, tested, proficient in rows(
    "math_2013_2023",
    "geographic_division, grade, number_tested, num_level_3_and_4",
    "report_category = 'School' AND student_category = 'All Students' AND year = 2019",
):
    grades.setdefault(dbn, set()).add(grade)
    if grade == "All Grades" and number(proficient) is not None and tested >= 50:
        overall[dbn] = (tested, number(proficient))
need = {dbn: eni(v) for dbn, v in rows("demographics_2017_2022", "dbn, economic_need_index", "year = '2018-19'")}


def kind(dbn: str) -> str:
    return "K-8" if {"3", "6"} <= grades[dbn] else "elementary" if "3" in grades[dbn] else "middle"


schools = [d for d in overall if d in need]
result = []
for d in schools:
    near = sorted((round(abs(need[d] - need[o]), 3), o) for o in schools if o != d and kind(o) == kind(d))
    near = [x for x in near if x[0] <= near[:40][-1][0]]
    peers = sum(overall[o][1] for _, o in near) / sum(overall[o][0] for _, o in near)
    n, p = overall[d]
    result.append((p / n - peers, d, kind(d), need[d], n, round(100 * p / n, 1), round(100 * peers, 1)))
for diff, d, k, e, n, pct, peers_pct in sorted(result, key=lambda r: (-r[0], r[1]))[:15]:
    print(d, k, e, n, pct, peers_pct, round(100 * diff, 1))
