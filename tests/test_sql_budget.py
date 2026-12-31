"""The SQL of every control within its budget (sql_budget.py): size, CTEs, reads of each table; for the shop the scans of DuckDB's plan too."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from sql_budget import AS_OF, DIALECTS, ROOT, SHOP, Cost, budgets, cost, costs, kept_in, models, read, scans, shop_scans, sql_of

from maratus import Engine, savings

AGAIN = "worth it? `python tests/sql_budget.py write` keeps the new numbers"


@pytest.mark.parametrize("model", models(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_each_statement_is_within_its_budget(model: Path) -> None:
    kept, now = budgets(model), costs(model)
    assert kept.keys() == now.keys(), f"controls came or went: {sorted(kept.keys() ^ now.keys())}: `python tests/sql_budget.py write`"
    over = [f"{name} ({d}): {what}" for name, by in now.items() for d, c in by.items() for what in c.over(kept[name][d])]
    assert not over, "\n".join([*over, AGAIN])


def test_duckdb_scans_the_shop_no_more_often_than_it_did() -> None:
    """A text may name a table once and the plan read it twice: a CTE that DuckDB writes out where it is read."""
    kept = read(kept_in(SHOP))
    if kept["duckdb"] != duckdb.__version__:
        pytest.skip(f"the scans were counted on DuckDB {kept['duckdb']}: another version may plan otherwise")
    over = [f"{name}: {t} scanned {kept['scans'][name].get(t, 0)} times -> {n}" for name, by in shop_scans().items() for t, n in by.items() if n > kept["scans"][name].get(t, 0)]
    assert not over, "\n".join([*over, AGAIN])


def test_the_request_of_the_readme_reads_the_orders_once() -> None:
    """Its two facts, each read once however many cohorts and windows; the customers once more for the anchor each order joins."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    model = text.split('Engine.from_text("""')[1].split('"""')[0]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INT, first_order DATE); CREATE TABLE orders (customer_id INT, day DATE, amount DECIMAL(10, 2))")
    con.execute("INSERT INTO customers VALUES (1, '2026-01-05'); INSERT INTO orders VALUES (1, '2026-01-05', 100)")          # an empty table is planned away
    sql = Engine.from_text(model, con=con).sql({"measures": ["new_customers", "spend_per_customer@D30"], "by": ["cohort_month"], "as_of": "2026-03-29"})
    assert cost(sql, "duckdb").reads == scans(con, sql) == {"customers": 2, "orders": 1}


def test_a_second_read_a_cte_and_a_longer_text_are_told() -> None:
    """Counted by hand: `a` reads the orders once, though it is read twice itself; the join adds a read, the copy of `a` a CTE."""
    one = "WITH a AS (SELECT day, amount FROM orders) SELECT x.day, y.amount FROM a AS x JOIN a AS y ON x.day = y.day"
    assert cost(one, "duckdb") == Cost(len(one), 1, {"orders": 1})
    two = one + " JOIN shop.orders AS o ON o.day = x.day JOIN orders AS p ON p.day = x.day"
    assert cost(two, "duckdb").reads == {"orders": 2, "shop.orders": 1}
    assert cost(two, "duckdb").over(cost(one, "duckdb")) == ["orders read 1 times -> 2", "shop.orders read 0 times -> 1"]
    kept = Cost(10_000, 5, {"orders": 1})
    assert Cost(11_000, 6, {"orders": 1}).over(kept) == [] and Cost(300, 1, {}).over(Cost(100, 1, {})) == []
    assert Cost(11_001, 7, {"orders": 1}).over(kept) == ["10,000 characters -> 11,001", "5 CTEs -> 7"]


def test_a_saving_lost_is_over_the_budget(monkeypatch) -> None:
    """Two dimensions per visit counted by one GROUP BY: without that saving (savings.py) the orders are read once more, and no row of the answer changes."""
    request = {"measures": ["orders"], "by": ["visit_orders", "visit_refunds"], "as_of": AS_OF}
    kept = cost(sql_of(SHOP, request, "duckdb"), "duckdb")
    monkeypatch.setattr(savings, "OFF", frozenset({"values_together"}))
    assert f"orders read {kept.reads['orders']} times -> {kept.reads['orders'] + 1}" in cost(sql_of(SHOP, request, "duckdb"), "duckdb").over(kept)


def test_every_dialect_of_the_files_is_counted() -> None:
    for model in models():
        for name, by in budgets(model).items():
            assert by.keys() == DIALECTS.keys() and all(c.size > 0 for c in by.values()), name
