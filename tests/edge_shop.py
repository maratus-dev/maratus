"""A second, small shop for the drawn tests, its rows made to lie ON the edges the engine compares with (docs/design/spoiled-sql.md).

The dirty shop of test_differential.py has thousands of rows at hashed times and amounts in cents: few of them stand exactly on an edge, and one that does
moves a sum of hundreds of rows, a median not at all. tests/spoil.py lists the places of the engine's SQL where a wrong comparison left every answer on it
as it was. Here are 60 customers whose dates, times and amounts are taken from the edges themselves, so that one row on the wrong side shows:

- dates: the first and the last day of a month, a quarter, a fiscal and a retail period, the days CUTS name and their neighbours; for a customer, the days
  0, 1, 3, 6, 7, 13, 14, 29 and 30 of life and the day before it (`<` for `<=` at the end of a life window);
- times: midnight, the last second of a day, 07:00 (tickets are read at it); the next event of a visit 0 or 10 minutes, exactly 1, 2, 6 or 24 hours later
  (the limits of the funnels and the pause of a session), so a step exactly at the end of a funnel's window;
- amounts: the edges of the model's bins (20, 40, 50, 100, 120.5, 200, 300), the thresholds of its conditions, 0, a negative one, none. All are whole
  halves, whose sums are exact: `=` with an edge is a matter of meaning here, not of a float's last bit;
- balances at 250, the threshold of `wallet_then`, and a half below; a tip at 2.5; rates and prices that change on the very day of an order;
- subscriptions and tickets that end the day (the moment) they start, at midnight, on the first of a month, where the next one starts, and never;
- keys: rows of a customer, a campaign, a currency the tables do not know; rows without a key on both sides of a join (a guest's order and a subscription of
  nobody, an order without a currency and a rate of none), which must not meet.

The rows are drawn with a fixed seed: the same shop everywhere."""
from __future__ import annotations

import datetime as dt
import random
from collections.abc import Iterable
from typing import Any

START = dt.date(2026, 1, 1)
CUSTOMERS = 60
# month and quarter ends, Mondays and Sundays, the fiscal year (1 February), retail weeks and months (Sundays), CUTS and PAYBACK_DAYS of the drawn tests
EDGE_DAYS = [dt.date.fromisoformat(x) for x in (
    "2026-01-01", "2026-01-05", "2026-01-20", "2026-01-31", "2026-02-01", "2026-02-02", "2026-02-14", "2026-02-15", "2026-02-28", "2026-03-01", "2026-03-02",
    "2026-03-08", "2026-03-31", "2026-04-01", "2026-04-05", "2026-04-30", "2026-05-01", "2026-05-02")]
SHOPS = {"edges": (14, 60), "few": (101, 12), "some": (102, 40)}        # name: (seed, customers); in a shop of a dozen one row is a group, a median, a rank
LIFE_DAYS = [-7, -1, 0, 0, 0, 1, 2, 3, 4, 6, 7, 13, 14, 28, 29, 30]
AMOUNTS = [0, -5, 0.5, 20, 40, 40, 50, 99.5, 100, 100, 120.5, 150, 200, 250, 300, 300.5, 500, None]
TIMES = ["00:00:00", "00:00:00", "23:59:59", "07:00:00", "12:00:00", "20:00:00", "09:00:00"]
STEPS = [dt.timedelta(0), dt.timedelta(minutes=10), dt.timedelta(hours=1), dt.timedelta(hours=2), dt.timedelta(hours=6), dt.timedelta(days=1), dt.timedelta(minutes=30)]


def _sql(v: Any) -> str:
    match v:
        case None:
            return "NULL"
        case str():
            return "'" + v.replace("'", "''") + "'"
        case dt.datetime():
            return f"TIMESTAMP '{v}'"
        case dt.date():
            return f"DATE '{v}'"
        case _:
            return str(v)


def _insert(table: str, rows: Iterable[tuple[Any, ...]]) -> str:
    return f"DELETE FROM {table};\nINSERT INTO {table} VALUES " + ",\n".join(f"({', '.join(map(_sql, r))})" for r in rows) + ";\n"


