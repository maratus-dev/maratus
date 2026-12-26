"""Tables given by SQL (`sql:` on a table of the model): a SELECT over other tables of the model where a view would be. The five
orders and four refunds below are counted by hand, and the plausible wrong answer beside each number differs."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, QueryError, build

D = dt.date
# Order 1 is refunded twice, order 3 in full; a refund names an order nobody has (9); order 4 has no customer.
SHOP = """
CREATE TABLE orders AS SELECT * FROM (VALUES
    (1, 'a', DATE '2026-03-01', 100.0), (2, 'a', DATE '2026-03-02', 50.0), (3, 'b', DATE '2026-03-02', 80.0),
    (4, NULL, DATE '2026-03-03', 40.0), (5, 'b', DATE '2026-03-03', 60.0)) t(order_id, customer, day, amount);
ALTER TABLE orders ALTER amount TYPE DOUBLE;
CREATE TABLE refunds AS SELECT * FROM (VALUES
    (1, DATE '2026-03-02', 30.0), (1, DATE '2026-03-05', 20.0), (3, DATE '2026-03-04', 80.0), (9, DATE '2026-03-04', 5.0)) t(order_id, day, amount);
ALTER TABLE refunds ALTER amount TYPE DOUBLE;
"""
NETS = """
WITH back AS (SELECT order_id, sum(amount) AS amount, count(*) AS times FROM {refunds} GROUP BY order_id)
SELECT o.order_id, o.customer, o.day, o.amount - coalesce(b.amount, 0) AS net, coalesce(b.times, 0) AS times  -- one row per order
FROM {orders} AS o LEFT JOIN back AS b ON b.order_id = o.order_id
"""
RAW = {
    "tables": {"orders": {}, "refunds": {}, "nets": {"sql": NETS, "key": "order_id"},
               "buyers": {"sql": "SELECT customer, min(day) AS first_day, count(*) AS n FROM {orders} WHERE customer IS NOT NULL GROUP BY customer", "key": "customer"}},
    "entity": {"table": "buyers", "key": "customer", "anchor": "first_day"},
    "facts": {"nets": {"table": "nets", "date": "day", "entity": "customer"}, "refunds": {"table": "refunds", "date": "day", "joins": {"nets": "order_id"}},
              "orders": {"table": "orders", "date": "day", "entity": "customer"}},
    "dimensions": {"kept": {"table": "nets", "expr": "CASE WHEN net = 0 THEN 'nothing' WHEN times > 0 THEN 'part' WHEN times = 0 THEN 'all' END"}, "bought": {"table": "buyers", "expr": "n"}},
    "measures": {"net": {"fact": "nets", "agg": "sum", "expr": "net"}, "orders": {"fact": "nets", "agg": "count"}, "typical": {"fact": "nets", "agg": "median", "expr": "net"},
                 "refunded": {"fact": "refunds", "agg": "sum", "expr": "amount"}, "sold": {"fact": "orders", "agg": "sum", "expr": "amount"}},
}
DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"]


@pytest.fixture(scope="module")
def shop():
    con = duckdb.connect()
    con.execute(SHOP)
    return con


def changed(name: str, **keys) -> dict:
    raw = copy.deepcopy(RAW)
    raw["tables"][name] = {k: v for k, v in {**raw["tables"].get(name, {}), **keys}.items() if v is not None}
    return raw


def run(con, q, raw=RAW, **kwargs):
    return list(Engine(build(raw), con=con, **kwargs).run({"as_of": "2026-03-31", **q}).rows)


def test_the_net_of_an_order_counted_by_hand(shop):
    """Nets 50, 50, 0, 40, 60: five orders, 200 in all, 50 the median. The orders joined to the refunds without the query count order 1
    twice (6 orders, 300); sales less refunds by day give 100, 100, 100, -85, -20, and 195 with the refund of nobody's order."""
    assert run(shop, {"measures": ["net", "orders", "typical"]}) == [(200.0, 5, 50.0)]
    assert run(shop, {"measures": ["net"], "by": ["day"]}) == [(D(2026, 3, 1), 50.0), (D(2026, 3, 2), 50.0), (D(2026, 3, 3), 100.0)]


