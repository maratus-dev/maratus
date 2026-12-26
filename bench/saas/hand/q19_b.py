from collections import defaultdict
from datetime import date

from second import ASOF, Data, live

data = Data()
events: dict[int, list] = defaultdict(list)
for org, at in data.rows("usage_events", "organization_id, occurred_at"):
    events[org].append(at.date())
groups: dict[str, list] = {"cancelled": [], "live": []}
for s in data.subscriptions():
    if s["mrr"] <= 0:
        continue
    end = s["end"]
    if end and date(2025, 1, 1) <= end <= date(2025, 12, 29) and (end - s["start"]).days >= 60:
        groups["cancelled"].append((s["org"], end))
    if live(s, ASOF) and (date(2026, 1, 1) - s["start"]).days >= 60:
        groups["live"].append((s["org"], date(2026, 1, 1)))
result = []
for name, members in groups.items():
    pairs = []
    for org, day0 in members:
        ago = [(day0 - day).days for day in events[org]]
        pairs.append((sum(30 < a <= 60 for a in ago), sum(0 < a <= 30 for a in ago)))
    n = len(pairs)
    used = [(a, b) for a, b in pairs if a]
    total_a, total_b = sum(a for a, _ in pairs), sum(b for _, b in pairs)
    result.append((name, n, round(total_a / n, 3), round(total_b / n, 3), round(total_b / total_a, 4), len(used),
                   round(sum(b <= a / 2 for a, b in used) / len(used), 4), round(sum(not b for _, b in pairs) / n, 4)))
data.compare("q19", result)
