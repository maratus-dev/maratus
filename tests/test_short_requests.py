"""A request written short in a Python call (engine/asked.py) is the mapping it stands for; a model from text or a dict is the file's."""
from __future__ import annotations

import copy
import inspect

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, QueryError
from maratus.compiler import REQUEST_KEYS
from maratus.engine.asked import RequestKeys
from maratus.limits import capped

TEXT = """
entity: {table: customers, key: customer_id, anchor: first_order}
facts:
  orders:    {date: day, entity: customer_id}
  customers: {date: first_order, entity: customer_id}
dimensions:
  country: {table: customers, expr: country}
measures:
  revenue:            {fact: orders, agg: sum, expr: amount}
  new_customers:      {fact: customers, agg: count}
  spend_per_customer: {expr: revenue / new_customers}
"""
DAY = "2026-03-29"
SHORT = {name for name, f in inspect.getmembers(Engine, inspect.isfunction)
         if any(p.kind is p.VAR_KEYWORD for p in inspect.signature(f).parameters.values())}


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE customers (customer_id INT, first_order DATE, country VARCHAR);
        CREATE TABLE orders (customer_id INT, day DATE, amount DECIMAL(10, 2));
        INSERT INTO customers VALUES (1, '2026-01-05', 'DE'), (2, '2026-01-20', 'FR'), (3, '2026-03-20', 'DE');
        INSERT INTO orders VALUES (1, '2026-01-05', 100), (1, '2026-01-25', 50), (2, '2026-01-20', 30), (2, '2026-03-29', 500), (3, '2026-03-20', 40)""")
    yield con
    con.close()


@pytest.fixture(scope="module")
def engine(con):
    return Engine.from_text(TEXT, con=con)


@pytest.mark.parametrize(("measures", "keys", "mapping"), [
    ("revenue", {}, {"measures": ["revenue"]}),
    ("spend_per_customer@D30", {"by": "cohort_month", "as_of": DAY}, {"measures": ["spend_per_customer@D30"], "by": ["cohort_month"], "as_of": DAY}),
    (("new_customers", "revenue@D30"), {"by": ("cohort_month", "country"), "filters": {"country": ["DE"]}, "totals": True, "as_of": DAY},
     {"measures": ["new_customers", "revenue@D30"], "by": ["cohort_month", "country"], "filters": {"country": ["DE"]}, "totals": True, "as_of": DAY}),
    (["revenue"], {"by": ["month"], "as_of": "data", "sort": "revenue", "limit": 1}, {"measures": ["revenue"], "by": ["month"], "as_of": "data", "sort": "revenue", "limit": 1}),
])
def test_both_forms_are_one_request(engine, measures, keys, mapping):
    short, long = engine.run(measures, **keys), engine.run(mapping)
    assert short.rows and (short.columns, short.rows, short.notes, short.sql, short.request) == (long.columns, long.rows, long.notes, long.sql, long.request)
    assert engine.sql(measures, **keys) == engine.sql(mapping)


def test_the_answer_is_the_one_counted_by_hand(engine):
    """January's two customers spent 100 + 50 + 30 in their first 30 days; the order of 500 is later."""
    assert engine.run(["new_customers", "revenue@D30"], by="cohort_month", as_of=DAY).rows[0][1:] == (2, 180)


