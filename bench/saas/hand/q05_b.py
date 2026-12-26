from second import ASOF, Data, live

data = Data()
members: dict[int, int] = {}
for org, joined, left in data.rows("users", "organization_id, joined_on, deactivated_on"):
    if joined <= ASOF and (left is None or left >= ASOF):
        members[org] = members.get(org, 0) + 1
over = [
    (s["org"], s["tier"], s["seats"], members[s["org"]], members[s["org"]] - s["seats"], s["mrr"])
    for s in data.subscriptions()
    if live(s, ASOF) and s["mrr"] > 0 and members.get(s["org"], 0) > s["seats"]
]
extra = sum(row[4] for row in over)
data.compare("q05", [row + (len(over), extra) for row in sorted(over, key=lambda r: (-r[4], r[0]))[:20]])
