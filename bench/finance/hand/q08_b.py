import sys

from common import MONTHS, rows

month: dict[str, int] = {}
ytd: dict[str, int] = {}
for r in rows(sys.argv[1], "fps_revenue", "*", "fisc_yr = 2026"):
    if r["dscrpt"] != "Intra-City Revenue":
        target = month if r["curr_ytd"] == "Current" else ytd
        target[r["mnth"]] = target.get(r["mnth"], 0) + r["act"]
running = 0
for name in MONTHS:
    if name in month:
        running += month[name]
        print(name, month[name], "running sum", running, "reported", ytd[name], "gap", ytd[name] - running)
