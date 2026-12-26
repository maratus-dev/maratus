"""Apache Ossie documents: the shop's model written as one and read back (with this library's extension: the same model
and the same SQL; from the core alone: the same numbers for what the core holds), and documents written here by hand
over the shop's tables, read as models whose answers are compared with SQL written by hand. The documents below are
this suite's own, not the specification's examples. Nothing here comes from a real system."""
from __future__ import annotations

import copy
import json
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from conftest import MODEL, known, shop_engine

from maratus import Engine, build, load
from maratus.__main__ import main
from maratus.osi import VENDOR, VERSION, OsiError, from_osi, to_osi
from maratus.osi.sql import OSSIE, to_duck, to_ossie

# the specification's schema, when a copy of it lies in the working directory (it is not in the repository)
SCHEMA = Path("ossie-schema.json")

# requests over every kind of thing the shop's model has: the extension must bring each back
EVERYTHING = [
    {"measures": ["revenue", "orders", "aov", "arppu", "p90_order", "order_spread"], "by": ["month", "channel"], "totals": True},
    {"measures": ["mrr", "subscribers", "open_tickets", "balance", "earned"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"]},
    {"measures": ["retention@D30", "revenue@D7@no_whales", "revenue@capped", "arpu@D7"], "by": ["cohort_month"]},
    {"measures": ["purchase.viewed", "purchase.bought", "checkout.hours_to_buy", "purchase_conversion"], "by": ["category"]},
    {"measures": ["median_aov", "campaigns_per_customer", "revenue_usd", "refunds", "repeat_share"], "by": ["country"]},
    {"measures": ["revenue@shift(-1, month)", "orders@paid", "paid_share"], "by": ["fiscal_quarter"]},
    {"measures": ["orders", "spend", "roas"], "by": ["orders_d7", "plan_then", "acq_channel"]},
    {"measures": ["conversion@D7", "signed_up"], "by": ["cohort_month"], "anchor": "signup"},
]
# from the core alone: (measures, by) whose numbers must not change; by month only where the fact's date is the
# first time field of its dataset (signups is dated by the sign-up, which the core cannot say: its measures are read
# back on the first order's date, so `as_of` cuts other rows of them, and they are compared where it cuts none)
CORE = [
    (["revenue", "orders", "buyers", "tips", "median_order", "p90_order", "order_spread", "campaigns_used", "aov"], ["month", "channel"]),
    (["revenue", "buyers", "arppu", "arpu", "retention", "new_customers"], ["country"]),
    (["spend", "cac", "roas", "new_customers"], ["month"]),
    (["carts", "revenue"], ["category"]),
    (["orders", "revenue"], ["status", "agency", "acq_channel", "segment"]),
    (["arppu", "buyers"], ["day"]),                     # the guard: days with fewer than 20 buyers have no arppu
]


def _rows(rows: list[tuple]) -> list[tuple]:
    out = [tuple(float(v) if isinstance(v, (float, Decimal)) else v for v in r) for r in rows]
    return sorted(out, key=lambda r: repr(tuple(round(v, 4) if isinstance(v, float) else v for v in r)))


def _close(got: list[tuple], want: list[tuple]) -> None:
    """The same rows, numbers to a relative 1e-9 (sums added in another order differ in their last bits)."""
    got, want = _rows(got), _rows(want)
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w) and all(a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, float) else a == b for a, b in zip(g, w)), (g, w)


def _core(doc: dict) -> dict:
    """The document as a tool that does not know this library keeps it: its extension and its DuckDB SQL gone."""
    doc = copy.deepcopy(doc)

    def strip(x):
        if isinstance(x, dict):
            x.pop("nonportable_extensions", None)
            if isinstance(x.get("expression"), dict) and "sql" in x["expression"]:
                x["expression"].pop("nonportable_dialects", None)
            for v in x.values():
                strip(v)
        elif isinstance(x, list):
            for v in x:
                strip(v)
    strip(doc)
    return doc