def test_it_is_joined_filtered_and_the_entity_s_as_any_table_is(shop):
    """The refunds by what was kept of their order; the first two days of each customer: a 100 (from 1 March), b 60 (from the 2nd)."""
    assert run(shop, {"measures": ["refunded", "orders"], "by": ["kept"]}) == [("all", 0.0, 3), ("nothing", 80.0, 1), ("part", 50.0, 1), (None, 5.0, 0)]
    assert run(shop, {"measures": ["net"], "filters": {"kept": ["part", "nothing"]}}) == [(50.0,)]
    assert run(shop, {"measures": ["net@D2"], "by": ["cohort_day"]}) == [(D(2026, 3, 1), 100.0), (D(2026, 3, 2), 60.0)]
    assert run(shop, {"measures": ["net"], "by": ["bought"]}) == [(2, 160.0), (None, 40.0)]


def test_as_of_does_not_reach_inside_and_the_answer_says_so(shop):
    """As of 2 March three orders are read, and the query has already taken off the refunds of the 4th and the 5th: 100, not the 200
    known that day (70 + 50 + 80). Said for a past day only, and not of a query that takes the rows of one table as they are."""
    engine = Engine(build(RAW), con=shop)
    past = engine.run({"measures": ["net"], "as_of": "2026-03-02"})
    assert list(past.rows) == [(100.0,)]
    said = [n for n in past.notes if n.code == "SQL_AS_OF_NOW"]
    assert len(said) == 1 and "nets: made by the model's SQL" in str(said[0]) and "2026-03-02" in str(said[0])
    assert not [n for n in engine.run({"measures": ["net"]}).notes if n.code == "SQL_AS_OF_NOW"]
    assert not [n for n in engine.run({"measures": ["sold"], "as_of": "2026-03-02"}).notes if n.code == "SQL_AS_OF_NOW"]
    plain = changed("nets", sql="SELECT order_id, customer, day, amount AS net, 0 AS times FROM {orders} WHERE amount > 40")
    assert not build(plain).queries["nets"].gathers
    assert not [n for n in Engine(build(plain), con=shop).run({"measures": ["net"], "as_of": "2026-03-02"}).notes if n.code == "SQL_AS_OF_NOW"]


REQUESTS = [
    {"measures": ["net", "orders", "refunded"], "by": ["day"], "totals": True},
    {"measures": ["net@D2", "typical", "refunded"], "by": ["cohort_day"], "totals": True},
    {"measures": ["refunded", "net", "sold"], "by": ["kept", "month"]},
    {"measures": ["net", "net@shift(-1, day)"], "by": ["day"], "period": ["2026-03-01", "2026-03-04"], "fill": True},
]


def test_the_reference_agrees(shop):
    model = build(RAW)
    for q in REQUESTS:
        for as_of in ("2026-03-02", "2026-03-31"):
            got = Engine(model, con=shop).run({**q, "as_of": as_of}).rows
            want = Evaluator(with_roles(model), shop).answer({**q, "as_of": as_of})
            assert [r[:len(w)] for r, w in zip(got, want, strict=True)] == want, (q, as_of)


def test_the_key_the_columns_and_the_tables_are_checked(shop):
    """The declared key is counted in the data as any table's: joined without the grouping, order 1 is there twice."""
    assert Engine(build(RAW), con=shop).check().problems == ()
    twice = changed("nets", sql="SELECT o.*, o.amount - coalesce(r.amount, 0) AS net, 1 AS times FROM {orders} o LEFT JOIN {refunds} r USING (order_id)")
    engine = Engine(build(twice), con=shop)
    assert any("nets" in p and "order_id" in p for p in engine.check().problems)
    assert "KEY_READ_ONCE" in [n.code for n in engine.run({"measures": ["refunded"], "by": ["kept"], "as_of": "2026-03-31"}).notes]
    broken = changed("nets", sql=NETS.replace("o.customer", "o.client AS customer"))
    problems = Engine(build(broken), con=shop, check_keys=False).check().problems
    assert len(problems) == 1 and "table nets (its sql) cannot be read" in problems[0]


