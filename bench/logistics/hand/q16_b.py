from collections import defaultdict

from second import compare, rows

days = defaultdict(list)
for tail, day, origin, dest, dep, dep15, arr15, net, num in rows(
    "Tail_Number, FlightDate, Origin, Dest, CRSDepTime, DepDel15, ArrDel15, Marketing_Airline_Network, Flight_Number_Marketing_Airline", "Quarter = 3 AND Cancelled = 0 AND Tail_Number <> ''"
):
    days[tail, day].append((dep, origin, dest, net, num, dep15, arr15))
acc = defaultdict(lambda: [0, 0, 0, 0, 0])  # departures, late, known delay, late with inbound, of them inbound late
for legs in days.values():
    legs.sort(key=lambda x: x[:5])
    for i, leg in enumerate(legs):
        a = acc[min(i + 1, 7)]
        a[0] += 1
        if leg[5] is not None:
            a[2] += 1
            a[1] += leg[5] == 1
        if i and leg[5] == 1 and legs[i - 1][2] == leg[1] and legs[i - 1][6] is not None:
            a[3] += 1
            a[4] += legs[i - 1][6] == 1
compare("q16", [(k, a[0], round(a[1] / a[2], 4), a[3], round(a[4] / a[3], 4) if a[3] else None) for k, a in sorted(acc.items())])
