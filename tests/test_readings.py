"""How often a statement reads its tables on a database that puts a CTE in place wherever it is read (ClickHouse, Trino): the product of
the references along a chain (explain_sweep.readings), counted from the statement's text, with no database."""
from __future__ import annotations

import pytest
from compile_diff import shop_items
from conftest import shop_engine
from explain_sweep import compiled, readings

MOST = 200              # the most on 24 Dec 2026 was 158, a capped average compared with the month before, with an interval


def test_the_references_along_a_chain_multiply():
    """b reads a twice and a reads the table once: 2; c reads b twice: 4; the answer c twice and the table itself: 9. An inner WITH has names of its own."""
    chain = "WITH a AS (SELECT * FROM t), b AS (SELECT * FROM a AS x JOIN a AS y ON x.k = y.k), c AS (SELECT * FROM b UNION ALL SELECT * FROM b)"
    assert readings(f"{chain} SELECT * FROM c JOIN c AS d ON c.k = d.k WHERE c.k IN (SELECT k FROM t)", "clickhouse") == 9
    assert readings("WITH a AS (SELECT * FROM t JOIN u ON t.k = u.k) SELECT * FROM (WITH a AS (SELECT * FROM t) SELECT * FROM a) AS i JOIN a ON a.k = i.k", "clickhouse") == 3


@pytest.mark.parametrize("dialect", ["clickhouse", "trino"])
def test_no_request_of_the_shop_reads_its_tables_too_often(dialect):
    """Every seventh request over the shop's measures, trims, clocks, feature tables and bootstraps."""
    often = {origin: readings(sql, dialect) for origin, _, req in shop_items()[1][::7] if (sql := compiled(shop_engine(dialect).model, req, dialect)) is not None}
    assert len(often) > 60 and {k: n for k, n in often.items() if n > MOST} == {}
