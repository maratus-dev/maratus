from second import compare, rows

first = {}
for tail, origin, origin_id, dep, delay in rows(
    "Tail_Number, Origin, OriginAirportID, CRSDepTime, DepDelay",
    "FlightDate = DATE '2024-07-16' AND Cancelled = 0 AND Tail_Number <> ''",
):
    if dep >= "0400" and (tail not in first or (dep, origin_id) < first[tail][:2]):
        first[tail] = (dep, origin_id, origin, delay)
out = []
for hub in ["ATL", "CLT", "DEN", "DFW", "ORD"]:
    delays = [f[3] for f in first.values() if f[2] == hub]
    known = [d for d in delays if d is not None]
    on = sum(d <= 0 for d in known)
    out.append((hub, len(delays), on, round(on / len(known), 4), round(sum(max(d, 0) for d in known) / len(known), 1)))
compare("q05", out)
