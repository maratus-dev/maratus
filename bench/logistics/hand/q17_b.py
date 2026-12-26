from collections import defaultdict

from second import compare, minutes, rows, sched_arrival

inbound = defaultdict(list)
outbound = defaultdict(list)
for day, o, d, canc, div, dd, ad, dep, arr, el in rows(
    "DayofMonth, Origin, Dest, Cancelled, Diverted, DepDelay, ArrDelay, CRSDepTime, CRSArrTime, CRSElapsedTime",
    "Month = 7 AND Marketing_Airline_Network = 'DL' AND (Origin = 'ATL' OR Dest = 'ATL')",
):
    if d == "ATL":
        sta = sched_arrival(dep, arr, el)
        if sta < 1440:
            inbound[day].append((sta, o, canc == 1 or div == 1, ad))
    else:
        outbound[day].append((minutes(dep), d, canc == 1, dd))
acc = defaultdict(lambda: [0, 0, 0])
for day, ins in inbound.items():
    period = "outage 19-24 Jul" if 19 <= day <= 24 else "rest of July"
    for sta, source, lost_in, ad in ins:
        for std, to, lost_out, dd in outbound[day]:
            if to != source and 40 <= std - sta <= 180:
                a = acc[period]
                a[0] += 1
                if lost_in or lost_out:
                    a[1] += 1
                elif dd is not None and ad is not None and std + dd - (sta + ad) < 30:
                    a[2] += 1
compare("q17", [(p, a[0], a[1], a[2], round((a[1] + a[2]) / a[0], 4)) for p, a in sorted(acc.items())])
