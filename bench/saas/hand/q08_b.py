from second import ASOF, Data, live, month_end, mrr_by_org

data = Data()
subs = data.subscriptions()
then, now = month_end(2024, 12), mrr_by_org(subs, ASOF)
start = mrr_by_org(subs, then)
tier = {s["org"]: s["tier"] for s in subs if s["mrr"] > 0 and live(s, then)}
result = []
for group in sorted(set(tier.values())) + ["all"]:
    orgs = [o for o in start if group in (tier[o], "all")]
    a = sum(start[o] for o in orgs)
    b = sum(now.get(o, 0) for o in orgs)
    kept = sum(min(start[o], now.get(o, 0)) for o in orgs)
    result.append((group, len(orgs), sum(1 for o in orgs if o in now), a, b, round(b / a, 4), round(kept / a, 4)))
data.compare("q08", result)
