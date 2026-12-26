"""Totals only, from another source: the adopted budget is balanced, so the expense file's adopted column (net of intra-city) is the adopted revenue."""

import sys

from common import rows

adopted: dict[int, int] = {}
taken: dict[int, str] = {}
for r in rows(sys.argv[1], "expense_budget", "publication_date p, fiscal_year - 1 fy, adopted_budget_amount a, intra_city_purchase_code ic",
              "fiscal_year - 1 between 2019 and 2025"):
    day = str(r["p"])
    if taken.setdefault(r["fy"], day) == day and not (r["ic"] or "").strip():
        adopted[r["fy"]] = adopted.get(r["fy"], 0) + r["a"]
actual: dict[int, int] = {}
for r in rows(sys.argv[1], "revenue_actuals", "*", "fiscal_year between 2019 and 2025"):
    if not r["revenue_category"].startswith("TOTAL"):
        actual[r["fiscal_year"]] = actual.get(r["fiscal_year"], 0) + r["revenue_amount"]
for fy in sorted(adopted):
    print(fy, "adopted", round(adopted[fy] / 1e6), "actual", actual[fy], "outturn_pct", round(100 * actual[fy] / (adopted[fy] / 1e6), 1))
