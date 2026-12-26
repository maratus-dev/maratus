"""q18 again: accumulate school rows by district. Also: District row minus school rows is the same for SWD and for All Students."""

from collections import defaultdict

from _slice import number, rows

school: dict = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
district: dict = {}
gap: dict = defaultdict(lambda: {"SWD": 0, "All Students": 0})
for category, key, group, tested, proficient in rows(
    "math_2013_2023",
    "report_category, geographic_division, student_category, number_tested, num_level_3_and_4",
    "report_category IN ('School', 'District') AND year = 2023 AND grade = 'All Grades' AND student_category IN ('SWD', 'All Students')",
):
    d = key.zfill(2) if category == "District" else key[:2]
    gap[d][group] += tested if category == "District" else -tested
    if group != "SWD":
        continue
    if category == "District":
        district[d] = (tested, number(proficient))
        continue
    acc = school[d]
    acc[0] += 1
    acc[2] += tested
    if number(proficient) is None:
        acc[1] += 1
        acc[3] += tested
    else:
        acc[4] += tested
        acc[5] += number(proficient)
for key in sorted(district):
    schools, hidden_schools, all_n, hidden, shown, p = school[key]
    n, proficient = district[key]
    print(key, schools, hidden_schools, all_n, hidden, round(100 * p / shown, 2), round(100 * p / all_n, 2), round(100 * (p + hidden) / all_n, 2), n,
          round(100 * proficient / n, 2), "| extra pupils SWD", gap[key]["SWD"], "all", gap[key]["All Students"])
