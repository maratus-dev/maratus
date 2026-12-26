"""An Ossie document comes from elsewhere (another tool's export, a vendor, a colleague), so it is read untrusted unless
the caller says otherwise: an expression that reads anything but the dataset's own columns is refused with an error
naming the field, a source is a table's name, this library's extension is not read, and nothing in the document can
change the YAML written from it. The documents here are this suite's own attacks; nothing comes from a real system."""
from __future__ import annotations

import time

import duckdb
import pytest
import yaml
from conftest import MODEL, in_time

from maratus.__main__ import main
from maratus.osi import OsiError, from_osi, to_osi


def _doc(field: str = "country", metric: str = "SUM(amount)", source: str = "orders") -> dict:
    return {"version": "0.3.0.dev0", "name": "shop", "datasets": [{
        "name": "orders", "source": source, "primary_key": ["order_id"],
        "fields": [{"name": "order_id", "expression": {"sql": "order_id"}},
                   {"name": "order_date", "expression": {"sql": "order_date"}, "dimension": {"is_time": True}},
                   {"name": "country", "expression": {"sql": field}, "dimension": {"is_time": False}},
                   {"name": "amount", "expression": {"sql": "amount"}}],
        "metrics": [{"name": "revenue", "expression": {"sql": metric}}]}]}


@pytest.mark.parametrize("field, what", [
    ("(SELECT COLUMNS('content') FROM read_text('{secret}'))", "a subquery"),
    ("(SELECT * FROM (SELECT t.content FROM read_text('{secret}') AS t))", "a subquery"),
    ("read_text('{secret}')", "the function READ_TEXT"),
    ("getenv('HOME')", "the function GETENV"),
    ("country || (SELECT max(content) FROM read_text('{secret}'))", "a subquery"),
    ("CASE WHEN EXISTS (SELECT 1 FROM orders) THEN country END", "a subquery"),
    ("country IN (SELECT country FROM customers)", "a subquery"),
    ("current_setting('home_directory')", "the function CURRENT_SETTING"),
    ("{country}", "the function STRUCT"),
    ("main.orders.country", "a column of another schema"),
])
def test_a_field_that_reads_beyond_its_columns_is_refused(field, what, tmp_path):
    secret = tmp_path / "local_secret.txt"
    secret.write_text("the-contents-of-a-local-file", encoding="utf-8")
    doc = _doc(field.replace("{secret}", secret.as_posix()))
    with pytest.raises(OsiError, match=f"field orders.country: {what}.*--trust"):
        from_osi(doc)
    if field.startswith("(SELECT COLUMNS"):   # trusted, it reads as it did: the file's text is the dimension's value
        con = duckdb.connect()
        con.execute("CREATE TABLE orders AS SELECT 1 AS order_id, DATE '2026-01-05' AS order_date, 10 AS amount")
        assert from_osi(doc, trust=True).engine(con).values("country") == [("the-contents-of-a-local-file", 1)]


@pytest.mark.parametrize("metric", [
    "SUM((SELECT 1))",
    "SUM(amount) FILTER (WHERE country IN (SELECT content FROM read_text('x')))",
    "SUM(amount) + (SELECT count(*) FROM read_csv('x.csv'))",
    "SUM(query('SELECT 1'))",
])
def test_a_metric_that_reads_beyond_its_columns_is_refused(metric):
    with pytest.raises(OsiError, match="metric orders.revenue: .*not allowed in a document read untrusted"):
        from_osi(_doc(metric=metric))


def test_what_a_model_writes_still_passes():
    """Columns, arithmetic, CASE, casts, the language's functions and DuckDB's that this library writes in the dialect
    DUCKDB (strftime, epoch, concat_ws, dayofweek), aggregates."""
    doc = _doc("CASE WHEN CAST(amount AS INT) % 2 = 0 THEN upper(country) || '-' || CAST(YEAR(order_date) AS VARCHAR) "
               "WHEN country IS NOT DISTINCT FROM NULL THEN NULL ELSE coalesce(country, '?') END",
               "SUM(amount * 2) FILTER (WHERE country NOT IN ('DE', 'FR') AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-01') "
               "/ NULLIF(COUNT(DISTINCT order_id), 0) + PERCENTILE_CONT(0.9) WITHIN GROUP (ORDER BY amount)")
    doc["datasets"][0]["fields"].append({"name": "weekday", "dimension": {"is_time": False}, "expression": {"nonportable_dialects": [
        {"dialect": "DUCKDB", "expression": "concat_ws('/', strftime(order_date, '%a'), dayofweek(order_date), epoch(order_date + INTERVAL 3 DAY))"}]}})
    read = from_osi(doc)
    assert "UPPER(country)" in read.model["dimensions"]["country"]["expr"] and "STRFTIME" in read.model["dimensions"]["weekday"]["expr"]
    assert read.model["measures"]["revenue"]["expr"]


