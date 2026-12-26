"""The actual of a month is taken from the LAST statement of its year (the SQL takes the first one that closes it)."""

import sys
from statistics import median

from common import MONTHS, rows

data = sys.argv[1]
statement_month = {(r["pub_dt"], r["fisc_yr"], MONTHS.index(r["mnth"])) for r in rows(data, "fps_revenue", "pub_dt, fisc_yr, mnth")}
balances: dict[tuple[int, object, int], dict[int, int]] = {}
for r in rows(data, "fps_cash_flow", "pub_dt, fisc_yr, mon, amt", "dscrpt = 'Ending Balance' and mon <> 'Adjustments'"):
    year, suffix = int(r["fisc_yr"][:4]), r["fisc_yr"][5:]
    if not 2022 <= year <= 2026:
        continue
    for pub, fisc, through in statement_month:
        if pub == r["pub_dt"] and fisc == year and (not suffix or MONTHS[through].upper().startswith(suffix)):
            balances.setdefault((year, pub, through), {})[MONTHS.index(r["mon"])] = r["amt"]
errors: dict[int, list[int]] = {}
for year in range(2022, 2027):
    last = balances[max((k for k in balances if k[0] == year), key=lambda k: (k[1], k[2]))]
    for (y, _, through), values in balances.items():
        if y == year:
            for month, value in values.items():
                if through < month <= MONTHS.index("May"):  # June is never closed by a revenue statement
                    errors.setdefault(month - through, []).append(value - last[month])
for ahead, e in sorted(errors.items()):
    print(ahead, len(e), round(sum(abs(x) for x in e) / len(e)), round(sum(e) / len(e)), round(median(e)),
          sum(x < 0 for x in e), sum(x > 0 for x in e))
