"""`sample: {error}`: a pilot sample finds the fraction of the entities a relative error needs, in the same statement.

The reference works in Python from the customers' own totals: the pilot's variance by hand, the fraction it needs, and
the estimates and intervals at that fraction."""
from __future__ import annotations

import hashlib
import math
from collections import defaultdict

import duckdb
import pytest
import sqlglot
from conftest import shop_engine

from maratus import Engine, QueryError, build
from maratus.errors import Conflict

Z = 1.959963984540054
LADDER = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0)
SIMPLE = {"tables": {"customers": {"key": "customer_id"}}, "entity": {"table": "customers", "key": "customer_id", "anchor": "born"},
          "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer_id"}},
          "measures": {"orders": {"fact": "orders", "agg": "count"}, "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
                       "aov": {"expr": "revenue / nullif(orders, 0)"}, "median_order": {"fact": "orders", "agg": "median", "expr": "amount"}}}
AS_OF = "2026-02-28"


@pytest.fixture(scope="module")
def shop():
    """Four thousand customers with one to six orders over two months, the amounts even enough for a pilot to judge."""
    con = duckdb.connect()
    con.execute("SELECT setseed(0.3)")
    con.execute("CREATE TABLE customers AS SELECT i AS customer_id, DATE '2026-01-01' AS born FROM range(4000) t(i)")
    con.execute("""CREATE TABLE orders AS SELECT customer_id, DATE '2026-01-01' + CAST(floor(random() * 59) AS INT) AS day, 10 + floor(random() * 40) AS amount
                   FROM customers, range(6) k(j) WHERE j <= (customer_id % 6)""")
    return Engine(build(SIMPLE), con=con)


def _totals(engine):
    """month -> customer -> (its amounts, its orders)."""
    out = defaultdict(dict)
    for m, c, a, n in engine.con.execute("SELECT CAST(date_trunc('month', day) AS DATE), customer_id, sum(amount), count(*) FROM orders GROUP BY ALL").fetchall():
        out[m][c] = (a, n)
    return dict(sorted(out.items()))


def _in(key, f: float) -> bool:
    return int(hashlib.md5(str(key).encode()).hexdigest()[:8], 16) < round(f * 16 ** 8)


def _total(ys, f):
    """(the estimate, the half width of its interval) of a total from the sampled customers' own ones."""
    return sum(ys) / f, Z * math.sqrt((1 - f) / f ** 2 * sum(y * y for y in ys))


def _rung(need: float, pilot: float) -> float:
    return next(f for f in (pilot, *(x for x in LADDER if x > pilot)) if f >= need)


@pytest.mark.parametrize("error, chosen", [(0.08, 0.2), (0.077, 0.5), (0.05, 0.5), (0.02, 1.0)])
def test_the_fraction_is_what_the_pilot_says_and_the_answer_is_that_samples(shop, error, chosen):
    """Orders and revenue by month: the largest fraction of the four cells, the next rung of the ladder; then the
    estimates and intervals of that fraction. At 0.077 the pilot's factor (1 - p) decides between two rungs."""
    months, p = _totals(shop), 0.1
    need = 0.0
    for cs in months.values():
        for j in (0, 1):
            v, h = _total([y[j] for c, y in cs.items() if _in(c, p)], p)
            need = max(need, 1 / (1 + (error * v) ** 2 * (1 - p) / (h * h * p)))
    f = _rung(need, p)
    assert f == chosen            # the data tells the rungs apart
    got = shop.run({"measures": ["orders", "revenue"], "by": ["month"], "as_of": AS_OF, "sample": {"error": error, "pilot": p}, "totals": True})
    assert got.columns == ("month", "orders", "revenue", "orders__low", "orders__high", "revenue__low", "revenue__high", "is_few_sampled", "sample_fraction", "is_total")
    cells = [*months.items(), (None, {c: tuple(sum(cs.get(c, (0, 0))[j] for cs in months.values()) for j in (0, 1)) for c in range(4000)})]
    for row, (m, cs) in zip(got.rows, cells, strict=True):
        (a, ha), (n, hn) = (_total([y[j] for c, y in cs.items() if _in(c, f)], f) for j in (0, 1))
        assert row[0] == m and list(row[1:7]) == pytest.approx([n, a, n - hn, n + hn, a - ha, a + ha], rel=1e-9)
        assert row[7] is False and row[8] == f and row[9] is (m is None)
        assert m is None or (hn / n <= error * 1.1 and ha / a <= error * 1.1)
    assert [n.code for n in got.notes] == ["SAMPLED"] and "a pilot of 10 % of the entities" in got.notes[0]
    assert {c["name"]: c["role"] for c in got.to_dict()["columns"]}["sample_fraction"] == "sample_fraction"


def test_a_ratio_aims_by_the_delta_method(shop):
    """aov: the pilot's variance of the linearised value, z = (a - R n) / N per customer, S = p * the sum of (z / p)^2
    over the pilot's customers."""
    p, error, need = 0.1, 0.02, 0.0
    months = _totals(shop)
    for cs in months.values():
        ys = [y for c, y in cs.items() if _in(c, p)]
        a, n = sum(y[0] for y in ys) / p, sum(y[1] for y in ys) / p
        h2 = Z * Z * sum(((y[0] - a / n * y[1]) / n / p) ** 2 for y in ys)
        need = max(need, 1 / (1 + (error * a / n) ** 2 / (h2 * p)))
    f = _rung(need, p)
    assert f == 0.2
    got = shop.run({"measures": ["aov"], "by": ["month"], "as_of": AS_OF, "sample": {"error": error, "pilot": p}})
    for row, cs in zip(got.rows, months.values(), strict=True):
        ys = [y for c, y in cs.items() if _in(c, f)]
        assert row[1] == pytest.approx(sum(y[0] for y in ys) / sum(y[1] for y in ys)) and row[-1] == f