@pytest.fixture(scope="module")
def exported():
    return to_osi(MODEL)


def test_the_document_holds_the_core_and_keeps_the_rest(exported):
    doc = exported.document
    assert doc["version"] == VERSION and doc["name"] == "shop"
    sets = {d["name"]: d for d in doc["datasets"]}
    metrics = {m["name"]: m["expression"].get("sql") for d in doc["datasets"] for m in d.get("metrics", [])}
    assert metrics["revenue"] == "SUM(amount)" and metrics["buyers"] == "COUNT(DISTINCT customer_id)"
    assert metrics["p90_order"] == "PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY amount)"
    assert metrics["carts"] == "COUNT(*) FILTER (WHERE event_type = 'cart')"
    model = {m["name"]: m["expression"]["sql"] for m in doc["metrics"]}
    assert model["aov"] == "AGG(orders.revenue) / NULLIF(AGG(orders.orders), 0)"
    assert model["arppu"] == "CASE WHEN AGG(orders.buyers) >= 20 THEN AGG(orders.revenue) / NULLIF(AGG(orders.buyers), 0) END"
    # a state, a nested measure, a measure on another date, one read through a dimension, a funnel: none is a metric
    for name in ("mrr", "median_aov", "refunds", "revenue_usd", "purchase_conversion", "repeat_share"):
        assert name not in metrics and name not in model
        assert any(n.startswith(f"measure {name}:") for n in exported.notes)
    kept = doc["nonportable_extensions"][0]
    assert kept["vendor_name"] == VENDOR and {"entity", "modifiers", "funnels", "calendar"} <= set(kept["data"]["model"])
    assert {"mrr", "median_aov"} <= set(kept["data"]["model"]["measures"]) and "revenue" not in kept["data"]["model"]["measures"]
    assert any(n.startswith("modifiers:") for n in exported.notes)
    # a role is a dataset of its own over the same table; a bridge is joined one to many; fields name what joins
    assert sets["acq_campaigns"]["source"] == "campaigns" and sets["acq_campaigns"]["primary_key"] == ["campaign_id"]
    rel = {r["name"]: r for r in doc["relationships"]}
    assert rel["customers_to_customer_segments"]["cardinality"] == "OneToMany"
    for r in doc["relationships"]:
        assert set(r["from_columns"]) <= {f["name"] for f in sets[r["from"]]["fields"]}
        assert set(r["to_columns"]) <= {f["name"] for f in sets[r["to"]]["fields"]}
    for d in doc["datasets"]:                          # fields and metrics of a dataset: one namespace
        names = [x["name"] for x in d["fields"] + d.get("metrics", [])]
        assert len(names) == len(set(names)), d["name"]
    # each fact's own date is the first time field of its dataset
    first = {d["name"]: next((f["name"] for f in d["fields"] if f.get("dimension", {}).get("is_time")), None) for d in doc["datasets"]}
    assert first["orders"] == "order_date" and first["customers"] == "first_order_date" and first["ad_spend"] == "day"
    json.dumps(doc)                                    # the extension's data is JSON (dates as text)


def test_the_document_fits_the_specifications_schema(exported):
    jsonschema = pytest.importorskip("jsonschema")
    if not SCHEMA.exists():
        pytest.skip(f"the specification's schema is not at {SCHEMA}")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(json.loads(exported.json()))
    jsonschema.Draft202012Validator(schema).validate(yaml.safe_load(exported.yaml()))


def test_back_with_the_extension_the_same_model_and_answers(exported, backend, con):
    back = from_osi(yaml.safe_load(exported.yaml()), trust=True)
    original = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    assert back.model == original and back.tables == {} and back.notes == ()
    mine = shop_engine(backend.name)
    theirs = Engine(build(back.model), back.tables, dialect=backend.name)
    requests = [*EVERYTHING, *(c.request for c in mine.model.controls.values()), *(s.request for s in mine.model.saved.values())]
    for q in requests:
        q = {"as_of": "2026-03-20", **q}
        a, b = mine.compile(q), theirs.compile(q)
        assert a.sql == b.sql, q
        _close(backend.query(b.sql), backend.query(a.sql))
    if backend.name == "duckdb":
        assert theirs.reconcile(con).ok                 # the controls, with their dates written as text in the document


