"""A draft of a model from a dbt project (`dbt import`): the manifest is written by hand here, in the shape dbt 1.12 writes, and the numbers of the draft are compared
with SQL by hand over the tables the project builds."""
from __future__ import annotations

import copy
import json
from typing import Any

import duckdb
import pytest

from maratus import Engine, build
from maratus.__main__ import main
from maratus.dbt import DbtError, from_dbt

TABLES = """
CREATE SCHEMA marts;
CREATE TABLE marts.dim_customers (customer_id INT, country VARCHAR, email VARCHAR, signed_up DATE);
INSERT INTO marts.dim_customers VALUES (1, 'DE', 'a@x', '2026-01-02'), (2, 'FR', 'b@x', '2026-01-20'), (3, 'DE', 'c@x', '2026-02-10');
CREATE TABLE marts.fct_orders (order_id INT, customer_id INT, buyer_id INT, seller_id INT, status VARCHAR, ordered_at DATE, shipped_at DATE, amount INT, is_gift BOOLEAN);
INSERT INTO marts.fct_orders VALUES (1, 1, 1, 2, 'paid', '2026-01-05', '2026-01-08', 100, true), (2, 1, 1, 3, 'returned', '2026-01-30', '2026-02-02', 50, false),
                                    (3, 2, 2, 1, 'paid', '2026-02-03', '2026-02-04', 30, true), (4, 3, 3, 1, 'paid', '2026-02-20', '2026-03-01', 45, true);
CREATE TABLE marts.fct_visits (visit_id INT, customer_id INT, day DATE);
INSERT INTO marts.fct_visits VALUES (1, 1, '2026-01-04'), (2, 2, '2026-01-31'), (3, 2, '2026-02-01'), (4, 3, '2026-02-15'), (5, 3, '2026-02-16');
"""


def node(name: str, **more: Any) -> dict[str, Any]:
    return {"unique_id": f"model.shop.{name}", "name": name, "resource_type": "model", "package_name": "shop", "database": "dev", "schema": "marts", "alias": name,
            "relation_name": f'"dev"."marts"."{name}"', "config": {"enabled": True, "materialized": "table"}, "columns": {}, "constraints": [], "time_spine": None, **more}


def checked(kind: str, on: str, column: str | None = None, where: str | None = None, severity: str = "ERROR", **kwargs: Any) -> dict[str, Any]:
    """A generic test as the manifest holds it: its arguments beside `model` and `column_name`."""
    return {"unique_id": f"test.shop.{kind}_{on}_{column}", "name": f"{kind}_{on}_{column}", "resource_type": "test", "package_name": "shop", "column_name": column, "attached_node": f"model.shop.{on}",
            "test_metadata": {"name": kind, "kwargs": {"model": f"{{{{ get_where_subquery(ref('{on}')) }}}}", "column_name": column, **kwargs}, "namespace": None},
            "config": {"enabled": True, "severity": severity, "where": where}}


def manifest(nodes: list[dict[str, Any]], **sections: list[dict[str, Any]]) -> dict[str, Any]:
    return {"metadata": {"dbt_schema_version": "https://schemas.getdbt.com/dbt/manifest/v12.json", "dbt_version": "1.12.8", "project_name": "shop", "adapter_type": "snowflake"},
            "nodes": {n["unique_id"]: n for n in nodes}, "sources": {}, **{k: {f"{k}.{x['name']}": x for x in v} for k, v in sections.items()}}


NODES = [
    node("dim_customers", description="one row per customer"), node("fct_orders"), node("fct_visits"), node("stg_orders", config={"materialized": "ephemeral"}), node("days", time_spine={"standard_granularity_column": "d"}),
    checked("unique", "dim_customers", "customer_id"), checked("unique", "dim_customers", "email"), checked("not_null", "dim_customers", "customer_id"),
    checked("unique", "fct_orders", "order_id"), checked("relationships", "fct_orders", "customer_id", to="ref('dim_customers')", field="customer_id"),
    checked("relationships", "fct_visits", "customer_id", to="ref('shop', 'dim_customers')", field="customer_id"),
    checked("accepted_values", "fct_orders", "status", values=["paid", "returned"]), checked("accepted_values", "dim_customers", "country", values=["DE", "FR"], severity="warn"),
]


def semantic(name: str, table: str, entities: list[tuple[str, str, str]], dimensions: list[dict[str, Any]], measures: list[dict[str, Any]], default: str | None = None) -> dict[str, Any]:
    return {"name": name, "resource_type": "semantic_model", "model": f"ref('{table}')", "depends_on": {"nodes": [f"model.shop.{table}"]}, "defaults": {"agg_time_dimension": default} if default else None,
            "entities": [{"name": n, "type": t, "expr": e} for n, t, e in entities], "dimensions": dimensions, "measures": measures, "primary_entity": None}