def test_every_method_that_takes_only_a_request_takes_both(engine, con, capsys):
    assert SHORT == {"run", "show", "sql", "compile", "df", "pl", "arrow", "numpy", "nearest", "series", "compile_series"}
    mapping = {"measures": ["revenue"], "by": ["month"], "as_of": DAY}
    keys = {"by": "month", "as_of": DAY}
    assert engine.compile("revenue", con, **keys) == engine.compile(mapping, con)
    assert engine.series("revenue", con=con, **keys) == engine.series(mapping)
    assert engine.compile_series("revenue", **keys).sql == engine.compile_series(mapping).sql
    assert engine.arrow("revenue", **keys).equals(engine.arrow(mapping))
    assert engine.nearest("revenu", **keys) == engine.nearest(mapping | {"measures": ["revenu"]})
    engine.show("revenue", digits=0, max_rows=1, **keys)
    engine.show(query=mapping, digits=0, max_rows=1)
    printed = capsys.readouterr().out
    assert "180" in printed and printed[:len(printed) // 2] == printed[len(printed) // 2:]


def test_no_parameter_of_a_method_hides_a_key_of_a_request():
    for name in SHORT:
        own = {p.name for p in inspect.signature(getattr(Engine, name)).parameters.values() if p.kind is not p.VAR_KEYWORD}
        assert not own & set(REQUEST_KEYS), name
    assert set(RequestKeys.__annotations__) == set(REQUEST_KEYS) - {"measures"}


@pytest.mark.parametrize("wrong", [{"bye": ["month"]}, {"order_by": "revenue"}, {"where": "amount > 1"}, {"digit": 1}])
def test_an_unknown_keyword_is_refused_as_an_unknown_key(engine, wrong):
    with pytest.raises(QueryError) as short:
        engine.run("revenue", **wrong)
    with pytest.raises(QueryError) as long:
        engine.run({"measures": ["revenue"], **wrong})
    assert (str(short.value), short.value.code, short.value.suggestion) == (str(long.value), long.value.code, long.value.suggestion)
    with pytest.raises(QueryError, match="unknown keys"):
        engine.show({"measures": ["revenue"]}, digit=1)


def test_the_two_forms_are_not_mixed(engine):
    with pytest.raises(QueryError, match=r"a mapping is the whole request, and it has by, limit given beside it: write everything into the mapping .* or the measures first"):
        engine.run({"measures": ["revenue"]}, by="month", limit=3)
    with pytest.raises(QueryError, match="measures: given twice"):
        engine.run("revenue", measures=["new_customers"])
    with pytest.raises(QueryError, match="the measures of the request come first, before by"):
        engine.run(by="month")


def test_a_mapping_and_a_server_stay_as_strict_as_json(engine):
    with pytest.raises(QueryError, match="measures: expected a non-empty list"):
        engine.run({"measures": "revenue"})
    with pytest.raises(QueryError, match="by: expected a list"):
        engine.run({"measures": ["revenue"], "by": "month"})
    for body in ("revenue", ["revenue"]):
        with pytest.raises(QueryError, match="query: expected a mapping"):
            capped(body, 100)


def test_a_model_from_text_or_a_dict_is_the_files(tmp_path, con):
    (tmp_path / "model.yaml").write_text(TEXT, encoding="utf-8")
    raw = yaml.safe_load(TEXT)
    before = copy.deepcopy(raw)
    file, text, given = Engine.from_file(tmp_path / "model.yaml", con=con), Engine.from_text(TEXT, con=con), Engine.from_dict(raw, con=con)
    assert file.model == text.model == given.model and raw == before
    assert Engine.from_text(TEXT, dialect="postgres").sql("revenue", as_of=DAY) == Engine.from_dict(raw, dialect="postgres").sql("revenue", as_of=DAY)


def test_an_error_in_a_text_names_its_line_and_extends_reads_the_current_folder(tmp_path, monkeypatch):
    with pytest.raises(ModelError, match=r"^<text>:9: measure revenue: agg"):
        Engine.from_text(TEXT.replace("agg: sum", "agg: summ"))
    (tmp_path / "base.yaml").write_text(TEXT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    more = "extends: base.yaml\nmeasures:\n  orders: {fact: orders, agg: count}\n"
    assert {"revenue", "orders"} <= set(Engine.from_text(more).model.measures) & set(Engine.from_dict(yaml.safe_load(more)).model.measures)
    with pytest.raises(ModelError, match=r"^<text>:3: measure orders: agg"):
        Engine.from_text(more.replace("count", "counts"))


def test_the_wrong_door_names_the_right_one():
    with pytest.raises(ModelError, match="from_text"):
        Engine.from_file(TEXT)
    with pytest.raises(ModelError, match="not a dict: Engine.from_dict"):
        Engine({"measures": {}})
