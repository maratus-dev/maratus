import sys

from common import rows

codes: dict[tuple[str, str, str], list[int]] = {}
for r in rows(sys.argv[1], "expense_budget",
              "agency_number a, unit_appropriation_number u, budget_code_number b, adopted_budget_amount o, financial_plan_amount n",
              "publication_date = '2026-06-30'"):
    c = codes.setdefault((r["a"], r["u"], r["b"]), [0, 0])
    c[0] += r["o"] or 0
    c[1] += r["n"] or 0
steps: dict[str, list[int]] = {}
for old, new in codes.values():
    if old == 0 and new == 0:
        kind = "6 zero in both"
    elif old == 0:
        kind = "1 new"
    elif new == 0:
        kind = "2 ended"
    elif new != old:
        kind = "3 increased" if new > old else "4 decreased"
    else:
        kind = "5 unchanged"
    s = steps.setdefault(kind, [0, 0, 0])
    s[0] += 1
    s[1] += old
    s[2] += new
for kind, (n, old, new) in sorted(steps.items()):
    print(kind, n, round(old / 1e6, 1), round(new / 1e6, 1), round((new - old) / 1e6, 1))
print("change total", round(sum(n - o for _, o, n in steps.values()) / 1e6, 1))
