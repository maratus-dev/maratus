"""A state's sum of doubles on a day is the sum of the rows held on it: what has ended leaves nothing behind (SEMANTICS 10, builder/state_floats.py).

By hand: 4.99, 9.99 and 19.99 end in January and a row of 0 goes on, so from the end of January the state is 0 and `n / nullif(mrr, 0)` is empty. Added at
the start and taken away at the end, the three left -3.55e-15 and the ratio was -281474976710656."""
from __future__ import annotations

import datetime as dt
import math
import random
from decimal import Decimal
from typing import Any

import duckdb
import pytest
from twice import difference

from maratus import Engine
from maratus.model import build
from maratus.number_kinds import number_of

RAW: dict[str, Any] = {
    "facts": {"subs": {"table": "subs", "from": "a", "to": "b"}, "weekly": {"table": "stock", "from": "day", "to": "day + 7"}},
    "dimensions": {"plan": {"table": "subs", "expr": "plan"}},
    "measures": {
        "mrr": {"fact": "subs", "agg": "sum", "expr": "mrr", "read": "closing"},
        "opened": {"fact": "subs", "agg": "sum", "expr": "mrr", "read": "opening"},
        "third": {"fact": "subs", "agg": "sum", "expr": "mrr / 3", "read": "closing"},
        "twice": {"fact": "subs", "agg": "sum", "expr": "2 * mrr", "read": "closing"},
        "n": {"fact": "subs", "agg": "count", "read": "closing"},
        "stock": {"fact": "weekly", "agg": "sum", "expr": "held", "read": "closing"},
        "monthly": {"agg": "avg", "of": "mrr", "per": "month"},
        "per_mrr": {"expr": "n / nullif(mrr, 0)"}, "per_opened": {"expr": "n / nullif(opened, 0)"},
        "per_move": {"expr": "n / nullif(mrr@delta(1, month), 0)"}}}
MODEL = build(RAW)
PERIOD = ["2026-01-01", "2026-03-31"]
JAN, FEB, MAR = (dt.date(2026, m, 1) for m in (1, 2, 3))
PRICES = [("2026-01-01", "2026-01-20", 4.99), ("2026-01-05", "2026-01-25", 9.99), ("2026-01-07", "2026-01-28", 19.99), ("2026-01-02", None, 0.0)]


