"""Windows of whole months read a month of rows as one (builder/windows.py, step_day_t); the last one, on a day inside a month, cuts two months.
Every day has a power of two of its own, so a sum names its days. Counted by hand:

    15 January 1, 16 January 2, 31 January 4, 1 February 8, 15 February 16, 16 February 32, 1 March 64, 15 March 128, 16 March 256"""
from __future__ import annotations

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, build

DAYS = ["2026-01-15", "2026-01-16", "2026-01-31", "2026-02-01", "2026-02-15", "2026-02-16", "2026-03-01", "2026-03-15", "2026-03-16"]
MODEL = {"calendar": {"fiscal_year_start": "february"},
         "facts": {"sales": {"table": "sales", "date": "day"}}, "dimensions": {"shop": {"table": "sales"}},
         "measures": {"amount": {"fact": "sales", "agg": "sum", "expr": "amount"}, "buyers": {"fact": "sales", "agg": "count_distinct", "expr": "buyer"},
                      "last_one": {"fact": "sales", "agg": "max", "expr": "amount"}}}
JAN, FEB, MAR = 1 + 2 + 4, 8 + 16 + 32, 64 + 128 + 256


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (day DATE, shop TEXT, buyer INTEGER, amount INTEGER)")
    con.executemany("INSERT INTO sales VALUES (?, ?, ?, ?)", [(x, "ab"[n % 2], n % 4, 2 ** n) for n, x in enumerate(DAYS)])
    yield con
    con.close()


def ask(con, measure: str, by: str, as_of: str) -> list:
    rows = Engine(build(MODEL), con=con).run({"measures": [measure], "by": [by], "period": ["2026-01-01", "2026-03-31"], "as_of": as_of}).rows
    return [r[1] for r in rows]


@pytest.mark.parametrize(("measure", "by", "as_of", "want"), [
    ("amount@last(2, month)", "month", "2026-03-31", [JAN, JAN + FEB, FEB + MAR]),
    ("amount@last(2, month)", "month", "2026-03-15", [JAN, JAN + FEB, 2 + 4 + FEB + 64 + 128]),       # 16 January to 15 March: not 1, not 256
    ("amount@last(1, month)", "quarter", "2026-03-15", [32 + 64 + 128]),                              # 16 February to 15 March
    ("amount@last(1, month)", "month", "2026-02-15", [JAN, 2 + 4 + 8 + 16, None]),                    # 16 January to 15 February; March has not begun
    ("amount@to_date(year)", "month", "2026-03-15", [JAN, JAN + FEB, JAN + FEB + 64 + 128]),
    ("amount@to_date(fiscal_year)", "month", "2026-03-15", [JAN, FEB, FEB + 64 + 128]),               # the year starts in February
])
def test_the_days_of_each_window(con, measure, by, as_of, want):
    assert ask(con, measure, by, as_of) == want


@pytest.mark.parametrize("as_of", ["2026-01-15", "2026-01-31", "2026-02-28", "2026-03-01", "2026-03-30", "2026-04-30"])
def test_as_the_reference_counts_them(con, as_of):
    m = build(MODEL)
    engine, reference = Engine(m, con=con), Evaluator(m, con, Data(m, con))
    measures = [f"{x}@{w}" for x in ("amount", "buyers", "last_one") for w in ("last(1, month)", "last(2, month)", "last(1, quarter)", "to_date(quarter)")]
    for by in (["month"], ["shop", "month"], ["quarter"], ["month", "quarter"]):
        request = {"measures": measures, "by": by, "period": ["2026-01-01", "2026-03-31"], "as_of": as_of}
        assert [tuple(r) for r in engine.run(request).rows] == [tuple(r) for r in reference.answer(request)], by
