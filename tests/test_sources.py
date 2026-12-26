"""`source:` names the physical table behind a model table (a table's entry or a fact's): one to three identifier
parts, never a query or a path; joins, the profile, check_keys, contracts, rollups, invariants, reconcile, extends and
describe read it; imported Ossie models carry it and run from the command line; the model's own names stay in requests,
notes and errors."""
from __future__ import annotations

import copy
import datetime as dt
import json
from decimal import Decimal

import duckdb
import pytest
import yaml
from conftest import BACKENDS, DATA, MODEL, TABLES, known

from maratus import Engine, ModelError, build, load
from maratus.__main__ import main
from maratus.osi import from_osi, to_osi


def _raw(schema: str = "src_phys") -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    roles = {"acq_campaigns", "acq_agencies"}
    for t in list(raw["tables"]):
        if t not in roles:
            raw["tables"][t] = {**raw["tables"][t], "source": f"{schema}.{t}"}
    for name, v in list(raw["facts"].items()):
        if "changes" in v or v.get("table", name) in raw["tables"]:
            continue
        raw["tables"][v.get("table", name)] = {"source": f"{schema}.{v.get('table', name)}"}
    return raw


@pytest.fixture(scope="module")
def layered(con):
    con.execute("CREATE SCHEMA IF NOT EXISTS src_phys")
    for t in [*TABLES, "exposures", "checkouts"]:
        con.execute(f"CREATE OR REPLACE VIEW src_phys.{t} AS SELECT * FROM main.{t}")
    return build(_raw()), con


def test_source_on_a_table_and_on_a_fact(layered):
    model, _ = layered
    assert model.physical["customers"] == "src_phys.customers"
    assert model.physical["orders"] == "src_phys.orders"
    assert model.source("acq_campaigns") == "campaigns"
    assert model.physical.get("campaigns") == "src_phys.campaigns"


def test_source_is_quoted_for_each_dialect():
    raw = {"name": "m", "tables": {"orders": {"source": "Src.Orders"}},
           "facts": {"orders": {"table": "orders", "date": "order_date"}},
           "measures": {"n": {"fact": "orders", "agg": "count"}}}
    model = build(raw)
    for dialect in BACKENDS:
        sql = Engine(model, dialect=dialect).compile({"measures": ["n"], "as_of": "2026-01-01"}).sql
        if dialect == "mssql":
            assert "[Src].[Orders]" in sql
        elif dialect == "oracle":
            assert any(part in sql for part in ("Src.Orders", "SRC.ORDERS", '"Src"."Orders"', '"SRC"."ORDERS"'))
        else:
            assert '"Src"."Orders"' in sql


@pytest.mark.parametrize("bad", ["orders; DROP TABLE x", "read_csv('x.csv')", "read_parquet('x.parquet')", "a/b", "../orders",
                                 "a.b.c.d", "a..b", "1abc", "orders ", "orders\n", "sch.orders;x", '"orders', "(SELECT 1)", "orders.x()", "Sales 2024", '"sales.csv"', '"data/sales"', '"a""b"', 'main."x', '""'])
def test_a_source_must_be_a_table_name(bad):
    for where in ("table", "fact"):
        if where == "table":
            raw = {"name": "m", "tables": {"orders": {"source": bad}},
                   "facts": {"orders": {"table": "orders", "date": "order_date"}},
                   "measures": {"n": {"fact": "orders", "agg": "count"}}}
        else:
            raw = {"name": "m", "tables": {"orders": {"source": bad}}, "facts": {"orders": {"date": "order_date"}},
                   "measures": {"n": {"fact": "orders", "agg": "count"}}}
        with pytest.raises(ModelError, match="source: expected a table name"):
            build(raw)


@pytest.mark.parametrize("good", ["orders", "sales.orders", "lake.sales.orders", "sales.o$1", '"Sales 2024"', 'main."Sales (2024)"', "Продажи"])
def test_source_parts_one_to_three_identifiers(good):
    raw = {"name": "m", "tables": {"orders": {"source": good}}, "facts": {"orders": {"date": "order_date"}},
           "measures": {"n": {"fact": "orders", "agg": "count"}}}
    assert build(raw).physical["orders"] == good


def test_a_source_is_written_on_the_table_not_on_the_fact():
    raw = {"name": "m", "facts": {"orders": {"source": "b.orders", "date": "order_date"}},
           "measures": {"n": {"fact": "orders", "agg": "count"}}}
    with pytest.raises(ModelError, match="fact orders: `source` is now `source` of the table in `tables"):
        build(raw)


def _close(got, want):
    got = [tuple(float(v) if isinstance(v, (float, Decimal)) else v for v in r) for r in got]
    want = [tuple(float(v) if isinstance(v, (float, Decimal)) else v for v in r) for r in want]
    got.sort(key=lambda r: repr(tuple(round(v, 4) if isinstance(v, float) else v for v in r)))
    want.sort(key=lambda r: repr(tuple(round(v, 4) if isinstance(v, float) else v for v in r)))
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert all(a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, float) else a == b for a, b in zip(g, w)), (g, w)


