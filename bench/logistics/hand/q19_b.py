from collections import defaultdict

from second import compare, rows

block = defaultdict(lambda: [0.0, 0])
for carrier, tail, day, elapsed in rows(
    "Operating_Airline, Tail_Number, FlightDate, ActualElapsedTime", "Month = 7 AND Cancelled = 0 AND Diverted = 0 AND Tail_Number <> ''"
):
    b = block[carrier, tail, day]
    b[0] += elapsed or 0
    b[1] += 1
acc = defaultdict(lambda: [set(), 0, 0.0, 0])
for (carrier, tail, _), (mins, legs) in block.items():
    a = acc[carrier]
    a[0].add(tail)
    a[1] += 1
    a[2] += mins
    a[3] += legs
out = [(c, len(a[0]), a[1], round(a[2] / 60 / a[1], 2), round(a[3] / a[1], 2)) for c, a in acc.items()]
out.sort(key=lambda r: (-r[3], r[0]))
compare("q19", out)