def made(rows: list[tuple[Any, ...]], type_: str = "DOUBLE", told: bool = True) -> tuple[Engine, Any]:
    """An engine over the rows (from, to, mrr, plan); without `told` nobody read the column's type."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE subs (a DATE, b DATE, mrr {type_}, plan TEXT)")
    con.execute("CREATE TABLE stock (day DATE, held DOUBLE)")
    con.executemany("INSERT INTO subs VALUES (?, ?, ?, ?)", [(*r, None)[:4] for r in rows])
    return Engine(MODEL, con=con, check_keys=told), con


def rows(e: Engine, measures: list[str], by: tuple[str, ...] = ("month",), **more: Any) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in e.run({"measures": measures, "by": list(by), "period": PERIOD, "as_of": "2026-03-31", **more}).rows]


@pytest.mark.parametrize("told", [True, False])
def test_nothing_is_left_of_the_rows_that_ended(told: bool) -> None:
    e, _ = made(PRICES, told=told)
    assert rows(e, ["mrr", "n", "per_mrr"]) == [(m, 0, 1, None) for m in (JAN, FEB, MAR)]
    assert rows(e, ["opened", "per_opened"])[1:] == [(m, 0, None) for m in (FEB, MAR)]
    assert rows(e, ["mrr", "per_mrr"], ("plan",)) == [(None, 0, None)]
    assert rows(e, ["mrr", "per_mrr"], totals=True)[-1] == (None, 0, None, True)
    assert rows(e, ["third", "twice", "monthly"], ()) == [(0, 0, 0)]


@pytest.mark.parametrize("told", [True, False])
def test_a_large_row_takes_no_digits_with_it(told: bool) -> None:
    e, _ = made([("2026-01-01", "2026-01-10", 1e17), ("2026-01-02", None, 1.2)], told=told)
    assert rows(e, ["mrr"]) == [(m, 1.2) for m in (JAN, FEB, MAR)]
    days = dict(rows(e, ["mrr"], ("day",)))
    assert days[dt.date(2026, 1, 9)] == 1e17 and days[dt.date(2026, 1, 10)] == 1.2


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("odd", [math.nan, math.inf])
def test_a_value_that_is_no_number_goes_with_its_row(odd: float, told: bool) -> None:
    e, _ = made([("2026-01-01", "2026-02-10", odd), ("2026-01-02", None, 1.2)], told=told)
    january, february, march = (v for _, v in rows(e, ["mrr"]))
    assert (math.isnan(january) if math.isnan(odd) else january == odd) and (february, march) == (1.2, 1.2)


def test_held_rows_that_cancel_and_a_state_that_does_not_move() -> None:
    """5 and -5 held together are 0; 0.2 that ends the day another 0.2 starts moves nothing, whatever is held beside them."""
    e, _ = made([*PRICES, ("2026-01-03", None, 5.0), ("2026-01-04", None, -5.0)])
    assert rows(e, ["mrr", "per_mrr"]) == [(m, 0, None) for m in (JAN, FEB, MAR)]
    e, _ = made([*PRICES, ("2026-01-03", None, 0.1), ("2026-01-03", "2026-02-10", 0.2), ("2026-02-10", None, 0.2)])
    assert [r[1:] for r in rows(e, ["mrr@delta(1, month)", "per_move"])][:2] == [(0, None), (0, None)]


def test_a_state_of_no_value_is_empty() -> None:
    e, _ = made([("2026-01-01", "2026-01-20", 4.99), ("2026-01-02", None, None)])
    assert rows(e, ["mrr", "n"]) == [(m, None, 1) for m in (JAN, FEB, MAR)]


def test_exact_numbers_stay_what_they_are() -> None:
    for told in (True, False):
        e, _ = made([(*r[:2], Decimal(str(r[2]))) for r in PRICES] + [("2026-01-03", None, Decimal("7.10"))], "DECIMAL(10, 2)", told)
        found = rows(e, ["mrr"])
        assert found == [(m, Decimal("7.10")) for m in (JAN, FEB, MAR)] and all(isinstance(v, Decimal) for _, v in found)
        sql = e.compile({"measures": ["mrr"], "by": ["month"], "period": PERIOD}).sql
        assert ("_h AS (" in sql) is not told          # added and taken away where the profile says the column is exact


def test_the_kind_of_an_expression() -> None:
    kinds: Any = {"mrr": "double", "seats": "exact"}
    said = {e: number_of(e, kinds, "subs") for e in ("mrr", "subs.mrr", "seats * 2", "(seats - 1) * mrr", "-seats", "mrr / 2", "seats * 1.5", "other", "seats + other",
                                                     "x.seats", "abs(mrr)", "{rate} * mrr", "CAST(mrr AS INTEGER)")}
    assert said == {"mrr": "double", "subs.mrr": "double", "seats * 2": "exact", "(seats - 1) * mrr": "double", "-seats": "exact"} | dict.fromkeys(
        ["mrr / 2", "seats * 1.5", "other", "seats + other", "x.seats", "abs(mrr)", "{rate} * mrr", "CAST(mrr AS INTEGER)"])


def _near(a: Any, b: Any) -> bool:
    return a is b is None or a is not None and b is not None and a == pytest.approx(b, rel=1e-12, abs=1e-12)


@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("seed", range(4))
def test_every_day_is_the_sum_of_the_rows_held_on_it(seed: int, told: bool) -> None:
    """Drawn rows of every size, compared with each day's rows added up alone (a join of the days to the raw rows)."""
    r = random.Random(seed)
    drawn = []
    for _ in range(250):
        a = dt.date(2025, 11, 1) + dt.timedelta(days=r.randrange(170))
        b = None if r.random() < 0.2 else a + dt.timedelta(days=r.choice([-1, 0, 1, 2, 7, 30, 64, 128]))
        drawn.append((a, b, r.choice([None, 0.0, 4.99, 0.1, -0.1, 1 / 3, 1e-7, 12345.678]), r.choice(["x", "y", None])))
    e, con = made(drawn, told=told)
    held = "FROM (SELECT CAST(range AS DATE) AS d FROM range(DATE '2026-01-01', DATE '2026-04-01', INTERVAL 1 DAY)) JOIN subs ON a <= d{0} AND (b IS NULL OR b > d{0}) AND (b IS NULL OR b > a)"
    for by, keys in ((("day",), "d"), (("day", "plan"), "d, plan")):
        for measure, eve in (("mrr", ""), ("opened", " - 1")):
            hand = {tuple(x[:-2]): (x[-2] if x[-1] else None) for x in con.execute(f"SELECT {keys}, sum(mrr), count(mrr) {held.format(eve)} GROUP BY ALL").fetchall()}
            found = {tuple(x[:-1]): x[-1] for x in rows(e, [measure], by)}
            wrong = {k: (found.get(k), v) for k, v in hand.items() if not _near(found.get(k), v)}
            assert hand and not wrong and all(v == 0 for k, v in found.items() if k not in hand), wrong
    for request in ({"measures": ["mrr", "opened", "third", "n"], "by": ["month", "plan"], "totals": True}, {"measures": ["mrr@shift(-1, month)", "monthly"], "by": ["month"]},
                    {"measures": ["mrr"], "by": ["week"], "filters": {"plan": "x"}}):
        assert difference(e, con, {**request, "period": PERIOD, "as_of": "2026-03-31"}) is None


def test_a_snapshot_taken_as_a_state() -> None:
    """Rows of one span are added up first (savings.spans_first): a week of 0.1 + 0.2 and 1e17, then a week of 0.3."""
    e, con = made(PRICES)
    con.execute("INSERT INTO stock VALUES (DATE '2026-01-05', 0.1), (DATE '2026-01-05', 0.2), (DATE '2026-01-05', 1e17), (DATE '2026-01-12', 0.3)")
    days = dict(rows(e, ["stock"], ("day",)))
    assert days[dt.date(2026, 1, 11)] == 1e17 and days[dt.date(2026, 1, 12)] == days[dt.date(2026, 1, 18)] == 0.3 and days[dt.date(2026, 1, 19)] == 0