def test_what_changes_the_tables_reaches_inside(shop):
    """The table a request or an engine reads in place of another is read by the query too: its rows known by a moment, a file, a role."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["refunds"]["loaded_at"] = "CAST(day AS TIMESTAMP)"
    q = {"measures": ["net"], "known_as_of": "2026-03-01"}       # up to the midnight that ends the day: what the 2nd loaded at 00:00 is known
    with pytest.raises(QueryError, match="made by its sql from refunds, orders|made by its sql from orders, refunds"):
        run(shop, q, raw)
    raw["facts"]["orders"]["loaded_at"] = "CAST(day AS TIMESTAMP)"
    assert run(shop, q, raw) == [(200.0,)]                       # orders 1 to 3 and the refund of 30: 70 + 50 + 80
    assert run(shop, {"measures": ["net"]}, tables={"refunds": "(SELECT * FROM refunds WHERE order_id <> 3)"}) == [(280.0,)]
    raw = copy.deepcopy(RAW)
    raw["tables"] |= {"returns": {"table": "refunds", "key": "order_id"}, "net_of": {"table": "nets", "key": "order_id"}}
    raw["tables"]["nets"]["sql"] = NETS.replace("{refunds}", "{returns}")
    raw["facts"]["refunds"]["joins"] = {"net_of": "order_id"}
    assert run(shop, {"measures": ["refunded"], "by": ["net_of__kept"]}, raw) == [("nothing", 80.0), ("part", 50.0), (None, 5.0)]


def test_a_caveat_of_a_table_it_reads_is_said(shop):
    raw = copy.deepcopy(RAW)
    raw["facts"]["refunds"]["caveat"] = "no refunds of the till"
    notes = Engine(build(raw), con=shop).run({"measures": ["net"], "as_of": "2026-03-31"}).notes
    assert any(n.code == "CAVEAT" and "no refunds of the till" in str(n) for n in notes)
    assert not any(n.code == "CAVEAT" for n in Engine(build(raw), con=shop).run({"measures": ["sold"], "as_of": "2026-03-31"}).notes)


def test_groups_and_unions_of_it_and_a_calendar(shop):
    raw = copy.deepcopy(RAW)
    raw["tables"] |= {"people": {"groups": {"of": "nets", "per": "customer", "columns": {"best": {"agg": "max", "expr": "net"}}}},
                      "lines": {"union": {"columns": ["day", "amount"], "parts": {"nets": {"columns": {"amount": "net"}}, "refunds": {}}}},
                      "days": {"sql": "SELECT CAST(DATE '2026-03-01' + to_days(CAST(n AS INTEGER)) AS DATE) AS day FROM range(4) AS r(n)"},
                      "top": {"sql": "SELECT customer, best FROM {people} WHERE best > 50"}}
    raw["facts"] |= {"lines": {"table": "lines", "date": "day"}, "days": {"table": "days", "date": "day"}, "top": {"table": "top"}}
    raw["measures"] |= {"lined": {"fact": "lines", "agg": "sum", "expr": "amount"}, "days": {"fact": "days", "agg": "count"}, "top": {"fact": "top", "agg": "count"}}
    assert run(shop, {"measures": ["lined", "days", "top"]}, raw) == [(335.0, 4, 1)]           # 200 of nets and 135 of refunds; b's best is 60, a's 50


def test_sessions_of_its_rows_and_of_a_table_it_reads(shop):
    """A pause of a day between a customer's orders: a's two are one session, b's two another, over the query's rows as over the table's."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["nets"]["sessions"] = {"spree": "1 day"}
    raw["facts"]["orders"]["sessions"] = {"visit": "12 hours"}
    raw["tables"]["visits"] = {"sql": "SELECT visit, sum(amount) AS worth FROM {orders} WHERE visit IS NOT NULL GROUP BY visit", "key": "visit"}
    raw["facts"]["visits"] = {"table": "visits"}
    raw["measures"] |= {"sprees": {"fact": "nets", "agg": "count_distinct", "expr": "spree"}, "best_visit": {"fact": "visits", "agg": "max", "expr": "worth"}}
    q = {"measures": ["sprees", "best_visit"]}
    assert run(shop, q, raw) == [(2, 100.0)]                        # apart by more than 12 hours each order is a visit: the best is 100, not a's 150
    assert Evaluator(with_roles(build(raw)), shop).answer({**q, "as_of": "2026-03-31"}) == [(2, 100.0)]


