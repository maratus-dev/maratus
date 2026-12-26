"""Columns named by words of SQL (expressions.py): what an expression begins with is no statement; a reserved word needs quotes, and the error says so."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest

from maratus import Engine, ModelError
from maratus.dialect import DIALECTS
from maratus.model import build

FREE = ("call", "comment", "load", "set", "update", "copy", "cache", "release", "begin", "use")      # DuckDB takes them as they are: 1 and 2 in the two rows
RESERVED = ("select", "desc", "show", "group", "where")                                          # ... and these in quotes only


def model(expr: str, where: str, by: str) -> dict[str, Any]:
    return {"facts": {"t": {"table": "t", "date": "d"}}, "dimensions": {"g": {"table": "t", "expr": by}},
            "measures": {"total": {"fact": "t", "agg": "sum", "expr": expr}, "above": {"fact": "t", "agg": "count", "where": where}, "twice": {"fact": "t", "agg": "sum", "expr": f"{expr} * 2"}}}


def table(word: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t AS SELECT * FROM (VALUES (DATE '2026-01-01', 1), (DATE '2026-01-02', 2)) v(d, \"{word}\")")
    return con


@pytest.mark.parametrize("word", [*FREE, *(f'"{w}"' for w in RESERVED)])
def test_a_column_named_by_a_word_of_sql_is_a_column(word: str):
    engine = Engine(build(model(word, f"{word} > 1", word)), con=table(word.strip('"')))
    asked = {"measures": ["total", "above", "twice"], "by": ["g"], "totals": True, "as_of": "2026-01-31"}
    assert engine.misfits() == [] and engine.run(asked).rows == ((1, 1, 0, 2, False), (2, 2, 1, 4, False), (None, 3, 1, 6, True))
    for dialect in DIALECTS:
        assert word.strip('"') in Engine(build(model(word, f"{word} > 1", word)), dialect=dialect).sql(asked).lower()


@pytest.mark.parametrize("word", ["select", "desc", "show", "where"])
def test_a_reserved_word_is_refused_with_its_quotes(word: str):
    for raw in (model(word, "TRUE", "d"), model("1", f"{word} > 1", "d"), model("1", "TRUE", word)):
        with pytest.raises(ModelError) as e:
            build(raw)
        assert str(e.value).endswith(f'if {word} is a column here, write it in quotes: "{word}"')


def test_a_text_that_is_no_expression_for_another_reason_is_told_no_column():
    with pytest.raises(ModelError) as e:
        build(model("1 +", "TRUE", "d"))
    assert "not valid SQL: '1 +'" in str(e.value) and "quotes" not in str(e.value)
    assert build(model("CASE WHEN TRUE THEN 1 END", "TRUE", "current_date"))         # values and functions without brackets are no columns
