"""q14 again: all three releases stacked, one dictionary entry per school and year (latest release wins)."""

from collections import defaultdict

from _slice import rows

school_year: dict = {}
for table, names in (
    ("demographics_2011_2016", "asian_1, black_1, hispanic_1, white_1"),
    ("demographics_2013_2018", "asian_1, black_1, hispanic_1, white_1"),
    ("demographics_2017_2022", "asian, black, hispanic, white"),
):
    for dbn, year, *counts in rows(table, f"dbn, year, total_enrollment, {names}"):
        school_year[dbn, year] = counts
total: dict = defaultdict(lambda: [0, 0, 0, 0, 0])
for (_, year), counts in school_year.items():
    total[year] = [a + b for a, b in zip(total[year], counts, strict=True)]
for year in sorted(total):
    n, *groups = total[year]
    print(year, sum(1 for k in school_year if k[1] == year), n, *[round(100 * g / n, 2) for g in groups], round(100 * (n - sum(groups)) / n, 2))
