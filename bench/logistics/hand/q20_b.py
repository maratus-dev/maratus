from collections import defaultdict
from datetime import date
from statistics import median

from second import compare, rows

count = defaultdict(lambda: [0, 0])
for net, day, canc in rows("Marketing_Airline_Network, FlightDate, Cancelled", "Month = 7"):
    c = count[net, day.day]
    c[0] += 1
    c[1] += canc == 1
out = []
for net in sorted({n for n, _ in count}):
    days = {d: c for (n, d), c in count.items() if n == net}
    threshold = max(2 * median(c[1] / c[0] for d, c in days.items() if d < 19), 0.02)
    normal = min(d for d, c in days.items() if d >= 19 and c[1] / c[0] <= threshold)
    until = [days[d][1] for d in range(19, normal)]
    worst = max(days[d][1] / days[d][0] for d in range(19, 26))
    first = date(2024, 7, normal)
    out.append((net, sum(until) if until else None, round(worst, 4), round(threshold, 4), first, normal - 19))
out.sort(key=lambda r: (r[1] is None, -(r[1] or 0), r[0]))
compare("q20", out)
