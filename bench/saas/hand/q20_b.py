from datetime import date, timedelta
from statistics import median

from second import ASOF, Data

data = Data()
subs = {s["id"]: s for s in data.subscriptions()}
charges = data.charges()
result = []
for group in sorted({s["tier"] for s in subs.values() if s["mrr"] > 0}) + ["all"]:
    failed = [
        (start, c) for (sid, start), c in charges.items()
        if c["had_failure"] and c["amount"] > 0 and date(2025, 1, 1) <= start <= ASOF and group in (subs[sid]["tier"], "all")
    ]
    recovered = [c for _, c in failed if c["outcome"] in ("paid", "refunded")]
    days = [(c["first_paid"] - start).days for start, c in failed if c["outcome"] == "paid"]
    lost = [
        s for s in subs.values()
        if s["reason"] == "non_payment" and s["mrr"] > 0 and s["end"] and s["start"] <= s["end"]
        and date(2025, 1, 1) <= s["end"] <= ASOF and group in (s["tier"], "all")
    ]
    unpaid = sum(
        any(sid == s["id"] and c["outcome"] in ("failed", "open") and start >= s["end"] - timedelta(days=60) for (sid, start), c in charges.items())
        for s in lost
    )
    result.append((group, len(failed), len(recovered), round(len(recovered) / len(failed), 4), median(days),
                   sum(c["amount"] for _, c in failed if c["outcome"] in ("failed", "open")), len(lost), unpaid))
data.compare("q20", result)
