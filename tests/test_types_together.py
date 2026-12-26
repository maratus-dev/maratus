"""Values of two types in one column: a count beside a double, an hour beside a number the statement counts itself, a code of a fixed
length as a text, the seconds of a time. ClickHouse has no common type for a UInt64 and an Int32 or a Float64. Answers by hand."""
from __future__ import annotations

import pytest
import sqlglot

from maratus import Engine, build
from maratus.dialect import dialect

T = "(SELECT 1 AS k, 3 AS n UNION ALL SELECT 1 AS k, 4 AS n UNION ALL SELECT 2 AS k, 5 AS n) AS t"
CASES = {
    "least of a count and a double": (f"SELECT k, least(count(*), 3 / 2) AS v FROM {T} GROUP BY k ORDER BY k", [(1, 1.5), (2, 1.0)]),
    "a CASE of both as a key": (f"SELECT c.v AS v, count(*) AS n FROM (SELECT k, CASE WHEN k = 1 THEN count(*) ELSE CAST(0.5 AS DOUBLE) END AS v FROM {T} GROUP BY k) AS c GROUP BY c.v ORDER BY v",
                                [(0.5, 1), (2.0, 1)]),
    # the running sums of k are 1 and 2; the other part has no value, a double by its cast
    "the same through a star": ((f"SELECT u.v AS v, u.w AS w FROM (SELECT m.*, 0 AS w FROM (SELECT t.n + count(*) AS v FROM {T} GROUP BY t.n) AS m UNION ALL "
                                "SELECT x.v AS v, 1 AS w FROM (SELECT CAST(NULL AS DOUBLE) AS v) AS x) AS u WHERE u.v IS NOT NULL ORDER BY u.v"), [(4.0, 0.0), (5.0, 0.0), (6.0, 0.0)]),
    "an empty double under a sum of whole numbers": ((f"SELECT u.v AS v FROM (SELECT sum(t.k) OVER (ORDER BY t.n ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS v FROM {T} WHERE t.n < 5 "
                                                     "UNION ALL SELECT x.w AS v FROM (SELECT CAST(NULL AS DOUBLE) AS w) AS x) AS u WHERE u.v IS NOT NULL ORDER BY u.v"), [(1.0,), (2.0,)]),
    "seconds since 1970": (("SELECT epoch(TIMESTAMP '1970-01-02 00:00:01.5') - epoch(TIMESTAMP '1970-01-01 00:00:00') AS v, epoch(TIMESTAMP '2026-03-29 03:30:00') - "
                           "epoch(TIMESTAMP '2026-03-29 01:30:00') AS w"), [(86401.5, 7200.0)]),
}


@pytest.mark.parametrize("name", CASES)
def test_values_of_two_types(backend, name):
    if name.startswith("seconds") and backend.name not in ("duckdb", "clickhouse"):
        pytest.skip("epoch is written for ClickHouse here, for the others where a model asks for it (test_nearest_row.py)")
    sql, want = CASES[name]
    assert [tuple(map(float, r)) for r in backend.query(dialect(backend.name).finish(sqlglot.parse_one(sql, read="duckdb")))] == want


def test_a_code_of_a_fixed_length_is_a_text(backend):
    """A FixedString(3) of two and of three letters: the answer's keys are texts, without the zero that fills the shorter one."""
    if backend.name != "clickhouse":
        pytest.skip("the type is ClickHouse's")
    client = backend.other.client
    client.command("DROP TABLE IF EXISTS tt_sales")
    client.command("CREATE TABLE tt_sales (person Int32, day Date, code FixedString(3)) ENGINE = MergeTree ORDER BY tuple()")
    client.command("INSERT INTO tt_sales VALUES (1, '2026-03-01', 'EUR'), (1, '2026-03-02', 'EU'), (1, '2026-03-03', 'EUR')")
    client.command("DROP TABLE IF EXISTS tt_people")
    client.command("CREATE TABLE tt_people (id Int32, joined Date) ENGINE = MergeTree ORDER BY tuple()")
    client.command("INSERT INTO tt_people VALUES (1, '2026-03-01')")
    engine = Engine(build({"name": "codes", "tables": {"tt_people": {"key": "id"}}, "entity": {"table": "tt_people", "key": "id", "anchor": "joined"},
                           "facts": {"sales": {"table": "tt_sales", "date": "day", "entity": "person"}}, "dimensions": {"code": {"table": "tt_sales"}},
                           "measures": {"sales": {"fact": "sales", "agg": "count"}}}), dialect="clickhouse", con=client)
    q = {"measures": ["sales"], "by": ["code"], "as_of": "2026-03-31"}
    assert [tuple(r) for r in engine.run(q).rows] == [("EU", 1), ("EUR", 2)]
    assert [tuple(r) for r in engine.run({**q, "filters": {"code": ["EUR"]}}).rows] == [("EUR", 2)]


def test_a_prefix_of_a_status_and_of_a_text_with_a_percent(backend):
    """starts_with on an Enum8, and on a text whose prefix holds %, _ and a backslash: those are letters there."""
    if backend.name != "clickhouse":
        pytest.skip("the types are ClickHouse's")
    client = backend.other.client
    client.command("DROP TABLE IF EXISTS tt_marks")
    client.command("CREATE TABLE tt_marks (id Int32, status Enum8('completed' = 1, 'counted' = 2, 'paid' = 3), t LowCardinality(String)) ENGINE = MergeTree ORDER BY tuple()")
    client.insert("tt_marks", [(1, "completed", "50%_off"), (2, "counted", "50 off"), (3, "paid", "a\\b"), (4, "paid", "ab")], column_names=["id", "status", "t"])

    def ids(where: str) -> list[int]:
        return [r[0] for r in backend.query(dialect("clickhouse").finish(sqlglot.parse_one(f"SELECT id FROM tt_marks WHERE {where} ORDER BY id", read="duckdb")))]
    assert ids("starts_with(status, 'co')") == [1, 2] and ids("starts_with(status, 'com')") == [1]
    assert ids("starts_with(t, '50%_')") == [1] and ids("starts_with(t, '50')") == [1, 2] and ids("starts_with(t, 'a\\')") == [3]
    empty = dialect("clickhouse").finish(sqlglot.parse_one("SELECT m.id AS id, coalesce((SELECT t.t FROM tt_marks AS t WHERE 1 = 0), 'none') AS v FROM tt_marks AS m WHERE m.id = 1", read="duckdb"))
    assert backend.query(empty) == [(1, "none")]          # an empty value of the column's type, a LowCardinality(String) here


def test_a_statement_larger_than_the_servers_limit_runs(backend):
    """Twelve thousand columns, more than the 50 000 nodes ClickHouse takes by default: the statement raises the limit itself, and a small one says nothing of it."""
    if backend.name != "clickhouse":
        pytest.skip("the limit is ClickHouse's")
    d = dialect("clickhouse")
    sql = d.finish(sqlglot.parse_one("SELECT " + ", ".join(f"t.n + {i} AS c{i}" for i in range(12_000)) + f" FROM {T} WHERE t.n = 5", read="duckdb"))
    assert sum(backend.query(sql)[0]) == 12_000 * 5 + sum(range(12_000)) and "max_ast_elements" in sql
    assert "max_ast_elements" not in d.finish(sqlglot.parse_one("SELECT 1 AS a", read="duckdb"))
