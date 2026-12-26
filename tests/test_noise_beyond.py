"""`intervals` with `bootstrap` of a quantile of the rows (docs/design/noise.md, step 23): none where fewer than 8 customers are
expected beyond it, n min(q, 1 - q), n the effective number of customers among the rows, counted here from the raw orders."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable

import pytest
from conftest import DATA, shop_engine
from test_trims_per import raw_model

from maratus import Engine, build
from maratus.request import HIGH, LOW

PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
R = 20
MEASURES = {"p75": {"fact": "orders", "agg": "quantile(0.75)", "expr": "amount"}, "p20": {"fact": "orders", "agg": "quantile(0.2)", "expr": "amount"},
            "p90": {"fact": "orders", "agg": "quantile(0.9)", "expr": "amount"},
            "usual_p75": {"agg": "avg", "of": "p75", "per": "country"}, "customers_p75": {"agg": "quantile(0.75)", "of": "revenue", "per": "entity"}}
Rows = list[tuple[float, int | None]]


def _orders(con) -> dict[tuple, Rows]:
    """(month, country) -> its orders' (amount, customer or None), by amount."""
    out: dict = defaultdict(list)
    for month, country, amount, customer in con.execute(
            """SELECT CAST(date_trunc('month', o.order_date) AS DATE), c.country, o.amount, o.customer_id FROM orders o LEFT JOIN customers c USING (customer_id)
               WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' ORDER BY o.amount""").fetchall():
        out[month, country].append((amount, customer))
    return out


def customers(of: Iterable[int | None]) -> float:
    """The effective number of customers among rows, each given by its customer (None: a guest's, one of its own)."""
    n = Counter(of)
    alone = n.pop(None, 0)
    return (n.total() + alone) ** 2 / (sum(k * k for k in n.values()) + alone)


def enough(rows: Rows, q: float) -> bool:
    return customers(c for _, c in rows) * min(q, 1 - q) >= 8 - 1e-6


def _engine(con) -> Engine:
    return Engine(build(raw_model(measures=MEASURES)), con=con)


def _ends(r, measure: str) -> dict[tuple, tuple]:
    at, lo, hi = (r.columns.index(c) for c in (measure, f"{measure}{LOW}", f"{measure}{HIGH}"))
    keys = min(n for n, m in enumerate(r.columns) if m not in ("month", "country"))
    return {row[:keys]: (row[at], row[lo], row[hi]) for row in r.rows}


def _there(r, measure: str) -> dict[tuple, bool]:
    """Whether each row has the interval; one end without the other is a fault."""
    ends = _ends(r, measure)
    assert all((lo is None) == (hi is None) for _, lo, hi in ends.values())
    return {k: lo is not None for k, (_, lo, _) in ends.items()}


@pytest.mark.parametrize("measure, q", [("p75", 0.75), ("p20", 0.2), ("median_order", 0.5), ("p90", 0.9)])
def test_a_quantile_of_too_few_customers_has_no_interval(con, measure, q):
    r = _engine(con).run({"measures": [measure], "by": ["month", "country"], **PERIOD, "intervals": {"bootstrap": R}, "min_group": False})
    want = {k: enough(rows, q) for k, rows in _orders(con).items()}
    assert _there(r, measure) == want
    assert set(want.values()) == ({False} if q == 0.9 else {True, False})       # 80 customers for 0.9: no country has them in a month
    assert all(v[0] is not None for v in _ends(r, measure).values())
    note = next(n for n in r.notes if n.code == "NOISE")
    assert f"{measure}: both ends empty where the rows of the cell are of too few customers" in note


def _cells(cells: dict[int, list[int]], q: float):
    """The ends of a quantile, a cell per run: its customers' numbers of orders, amounts all apart."""
    import duckdb
    from test_noise import COVERAGE_MODEL
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INTEGER, run INTEGER, first_day DATE)")
    con.execute("CREATE TABLE orders (customer_id INTEGER, amount DOUBLE, day DATE)")
    for run, sizes in cells.items():
        for c, n in enumerate(sizes):
            con.execute("INSERT INTO customers VALUES (?, ?, DATE '2026-01-01')", [run * 1000 + c, run])
            con.execute("INSERT INTO orders SELECT ?, 100 * i + ?, DATE '2026-01-05' FROM range(?) t(i)", [run * 1000 + c, c, n])
    raw = {**COVERAGE_MODEL, "measures": {**COVERAGE_MODEL["measures"], "q": {"fact": "orders", "agg": f"quantile({q})", "expr": "amount"}}}
    rows = Engine(build(raw), con=con).run({"measures": ["q"], "by": ["run"], "as_of": "2026-01-31", "intervals": {"bootstrap": R}, "min_group": False}).rows
    return {run: lo is not None and hi is not None for run, _, lo, hi in rows}