def time(name: str, expr: str | None = None, grain: str = "day") -> dict[str, Any]:
    return {"name": name, "type": "time", "expr": expr, "type_params": {"time_granularity": grain, "validity_params": None}}


def metric(name: str, kind: str, where: str | None = None, **params: Any) -> dict[str, Any]:
    return {"name": name, "type": kind, "label": name, "description": None, "type_params": params, "filter": {"where_filters": [{"where_sql_template": where}]} if where else None}


SEMANTIC = [
    semantic("customers", "dim_customers", [("customer", "primary", "customer_id")], [{"name": "country", "type": "categorical"}, time("signed_up"),
                                                                                    {"name": "region", "type": "categorical", "expr": "iff(country = 'DE', 'home', 'abroad')"}], []),
    semantic("orders", "fct_orders", [("order", "primary", "order_id"), ("customer", "foreign", "customer_id")],
             [time("ordered_at"), time("shipped_at"), {"name": "status", "type": "categorical", "description": "how the order ended"}],
             [{"name": "amount", "agg": "sum"}, {"name": "gifts", "agg": "sum_boolean", "expr": "is_gift"}, {"name": "orders_n", "agg": "count", "expr": "1"},
              {"name": "shipped_amount", "agg": "sum", "expr": "amount", "agg_time_dimension": "shipped_at"}, {"name": "typical", "agg": "percentile", "expr": "amount", "agg_params": {"percentile": 0.5}},
              {"name": "balance", "agg": "sum", "expr": "amount", "non_additive_dimension": {"name": "ordered_at", "window_choice": "max"}}], "ordered_at"),
    semantic("visits", "fct_visits", [("customer", "foreign", "customer_id")], [time("day")], [{"name": "visitors", "agg": "count_distinct", "expr": "customer_id"}]),
]
METRICS = [
    metric("revenue", "simple", measure={"name": "amount"}),
    metric("paid_at_home", "simple", "{{ Dimension('order__status') }} = 'paid' and {{ Dimension('customer__region') }} = 'home'", measure={"name": "amount"}),
    metric("per_visitor", "ratio", numerator={"name": "revenue"}, denominator={"name": "visitors_m"}),
    metric("visitors_m", "simple", measure={"name": "visitors"}),
    metric("paid_share", "ratio", numerator={"name": "revenue", "filter": {"where_filters": [{"where_sql_template": "{{ Dimension('order__status') }} = 'paid'"}]}}, denominator={"name": "revenue"}),
    metric("growth", "derived", expr="now - before", metrics=[{"name": "revenue", "alias": "now"}, {"name": "revenue", "alias": "before", "offset_window": {"count": 1, "granularity": "month"}}]),
    metric("revenue_30d", "cumulative", measure={"name": "amount"}, cumulative_type_params={"window": {"count": 30, "granularity": "day"}, "period_agg": "last"}),
    metric("largest", "simple", metric_aggregation_params={"semantic_model": "orders", "agg": "max", "expr": None}, expr="amount"),                      # as dbt 1.12 writes it
    metric("late", "simple", "{{ TimeDimension('order__ordered_at', 'day') }} > '2026-02-01'", measure={"name": "amount"}),
    metric("bought_after_visit", "conversion", conversion_type_params={"entity": "customer"}),
    metric("month_start", "derived", expr="revenue", metrics=[{"name": "revenue", "offset_to_grain": "month"}]),
]


@pytest.fixture(scope="module")
def db():
    con = duckdb.connect()
    con.execute(TABLES)
    yield con
    con.close()


def test_a_project_without_semantic_models(db):
    """Keys, joins and lists of values by the tests; the facts have their rows counted, and what dates the orders is asked."""
    nodes = copy.deepcopy(NODES)
    nodes[2]["config"]["event_time"] = "day"
    nodes[1]["columns"] = {c: {"name": c, "data_type": "DATE"} for c in ("ordered_at", "shipped_at")}
    d = from_dbt(manifest(nodes))
    assert d.model["tables"] == {
        "dim_customers": {"key": "customer_id", "source": "marts.dim_customers"}, "fct_orders": {"key": "order_id", "source": "marts.fct_orders", "joins": {"dim_customers": "customer_id"}},
        "fct_visits": {"source": "marts.fct_visits", "joins": {"dim_customers": "customer_id"}}}
    assert d.model["facts"] == {"fct_visits": {"date": "day"}} and set(d.model["measures"]) == {"fct_visits_count"}
    assert d.model["dimensions"] == {"status": {"table": "fct_orders", "values": ["paid", "returned"]}, "country": {"table": "dim_customers", "examples": ["DE", "FR"]}}     # `warn`: no closed list
    notes = "\n".join(d.notes)
    for said in ("table dim_customers: email is unique too; the key is customer_id", "table fct_orders: a fact by which of ordered_at, shipped_at?", "stg_orders: ephemeral", "what is summed is not said", "`entity`"):
        assert said in notes, said
    assert "days" not in notes                              # the time spine is dbt's own
    got = Engine(build(d.model), con=db).run({"measures": ["fct_visits_count"], "by": ["country"], "as_of": "2026-03-31"}).rows
    assert sorted(got) == [("DE", 3), ("FR", 2)]