def test_an_experiment_whose_exposures_and_entity_are_given_by_sql(shop):
    """Exposures made by a query that reads the entity's table, itself a query: each customer in its variant, no table read through itself."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["seen"] = {"sql": "SELECT customer, CASE WHEN n = 2 AND customer = 'a' THEN 'old' ELSE 'new' END AS variant, CAST(first_day AS TIMESTAMP) AS at FROM {buyers}"}
    raw["experiments"] = {"price": {"table": "seen", "entity": "customer", "variant": "variant", "exposed": "at", "control": "old", "split": {"old": 0.5, "new": 0.5}}}
    got = Engine(build(raw), con=shop).run({"experiment": "price", "measures": ["net"], "as_of": "2026-03-31"})
    assert {r["price"]: r["net"] for r in got.dicts()} == {"old": 100.0, "new": 60.0}


def test_a_map_an_export_and_an_untrusted_document(shop):
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    shop.execute("CREATE OR REPLACE TABLE sales AS SELECT * FROM orders")
    q = {"measures": ["net", "refunded"], "by": ["kept"], "as_of": "2026-03-31"}
    want = Engine(build(RAW), con=shop).run(q).rows
    mapped, _ = apply_map(changed("buyers", sql="SELECT orders.customer, min(orders.day) AS first_day, count(*) AS n FROM {orders} GROUP BY orders.customer"), {"orders": "sales"})
    assert "{sales}" in mapped["tables"]["nets"]["sql"] and Engine(build(mapped), con=shop).run(q).rows == want
    with pytest.raises(ModelError, match="table buyers reads it in SQL|table nets reads it in SQL"):
        apply_map(RAW, {"orders.amount": "total"})
    exported = to_osi(RAW)
    assert any("nets" in n and "given by SQL" in n for n in exported.notes) and "nets" not in [d["name"] for d in exported.document["datasets"]]
    assert Engine(build(from_osi(exported.document, trust=True).model), con=shop).run(q).rows == want
    read = from_osi(exported.document)                                      # untrusted: no query, nor anything that would read a table of its name
    assert set(read.model["tables"]) <= {"orders", "refunds"} and "nets" not in read.model["facts"] and "entity" not in read.model
    assert "kept" not in read.model.get("dimensions", {}) and "joins" not in str(read.model["facts"].get("refunds", {}).get("joins") or "")
    assert any(n.startswith("table nets: sql:") for n in read.notes) and any(n.startswith("entity: left out") for n in read.notes)


def test_no_query_of_an_untrusted_document_whatever_reads_it():
    """A fact named as the table, a role of it, a part of a union without a mapping: each would read a table of that name in the database."""
    from maratus.osi.untrusted import clean_model
    model, notes = clean_model({"tables": {"x": {"sql": ["SELECT 1"]}, "y": {"table": "x", "key": "id"}, "z": {"union": {"columns": ["id"], "parts": {"x": None, "w": None}}}},
                                "entities": {"org": {"table": "x", "key": "id"}}, "facts": {"x": {"date": "day"}, "w": {"date": "day", "joins": {"y": "id"}}}})
    assert model == {"tables": {}, "entities": {}, "facts": {"w": {"date": "day", "joins": {}}}}
    assert len(notes) == 6


def test_compiles_for_every_database():
    """SQL for each of the seven databases, no database needed; SQL Server takes no WITH inside FROM and no ORDER BY there."""
    for dialect in DIALECTS:
        sql = Engine(build(RAW), dialect=dialect).compile({"measures": ["net@D2", "typical", "refunded"], "by": ["cohort_month", "kept"], "totals": True, "as_of": "2026-03-31"}).sql
        assert "times" in sql and "{" not in sql, dialect
        assert dialect != "mssql" or "(WITH" not in sql.replace("\n", "").replace("( ", "(")


@pytest.mark.parametrize("sql, says", [
    ("SELECT order_id FROM orders", "reads orders, which is not in braces"),
    ("SELECT order_id FROM {orders} JOIN lake.sales.refunds USING (order_id)", "reads lake.sales.refunds"),
    ("SELECT * FROM read_csv('secret.csv')", "is not in braces"),
    ("SELECT * FROM {order}", "did you mean {orders}?"),
    ("SELECT * FROM {nets}", "made of itself"),
    ("SELECT * FROM {orders} WHERE day <= {as_of}", "as_of does not reach inside"),
    ("SELECT order_id, sum(amount) FROM {orders} GROUP BY order_id", "give the column SUM(amount) a name"),
    ("SELECT order_id, amount AS Order_ID FROM {orders}", "two columns are named order_id"),
    ("SELECT order_id, random() AS r FROM {orders}", "gives other rows each time"),
    ("SELECT 1 AS a; DROP TABLE orders", "expected one SELECT"),
    ("DELETE FROM {orders}", "expected one SELECT"),
    ("SELECT order_id, customer, day, amount AS net FROM {orders}", "times is no column of nets, a table given by SQL"),
    ("", "expected one SELECT"),
])
def test_refused_when_the_model_is_loaded(sql, says):
    with pytest.raises(ModelError) as e:
        build(changed("nets", sql=sql))
    assert says in str(e.value) and "nets" in str(e.value)


@pytest.mark.parametrize("key, value", [("source", "raw.nets"), ("table", "orders"), ("groups", {"of": "orders", "per": "order_id"}), ("union", {"columns": ["a"], "of": {"orders": {}, "refunds": {}}})])
def test_what_it_cannot_have(key, value):
    with pytest.raises(ModelError, match=f"`{key}` does not go with `sql`|`sql` does not go with `{key}`"):
        build(changed("nets", key=None, **{key: value}))
