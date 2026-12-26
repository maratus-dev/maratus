"""A difference's intervals (`intervals` in its requests; docs/design/difference.md, "Intervals"): the start's, the end's, each
part's and the whole difference's, from every step's customers' totals side by side.

The references below write each number's variance in its textbook form per customer: the customer's own totals in
each step, combined as the number combines the steps (a part: its Shapley average of the changes; the whole
difference: the end less the start), squared and summed. A customer on both sides counts its own change."""
from __future__ import annotations

import math
import random

import pytest
from conftest import MODEL, said, shop_engine
from test_noise import COVERAGE_MODEL, _poisson

from maratus import Engine, QueryError, build
from maratus.difference import compile_difference, difference_rows

Z = 1.959963984540054
SPAN = "order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
START = {"measures": ["revenue"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30", "totals": True, "intervals": True}
END = {**START, "measures": ["revenue@paid"], "filters": {"country": ["DE", "FR"]}}


def compared(backend, start: dict, end: dict | None = None):
    engine = shop_engine(backend.name)
    b = compile_difference(engine.model, start, end, engine.tables, engine.dialect)
    return difference_rows(b, backend.query(b.sql))


def test_every_number_of_a_difference_has_its_interval(con, backend):
    """revenue -> revenue@paid of the customers in DE or FR, by month and in the totals row: two differences, four
    steps. Per customer a0 (revenue), a1 (paid), a2 (in DE or FR), a3 (both); the start's variance is the sum of a0^2,
    the end's of a3^2, the part of @paid's of ((a1 - a0) + (a3 - a2))^2 / 4 (its change taken first and second), the
    country's of ((a2 - a0) + (a3 - a1))^2 / 4, the whole difference's of (a3 - a0)^2."""
    columns, rows, notes = compared(backend, START, END)
    assert columns == ("month", "step", "part", "value", "value__low", "value__high", "is_total")
    want = con.execute(f"""
        WITH o AS (SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m, o.customer_id, o.amount, k.channel = 'paid' AS paid,
                          c.country IN ('DE', 'FR') AS de
                   FROM orders o LEFT JOIN customers c USING (customer_id) LEFT JOIN campaigns k USING (campaign_id) WHERE o.{SPAN}),
             e AS (SELECT m, customer_id, sum(amount) AS a0, coalesce(sum(amount) FILTER (WHERE paid), 0) AS a1,
                          coalesce(sum(amount) FILTER (WHERE de), 0) AS a2, coalesce(sum(amount) FILTER (WHERE paid AND de), 0) AS a3, FALSE AS total
                   FROM o GROUP BY 1, 2
                   UNION ALL SELECT NULL, customer_id, sum(amount), coalesce(sum(amount) FILTER (WHERE paid), 0),
                          coalesce(sum(amount) FILTER (WHERE de), 0), coalesce(sum(amount) FILTER (WHERE paid AND de), 0), TRUE FROM o GROUP BY 2)
        SELECT total, m, sum(a0), sum(a1), sum(a2), sum(a3), sum(a0 * a0), sum(((a1 - a0) + (a3 - a2)) * ((a1 - a0) + (a3 - a2))) / 4,
               sum(((a2 - a0) + (a3 - a1)) * ((a2 - a0) + (a3 - a1))) / 4, sum(a3 * a3), sum((a3 - a0) * (a3 - a0))
        FROM e GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert len(rows) == 5 * len(want) == 20
    for n, (_, m, a0, a1, a2, a3, *vs) in enumerate(want):
        values = [a0, ((a1 - a0) + (a3 - a2)) / 2, ((a2 - a0) + (a3 - a1)) / 2, a3, a3 - a0]
        got = rows[5 * n:5 * n + 5]
        assert [r[0] for r in got] == [m] * 5 and [r[1] for r in got] == [0, 1, 2, 3, 4]
        assert got[-1][2] == "difference: end - start"
        for r, value, v in zip(got, values, vs):
            assert list(r[3:6]) == pytest.approx([value, value - Z * math.sqrt(v), value + Z * math.sqrt(v)], rel=1e-9), (m, r[2])
    assert [n.code for n in said(notes, backend)] == ["DIFFERENCE_PARTS", "DIFFERENCE_NOISE"]


def test_the_start_and_the_end_have_the_intervals_of_their_requests(con):
    """The start's and the end's rows carry the interval each request has asked alone with `intervals`."""
    engine = Engine.from_file(MODEL, con=con)
    rows = engine.difference(START, END).rows
    for request, step in ((START, 0), (END, 3)):
        alone = engine.run(request).rows
        assert [x for r in rows if r[1] == step for x in r[3:6]] == pytest.approx([x for r in alone for x in r[1:4]], rel=1e-9)


def test_a_ratio_across_two_periods_counts_each_customer_on_both_sides(con, backend):
    """aov (revenue over orders) of January against February, by country: one difference (`period`). Each side's
    influence of a customer is (a - R n) / N; the difference's variance is the sum of the customers' (side 2 less side 1)
    squared, so a customer who bought in both months counts its own change."""
    start = {"measures": ["aov"], "by": ["country"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-04-30", "intervals": 0.9}
    end = {**start, "period": ["2026-02-01", "2026-02-28"]}
    del end["intervals"]
    _, rows, _ = compared(backend, start, end)
    z = 1.6448536269514722
    want = con.execute("""
        WITH o AS (SELECT c.country, o.customer_id, o.amount, month(o.order_date) AS m FROM orders o LEFT JOIN customers c USING (customer_id)
                   WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
             e AS (SELECT country, customer_id, coalesce(sum(amount) FILTER (WHERE m = 1), 0) AS a1, count(*) FILTER (WHERE m = 1) AS n1,
                          coalesce(sum(amount) FILTER (WHERE m = 2), 0) AS a2, count(*) FILTER (WHERE m = 2) AS n2 FROM o GROUP BY 1, 2),
             c AS (SELECT country, sum(a1) / sum(n1) AS r1, sum(n1) AS n1, sum(a2) / sum(n2) AS r2, sum(n2) AS n2 FROM e GROUP BY 1)
        SELECT c.country, c.r1, c.r2, sum(((e.a2 - c.r2 * e.n2) / c.n2 - (e.a1 - c.r1 * e.n1) / c.n1) ^ 2)
        FROM e JOIN c ON e.country IS NOT DISTINCT FROM c.country GROUP BY 1, 2, 3, c.n1, c.n2 ORDER BY 1 NULLS LAST""").fetchall()
    diffs = [r for r in rows if r[2] == "difference: end - start"]
    assert len(diffs) == len(want) == 4
    for r, (country, r1, r2, v) in zip(diffs, want):
        assert r[0] == country and list(r[3:6]) == pytest.approx([r2 - r1, r2 - r1 - z * math.sqrt(v), r2 - r1 + z * math.sqrt(v)], rel=1e-9)


def _two_months():
    """400 runs, each a Poisson(200) number of customers; a customer's level L ~ Exp(mean 50) and 1 + Poisson(1) orders
    in January of L times an Exp(1) amount each, the same in February times 1.1: the expected difference of a run's
    revenue is 200 * 2 * 50 * 0.1 = 2000, and a customer's two months go together (through L)."""
    import duckdb
    rng = random.Random(20261215)
    customers, runs, orders = [], [], []
    for run in range(400):
        for _ in range(_poisson(rng, 200)):
            c = len(customers) + 1
            customers.append(c)
            runs.append(run)
            level = rng.expovariate(1 / 50)
            for day, lift in (("2026-01-05", 1.0), ("2026-02-05", 1.1)):
                for _ in range(1 + _poisson(rng, 1)):
                    orders.append((c, level * lift * rng.expovariate(1), day))
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [customers, runs])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS amount, CAST(unnest($3) AS DATE) AS day",
                [[c for c, _, _ in orders], [a for _, a, _ in orders], [d for _, _, d in orders]])
    return con


def test_about_95_percent_of_the_whole_differences_hold_the_truth():
    """The simulation above: the difference from January's revenue to February's, by run. About 95 % of the 400 intervals
    of the whole difference hold 2000. Without the covariance of the two months (each side's variance added) the
    intervals would be far too wide: nearly all would hold it."""
    engine = Engine(build(COVERAGE_MODEL), con=_two_months())
    start = {"measures": ["revenue"], "by": ["run"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28", "intervals": True}
    rows = engine.difference(start, {**start, "period": ["2026-02-01", "2026-02-28"]}).rows
    diffs = [r for r in rows if r[2] == "difference: end - start"]
    starts = {r[0]: r for r in rows if r[1] == 0}
    ends = {r[0]: r for r in rows if r[1] == 2}
    assert len(diffs) == 400
    assert 0.92 <= sum(1 for r in diffs if r[4] <= 2000 <= r[5]) / 400 <= 0.98
    unpaired = [math.hypot(starts[r[0]][5] - starts[r[0]][3], ends[r[0]][5] - ends[r[0]][3]) for r in diffs]
    assert sum(1 for r, h in zip(diffs, unpaired) if abs(r[3] - 2000) <= h) / 400 > 0.99
    assert sum(r[5] - r[3] for r in diffs) < 0.8 * sum(unpaired)          # the paired interval is the narrower


def test_what_has_no_interval_says_why(con):
    """A median has none: every number of the difference from it is empty, and the note says why, naming the step. A split
    by the formula's terms has one in every row (its terms' rows: test_difference_split_noise.py)."""
    engine = Engine.from_file(MODEL, con=con)
    r = engine.difference({**START, "measures": ["median_order"], "totals": False}, {**START, "measures": ["median_order@paid"], "totals": False})
    assert all(row[4] is None and row[5] is None for row in r.rows)
    note = next(n for n in r.notes if n.code == "DIFFERENCE_NOISE")
    assert "start: median_order: no interval (the start request: a quantile or a standard deviation" in note
    assert "difference: end - start: no interval" in note
    r = engine.difference({**START, "measures": ["aov"], "totals": False}, {**START, "measures": ["aov@paid"], "totals": False}, split="formula")
    for row in r.rows:
        value, low, high = row[4:7]
        assert low < value < high, row


def test_within_the_noise_says_which_parts_hold_0(con):
    """February's revenue by country against March's completed orders: the part of the status filter is beyond the noise
    in three countries (a refund is a sure loss), the month's part and the whole difference in none. WITHIN_NOISE counts,
    per part and for the whole difference, the rows whose interval holds 0."""
    engine = Engine.from_file(MODEL, con=con)
    start = {"measures": ["revenue"], "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30", "intervals": True}
    r = engine.difference(start, {**start, "period": ["2026-03-01", "2026-03-31"], "filters": {"status": ["completed"]}})
    held = {part: sum(1 for row in r.rows if row[2] == part and row[4] <= 0 <= row[5]) for part in dict.fromkeys(row[2] for row in r.rows)}
    status, month = "filters: status in (completed) added", "period: 2026-02-01 to 2026-02-28 -> 2026-03-01 to 2026-03-31"
    assert held == {"start: revenue": 0, status: 1, month: 4, "end: revenue": 0, "difference: end - start": 4}
    assert next(n for n in r.notes if n.code == "WITHIN_NOISE") == (
        f"difference: the 95 % interval holds 0 for {status} in 1 of 4 rows; {month} in 4 of 4 rows; difference: end - start in 4 of 4 rows: "
        f"there the difference is within the noise of the entities' own totals, not a rise or a fall")


def test_refused():
    engine = shop_engine("duckdb")
    with pytest.raises(QueryError, match="two levels"):
        engine.compile_difference(START, {**END, "intervals": 0.9})
    with pytest.raises(QueryError, match="difference_rows: the rows on one side take no intervals"):
        engine.compile_difference_rows({**START, "totals": False}, {**END, "totals": False})