def test_back_untrusted_keeps_the_entity_and_windows_without_trust(exported, backend):
    back = from_osi(yaml.safe_load(exported.yaml()))
    assert "entity" in back.model and "modifiers" in back.model and "funnels" in back.model
    mine = shop_engine(backend.name)
    theirs = Engine(build(back.model), back.tables, dialect=backend.name)
    for q in ({"measures": ["revenue@D7@no_whales", "retention@D30", "mrr"], "by": ["cohort_month"], "as_of": "2026-03-20"},
              {"measures": ["mrr", "subscribers", "balance"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"],
               "as_of": "2026-03-20"}):
        a, b = mine.compile(q), theirs.compile(q)
        _close(backend.query(b.sql), backend.query(a.sql))


def test_back_from_the_core_alone_the_same_numbers(exported, backend):
    back = from_osi(_core(exported.document))
    assert "entity" not in back.model and "modifiers" not in back.model
    assert {"revenue", "aov", "arppu", "spend"} <= set(back.model["measures"]) and "mrr" not in back.model["measures"]
    # the model's dimensions keep their names; the columns of keys, joins and measures are no dimensions
    dims = set(back.model["dimensions"])
    assert {"country", "channel", "acq_channel", "plan", "category", "segment", "visit", "session"} <= dims
    assert not dims & {"amount", "customer_id", "campaign_id", "orders_customer_id"}
    mine = shop_engine(backend.name)
    theirs = Engine(build(back.model), back.tables, dialect=backend.name)
    for measures, by in CORE:
        for d in by:
            q = {"measures": measures, "by": [d], "totals": True, "as_of": "2026-03-20"}
            _close(backend.query(theirs.compile(q).sql), backend.query(mine.compile(q).sql))
    q = {"measures": ["signed_up", "conversion", "new_customers"], "by": ["country"], "totals": True, "as_of": "2026-06-30"}      # after the last row
    _close(backend.query(theirs.compile(q).sql), backend.query(mine.compile(q).sql))


def test_a_metric_another_tool_changed_is_read_from_the_core(exported, con):
    doc = copy.deepcopy(exported.document)
    orders = next(d for d in doc["datasets"] if d["name"] == "orders")
    revenue = next(m for m in orders["metrics"] if m["name"] == "revenue")
    revenue["expression"]["sql"] = "SUM(amount) FILTER (WHERE status <> 'refunded')"
    revenue["description"] = "revenue of orders kept"
    orders["metrics"].append({"name": "tipped", "expression": {"sql": "COUNT(tip)"}})      # a new one, on the fact orders
    back = from_osi(doc, trust=True)
    assert back.model["measures"]["revenue"] == {"fact": "orders", "agg": "sum", "expr": "amount", "where": "status <> 'refunded'",
                                                 "description": "revenue of orders kept", "synonyms": ["sales", "turnover"],
                                                 "questions": ["How much did we sell last month?"]}
    assert any("revenue" in n and "changed" in n for n in back.notes)
    got = back.engine(con).run({"measures": ["revenue", "tipped", "arpu"], "by": ["month"], "as_of": "2026-03-20", "fill": False})
    want = known(con, "2026-03-20").execute("""
        SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m, sum(amount) FILTER (WHERE status <> 'refunded'),
               count(tip), sum(amount) FILTER (WHERE status <> 'refunded') / n.v
        FROM orders o LEFT JOIN (SELECT CAST(date_trunc('month', first_order_date) AS DATE) AS m, count(*) AS v
                                 FROM customers WHERE first_order_date <= DATE '2026-03-20' GROUP BY 1) n ON n.m = CAST(date_trunc('month', o.order_date) AS DATE)
        GROUP BY 1, n.v ORDER BY 1""").fetchall()
    _close([tuple(r) for r in got.rows], want)


# A small document written by hand over the shop's tables, as another tool might write it: datasets named otherwise
# than their tables, fields with expressions, metrics with FILTER, a count of a column, an ordered quantile, two
# aggregates in one metric, and model metrics over two datasets.
LITTLE = """
version: 0.3.0.dev0
name: little_shop
datasets:
  - name: sales
    source: orders
    fields:
      - {name: order_day, expression: {sql: order_date}, datatype: Date}
      - {name: net, expression: {sql: "amount - COALESCE(tip, 0)"}, description: the amount without the tip}
      - {name: state, expression: {sql: status}}
      - {name: buyer, expression: {sql: customer_id}}
      - {name: campaign, expression: {sql: campaign_id}}
      - {name: week_of_year, expression: {sql: "DATEDIFF(day, DATE_TRUNC('year', order_date), order_date) / 7"}}
    metrics:
      - {name: net_sales, expression: {sql: SUM(net)}, ai_context: {synonyms: [net revenue]}}
      - {name: kept_orders, expression: {sql: "COUNT(*) FILTER (WHERE state <> 'refunded')"}}
      - {name: tipped_orders, expression: {sql: COUNT(source.tip)}}
      - {name: p75_net, expression: {sql: PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY net)}}
      - {name: net_per_order, expression: {sql: SUM(net) / COUNT(*)}}
  - name: clients
    source: customers
    primary_key: [id]
    fields:
      - {name: id, expression: {sql: customer_id}}
      - {name: market, expression: {sql: country}}
      - {name: first_order, expression: {sql: first_order_date}, dimension: {is_time: true}}
  - name: campaigns
    source: campaigns
    primary_key: [campaign_id]
    fields:
      - {name: campaign_id, expression: {sql: campaign_id}}
      - {name: medium, expression: {sql: UPPER(channel)}}
relationships:
  - {name: sales_clients, from: sales, to: clients, from_columns: [buyer], to_columns: [id]}
  - {name: sales_campaigns, from: sales, to: campaigns, from_columns: [campaign], to_columns: [campaign_id]}
metrics:
  - {name: net_per_client, expression: {sql: "AGG(sales.net_sales) / NULLIF(COUNT(DISTINCT clients.id), 0)"}}
  - {name: kept_share, expression: {sql: "AGG(sales.kept_orders) / COUNT(sales.buyer)"}}
"""


def _same(backend, con, engine: Engine, request: dict, reference: str) -> None:
    _close(backend.query(engine.compile({"as_of": "2026-12-01", **request}).sql), con.execute(reference).fetchall())


def test_a_document_written_by_hand(backend, con):
    read = from_osi(yaml.safe_load(LITTLE))
    assert read.tables == {} and read.notes == ()
    m = read.model["measures"]
    assert m["net_per_order"] == {"expr": "net_sales / net_per_order_1"}        # SUM(net) is net_sales: one measure, not two
    assert m["net_per_order_1"] == {"fact": "sales", "agg": "count"}
    assert m["tipped_orders"] == {"fact": "sales", "agg": "count", "expr": "tip"}
    assert read.model["facts"] == {"sales": {"table": "sales", "date": "order_date"}, "clients": {"table": "clients", "date": "first_order_date"}}
    assert {t: v.get("source") for t, v in read.model["tables"].items()} == {"sales": "orders", "clients": "customers", "campaigns": None}
    engine = Engine(build(read.model), read.tables, dialect=backend.name)
    _same(backend, con, engine, {"measures": ["net_sales", "kept_orders", "tipped_orders"], "by": ["medium"]}, """
        SELECT upper(c.channel), sum(amount - coalesce(tip, 0)), count(*) FILTER (WHERE status <> 'refunded'), count(tip)
        FROM orders o LEFT JOIN campaigns c ON c.campaign_id = o.campaign_id GROUP BY 1""")
    _same(backend, con, engine, {"measures": ["p75_net", "net_per_order", "kept_share"], "by": ["month"], "fill": False}, """
        SELECT CAST(date_trunc('month', order_date) AS DATE), quantile_cont(CAST(amount - coalesce(tip, 0) AS DOUBLE), 0.75),
               sum(amount - coalesce(tip, 0)) / count(*), count(*) FILTER (WHERE status <> 'refunded') / count(customer_id)
        FROM orders GROUP BY 1""")
    # a model metric over two datasets: the orders of a market's clients over all its clients (with orders or not)
    _same(backend, con, engine, {"measures": ["net_per_client"], "by": ["market"]}, """
        SELECT n.country, s.v / n.v FROM (SELECT country, count(DISTINCT customer_id) AS v FROM customers GROUP BY 1) n
        LEFT JOIN (SELECT c.country, sum(amount - coalesce(tip, 0)) AS v FROM orders o JOIN customers c USING (customer_id) GROUP BY 1) s
        ON s.country IS NOT DISTINCT FROM n.country""")
    _same(backend, con, engine, {"measures": ["kept_orders"], "by": ["week_of_year"], "period": ["2026-01-01", "2026-01-31"]}, """
        SELECT date_diff('day', date_trunc('year', order_date), order_date) / 7, count(*) FILTER (WHERE status <> 'refunded')
        FROM orders WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' GROUP BY 1""")


REFUSED = """
version: 0.3.0.dev0
name: refusals
datasets:
  - name: orders
    source: orders
    fields:
      - {name: order_date, expression: {sql: order_date}, dimension: {is_time: true}}
      - {name: amount, expression: {sql: amount}}
      - {name: tableau_only, expression: {nonportable_dialects: [{dialect: TABLEAU, expression: "[amount] * 2"}]}}
      - {name: summed, expression: {sql: SUM(amount)}}
    metrics:
      - {name: spread_pop, expression: {sql: STDDEV_POP(amount)}}
      - {name: distinct_sum, expression: {sql: SUM(DISTINCT amount)}}
      - {name: median_value, expression: {sql: PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY amount)}}
      - {name: running, expression: {sql: SUM(amount) OVER (ORDER BY order_date)}}
      - {name: loose, expression: {sql: amount + SUM(amount)}}
      - {name: source_measure, expression: {sql: AGG(source.revenue)}}
      - {name: through_tableau, expression: {sql: SUM(tableau_only)}}
      - {name: dax_only, expression: {nonportable_dialects: [{dialect: DAX, expression: "SUM(orders[amount])"}]}}
      - {name: revenue, expression: {sql: SUM(amount)}}
  - name: customers
    source: customers
    primary_key: [customer_id]
    fields:
      - {name: customer_id, expression: {sql: customer_id}}
      - {name: country, expression: {sql: country}}
      - {name: first_order_date, expression: {sql: first_order_date}, datatype: Date}
    metrics:
      - {name: customers, expression: {sql: COUNT(*)}}
relationships:
  - {name: by_two, from: orders, to: customers, from_columns: [amount, order_date], to_columns: [customer_id, country]}
metrics:
  - {name: mixed, expression: {sql: SUM(orders.amount * customers.customer_id)}}
  - {name: on_refused, expression: {sql: AGG(orders.spread_pop) / AGG(orders.revenue)}}
  - {name: bare_count, expression: {sql: COUNT(*)}}
"""


def test_what_a_model_cannot_say_is_refused_and_said():
    read = from_osi(yaml.safe_load(REFUSED))
    notes = "\n".join(read.notes)
    for name, why in [("spread_pop", "STDDEV_POP"), ("distinct_sum", "DISTINCT"), ("median_value", "PERCENTILE_DISC"),
                      ("running", "window"), ("loose", "outside an aggregate"), ("source_measure", "source"),
                      ("through_tableau", "TABLEAU"), ("dax_only", "DAX"), ("mixed", "at once"), ("on_refused", "not read"),
                      ("bare_count", "name the dataset")]:
        assert name not in read.model.get("measures", {})
        assert any(f"{name}: " in n and why in n and n.endswith("not read") for n in read.notes), (name, notes)
    assert "field orders.tableau_only: written only in the dialects TABLEAU; not read" in read.notes
    assert any("orders.summed" in n and "aggregate" in n for n in read.notes)
    assert any("by_two" in n and "2 fields" in n for n in read.notes)
    assert set(read.model["measures"]) == {"revenue", "customers"}
    build(read.model)


def test_a_dataset_without_a_time_field_is_an_undated_fact():
    doc = yaml.safe_load(LITTLE)
    doc["datasets"][0]["fields"][0].pop("datatype")
    read = from_osi(doc)
    assert read.model["facts"]["sales"] == {"table": "sales"} and "net_sales" in read.model["measures"]
    assert any("sales has no time field" in n and "--date sales=" in n and "undated fact" in n for n in read.notes)
    build(read.model)
    read = from_osi(doc, dates={"sales": "order_date"})
    assert read.model["facts"]["sales"] == {"table": "sales", "date": "order_date"} and "net_sales" in read.model["measures"]


def test_documents_of_another_shape_are_unwrapped_or_refused():
    doc = yaml.safe_load(LITTLE)
    old = {"version": "0.1.1", "semantic_model": [{k: v for k, v in doc.items() if k != "version"}]}
    read = from_osi(old)
    assert "net_sales" in read.model["measures"] and any("0.1.1" in n for n in read.notes)
    with pytest.raises(OsiError, match="several models"):
        from_osi({"version": "0.1.1", "semantic_model": [doc, doc]})
    with pytest.raises(OsiError, match="datasets"):
        from_osi({"version": VERSION, "name": "x"})


@pytest.mark.parametrize("duck", [
    "date_diff('day', first_order_date, signup_date)",
    "CASE WHEN country IN ('DE', 'FR') THEN 'EU' ELSE coalesce(country, '?') END",
    "concat(customer_id, '/', country)",
    "date_trunc('month', signup_date)",
    "round(customer_id / 7, 1)",
    "dayofyear(signup_date) + quarter(signup_date)",
])
def test_an_expression_means_the_same_read_back(duck, con):
    ossie = to_ossie(duck)
    assert ossie is not None
    back = to_duck(ossie, OSSIE)
    assert con.execute(f"SELECT {duck} FROM customers ORDER BY customer_id").fetchall() == \
        con.execute(f"SELECT {back} FROM customers ORDER BY customer_id").fetchall()


@pytest.mark.parametrize("duck", ["strftime(signup_date, '%Y')", "signup_date + INTERVAL 3 DAY", "hash(customer_id)", "sum(x) OVER ()"])
def test_an_expression_outside_the_language_stays_duckdbs(duck):
    assert to_ossie(duck) is None


def test_the_command_line(tmp_path, capsys):
    doc, model = tmp_path / "shop.osi.yaml", tmp_path / "shop.yaml"
    assert main(["osi", "export", str(MODEL), "--out", str(doc)]) == 0
    assert "measure mrr:" in capsys.readouterr().err
    assert main(["osi", "import", str(doc), "--out", str(model), "--trust"]) == 0
    assert load(model).measures.keys() == load(MODEL).measures.keys()
    assert main(["osi", "import", str(doc), "--core", "--strict"]) == 1             # renamed dimensions are said, and --strict fails
    out = capsys.readouterr()
    assert out.out.startswith("# Read from an Ossie document") and "dimensions renamed" in out.err
    assert main(["osi", "export", str(MODEL), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "shop"
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 0.3.0.dev0\nname: x\n", encoding="utf-8")
    assert main(["osi", "import", str(bad)]) == 2
    assert "document error" in capsys.readouterr().err