@pytest.mark.parametrize("q, needed", [(0.5, 16), (0.75, 32), (0.9, 80), (0.1, 80)])
def test_the_number_of_customers_it_needs(q, needed):
    """At the number and one below it; three orders each change nothing."""
    assert _cells({1: [1] * needed, 2: [1] * (needed - 1), 3: [3] * needed, 4: [3] * (needed - 1)}, q) == {1: True, 2: False, 3: True, 4: False}


def test_a_few_customers_with_most_of_the_rows_are_not_many():
    """Twenty customers of an order each, and nineteen beside one of twenty orders: 39^2 / (19 + 400) = 3.6 of them, not 20."""
    assert _cells({1: [1] * 20, 2: [1] * 19 + [20]}, 0.5) == {1: True, 2: False}


def test_a_formula_around_it_and_a_calculation_over_the_rows(con):
    """A formula that gives an empty value another one has no interval in the same cells; a value of other rows (`previous`) none
    in any row while one row has too few."""
    formulas = {"filled": "coalesce(p75, 0) + revenue", "step": "p75 - previous(p75)"}
    asked = {"measures": ["p75", *formulas], **PERIOD, "formulas": formulas, "intervals": {"bootstrap": R}, "min_group": False}
    r = _engine(con).run({**asked, "by": ["month", "country"]})
    assert _there(r, "filled") == _there(r, "p75") and set(_there(r, "p75").values()) == {True, False}
    assert any(v[0] is not None for v in _ends(r, "step").values()) and set(_there(r, "step").values()) == {False}
    whole = _engine(con).run({**asked, "by": ["month"]})                                 # every month has enough
    assert {k: v[0] is not None for k, v in _ends(whole, "step").items()} == _there(whole, "step") and any(_there(whole, "step").values())


def test_of_the_rows_a_trim_keeps(con):
    """The customers of the orders left out are not counted."""
    keep = "median_order@no_big_orders"
    model = raw_model(measures=MEASURES)
    r = Engine(build(model), con=con).run({"measures": [keep, "median_order"], "by": ["month", "country"], **PERIOD, "intervals": {"bootstrap": R}, "min_group": False})
    q = model["modifiers"]["no_big_orders"]["trim"]["drop_above"]
    want = {}
    for k, rows in _orders(con).items():
        place = q * (len(rows) - 1)
        low, high = rows[int(place)][0], rows[min(int(place) + 1, len(rows) - 1)][0]
        want[k] = enough([x for x in rows if x[0] <= low + (place - int(place)) * (high - low) + 1e-9], 0.5)
    assert _there(r, keep) == want and set(want.values()) == {True, False}


def test_an_average_of_the_groups_quantiles_needs_enough_in_every_group():
    """The countries' average 0.75 quantile has an interval in the months where each country has 32 customers; the customers'
    0.75 quantile of revenue where 32 customers bought. Without the orders of an unknown country, a group too small in every month."""
    import duckdb
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("DELETE FROM orders WHERE customer_id IS NULL OR customer_id NOT IN (SELECT customer_id FROM customers WHERE country IS NOT NULL)")
    r = _engine(con).run({"measures": ["usual_p75", "customers_p75"], "by": ["month"], **PERIOD, "intervals": {"bootstrap": R}, "min_group": False})
    every: dict[tuple, bool] = {}
    bought: dict[tuple, set] = defaultdict(set)
    for (month, _), rows in _orders(con).items():
        every[(month,)] = every.get((month,), True) and enough(rows, 0.75)
        bought[(month,)] |= {c for _, c in rows}
    assert _there(r, "usual_p75") == every and set(every.values()) == {True, False}
    assert _there(r, "customers_p75") == {m: len(c) >= 32 for m, c in bought.items()}


def test_under_another_anchor(con):
    """The inner statement's own cells: the 0.9 quantile of a country's first 30 days has too few customers, the median enough."""
    asked = ["p90@anchor(signup)@D30", "median_order@anchor(signup)@D30"]
    r = _engine(con).run({"measures": asked, "by": ["country"], "as_of": "2026-04-30", "intervals": {"bootstrap": R}, "min_group": False})
    named = [{k: v for k, v in _there(r, m).items() if k[0] is not None} for m in asked]
    assert all(v[0] is not None for m in asked for k, v in _ends(r, m).items() if k[0] is not None)
    assert set(named[1].values()) == {True} and named[0] != named[1]
    assert f"{', '.join(asked)}: both ends empty" in next(n for n in r.notes if n.code == "NOISE")


def test_the_statement_on_every_database():
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        c = shop_engine(dialect).compile({"measures": ["median_order", "median_order@no_whales"], "by": ["month"], **PERIOD, "intervals": {"bootstrap": R}})
        assert c.sql.count("__m") >= 4, dialect
