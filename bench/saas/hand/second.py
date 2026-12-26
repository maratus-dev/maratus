"""The second way of counting: plain loops over the raw rows, compared with the SQL answer.

Used by the qNN_b.py files: python -X utf8 hand/qNN_b.py DATA_DIR
"""

import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hand

ASOF = date(2025, 12, 31)


class Data:
    def __init__(self) -> None:
        self.dir = sys.argv[1]
        self.con = hand.connect()

    def rows(self, table: str, columns: str) -> list[tuple]:
        path = f"{hand.parquet_dir(self.dir)}/{table}.parquet"
        return self.con.execute(f"SELECT {columns} FROM read_parquet('{path}')").fetchall()

    def subscriptions(self) -> list[dict]:
        plans = {p: (tier, base, seat) for p, tier, base, seat in self.rows("plans", "plan_id, tier, monthly_price, seat_price")}
        out = []
        for sid, org, plan, start, end, seats, reason in self.rows(
            "subscriptions", "subscription_id, organization_id, plan_id, started_on, ended_on, seats, cancel_reason"
        ):
            tier, base, seat = plans[plan]
            out.append({"id": sid, "org": org, "tier": tier, "start": start, "end": end, "seats": seats, "reason": reason, "mrr": base + seat * seats})
        return out

    def charges(self) -> dict[tuple, dict]:
        rows = defaultdict(list)
        for sid, start, amount, status, paid in self.rows("invoices", "subscription_id, period_start, amount, status, paid_on"):
            rows[sid, start].append((amount, status, paid))
        out = {}
        for key, group in rows.items():
            statuses = [status for _, status, _ in group]
            outcome = next(s for s in ("paid", "refunded", "open", "failed") if s in statuses)
            paid = [day for _, _, day in group if day]
            out[key] = {
                "amount": max(a for a, _, _ in group),
                "outcome": outcome,
                "had_failure": "failed" in statuses,
                "paid_rows": statuses.count("paid"),
                "first_paid": min(paid) if paid else None,
            }
        return out

    def compare(self, name: str, mine: list[tuple]) -> None:
        _, theirs = hand.run(self.con, self.dir, name)

        def plain(row: tuple) -> tuple:
            return tuple(v if v is None or isinstance(v, str) else round(float(v), 3) for v in row)

        a, b = [plain(r) for r in mine], [plain(r) for r in theirs]
        if len(a) != len(b):
            sys.exit(f"{name}: DIFFERENT row counts, loops {len(a)}, SQL {len(b)}")
        for left, right in zip(a, b):
            # a share rounded to 4 places may differ by one unit (halves round differently)
            if any(x != y and not (isinstance(x, float) and isinstance(y, float) and abs(x - y) < 0.0011) for x, y in zip(left, right)):
                sys.exit(f"{name}: DIFFERENT\n loops {left}\n SQL   {right}")
        print(f"{name}: both ways equal, {len(a)} rows")


def month_end(year: int, month: int) -> date:
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def live(sub: dict, day: date) -> bool:
    return sub["start"] <= day and (sub["end"] is None or sub["end"] > day)


def mrr_by_org(subs: list[dict], day: date) -> dict[int, float]:
    out: dict[int, float] = defaultdict(int)
    for sub in subs:
        if sub["mrr"] > 0 and live(sub, day):
            out[sub["org"]] += sub["mrr"]
    return dict(out)
