from collections import defaultdict

from second import compare, rows

ops = defaultdict(int)
bad = defaultdict(int)
for net, num, o, d, month, canc, delay in rows(
    "Marketing_Airline_Network, Flight_Number_Marketing_Airline, Origin, Dest, Month, Cancelled, ArrDelay", "true"
):
    key = (net, num, o, d, month)
    ops[key] += 1
    bad[key] += canc == 1 or (delay is not None and delay > 30)
chronic = defaultdict(set)
for key, n in ops.items():
    if n >= 10 and 2 * bad[key] > n:
        chronic[key[:4]].add(key[4])
total = defaultdict(int)
flights = defaultdict(int)
long_runs = defaultdict(int)
for (net, *_), months in chronic.items():
    total[net] += len(months)
    flights[net] += 1
    run = 0
    for m in range(1, 14):
        if m in months:
            run += 1
        else:
            long_runs[net] += run > 4
            run = 0
compare("q11", [(n, total[n], flights[n], long_runs[n]) for n in sorted(total, key=lambda n: (-total[n], n))])
