"""Columns and tables named by a word of SQL. Three events of two people: day 1 (5) and day 2 (7) of the first, no day (1) of the second; one span
of 3 from day 1 to day 5. Each request reads the day by a name DuckDB takes for a word when it stands alone."""
from __future__ import annotations

import copy
from typing import Any

import duckdb
import pytest

from maratus import Engine, ModelError, build

WORDS = ("at", "end", "group")


def _raw(w: str) -> dict[str, Any]:
    return {"entity": {"table": "people", "key": "who", "anchor": w},
            "facts": {"ev": {"table": "ev", "date": w, "entity": "who", "previous": {"before": w}}, "sp": {"table": "sp", "from": "beg", "to": w, "entity": "who"}},
            "dimensions": {"d": {"table": "ev", "expr": w, "type": "date"}},
            "measures": {"last": {"fact": "ev", "agg": "max", "expr": w}, "dated": {"fact": "ev", "agg": "count", "where": f"{w} IS NOT NULL"}, "days": {"fact": "ev", "agg": "count_distinct", "expr": w},
                         "later": {"fact": "ev", "agg": "sum", "expr": f"CASE WHEN {{d}} = {w} AND {w} > DATE '2026-01-01' THEN x END"},
                         "held": {"fact": "sp", "agg": "sum", "expr": "x", "read": "closing", "where": f"{w} > DATE '2025-01-01'"}},
            "funnels": {"f": {"fact": "ev", "steps": {"a": f"{w} IS NOT NULL", "b": "x > 5"}, "within": "2 days"}}}


@pytest.fixture
def con():
    c = duckdb.connect()
    yield c
    c.close()


@pytest.mark.parametrize("w", WORDS)
def test_a_column_named_by_a_word_is_read_wherever_the_model_reads_it(con, w):
    con.execute(f"""CREATE TABLE ev AS SELECT * FROM (VALUES (DATE '2026-01-01', 5, 1), (DATE '2026-01-02', 7, 1), (NULL, 1, 2)) t("{w}", x, who);
                    CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, NULL)) t(who, "{w}");
                    CREATE TABLE sp AS SELECT 1 AS who, DATE '2026-01-01' AS beg, DATE '2026-01-05' AS "{w}", 3 AS x""")
    raw, day = _raw(w), {"as_of": "2026-01-04"}
    engine = Engine(build(raw), con=con)
    (row,) = engine.run({"measures": ["dated", "days", "later", "held", "f.b"], **day}).rows
    assert row == (2, 2, 7, 3, 1)
    assert str(engine.run({"measures": ["last"], **day}).rows[0][0])[:10] == "2026-01-02"
    raw["facts"]["ev"]["watermark"] = f"max({w}) - INTERVAL 1 DAY"
    assert Engine(build(raw), con=con).run({"measures": ["dated"], **day}).rows == ((1,),)
    assert engine.check().ok
    oracle = Engine(build(raw), dialect="oracle").compile({"measures": ["dated"], **day}).sql
    assert f'"{w}"' not in oracle, "in quotes Oracle reads the name in small letters, and the table's column is not"


def test_a_union_may_call_its_column_so_and_no_table_may(con):
    con.execute("CREATE TABLE web AS SELECT DATE '2026-01-01' AS day, 1 AS x; CREATE TABLE app AS SELECT DATE '2026-01-03' AS day, 2 AS x")
    raw: dict[str, Any] = {"tables": {"all_events": {"union": {"columns": ["at", "x"], "parts": {n: {"table": n, "columns": {"at": "day"}} for n in ("web", "app")}}}},
                           "facts": {"hits": {"table": "all_events", "date": "at"}}, "measures": {"late": {"fact": "hits", "agg": "sum", "expr": "x", "where": "at > DATE '2026-01-02'"}}}
    assert Engine(build(raw), con=con).run({"measures": ["late"], "as_of": "2026-01-31"}).rows == ((2,),)
    made = copy.deepcopy(raw)
    made["tables"] = {"both": raw["tables"]["all_events"]}
    made["facts"]["hits"]["table"] = "both"
    with pytest.raises(ModelError, match="table both: the name is a word of SQL"):
        build(made)
    with pytest.raises(ModelError, match="source: '\"order\"'"):
        build({"facts": {"orders": {"table": "order", "date": "day"}}, "measures": {"n": {"fact": "orders", "agg": "count"}}})