def test_semantic_models_and_metrics_give_the_numbers_of_sql_by_hand(db):
    d = from_dbt(manifest(NODES, semantic_models=SEMANTIC, metrics=METRICS))
    e = Engine(build(d.model), con=db)
    assert e.check().ok
    q = {"by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-03-31"}
    got = e.run({**q, "measures": ["revenue", "paid_at_home", "visitors_m", "per_visitor", "paid_share", "growth", "largest", "gifts", "orders_n", "shipped_amount", "typical"]}).rows
    want = db.execute("""
        WITH m AS (SELECT DATE '2026-01-01' AS m UNION ALL SELECT DATE '2026-02-01'), o AS (SELECT *, CAST(date_trunc('month', ordered_at) AS DATE) AS m FROM marts.fct_orders JOIN marts.dim_customers USING (customer_id)),
             s AS (SELECT m, sum(amount) AS r, sum(amount) FILTER (status = 'paid' AND country = 'DE') AS home, sum(amount) FILTER (status = 'paid') AS paid, max(amount) AS top,
                          count(*) FILTER (is_gift) AS gifts, count(*) AS n, median(amount) AS mid FROM o GROUP BY m)
        SELECT m, r, home, v, r / v, paid / r, r - coalesce(lag(r) OVER (ORDER BY m), 0), top, gifts, n, (SELECT coalesce(sum(amount), 0) FROM marts.fct_orders WHERE date_trunc('month', shipped_at) = m), mid
        FROM m JOIN s USING (m) JOIN (SELECT date_trunc('month', day) AS m, count(DISTINCT customer_id) AS v FROM marts.fct_visits GROUP BY 1) USING (m) ORDER BY m""").fetchall()
    assert [tuple(map(str, r[:1])) + tuple(round(float(x), 6) for x in r[1:]) for r in got] == [tuple(map(str, r[:1])) + tuple(round(float(x), 6) for x in r[1:]) for r in want]
    assert want[0][1:4] == (150, 100, 2) and want[1][1:4] == (75, 45, 2) and want[1][10] == 80                       # the two joins, the filters and the second date tell themselves apart
    assert e.run({"measures": ["revenue_30d"], "by": ["day"], "period": ["2026-02-20", "2026-02-20"], "as_of": "2026-03-31"}).rows[0][1] == 125      # from 22 January: orders 2, 3, 4
    assert sorted(e.run({"measures": ["revenue"], "by": ["region"], "as_of": "2026-03-31"}).rows) == [("abroad", 30), ("home", 195)]            # Snowflake's iff


def test_what_is_not_taken_is_said():
    d = from_dbt(manifest(NODES, semantic_models=SEMANTIC, metrics=METRICS))
    notes = "\n".join(d.notes)
    for said in ("measure orders.balance: a level, taken on the last ordered_at of a period", "metric late: its filter reads TimeDimension('order__ordered_at')", "metric bought_after_visit: a conversion within a window: a funnel",
                 "metric month_start: reads revenue at the start of the month"):
        assert said in notes, said
    assert {"balance", "late", "bought_after_visit", "month_start"}.isdisjoint(d.model["measures"])
    assert d.model["dimensions"]["status"] == {"table": "fct_orders", "values": ["paid", "returned"], "description": "how the order ended"}
    assert d.model["facts"]["orders"] == {"table": "fct_orders", "date": "ordered_at", "dates": {"shipped_at": "shipped_at"}}


def test_a_join_nobody_proves_is_not_read():
    """A join by a column that repeats multiplies rows: the project has to say it is unique."""
    nodes = [n for n in NODES if n["name"] != "unique_dim_customers_customer_id"]
    d = from_dbt(manifest(nodes))
    assert "joins" not in d.model["tables"]["fct_orders"] and any("the key of dim_customers is email" in n for n in d.notes)
    d = from_dbt(manifest([n for n in nodes if n["name"] != "unique_dim_customers_email"]))
    assert "joins" not in d.model["tables"]["fct_orders"] and any("nothing says customer_id is unique in dim_customers" in n for n in d.notes)
    part = [n for n in nodes if n["name"] != "unique_dim_customers_email"] + [checked("unique", "dim_customers", "customer_id", where="country = 'DE'")]
    assert any("where country = 'DE' makes no key" in n for n in from_dbt(manifest(part)).notes)


