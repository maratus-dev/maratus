from second import Data, month_end, mrr_by_org

data = Data()
subs = data.subscriptions()
ends = [month_end(year, month) for year in (2023, 2024, 2025) for month in range(1, 13)]
seen: set[int] = set()
previous: dict[int, float] = {}
result = []
for end in ends:
    current = mrr_by_org(subs, end)
    if end.year == 2025:
        new = back = up = down = lost = 0
        for org in set(previous) | set(current):
            before, after = previous.get(org, 0), current.get(org, 0)
            if not before:
                if org in seen:
                    back += after
                else:
                    new += after
            elif not after:
                lost += before
            elif after > before:
                up += after - before
            else:
                down += before - after
        result.append((f"{end:%Y-%m}", sum(previous.values()), new, back, up, down, lost, sum(current.values())))
    seen |= set(current)
    previous = current
data.compare("q06", result)