def test_everything_that_names_a_table_uses_source(layered):
    model, con = layered
    engine = Engine(model, con=con, profile_seconds=0)
    query = {"measures": ["revenue", "orders"], "by": ["country"], "as_of": "2026-03-20"}
    got = con.execute(engine.compile(query).sql).fetchall()
    want = known(con, "2026-03-20").execute("""
        SELECT c.country, sum(o.amount), count(o.order_id) FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id
        GROUP BY 1 ORDER BY 1""").fetchall()
    _close(got, want)
    assert engine.check().ok
    assert engine.reconcile(con).ok
    assert engine.invariants(con, request={"as_of": "2026-03-20"}, measures=["revenue"], only=["total = groups"]).ok
    report = engine.contracts(con, only="keys", today=dt.date(2026, 3, 21), now=dt.datetime(2026, 3, 21, tzinfo=dt.UTC), budget=10)
    assert report.ok, report
    profile = engine.read_profile(con, full=True)
    assert profile.keys                                # the keys are read through the source
    assert "src_phys" not in engine.describe()
    raw = _raw()
    raw["rollups"] = {"orders_by_day": {"measures": ["revenue", "orders"], "dimensions": ["country"], "grain": "day"}}
    rolled = build(raw)
    sql = Engine(rolled).rollup_sql("orders_by_day", "2026-03-20")
    assert '"src_phys"."orders"' in sql and '"src_phys"."customers"' in sql
    assert "src_phys" not in json.dumps(Engine(rolled).catalog())


def test_extends_keeps_the_source_and_map_renames_a_plain_one(tmp_path):
    (tmp_path / "base.yaml").write_text("""
name: base
tables:
  orders: {key: order_id, source: raw.orders}
facts:
  orders: {table: orders, date: order_date}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
""", encoding="utf-8")
    (tmp_path / "child.yaml").write_text("extends: base.yaml\n", encoding="utf-8")
    assert load(tmp_path / "child.yaml").physical == {"orders": "raw.orders"}
    (tmp_path / "named.yaml").write_text("""
name: named
tables:
  orders: {key: order_id, source: orders}
facts:
  orders: {table: orders, date: order_date}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
""", encoding="utf-8")
    (tmp_path / "mapped.yaml").write_text("extends: named.yaml\nmap: {orders: my_orders}\n", encoding="utf-8")
    assert load(tmp_path / "mapped.yaml").physical == {"my_orders": "my_orders"}


def test_an_imported_model_carries_source_and_runs_from_the_command_line(tmp_path, capsys):
    doc = to_osi(MODEL).document
    for d in doc["datasets"]:
        if d["name"] in ("orders", "customers", "campaigns", "ad_spend", "events", "subscriptions", "tickets", "wallet",
                         "fx_rates", "price_tags", "calendar", "products", "product_categories", "categories", "plans",
                         "agencies", "customer_segments", "currencies", "checkouts"):
            d["source"] = f"shop.{d['source']}"
    doc = copy.deepcopy(doc)
    read = from_osi(doc, extension=False)
    assert read.tables == {}
    assert read.model["tables"]["orders"]["source"] == "shop.orders"
    assert read.model["tables"]["customers"]["source"] == "shop.customers"
    assert read.model["tables"]["campaigns"]["source"] == "shop.campaigns"
    path = tmp_path / "imported.yaml"
    path.write_text(read.yaml(), encoding="utf-8")
    model = load(path)
    assert model.physical["orders"] == "shop.orders"
    con = duckdb.connect()
    con.execute("CREATE SCHEMA shop")
    con.execute(DATA)
    for t in [*TABLES, "exposures", "checkouts"]:
        con.execute(f"CREATE OR REPLACE VIEW shop.{t} AS SELECT * FROM main.{t}")
    engine = Engine.from_file(path, con=con)
    got = con.execute(engine.compile({"measures": ["revenue"], "as_of": "2026-03-20"}).sql).fetchall()
    _close(got, known(con, "2026-03-20").execute("SELECT sum(amount) FROM orders").fetchall())
    assert main(["describe", str(path)]) == 0
    assert "Measures of the model" in capsys.readouterr().out
    tiny = {"version": "0.3.0.dev0", "name": "tiny", "datasets": [{
        "name": "orders", "source": "shop.orders", "primary_key": ["order_id"],
        "fields": [{"name": "order_id", "expression": {"sql": "order_id"}},
                   {"name": "order_date", "expression": {"sql": "order_date"}, "dimension": {"is_time": True}},
                   {"name": "amount", "expression": {"sql": "amount"}}],
        "metrics": [{"name": "revenue", "expression": {"sql": "SUM(amount)"}}]}]}
    tiny_read = from_osi(tiny)
    assert tiny_read.tables == {} and tiny_read.model["tables"]["orders"]["source"] == "shop.orders"
    tiny_path = tmp_path / "tiny.yaml"
    tiny_path.write_text(tiny_read.yaml(), encoding="utf-8")
    dbfile = tmp_path / "imported.duckdb"
    fcon = duckdb.connect(str(dbfile))
    fcon.execute(DATA)
    fcon.execute("CREATE SCHEMA shop")
    fcon.execute("CREATE OR REPLACE VIEW shop.orders AS SELECT * FROM main.orders")
    fcon.close()
    assert main(["check", str(tiny_path), str(dbfile)]) == 0
    assert "problem:" not in capsys.readouterr().out
