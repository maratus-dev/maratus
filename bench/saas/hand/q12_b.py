from second import Data

data = Data()
months: dict[str, list] = {}
for (_, start), charge in data.charges().items():
    amount = charge["amount"]
    if start.year != 2025 or amount <= 0:
        continue
    row = months.setdefault(f"{start:%Y-%m}", [0, 0, {"paid": 0, "refunded": 0, "open": 0, "failed": 0}, 0, 0])
    row[0] += 1
    row[1] += amount
    row[2][charge["outcome"]] += amount
    if charge["paid_rows"] > 1:
        row[3] += 1
        row[4] += amount * (charge["paid_rows"] - 1)
data.compare("q12", [
    (month, n, billed, by["paid"], by["refunded"], by["open"], by["failed"], round(float(by["paid"] / billed), 4), twice, excess)
    for month, (n, billed, by, twice, excess) in sorted(months.items())
])
