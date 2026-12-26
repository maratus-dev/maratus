"""A difference's intervals by the Poisson bootstrap (`intervals: {bootstrap: R}`; docs/design/noise.md, step 12). The
references weight each customer in each replicate by hand (test_noise.weights: its md5 and the replicate's number, the
same in every step), compute every number of the difference in each replicate from its definition (the steps' sums, the
Shapley value, the Owen value, Kitagawa's split) and take the replicates' order statistics."""
from __future__ import annotations

import math
import re

import pytest
from conftest import MODEL, shop_engine
from test_difference_noise import _two_months
from test_difference_split import owen
from test_difference_split_noise import CUSTOMERS, TWO_GROUPS, mixed
from test_difference_split_noise import MODEL as KINDS
from test_noise import COVERAGE_MODEL, order_statistics, weights

from maratus import Engine, QueryError, build
from maratus.difference import compile_difference, difference_rows

R = 100
BOOT = {"bootstrap": R}
SPAN = "o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
START = {"measures": ["revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "totals": True, "intervals": BOOT}
END = {**START, "measures": ["revenue@paid"], "filters": {"country": ["DE", "FR"]}}


def compared(backend, start: dict, end: dict, split: str | None = None):
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, start, end, engine.tables, engine.dialect, split=split)
    return difference_rows(b, backend.query(b.sql))


def test_every_number_of_a_difference_by_the_bootstrap(con, backend):
    """revenue -> revenue@paid of the customers in DE or FR, by month and in the totals row: per customer a0 (revenue),
    a1 (paid), a2 (in DE or FR), a3 (both); in replicate r each step's total is sum_u w_ur a_u, the numbers the start,
    each part's Shapley value, the end and end - start of those totals."""
    columns, rows, notes = compared(backend, START, END)
    assert columns == ("month", "step", "part", "value", "value__low", "value__high", "is_total")
    per: dict = {}
    for m, c, *a in con.execute(f"""
            SELECT CAST(date_trunc('month', o.order_date) AS DATE), o.customer_id, sum(o.amount),
                   coalesce(sum(o.amount) FILTER (WHERE k.channel = 'paid'), 0), coalesce(sum(o.amount) FILTER (WHERE c.country IN ('DE', 'FR')), 0),
                   coalesce(sum(o.amount) FILTER (WHERE k.channel = 'paid' AND c.country IN ('DE', 'FR')), 0)
            FROM orders o LEFT JOIN customers c USING (customer_id) LEFT JOIN campaigns k USING (campaign_id) WHERE {SPAN} GROUP BY 1, 2""").fetchall():
        for key in (m, None):
            got = per.setdefault(key, {}).setdefault(c, [0.0] * 4)
            per[key][c] = [x + y for x, y in zip(got, a)]
    assert len(rows) == 5 * len(per) == 20
    for key, customers in per.items():
        w = {c: weights(str(c), R) for c in customers}
        drawn: list[list[float]] = [[] for _ in range(5)]
        for r in range(R):
            a = [sum(w[c][r] * x[s] for c, x in customers.items()) for s in range(4)]
            for n, v in enumerate([a[0], ((a[1] - a[0]) + (a[3] - a[2])) / 2, ((a[2] - a[0]) + (a[3] - a[1])) / 2, a[3], a[3] - a[0]]):
                drawn[n].append(v)
        got = [r for r in rows if r[0] == key and bool(r[-1]) == (key is None)]
        assert [r[1] for r in got] == [0, 1, 2, 3, 4]
        for r, values in zip(got, drawn):
            assert list(r[4:6]) == pytest.approx(list(order_statistics(values, 0.95)), rel=1e-9), (key, r[2])
            assert r[4] <= r[3] <= r[5]
    assert "by the Poisson bootstrap of the entities, 100 replicates" in next(n for n in notes if n.code == "DIFFERENCE_NOISE")


def test_the_start_and_the_end_have_the_intervals_of_their_requests(con):
    """The start's and the end's rows carry the interval each request has alone with the same replicates."""
    engine = Engine.from_file(MODEL, con=con)
    rows = engine.difference(START, END).rows
    for request, step in ((START, 0), (END, 3)):
        alone = engine.run(request).rows
        assert [x for r in rows if r[1] == step for x in r[3:6]] == pytest.approx([x for r in alone for x in r[1:4]], rel=1e-9)


def _median(values: list[float]) -> float:
    v = sorted(values)
    h = 0.5 * (len(v) - 1)
    return v[math.floor(h)] + (h - math.floor(h)) * (v[min(math.floor(h) + 1, len(v) - 1)] - v[math.floor(h)])


def test_a_median_has_its_difference_by_the_bootstrap(con, backend):
    """median_order -> median_order@paid, the first quarter: the delta method has no interval for a median; the bootstrap
    has one for each number. In replicate r each order counts as often as its customer's weight; the start is the median
    of all the orders so repeated, the end of the paid ones, the part and the whole difference the end less the start."""
    start = {"measures": ["median_order"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": BOOT}
    _, rows, notes = compared(backend, start, {**start, "measures": ["median_order@paid"]})
    orders = con.execute(f"SELECT o.customer_id, o.amount, coalesce(k.channel = 'paid', FALSE) FROM orders o LEFT JOIN campaigns k USING (campaign_id) "
                         f"WHERE {SPAN}").fetchall()
    w = {c: weights(str(c), R) for c in {c for c, _, _ in orders}}
    drawn: list[list[float]] = [[] for _ in range(4)]
    for r in range(R):
        a = _median([x for c, x, _ in orders for _ in range(w[c][r])])
        b = _median([x for c, x, paid in orders if paid for _ in range(w[c][r])])
        for n, v in enumerate([a, b - a, b, b - a]):
            drawn[n].append(v)
    assert [r[0] for r in rows] == [0, 1, 2, 3]
    for r, values in zip(rows, drawn):
        assert list(r[3:5]) == pytest.approx(list(order_statistics(values, 0.95)), rel=1e-9), r[1]
    assert not any("no interval" in n for n in notes if n.code == "DIFFERENCE_NOISE")


def _customers(con) -> list[tuple[object, object, list[list[float]]]]:
    """(customer, country, [[revenue, orders] of each step]) per customer (test_difference_split_noise's steps)."""
    return [(r[0], r[1], [[float(r[2 + 2 * s]), float(r[3 + 2 * s])] for s in range(4)]) for r in con.execute(CUSTOMERS).fetchall()]


SPLIT_START = {"measures": ["aov"], "by": ["country"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-01", "totals": True, "min_group": False,
               "intervals": BOOT}
SPLIT_END = {**SPLIT_START, "measures": ["aov@paid"], "period": ["2026-02-01", "2026-03-31"]}


def test_the_pieces_of_a_split_by_the_bootstrap(con, backend):
    """aov against aov@paid of February and March, split by its terms and into mix and rate: in replicate r each step's
    revenue and orders are the customers' weighted sums (per country, and in all), the pieces their Owen value (each
    country's) and Kitagawa's split (the totals row's, from the countries' sums in the same replicate)."""
    found = _customers(con)
    w = {c: weights(str(c), R) for c, _, _ in found}
    countries = list(dict.fromkeys(country for _, country, _ in found))

    def sums(r: int, country: object, every: bool = False) -> list[list[float]]:
        return [[sum(w[c][r] * x[s][t] for c, k, x in found if every or k == country) for t in range(2)] for s in range(4)]
    _, rows, _ = compared(backend, SPLIT_START, SPLIT_END, "formula")
    for country, total in [*((c, False) for c in countries), (None, True)]:
        drawn = [[[], []], [[], []]]
        for r in range(R):
            pieces = owen(sums(r, country, total), 2, lambda y: y[0] / y[1])
            for i in range(2):
                for j in range(2):
                    drawn[i][j].append(pieces[i][j])
        got = [r for r in rows if (r[0], bool(r[-1])) == (country, total) and r[3] is not None]
        assert [(r[1], r[3]) for r in got] == [(1, "revenue"), (1, "orders"), (2, "revenue"), (2, "orders")]
        for r, (i, j) in zip(got, ((0, 0), (0, 1), (1, 0), (1, 1))):
            assert list(r[5:7]) == pytest.approx(list(order_statistics(drawn[i][j], 0.95)), rel=1e-9), (country, r[2], r[3])
    _, rows, _ = compared(backend, SPLIT_START, SPLIT_END, "mix")
    drawn = [[[], []], [[], []]]
    for r in range(R):
        pieces = mixed([sums(r, country) for country in countries])
        for i in range(2):
            for j in range(2):
                drawn[i][j].append(pieces[i][j])
    got = [r for r in rows if r[-1] and r[3] is not None]
    assert [(r[1], r[3]) for r in got] == [(1, "mix"), (1, "rate"), (2, "mix"), (2, "rate")]
    for r, (i, j) in zip(got, ((0, 0), (0, 1), (1, 0), (1, 1))):
        assert list(r[5:7]) == pytest.approx(list(order_statistics(drawn[i][j], 0.95)), rel=1e-9), r[2:4]


def test_mix_and_rate_with_a_customer_in_two_groups_have_theirs_by_the_bootstrap():
    """Where the delta method reads no moments between two groups (a customer in two kinds: the note), the bootstrap
    draws the customer once per replicate for every group, and mix and rate have their intervals."""
    import duckdb
    con = duckdb.connect()
    con.execute(TWO_GROUPS)
    engine = Engine(build(KINDS), con=con)
    start = {"measures": ["aov"], "by": ["kind"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-03-01", "totals": True, "min_group": False,
             "intervals": {"bootstrap": 50}}
    r = engine.difference(start, {**start, "period": ["2026-02-01", "2026-02-28"]}, split="mix")
    pieces = [row for row in r.rows if row[3] is not None]
    assert [row[3] for row in pieces] == ["mix", "rate"] and all(row[5] is not None and row[5] <= row[4] <= row[6] for row in pieces)


def test_about_95_percent_of_the_whole_differences_hold_the_truth_by_the_bootstrap():
    """test_difference_noise's simulation (400 runs; a customer's two months go together): the difference of January's revenue to
    February's by run, 100 replicates. About 95 % of the whole differences' intervals hold 2000."""
    engine = Engine(build(COVERAGE_MODEL), con=_two_months())
    start = {"measures": ["revenue"], "by": ["run"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28", "intervals": BOOT}
    rows = engine.difference(start, {**start, "period": ["2026-02-01", "2026-02-28"]}).rows
    diffs = [r for r in rows if r[2] == "difference: end - start"]
    assert len(diffs) == 400
    assert 0.92 <= sum(1 for r in diffs if r[4] <= 2000 <= r[5]) / 400 <= 0.98


def test_two_ways_of_intervals_are_refused():
    engine = shop_engine("duckdb")
    with pytest.raises(QueryError, match="two levels"):
        engine.compile_difference(START, {**END, "intervals": True})
    with pytest.raises(QueryError, match="two levels"):
        engine.compile_difference(START, {**END, "intervals": {"bootstrap": 50}})
    engine.compile_difference(START, {**END, "intervals": BOOT})


@pytest.mark.parametrize("intervals", [True, BOOT])
def test_the_types_are_the_database_s_own(intervals):
    """The columns written around the steps' finished statements are in the database's types: PostgreSQL has no DOUBLE
    (DOUBLE PRECISION), ClickHouse's holds no NULL (Nullable(Float64)), and the empty columns of a step are NULLs."""
    model = Engine.from_file(MODEL).model
    start, end = {**START, "intervals": intervals}, {**END, "intervals": intervals}
    assert not re.search(r"AS DOUBLE\b(?! PRECISION)", compile_difference(model, start, end, dialect="postgres").sql)
    clickhouse = compile_difference(model, start, end, dialect="clickhouse").sql
    assert "CAST(NULL AS Nullable(Float64))" in clickhouse
    assert not re.search(r"CAST\(NULL AS (?!Nullable\()", clickhouse)
