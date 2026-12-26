from second import Data, month_end, mrr_by_org

data = Data()
subs = data.subscriptions()
ends = [month_end(year, month) for year in (2023, 2024, 2025) for month in range(1, 13)]
snapshots = [mrr_by_org(subs, end) for end in ends]
first: dict[int, int] = {}
for index, snapshot in enumerate(snapshots):
    for org in snapshot:
        first.setdefault(org, index)
result = []
for quarter in range(12):  # quarters of 2023 .. 2025, a quarter is three month indexes
    members = [org for org, index in first.items() if index // 3 == quarter]
    for k in (3, 6, 12):
        if not members or quarter * 3 + 2 + k >= len(ends):
            continue
        a = sum(snapshots[first[o]][o] for o in members)
        later = [snapshots[first[o] + k].get(o, 0) for o in members]
        paying = sum(1 for value in later if value)
        name = f"{2023 + quarter // 4}-Q{quarter % 4 + 1}"
        result.append((name, k, len(members), paying, a, sum(later), round(float(sum(later) / a), 4), round(paying / len(members), 4)))
data.compare("q16", result)