class _Shop:
    """The rows of the edge shop's tables, one method a table."""

    def __init__(self, seed: int, customers: int = CUSTOMERS) -> None:
        self.r, self.size = random.Random(seed), customers
        self.first: dict[int, dt.date | None] = {c: self.day() for c in range(1, customers + 1)}
        self.first[7] = None                    # signed up, never bought: one anchor only

    def day(self) -> dt.date:
        """A day of the first five months, half of the time one of the edges."""
        return self.r.choice(EDGE_DAYS) if self.r.random() < 0.5 else START + dt.timedelta(days=self.r.randrange(135))

    def of_life(self, c: int | None) -> dt.date:
        """A day of the customer's life, most often a first or a last day of a window."""
        first = self.first.get(c) if c is not None else None
        return first + dt.timedelta(days=self.r.choice(LIFE_DAYS)) if first and self.r.random() < 0.7 else self.day()

    def moment(self, day: dt.date) -> dt.datetime:
        return dt.datetime.combine(day, dt.time.fromisoformat(self.r.choice(TIMES)))

    def customer(self) -> int | None:
        """A customer, one in thirty nobody, one in thirty one the table does not know."""
        x = self.r.random()
        return None if x < 0.033 else self.r.choice([9001, 9002]) if x < 0.066 else self.r.randint(1, self.size)

    def customers(self) -> list[tuple[Any, ...]]:
        out = []
        for c, first in self.first.items():
            signup = self.r.choice([None, *[(first or self.day()) + dt.timedelta(days=n) for n in (-30, -7, -1, 0, 0, 0, 1, 6)]])
            out.append((c, first, self.r.choice([None, 1, 2, 3, 4, 5, 6, 99]), self.r.choice(["DE", "DE", "FR", "US", None, "de", ""]), signup, signup and self.moment(signup)))
        return out

    def orders(self) -> list[tuple[Any, ...]]:
        out = []
        for o in range(1, 7 * self.size + 1):
            c = self.customer()
            day = self.of_life(c) if self.r.random() > 0.015 else None
            status = self.r.choice(["completed"] * 5 + ["refunded"] * 2 + [None, ""])
            back = (day or self.day()) + dt.timedelta(days=self.r.choice([0, 1, 28, 31])) if status == "refunded" and self.r.random() < 0.8 else None
            out.append((o, c, self.r.choice([None, 1, 2, 3, 4, 5, 6, 7, 99]), day, self.r.choice(AMOUNTS), status, self.r.choice([None, None, 0, 0.5, 2.5, 2, 5]),
                        self.r.choice(["EUR", "EUR", "USD", "GBP", "JPY", None]), back))
        return out

    def events(self) -> list[tuple[Any, ...]]:
        """Visits of one to six events, each a step of STEPS after the one before; a visit in ten is cut in two by a customer's next one at the same moment."""
        out: list[tuple[Any, ...]] = []
        for v in range(1, 3 * self.size + 1):
            c, at, product = self.customer(), None, self.r.randint(1, 5)
            at = self.moment(self.of_life(c))
            for _ in range(self.r.randint(1, 6)):
                kind = self.r.choice(["view", "view", "view", "cart", "cart", "purchase", "purchase", None if self.r.random() < 0.1 else "view"])
                out.append((len(out) + 1, c, v if self.r.random() > 0.02 else None, self.r.choice([1, 2, 3, 4, 5, 6, 7, None]), at if self.r.random() > 0.01 else None, kind,
                            product if self.r.random() < 0.7 else self.r.choice([1, 2, 3, 4, 5, None])))
                at += self.r.choice(STEPS)
        return out

    def subscriptions(self) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for c in [*range(1, self.size * 5 // 6 + 1), 9001, None]:
            at = self.of_life(c) - dt.timedelta(days=self.r.choice([0, 0, 1, 30]))
            for _ in range(self.r.randint(1, 3)):
                end = self.r.choice([None, at, at + dt.timedelta(days=1), at + dt.timedelta(days=30), max(at, self.day()), max(at, self.r.choice(EDGE_DAYS))])
                out.append((len(out) + 1, c, self.r.choice(["basic", "pro", "legacy", "gone"]), self.r.choice([10, 25, 5, 0, None]), at, end))
                if end is None:
                    break
                at = end + dt.timedelta(days=self.r.choice([0, 0, 1]))
        return out

    def tickets(self) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for n in range(1, self.size * 3 // 2 + 1):
            c = self.customer()
            at = self.moment(self.of_life(c))
            midnight = dt.datetime.combine(at.date(), dt.time())
            end = self.r.choice([None, at, midnight + dt.timedelta(days=1), midnight + dt.timedelta(days=4), midnight + dt.timedelta(days=3, hours=7), at + dt.timedelta(days=1),
                                 at + dt.timedelta(hours=1), at + dt.timedelta(days=self.r.randint(2, 30)), midnight + dt.timedelta(days=1, hours=7)])
            out.append((n, c, at, end if end is None or end >= at else at))
        return out

    def wallet(self) -> list[tuple[Any, ...]]:
        seen: dict[tuple[int | None, dt.datetime], tuple[Any, ...]] = {}
        for _ in range(2 * self.size):                    # one balance a moment: which of two holds after it, nothing says
            c = self.r.randint(1, self.size * 3 // 4)
            at = self.moment(self.of_life(c))
            seen[c, at] = (c, at, self.r.choice([250, 250, 249.5, 0, 100, 300, None]))
        return list(seen.values())

    def rates(self) -> list[tuple[Any, ...]]:
        days = sorted({START + dt.timedelta(days=3), *self.r.sample(EDGE_DAYS[1:], 9), *(self.day() for _ in range(8))})
        return [("USD", dt.date(2025, 12, 1), 1), (None, dt.date(2025, 12, 1), 7), *(("EUR", d, self.r.choice([1, 1.25, 1.5, 0.5, None])) for d in days)]

    def tags(self) -> list[tuple[Any, ...]]:
        # a tag seen without a price eleven days before the first price: nothing is known of prices before that one, whatever tags there are
        out: list[tuple[Any, ...]] = [(0, 1, dt.datetime(2025, 12, 20, 9), None), *((n, n, dt.datetime(2025, 12, 31, 9), 10 * n) for n in range(1, 6))]
        return out + [(n, self.r.randint(1, 5), self.moment(self.day()), self.r.choice([None, 0, 10, 41.5, 20, 41.5, 30])) for n in range(6, 90)]

    def spend(self) -> list[tuple[Any, ...]]:
        days = sorted({*EDGE_DAYS, *(self.day() for _ in range(40))})
        return [(c, d, self.r.choice([0, 50, 100, 100, 20, None])) for d in days for c in (1, 2, 3, 77) if self.r.random() < 0.5]


def edge_shop(seed: int = 14, customers: int = CUSTOMERS) -> str:
    """SQL that turns the clean shop (conftest.DATA) into the edge shop (spoil.py asks others of its kind, of other seeds and sizes)."""
    s = _Shop(seed, customers)
    return (_insert("customers", s.customers()) + _insert("orders", s.orders()) + _insert("events", s.events()) + _insert("subscriptions", s.subscriptions())
            + _insert("tickets", s.tickets()) + _insert("wallet", s.wallet()) + _insert("fx_rates", s.rates()) + _insert("price_tags", s.tags()) + _insert("ad_spend", s.spend())
            + f"""
INSERT INTO campaigns VALUES (7, 'paid', 99);                                             -- an agency the table does not know
INSERT INTO product_categories VALUES (2, NULL), (4, 99), (NULL, 1);                      -- no category, an unknown one, no product
DELETE FROM customer_segments WHERE customer_id > {customers};
INSERT INTO customer_segments VALUES (7, NULL), (8, 'b2b'), (8, 'b2b'), (9001, 'vip');
DELETE FROM checkouts WHERE customer_id > {customers};
CREATE TABLE events_tz AS SELECT * REPLACE (timezone('America/New_York', event_time) AS event_time) FROM events;  -- instants whose clock in the model's zone is the events'
-- sales booked on the day of the till, on its eve and on the day after it; exactly 7 days apart for the funnel `till`; some never booked, some without a time
CREATE TABLE till_sales AS
SELECT event_id AS sale_id, customer_id, campaign_id, CASE WHEN event_id % 9 <> 0 THEN CAST(event_time AS DATE) + CAST(event_id % 3 AS INTEGER) - 1 END AS booked,
       CASE WHEN event_id % 5 <> 0 THEN CASE WHEN event_id % 2 = 0 THEN event_time ELSE CAST(CAST(event_time AS DATE) + 7 * CAST(event_id % 4 AS INTEGER) AS TIMESTAMP) END END AS sold_at
FROM events WHERE event_type = 'purchase' OR event_id % 4 = 0;
""")
