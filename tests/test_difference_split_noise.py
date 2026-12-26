"""The intervals of a split difference's rows (docs/design/noise.md, step 11): each piece of a part, by the terms of the
formula or into mix and rate, is a function of every step's terms (of every group's terms for mix and rate); its
variance is the delta method's over the customers, each customer's influence being its own terms in each step weighed
by the piece's gradient. The references below take the pieces from their definitions (the Owen value, Kitagawa's
split), the gradient by central differences of those definitions, and the customers' totals by hand SQL."""
from __future__ import annotations

import math

import pytest
from conftest import shop_engine
from test_difference_split import AS_OF, owen

from maratus import Engine, build
from maratus.difference import compile_difference, difference_rows

Z = 1.959963984540054
START = {"measures": ["aov"], "by": ["country"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF, "totals": True, "min_group": False,
         "intervals": True}
END = {**START, "measures": ["aov@paid"], "period": ["2026-02-01", "2026-03-31"]}
del END["intervals"]
# per customer: revenue and orders in each of the four steps (bit 0: @paid, bit 1: February and March)
CUSTOMERS = """
    WITH o AS (SELECT o.customer_id, c.country, o.amount, coalesce(k.channel = 'paid', FALSE) AS paid, o.order_date >= DATE '2026-02-01' AS late
               FROM orders o LEFT JOIN customers c USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)
               WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31')
    SELECT customer_id, country,
           sum(amount), count(*), coalesce(sum(amount) FILTER (WHERE paid), 0), count(*) FILTER (WHERE paid),
           coalesce(sum(amount) FILTER (WHERE late), 0), count(*) FILTER (WHERE late),
           coalesce(sum(amount) FILTER (WHERE paid AND late), 0), count(*) FILTER (WHERE paid AND late)
    FROM o GROUP BY 1, 2"""


def customers(con) -> list[tuple[object, list[list[float]]]]:
    """(country, [[revenue, orders] of each step]) per customer."""
    return [(r[1], [[float(r[2 + 2 * s]), float(r[3 + 2 * s])] for s in range(4)]) for r in con.execute(CUSTOMERS).fetchall()]


def summed(xs: list[list[list[float]]]) -> list[list[float]]:
    return [[sum(x[s][t] for x in xs) for t in range(2)] for s in range(4)]


def gradient(f, at: list[list[float]]) -> list[list[float]]:
    """Central differences of f at each (step, term)."""
    out = []
    for s in range(4):
        row = []
        for t in range(2):
            h = 1e-5 * max(1.0, abs(at[s][t]))
            up = [list(v) for v in at]
            down = [list(v) for v in at]
            up[s][t] += h
            down[s][t] -= h
            row.append((f(up) - f(down)) / (2 * h))
        out.append(row)
    return out


def interval(value: float, variance: float) -> list[float]:
    return [value, value - Z * math.sqrt(variance), value + Z * math.sqrt(variance)]


def test_each_term_of_a_part_has_its_interval(con, backend):
    """aov against aov@paid of February and March, split by revenue and orders: each of the four pieces (a difference x a
    term), in each country and in the totals row, against the variance of its Owen value over the customers. The start,
    the end and the whole difference keep the intervals they have without a split."""
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, START, END, engine.tables, engine.dialect, split="formula")
    columns, rows, notes = difference_rows(b, backend.query(b.sql))
    assert columns == ("country", "step", "part", "through", "value", "value__low", "value__high", "is_total")
    found = customers(con)
    keys = [(c, False) for c in dict.fromkeys(c for c, _ in found)] + [(None, True)]
    for country, total in keys:
        xs = [x for c, x in found if total or c == country]
        at = summed(xs)
        got = [r for r in rows if (r[0], bool(r[-1])) == (country, total) and r[3] is not None]
        assert [(r[1], r[3]) for r in got] == [(1, "revenue"), (1, "orders"), (2, "revenue"), (2, "orders")]
        for r, (i, j) in zip(got, ((0, 0), (0, 1), (1, 0), (1, 1))):
            def piece(v, i=i, j=j):
                return owen(v, 2, lambda y: y[0] / y[1])[i][j]
            g = gradient(piece, at)
            variance = sum(sum(g[s][t] * x[s][t] for s in range(4) for t in range(2)) ** 2 for x in xs)
            assert list(r[4:7]) == pytest.approx(interval(piece(at), variance), rel=1e-6), (country, r[2], r[3])
    plain = compile_difference(engine.model, START, END, engine.tables, engine.dialect)
    _, unsplit, _ = difference_rows(plain, backend.query(plain.sql))
    kept = [r[:3] + r[4:] for r in rows if r[3] is None]
    assert len(kept) == 3 * len(keys)
    assert kept == [tuple(pytest.approx(x, rel=1e-9) if isinstance(x, float) else x for x in r) for r in unsplit if r[1] in (0, 3, 4)]
    assert "the rows of the split: each piece's interval by the delta method" in next(n for n in notes if n.code == "DIFFERENCE_NOISE")


def kitagawa(groups: list[list[list[float]]], s: int, t: int) -> tuple[float, float]:
    """Kitagawa's mix and rate between steps s and t of the groups' [revenue, orders]."""
    big = [sum(g[x][1] for g in groups) for x in (s, t)]
    mix = rate = 0.0
    for g in groups:
        share = [g[x][1] / big[p] for p, x in enumerate((s, t))]
        r = [g[x][0] / g[x][1] for x in (s, t)]
        mix += (share[1] - share[0]) * (r[0] + r[1]) / 2
        rate += (r[1] - r[0]) * (share[0] + share[1]) / 2
    return mix, rate