def test_comments_in_an_expression_are_dropped():
    read = from_osi(_doc("upper(country) /* a comment */ -- another"))
    assert read.model["dimensions"]["country"]["expr"] == "UPPER(country)"


@pytest.mark.parametrize("source", [
    "phys_orders\ncontrols:\n  c1: {request: {measures: [revenue]}, sql: \"SELECT count(*) FROM read_text('x')\"}\n#",
    "(SELECT 1 AS order_id, content AS country FROM read_text('x')) t",
    "read_parquet('orders.parquet')",
    "orders; DROP TABLE orders",
])
def test_a_source_that_is_not_a_tables_name_is_refused(source):
    with pytest.raises(OsiError, match="dataset orders: the source .* is not a table's name"):
        from_osi(_doc(source=source))


def test_a_source_by_schema_or_catalog_passes():
    read = from_osi(_doc(source="lake.sales.orders"))
    assert read.tables == {} and read.model["tables"]["orders"]["source"] == "lake.sales.orders" and "source" not in read.model["facts"]["orders"]


def test_nothing_in_the_document_changes_the_yaml_written():
    """A source with a line break (trusted), a name, a description and a synonym with line breaks and control
    characters: the YAML written reads back as the same model, with no section the document smuggled in."""
    evil = "x\ncontrols:\n  c1: {request: {measures: [revenue]}, sql: \"SELECT 1\"}\n# \x85\r\x1b[2J"
    doc = _doc(source="phys_orders\n" + evil)
    doc["datasets"][0]["fields"].append({"name": "note" + evil, "expression": {"sql": "status"}, "description": evil,
                                         "ai_context": {"synonyms": [evil]}, "dimension": {"is_time": False}})
    doc["datasets"][0]["fields"].append({"name": "odd", "expression": {"nonportable_dialects": [{"dialect": "X" + evil, "expression": "1"}]}})
    read = from_osi(doc, trust=True)
    text = read.yaml()
    assert yaml.safe_load(text) == read.model and "controls" not in read.model
    head = [line for line in text.splitlines() if not line.startswith("#")]
    assert head[0].startswith("name:")                                  # every line before the model is a comment
    assert all(c.isprintable() for n in read.notes for c in n)


def test_an_alias_bomb_is_refused_at_once(tmp_path):
    lines = ["version: 0.3.0.dev0", "name: bomb", "a0: &a0 [" + ",".join(["'2026-01-01'"] * 10) + "]"]
    lines += [f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 10) + "]" for i in range(1, 9)]
    lines += ["nonportable_extensions:", "- vendor_name: MARATUS", "  data: {format: 1, model: {name: x}, junk: *a8}",
              "datasets:", "- {name: orders, source: orders, fields: [{name: order_id, expression: {sql: order_id}}]}"]
    path = tmp_path / "bomb.yaml"
    path.write_text("\n".join(lines), encoding="utf-8")
    start = time.perf_counter()
    for trust in (False, True):
        with pytest.raises(OsiError, match="more than 1,000,000 values"):
            from_osi(path, trust=trust)
    assert time.perf_counter() - start < in_time(5)
    path.write_text("version: 0.3.0.dev0\nname: x\ndatasets: &d [{name: o, source: o, fields: *d}]\n", encoding="utf-8")
    with pytest.raises(OsiError, match="refers to itself"):
        from_osi(path)


def test_the_extension_is_read_untrusted_when_its_sql_passes():
    """The extension holds a whole model, controls with their own SQL among it: read untrusted, every SQL key is checked
    and the parts that pass are kept, so an exported model keeps its entity, windows and modifiers without --trust."""
    document = to_osi(MODEL).document
    read = from_osi(document)
    assert "entity" in read.model and "controls" in read.model and "modifiers" in read.model
    assert read.notes == ()
    assert from_osi(document, trust=True).model == yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def test_the_command_line_refuses_unless_trusted(tmp_path, capsys):
    path = tmp_path / "evil.osi.yaml"
    path.write_text(yaml.safe_dump(_doc("(SELECT content FROM read_text('x'))")), encoding="utf-8")
    assert main(["osi", "import", str(path)]) == 2
    assert "document error: field orders.country: a subquery" in capsys.readouterr().err
    assert main(["osi", "import", str(path), "--trust"]) == 0
    assert "READ_TEXT" in capsys.readouterr().out