def test_a_pilot_too_small_to_tell_reads_everyone(shop):
    """The default pilot is one customer in a hundred: 40 of these, fewer than 30 in a week. Every customer is read and the
    answer is exact, not flagged."""
    got = shop.run({"measures": ["revenue"], "by": ["week"], "as_of": AS_OF, "sample": {"error": 0.5}})
    want = [a for (a,) in shop.con.execute("SELECT sum(amount) FROM orders GROUP BY date_trunc('week', day) ORDER BY date_trunc('week', day)").fetchall()]
    assert [r[1] for r in got.rows] == want == [r[2] for r in got.rows] and {r[-2:] for r in got.rows} == {(False, 1.0)}


def test_the_large_ones_kept_whole_need_less(shop):
    """One customer spends as much as a tenth of the others: with him in the sample's draw the target needs everyone,
    kept whole a part. The fraction and the estimate by hand."""
    con = shop.con
    con.execute("CREATE OR REPLACE TABLE whale_orders AS SELECT * FROM orders UNION ALL SELECT 17, DATE '2026-01-05', 30000 UNION ALL SELECT 17, DATE '2026-02-05', 30000")
    engine = Engine(build(SIMPLE), con=con, tables={"orders": "whale_orders"})
    body = {"measures": ["revenue"], "by": ["month"], "as_of": AS_OF}
    assert _in(17, 0.1) is False and _in(17, 0.2) is False       # the pilot does not see him
    whole = {"measure": "revenue", "above_value": 20000}
    p, error, need, months = 0.1, 0.08, 0.0, _totals(shop)
    for cs in months.values():
        v, h = _total([y[0] for c, y in cs.items() if c != 17 and _in(c, p)], p)
        need = max(need, 1 / (1 + (error * (v + 30000 + cs.get(17, (0, 0))[0])) ** 2 * (1 - p) / (h * h * p)))
    f = _rung(need, p)
    got = engine.run({**body, "sample": {"error": error, "pilot": p, "whole": whole}})
    assert f < 1 and [r[-1] for r in got.rows] == [f, f]
    for row, cs in zip(got.rows, months.values(), strict=True):
        v, h = _total([y[0] for c, y in cs.items() if c != 17 and _in(c, f)], f)
        assert row[1:4] == pytest.approx((v + 30000 + cs.get(17, (0, 0))[0], v + 30000 + cs.get(17, (0, 0))[0] - h, v + 30000 + cs.get(17, (0, 0))[0] + h))


def test_with_intervals_and_a_limit(shop):
    """`intervals` keeps its own columns (the process's noise too); the fraction is the sample's error's all the same. A
    limit: the target is of the rows the pilot shows."""
    body = {"measures": ["orders", "revenue"], "by": ["month"], "as_of": AS_OF, "sample": {"error": 0.08, "pilot": 0.1}}
    got = shop.run({**body, "intervals": True})
    same = shop.run({**body, "sample": 0.2, "intervals": True})
    assert [r[-1] for r in got.rows] == [0.2, 0.2] and all(r[1:-2] == pytest.approx(s[1:-1]) for r, s in zip(got.rows, same.rows, strict=True))
    assert len(shop.run({**body, "sort": ["revenue", "desc"], "limit": 1}).rows) == 1


@pytest.mark.parametrize("sample, message", [
    ({"error": 0}, "a number between 0 and 1"), ({"error": 1}, "a number between 0 and 1"), ({"error": "1%"}, "a number between 0 and 1"),
    ({"error": 0.1, "fraction": 0.1}, "one of the two"), ({}, "one of the two"),
    ({"error": 0.1, "pilot": 0.7}, "at most 0.5"), ({"fraction": 0.1, "pilot": 0.01}, "with `fraction` there is none"),
])
def test_the_spec_is_checked(shop, sample, message):
    with pytest.raises(QueryError, match=message):
        shop.compile({"measures": ["orders"], "as_of": AS_OF, "sample": sample})


def test_what_has_no_interval_to_aim_at_is_refused(shop):
    body = {"as_of": AS_OF, "sample": {"error": 0.1}}
    with pytest.raises(Conflict, match="median_order has no interval to aim at"):
        shop.compile({**body, "measures": ["orders", "median_order"]})
    with pytest.raises(Conflict, match="aims at sums and counts"):
        shop.compile({**body, "measures": ["aov"], "sample": {"error": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.9}}})
    with pytest.raises(Conflict, match="sample.error, intervals.bootstrap"):
        shop.compile({**body, "measures": ["orders"], "intervals": {"bootstrap": 50}})
    with pytest.raises(Conflict, match="an error target chooses the fraction of an answer"):
        shop.rows({**body, "measures": ["orders"]}, {})


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "clickhouse", "mssql", "trino", "oracle"])
def test_it_compiles_on_every_dialect(dialect):
    for body in ({"measures": ["revenue", "orders"], "totals": True}, {"measures": ["aov"]},
                 {"measures": ["revenue"], "sample": {"error": 0.1, "whole": {"measure": "revenue", "above_quantile": 0.9}}}):
        sql = shop_engine(dialect).compile({"by": ["month"], "as_of": AS_OF, "sample": {"error": 0.1}, **body}).sql
        sqlglot.parse_one(sql, read={"mssql": "tsql"}.get(dialect, dialect))
        assert "__need" in sql
