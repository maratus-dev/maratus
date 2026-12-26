import itertools
from collections import defaultdict
from statistics import median

from second import compare, minutes, rows

days = defaultdict(list)
for carrier, tail, day, origin, dest, dep, arr, dd, ad, div, net, num in rows(
    "Operating_Airline, Tail_Number, FlightDate, Origin, Dest, CRSDepTime, CRSArrTime, DepDelay, ArrDelay, Diverted, Marketing_Airline_Network, Flight_Number_Marketing_Airline",
    "Month = 7 AND Cancelled = 0 AND Tail_Number <> ''",
):
    days[tail, day].append((dep, origin, dest, net, num, arr, dd, ad, div, carrier))
turns = defaultdict(list)
for legs in days.values():
    legs.sort(key=lambda x: x[:5])
    for a, b in itertools.pairwise(legs):
        sched = minutes(b[0]) - minutes(a[5])
        if a[2] != b[1] or a[8] != 0 or a[7] is None or b[6] is None or not 0 <= sched <= 360:
            continue
        actual = sched + b[6] - a[7]
        turns[b[9]].append((sched, actual, b[6] > 0 and actual > sched))
out = [
    (c, len(t), float(median(x[0] for x in t)), float(median(x[1] for x in t)), round(sum(x[2] for x in t) / len(t), 4))
    for c, t in sorted(turns.items(), key=lambda kv: (-len(kv[1]), kv[0]))
]
compare("q15", out)
