"""rank(x, all): a rank over every row of the answer (SEMANTICS section 5), counted by hand.

Five orders: 10 (DE) and 20 (FR) in January, 50 (DE) in February, 5 (DE) and 45 (FR) in April; none in March. January
is 30, February 50, April 50: the months rank 3, 1, 1. A rank that starts again in each month says 1 in every row; a
dense one says 2 for January; one that leaves out the row `fill` adds has no 4 for March.
"""
from __future__ import annotations

import datetime as dt
from functools import lru_cache

import duckdb
import pytest

from maratus import Engine, QueryError, build

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")
ORDERS = [("2026-01-05", "DE", 10), ("2026-01-09", "FR", 20), ("2026-02-03", "DE", 50), ("2026-04-02", "DE", 5), ("2026-04-20", "FR", 45)]
RAW = {"name": "ranks", "tables": {"orders": {}}, "facts": {"orders": {"table": "orders", "date": "day"}},
       "dimensions": {"country": {"table": "orders"}},
       "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "largest": {"fact": "orders", "agg": "max", "expr": "amount"}}}
SPAN = {"period": ["2026-01-01", "2026-05-31"], "as_of": "2026-04-30"}
JAN, FEB, MAR, APR, MAY = (dt.date(2026, m, 1) for m in range(1, 6))


@lru_cache
def engine(dialect: str = "duckdb") -> Engine:
    return Engine(build(RAW), dialect=dialect)


def rows(**request) -> list[tuple]:
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (day DATE, country VARCHAR, amount INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?, ?)", ORDERS)
    return con.execute(engine().compile({**SPAN, **request}).sql).fetchall()


@pytest.mark.parametrize("text", ["rank(revenue)", "rank(revenue, all)", "rank(revenue, ALL)"])
def test_months_rank_against_each_other(text):
    """By the date alone a plain rank is the rank over the rows too. March, a row `fill` adds, is 0 and ranks last; May
    starts after as_of and has no value, so no rank."""
    assert rows(measures=["revenue", "r"], by=["month"], formulas={"r": text}) == [
        (JAN, 30, 3), (FEB, 50, 1), (MAR, 0, 4), (APR, 50, 1), (MAY, None, None)]


def test_months_beside_their_quarter_rank_against_each_other():
    """A month says its quarter and its number in the year, so within the month each row is alone: 1 in every row was the answer until 23 Dec 2026. In whichever
    order they stand (23 Dec, evening); the place in the quarter is asked by name: January 2nd, February 1st, the empty March 3rd. A week does not say its month: the
    pieces of weeks rank against each other: 30 is 3rd, 50 1st, 5 last, 45 2nd. A third key ranks within the month."""
    q1, q2 = JAN, APR
    ranks = [(JAN, 3), (FEB, 1), (MAR, 4), (APR, 1), (MAY, None)]
    f = {"formulas": {"r": "rank(revenue)"}, "measures": ["r"]}
    assert rows(by=["month", "quarter"], **f) == [(m, q1 if m < APR else q2, r) for m, r in ranks]
    assert rows(by=["month", "month_of_year"], **f) == [(m, m.month, r) for m, r in ranks if m < MAY]          # a part of a date is filled up to as_of
    assert rows(by=["cohort_month", "cohort_year"], fill=False, **f) == [(m, JAN, r) for m, r in ranks if m in (JAN, FEB, APR)]
    assert rows(by=["quarter", "month"], **f) == [(q1 if m < APR else q2, m, r) for m, r in ranks]
    in_quarter = rows(by=["quarter", "month"], measures=["r"], formulas={"r": "rank(revenue, quarter)"})
    assert in_quarter == [(q1, JAN, 2), (q1, FEB, 1), (q1, MAR, 3), (q2, APR, 1), (q2, MAY, None)]
    assert [r[-1] for r in rows(by=["week", "month"], fill=False, **f)] == [3, 1, 4, 2]
    assert rows(by=["month", "quarter", "country"], fill=False, **f) == [(JAN, q1, "DE", 2), (JAN, q1, "FR", 1), (FEB, q1, "DE", 1), (APR, q2, "DE", 2), (APR, q2, "FR", 1)]
    level = rows(by=["month", "quarter", "country"], fill=False, subtotals=["quarter"], **f)
    assert [(r[0], r[3]) for r in level if r[4]] == [(JAN, 3), (FEB, 1), (APR, 1)], "the rows by month and quarter rank among themselves"


def test_an_empty_value_has_no_rank_and_takes_none():
    """The largest order of March is empty: no rank, and January is the 3rd of three also with the smallest first."""
    assert rows(measures=["largest", "r", "s"], by=["month"], formulas={"r": "rank(largest, all)", "s": "rank(-largest, all)"}) == [
        (JAN, 20, 3, 1), (FEB, 50, 1, 3), (MAR, None, None, None), (APR, 45, 2, 2), (MAY, None, None, None)]


def test_pairs_of_month_and_country_rank_against_each_other():
    """With another key beside the month a plain rank keeps its meaning, within the month; `all` goes over the six rows."""
    assert rows(measures=["revenue", "r", "within"], by=["month", "country"], fill=False, formulas={"r": "rank(revenue, all)", "within": "rank(revenue)"}) == [
        (JAN, "DE", 10, 4, 2), (JAN, "FR", 20, 3, 1), (FEB, "DE", 50, 1, 1), (APR, "DE", 5, 5, 2), (APR, "FR", 45, 2, 1)]


def test_total_rows_rank_within_their_level_or_among_all():
    """The subtotal rows of a level rank among themselves, the totals row is 1; with all_levels every row of every level
    ranks at once: 130, then 50 three times (February, its DE, April), 45, 30, 20, 10, 5."""
    got = rows(measures=["r", "every"], by=["month", "country"], fill=False, subtotals=True, totals=True,
               formulas={"r": "rank(revenue, all)", "every": "rank(revenue, all, all_levels)"})
    assert [(r[0], r[1], r[2], r[3]) for r in got] == [
        (JAN, "DE", 4, 8), (JAN, "FR", 3, 7), (JAN, None, 3, 6), (FEB, "DE", 1, 2), (FEB, None, 1, 2),
        (APR, "DE", 5, 9), (APR, "FR", 2, 5), (APR, None, 1, 2), (None, None, 1, 1)]


def test_having_and_limit_do_not_change_a_rank():
    """The best two months: ranked before `having` and `limit` cut the rows."""
    assert rows(measures=["r"], by=["month"], formulas={"r": "rank(revenue, all)"}, having={"r": {"gt": 1}}, sort=["r", "asc"], limit=1) == [(JAN, 3)]


@pytest.mark.parametrize(("text", "said"), [
    ("rank(revenue, all, country)", "`all` ranks over every row of the answer"),
    ("rank(revenue, country, all)", "`all` ranks over every row of the answer"),
    ("running(revenue, all)", "all is not a key of `by`"),
    ("coalesce(revenue, all)", "all"),
])
def test_all_is_refused_where_it_was_dropped_silently(text, said):
    with pytest.raises(QueryError, match=said):
        engine().compile({"measures": ["r"], "by": ["month", "country"], "formulas": {"r": text}, **SPAN})


def test_every_dialect_compiles_a_rank_over_every_row():
    for name in DIALECTS:
        sql = engine(name).compile({"measures": ["r", "within"], "by": ["month", "country"], "formulas": {"r": "rank(revenue, all)", "within": "rank(revenue)"}, **SPAN}).sql
        assert "rank() over (order by" in sql.lower() and "rank() over (partition by" in sql.lower(), (name, sql)
