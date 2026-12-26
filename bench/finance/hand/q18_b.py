"""Year end = actual to date from the revenue statement (not the forecast table) + the forecast's later months and Post June."""

import sys

from common import MONTHS, rows

statements = rows(sys.argv[1], "fps_revenue", "pub_dt, mnth, dscrpt, act", "fisc_yr = 2026 and curr_ytd = 'Year-to-Date'")
forecast = rows(sys.argv[1], "fps_forecast", "pub_dt, fisc_yr, mon, amt", "fisc_yr like '2026%' and rev_exp = 'Revenues'")
for through, name in enumerate(MONTHS[:11]):
    mine = [r for r in statements if r["mnth"] == name]
    to_date = sum(r["act"] for r in mine if r["dscrpt"] != "Intra-City Revenue")
    rest = 0
    for r in forecast:
        suffix = r["fisc_yr"][5:]
        same_statement = r["pub_dt"] == mine[0]["pub_dt"] and (not suffix or MONTHS[through].upper().startswith(suffix))
        if same_statement and (r["mon"] == "Post June" or MONTHS.index(r["mon"]) > through):
            rest += r["amt"]
    print(name, "to date", to_date, "to come", rest, "year end", to_date + rest)