def test_constraints_roles_and_two_ways_to_a_table(db):
    """Two columns that point to the customers are two roles; the customers reached through the visit too are reached in two ways, and one of them is left out."""
    keys = {"customer_id": {"name": "customer_id", "constraints": [{"type": "primary_key"}, {"type": "not_null"}]}}
    to = {"to": '"dev"."marts"."dim_customers"', "to_columns": ["customer_id"]}
    nodes = [node("dim_customers", columns=keys),
             node("fct_orders", columns={c: {"name": c, "constraints": [{"type": "foreign_key", **to}]} for c in ("buyer_id", "seller_id")},
                  constraints=[{"type": "primary_key", "columns": ["order_id", "customer_id"]}], config={"materialized": "table", "event_time": "ordered_at"}),
             node("fct_visits", constraints=[{"type": "foreign_key", "columns": ["customer_id"], **to}, {"type": "primary_key", "columns": ["visit_id"]}]),
             checked("relationships", "fct_visits", "visit_id", to="ref('fct_orders')", field="order_id"), checked("accepted_values", "dim_customers", "country", values=["DE", "FR"])]
    d = from_dbt(manifest(nodes))
    assert d.model["tables"]["fct_orders"]["joins"] == {"buyer": "buyer_id", "seller": "seller_id"} and d.model["tables"]["buyer"] == {"table": "dim_customers", "key": "customer_id"}
    assert any("unique by order_id and customer_id together" in n for n in d.notes) and any("nothing says order_id is unique in fct_orders" in n for n in d.notes)
    got = Engine(build(d.model), con=db).run({"measures": ["fct_orders_count"], "by": ["seller__country"], "as_of": "2026-03-31"}).rows
    assert sorted(got) == db.execute("SELECT country, count(*) FROM marts.fct_orders JOIN marts.dim_customers c ON c.customer_id = seller_id GROUP BY 1 ORDER BY 1").fetchall()
    nodes[1]["constraints"] = [{"type": "primary_key", "columns": ["order_id"]}]
    nodes[1]["columns"] = {"buyer_id": {"name": "buyer_id", "constraints": [{"type": "foreign_key", **to}]}}
    nodes[2]["config"] = {"event_time": "day"}
    d = from_dbt(manifest(nodes))
    left = [n for n in d.notes if n.startswith("join fct_")]
    assert len(left) == 1 and "not read" in left[0] and build(d.model)


@pytest.mark.parametrize("expr", ["(select max(email) from marts.dim_customers)", "read_text('C:/secret')", "{{ var('x') }}", "amount) or (1 = 1"])
def test_its_sql_is_data_from_elsewhere(expr):
    """An expression may hold what one of a document read untrusted may; the rest is left out with its name."""
    semantics = copy.deepcopy(SEMANTIC)
    semantics[1]["measures"] = [{"name": "amount", "agg": "sum", "expr": expr}, {"name": "orders_n", "agg": "count", "expr": "1"}]
    d = from_dbt(manifest(NODES, semantic_models=semantics, metrics=METRICS[:1]))
    assert "revenue" not in d.model["measures"] and "orders_n" in d.model["measures"] and any(n.startswith("metric revenue: ") for n in d.notes)


def test_the_command_and_what_is_no_manifest(tmp_path, capsys):
    path, out = tmp_path / "manifest.json", tmp_path / "model.yaml"
    noted = manifest(NODES, semantic_models=SEMANTIC, metrics=METRICS)
    noted["metrics"]["metrics.late"]["name"] = "late\nmeasures: {x: 1}"           # a name cannot leave its comment
    path.write_text(json.dumps(noted), encoding="utf-8")
    assert main(["dbt", "import", str(path), "--out", str(out)]) == 0 and "metric late" in capsys.readouterr().err
    assert "revenue" in Engine.from_file(out).model.measures
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# A draft from a dbt project") and "\nmeasures: {x: 1}" not in text
    for bad, said in (("{}", "no manifest"), ("[1]", "no manifest"), ("{", "not valid JSON"), ('{"semantic_models": [], "project_configuration": {}}', "give target/manifest.json")):
        path.write_text(bad, encoding="utf-8")
        assert main(["dbt", "import", str(path)]) == 2 and said in capsys.readouterr().err
    with pytest.raises(DbtError, match="nothing of a model"):
        from_dbt(manifest([node("a")]))
