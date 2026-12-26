"""A name that is not plain (model/plain_names.py): the error says what to write instead, and what it says works."""
from __future__ import annotations

import re
from typing import Any

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError
from maratus.model import build


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE TABLE lines AS SELECT * FROM (VALUES (1, 1, DATE '2026-01-05', 10), (1, 2, DATE '2026-01-05', 20), (2, 1, DATE '2026-02-01', 30)) t(bill, line, day, amount)")
    con.execute('CREATE TABLE "Sales 2026" AS SELECT line AS "Line No", * FROM lines')
    con.execute("CREATE SCHEMA shop")
    con.execute("CREATE TABLE shop.lines AS SELECT * FROM lines")
    return con


def model(tables: dict[str, Any], table: str = "lines") -> dict[str, Any]:
    return {"tables": tables, "facts": {"lines": {"table": table, "date": "day"}}, "measures": {"paid": {"fact": "lines", "agg": "sum", "expr": "amount"}}}


def refused(raw: dict[str, Any]) -> str:
    with pytest.raises(ModelError) as e:
        build(raw)
    return str(e.value)


def written(text: str) -> dict[str, Any]:
    """The tables an error writes in its backquotes, as YAML."""
    out: dict[str, Any] = {}
    for part in re.findall(r"`([^`]+)`", text):
        out |= yaml.safe_load(part if part.startswith("{") else f"{{{part}}}")
    return out


def paid(raw: dict[str, Any], con: Any, **more: Any) -> list[Any]:
    return [r[0] for r in Engine(build(raw), con=con, **more).run({"measures": ["paid"], "as_of": "2026-03-01"}).rows]


def test_a_key_of_several_columns_is_made_one_or_left_out(con: Any):
    said = refused(model({"lines": {"key": ["bill", "line"]}}))
    assert "table lines: key: expected a plain name, got ['bill', 'line']: a key is one column" in said and "Leave it out if none does" in said
    assert paid(model(written(said)), con) == paid(model({"lines": {}}), con) == [60]


@pytest.mark.parametrize("name", ["Line No", '"Line No"'])
def test_a_column_out_of_a_spreadsheet_gets_a_plain_name_on_its_table(con: Any, name: str):
    con.execute('CREATE OR REPLACE TABLE lines AS FROM "Sales 2026"')
    tables = written(refused(model({"lines": {"key": name}})))
    assert tables == {"lines": {"key": "line_no", "columns": {"line_no": '"Line No"'}}} and paid(model(tables), con) == [60]


def test_a_table_in_a_schema_is_named_by_its_source(con: Any):
    con.execute("DROP TABLE lines")
    said = refused(model({}, table="shop.lines"))
    assert "`tables: {lines: {source: shop.lines}}`" in said and paid(model(written(said)["tables"]), con) == [60]


def test_a_table_with_a_space_in_its_name_is_quoted_in_its_source(con: Any):
    said = refused(model({"lines": {"source": "Sales 2026"}}))
    assert "`source: '\"Sales 2026\"'`" in said and paid(model({"lines": written(said)}), con) == [60]
    said = refused(model({}, table="Sales 2026"))
    assert paid(model(written(said)["tables"], table="sales_2026"), con) == [60]


def test_a_name_of_the_model_and_a_query_get_no_advice_about_tables():
    assert refused({**model({"lines": {}}), "measures": {"Paid total": {"fact": "lines", "agg": "count"}}}).endswith("words for people go into `description`")
    assert "`source: " not in refused(model({"lines": {"source": "read_csv('x.csv')"}}))
