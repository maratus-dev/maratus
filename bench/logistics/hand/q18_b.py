from collections import defaultdict
from statistics import median

from second import compare, rows

day = defaultdict(lambda: [0, 0, 0, 0.0])
for date, canc, code, late in rows("FlightDate, Cancelled, CancellationCode, ArrDelayMinutes", "true"):
    d = day[date]
    d[0] += 1
    d[1] += canc == 1
    d[2] += code == "B"
    d[3] += late or 0
typical = median(d[1] / d[0] for d in day.values())
total_cancelled = sum(d[1] for d in day.values())
total_late = sum(d[3] for d in day.values())
out = []
for label, flag in [("disruption", True), ("normal", False)]:
    part = [d for d in day.values() if (d[1] / d[0] > 3 * typical) == flag]
    n, c, w, late = (sum(d[i] for d in part) for i in range(4))
    out.append((label, len(part), n, c, round(c / total_cancelled, 4), round(w / c, 4), round(late / total_late, 4)))
compare("q18", out)
