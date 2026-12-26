"""The statements of `intervals` that hold others inside them (docs/design/noise.md, steps 19 to 22), written for all seven
databases: each parses in its own dialect, a WITH stands only where the database takes one, no CTE's name comes twice where a
nested one is not its own scope, and the types a database does not have are not in it. No database runs them here."""
from __future__ import annotations

import re
from collections import Counter

import pytest
import sqlglot
from conftest import shop_engine
from sqlglot import exp
from test_noise_groups import GROUPS

from maratus.dialect import DIALECTS

READ = {"duckdb": "duckdb", "postgres": "postgres", "pg_duckdb": "postgres", "clickhouse": "clickhouse", "mssql": "tsql", "trino": "trino", "oracle": "oracle"}
MONTHS = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
RATE = "shrunk(orders@refunded, orders)"
BOOT = {"bootstrap": 20}
LEFT = {"a": {"agg": "avg", "of": "revenue", "per": "entity"}}
ASKED = {
    "groups by their units": ({"measures": ["typical_aov", "groups"], "by": ["month"], "define": GROUPS, **MONTHS}, True),
    "groups per replicate": ({"measures": ["all_aov", "day_medians", "typical_aov", "groups"], "by": ["month"], "define": GROUPS, **MONTHS}, BOOT),
    "another anchor": ({"measures": ["revenue@anchor(signup)@D30", "median_order@anchor(signup)@D30"], "by": ["country"], "as_of": "2026-04-30"}, BOOT),
    "outliers ranked again": ({"measures": ["median_order@no_whales", "median_order@no_whales@delta(-1, month)"], "by": ["month"], **MONTHS}, BOOT),
    "a number left out": ({"measures": ["revenue@no_top1", "a@no_top1"], "by": ["month"], "define": LEFT, **MONTHS}, True),
    "a number left out per replicate": ({"measures": ["revenue@no_top1", "a@no_top1", "order_spread"], "by": ["month"], "define": LEFT, **MONTHS}, BOOT),
    "forecasts": ({"measures": ["f", "e"], "by": ["week"], "formulas": {"f": "forecast(revenue, 3, linear)", "e": "expected(revenue, 4, mad)"}, **MONTHS}, BOOT),
    "a smoothing's own factors": ({"measures": ["f"], "by": ["week"], "formulas": {"f": "forecast(revenue, 3, holt, auto)"}, **MONTHS}, BOOT),
    "curves": ({"measures": ["p", "s"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30",
                "formulas": {"p": "projected(running(revenue))", "s": "survival(running(buyers), new_customers)"}}, BOOT),
    "shrunk rates": ({"measures": ["r", "d"], "by": ["month", "agency"], "formulas": {"r": RATE, "d": f"{RATE} - shrunk(orders@paid, orders)"}, **MONTHS}, True),
}
MISSING = {"postgres": r"AS DOUBLE\b(?! PRECISION)", "pg_duckdb": r"AS DOUBLE\b(?! PRECISION)", "clickhouse": r"CAST\(NULL AS (?!Nullable)\w+",
           "mssql": r"\b(?:TRUE|FALSE|DOUBLE(?! PRECISION))\b", "oracle": r"\bDOUBLE\b(?! PRECISION)"}      # what the database does not have (Oracle has TRUE since 23ai)


def _read_by_every_database(request, intervals):
    for dialect, read in READ.items():
        c = shop_engine(dialect).compile({**request, "intervals": intervals})
        assert "no interval" not in next(n for n in c.notes if n.code == "NOISE"), dialect
        tree = sqlglot.parse_one(c.sql, read=read)
        withs = list(tree.find_all(exp.With))
        if dialect in ("mssql", "oracle"):          # SQL Server takes no WITH inside a statement: every CTE at its head
            assert len(withs) == 1 and withs[0].parent is tree, dialect
        if dialect in ("mssql", "oracle", "clickhouse"):
            assert not [n for n, k in Counter(cte.alias.lower() for cte in tree.find_all(exp.CTE)).items() if k > 1], dialect
        if dialect in MISSING:
            assert re.findall(MISSING[dialect], c.sql) == [], dialect


@pytest.mark.parametrize("asked", ASKED)
def test_the_statement_is_one_every_database_reads(asked):
    _read_by_every_database(*ASKED[asked])


def test_a_quantile_by_blocks_is_written_for_every_database(monkeypatch):
    """Only DuckDB reads a bootstrap's quantile from one sort (`sorted_blocks`, step 30); the others keep the sort per replicate until the
    new form is measured there. It is written for them all, so that turning it on is one word."""
    request = {"measures": ["median_order", "median_customer"], "by": ["month", "country"], **MONTHS}
    for dialect in READ:
        sql = shop_engine(dialect).compile({**request, "intervals": BOOT}).sql
        assert ("__before" in sql.lower()) == (dialect == "duckdb"), dialect
    for d in DIALECTS.values():
        monkeypatch.setattr(d, "sorted_blocks", True)
    for dialect in READ:
        assert "__before" in shop_engine(dialect).compile({**request, "intervals": BOOT}).sql.lower(), dialect
    _read_by_every_database(request, BOOT)
