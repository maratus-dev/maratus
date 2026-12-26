import sys

from common import rows

totals: dict[tuple[str, int], list[int]] = {}
for fy in range(2021, 2026):
    for r in rows(sys.argv[1], "expense_budget", "agency_number n, adopted_budget_amount a, current_modified_budget_amount m",
                  f"fiscal_year = {fy + 1} and month(publication_date) = 6 and year(publication_date) = {fy}"):
        t = totals.setdefault((r["n"], fy), [0, 0])
        t[0] += r["a"] or 0
        t[1] += r["m"] or 0
found = []
for agency in {a for a, _ in totals}:
    years = [totals.get((agency, fy)) for fy in range(2021, 2026)]
    if all(y is not None and y[1] > y[0] for y in years):
        adopted = sum(y[0] for y in years if y)
        final = sum(y[1] for y in years if y)
        found.append((final - adopted, agency, round(100 * (final - adopted) / adopted, 1)))
for added, agency, pct in sorted(found, reverse=True):
    print(agency, round(added / 1e6), pct)
print("agencies:", len(found))
