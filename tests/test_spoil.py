"""tests/spoil.py on statements written by hand: what is spoiled, what is left alone."""
from __future__ import annotations

from pathlib import Path

import spoil
import sqlglot
from spoil_explained import EXPLAINED, KINDS

SOURCE = Path(spoil.PACKAGE)


def test_every_explained_place_has_a_known_reason_in_a_module_of_the_engine():
    """Whether its line is still there `spoil.py report` says: a change of the line is no failure of whoever changed it."""
    assert [(module, kind) for module, _, _, kind in EXPLAINED if kind not in KINDS or not (SOURCE / module).exists()] == []


def _spoilings(sql: str) -> dict[str, str]:
    """What is done -> the statement after it."""
    tree, out = sqlglot.parse_one(sql, read="duckdb"), {}
    for s in spoil._sites(tree):
        bad = tree.copy()
        s.edit(next(x for i, x in enumerate(bad.walk()) if i == s.index))
        out[s.done + (f" {len(out)}" if s.done in out else "")] = bad.sql("duckdb")
    return out


def test_each_node_is_spoiled_alone():
    assert _spoilings("SELECT COUNT(DISTINCT a) FROM t LEFT JOIN u ON t.k = u.k WHERE a < 1 AND b") == {
        "count(DISTINCT) to count": "SELECT COUNT(a) FROM t LEFT JOIN u ON t.k = u.k WHERE a < 1 AND b",
        "LEFT JOIN to INNER": "SELECT COUNT(DISTINCT a) FROM t JOIN u ON t.k = u.k WHERE a < 1 AND b",
        "< to <=": "SELECT COUNT(DISTINCT a) FROM t LEFT JOIN u ON t.k = u.k WHERE a <= 1 AND b",
        "a term of AND dropped": "SELECT COUNT(DISTINCT a) FROM t LEFT JOIN u ON t.k = u.k WHERE b",
        "a term of AND dropped 4": "SELECT COUNT(DISTINCT a) FROM t LEFT JOIN u ON t.k = u.k WHERE a < 1"}
    assert _spoilings("SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) FROM t WHERE x BETWEEN 1 AND 2") == {
        "frame's start moved by one": "SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 7 PRECEDING AND CURRENT ROW) FROM t WHERE x BETWEEN 1 AND 2",
        "frame's end moved by one": "SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND 1 PRECEDING) FROM t WHERE x BETWEEN 1 AND 2",
        "the one condition dropped": "SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) FROM t WHERE TRUE",
        "BETWEEN without its first value": "SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) FROM t WHERE (x > 1 AND x <= 2)",
        "BETWEEN without its last value": "SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) FROM t WHERE (x >= 1 AND x < 2)"}


def test_the_greater_of_two_values_is_left_alone():
    assert _spoilings("SELECT CASE WHEN a < b THEN b ELSE a END FROM t") == {}
    assert set(_spoilings("SELECT CASE WHEN a < b THEN b ELSE c END FROM t")) == {"< to <="}