def mixed(groups: list[list[list[float]]]) -> list[list[float]]:
    """Each difference's mix and rate: Kitagawa's split of each change, averaged over the two orders of the differences."""
    out = [[0.0, 0.0], [0.0, 0.0]]
    for order in ((0, 1), (1, 0)):
        done = 0
        for i in order:
            m, r = kitagawa(groups, done, done | 1 << i)
            out[i][0] += m / 2
            out[i][1] += r / 2
            done |= 1 << i
    return out


def test_the_mix_and_the_rate_have_their_intervals(con, backend):
    """The same difference split into mix and rate: the totals row's four pieces are functions of every country's revenue and
    orders in every step; a customer's influence is its own terms weighed by the gradient at its country's."""
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, START, END, engine.tables, engine.dialect, split="mix")
    _, rows, notes = difference_rows(b, backend.query(b.sql))
    found = customers(con)
    countries = list(dict.fromkeys(c for c, _ in found))
    at = [summed([x for c, x in found if c == country]) for country in countries]
    got = [r for r in rows if r[-1] and r[3] is not None]
    assert [(r[1], r[3]) for r in got] == [(1, "mix"), (1, "rate"), (2, "mix"), (2, "rate")]
    for r, (i, j) in zip(got, ((0, 0), (0, 1), (1, 0), (1, 1))):
        grads = []
        for n in range(len(countries)):
            def piece(v, n=n, i=i, j=j):
                return mixed([v if m == n else at[m] for m in range(len(countries))])[i][j]
            grads.append(gradient(piece, at[n]))
        variance = sum(sum(grads[countries.index(c)][s][t] * x[s][t] for s in range(4) for t in range(2)) ** 2 for c, x in found)
        assert list(r[4:7]) == pytest.approx(interval(mixed(at)[i][j], variance), rel=1e-6), r[2:4]
    assert all(r[5] is not None for r in rows)
    assert "the rows of the split: each piece's interval by the delta method" in next(n for n in notes if n.code == "DIFFERENCE_NOISE")


TWO_GROUPS = """
    CREATE TABLE orders AS SELECT * FROM (VALUES
        (1, 'a', 10.0, DATE '2026-01-05'), (1, 'b', 30.0, DATE '2026-02-05'), (2, 'a', 20.0, DATE '2026-01-06'),
        (2, 'a', 25.0, DATE '2026-02-06'), (3, 'b', 40.0, DATE '2026-01-07'), (3, 'b', 45.0, DATE '2026-02-07'),
        (4, 'b', 15.0, DATE '2026-02-08')) t(customer_id, kind, amount, day);
    CREATE TABLE customers AS SELECT DISTINCT customer_id, DATE '2026-01-01' AS first_day FROM orders"""
MODEL = {
    "name": "kinds", "tables": {"customers": {"key": "customer_id"}},
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer_id"}},
    "dimensions": {"kind": {"table": "orders", "expr": "kind"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                 "aov": {"expr": "revenue / nullif(orders, 0)"}},
}

def test_mix_and_rate_with_a_customer_in_two_groups_say_why_they_have_none():
    """A breakdown by a dimension of the orders puts customer 1 in both kinds: the groups' influences are not apart, the
    pieces of mix and rate have no interval, and the note says why; the countries' own rows and the totals row's start,
    end and whole difference keep theirs."""
    import duckdb
    con = duckdb.connect()
    con.execute(TWO_GROUPS)
    engine = Engine(build(MODEL), con=con)
    start = {"measures": ["aov"], "by": ["kind"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-03-01", "totals": True, "min_group": False,
             "intervals": True}
    r = engine.difference(start, {**start, "period": ["2026-02-01", "2026-02-28"]}, split="mix")
    pieces = [row for row in r.rows if row[3] is not None]
    assert [row[3] for row in pieces] == ["mix", "rate"] and all(row[5] is None and row[6] is None for row in pieces)
    assert all(row[5] is not None for row in r.rows if row[3] is None)
    note = next(n for n in r.notes if n.code == "DIFFERENCE_NOISE")
    assert "an entity is in several groups of the breakdown" in note


def test_about_95_percent_of_the_terms_pieces_hold_the_truth():
    """test_difference_noise's simulation (400 runs; a customer's January and February go together through its level), the
    difference of the average order from January to February split by its terms: the expected revenue is 200 * 2 * 50 in
    January and 1.1 times it in February, the expected orders 400 in both, so the revenue's piece is 5 and the orders'
    0 (the Owen value at the expected terms). About 95 % of each piece's 400 intervals hold it."""
    from test_difference_noise import _two_months
    from test_noise import COVERAGE_MODEL
    model = {**COVERAGE_MODEL, "measures": {**COVERAGE_MODEL["measures"], "aov": {"expr": "revenue / nullif(orders, 0)"}}}
    engine = Engine(build(model), con=_two_months())
    start = {"measures": ["aov"], "by": ["run"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28", "intervals": True}
    rows = engine.difference(start, {**start, "period": ["2026-02-01", "2026-02-28"]}, split="formula").rows
    for term, truth in (("revenue", 5.0), ("orders", 0.0)):
        got = [r for r in rows if r[3] == term]
        assert len(got) == 400
        assert 0.92 <= sum(1 for r in got if r[5] <= truth <= r[6]) / 400 <= 0.98, term
