"""What ClickHouse before 26.9 reads otherwise or refuses (docs/databases.md): the statement as it is written for every version, and its rows on whichever server is
reached, against rows counted by hand."""
from __future__ import annotations

import pytest

from maratus.dialect import dialect

KEYS = "SELECT r.k0 AS k0, grouping(r.k0) AS t0, count(*) AS c FROM (SELECT a AS k0 FROM cv_rows) AS r GROUP BY GROUPING SETS ((r.k0), ()) ORDER BY t0, k0"
DIGITS = "SELECT count(*) AS c FROM cv_rows AS x JOIN (SELECT 1 * a.n + 10 * b.n AS n FROM (SELECT 0 AS n UNION ALL SELECT 1 AS n) AS a CROSS JOIN (SELECT 0 AS n UNION ALL SELECT 1 AS n) AS b) AS n ON x.i = n.n"
# what is asked -> what stands in the SQL, and the rows: a, i, j are ('x', 1, 1), ('y', -5, 10), ('y', 10, -5)
ASKED = {
    KEYS: ("toNullable(k0) AS k0", [("x", 0, 1), ("y", 0, 2), (None, 1, 3)]),
    DIGITS: ("AS Nullable(Int32)) AS n", [(2,)]),
    "SELECT count(*) AS c FROM cv_rows AS x WHERE x.i IN (1, x.j + 15)": ("x.i = 1 OR x.i = x.j + 15", [(2,)]),
    "SELECT concat(x.a, x.i, '!') AS v FROM cv_rows AS x ORDER BY v": ("CAST(x.i AS Nullable(String))", [("x1!",), ("y-5!",), ("y10!",)]),
    "SELECT p.a AS a, q.c AS c FROM (SELECT x.a, 1 AS __probe_j FROM cv_rows AS x WHERE x.i = 1) AS p LEFT JOIN (SELECT count(*) AS c, 1 AS __probe_j FROM cv_rows AS y) AS q ON p.__probe_j = q.__probe_j":
        ("ON TRUE", [("x", 3)]),
}


@pytest.mark.parametrize("sql", ASKED)
def test_the_statement_is_one_every_version_reads(sql):
    assert ASKED[sql][0] in dialect("clickhouse").finish(sql)


def test_a_list_of_constants_stays_a_list():
    assert "IN (1, 2)" in dialect("clickhouse").finish("SELECT x.i IN (1, 2) AS v FROM cv_rows AS x")


@pytest.mark.database
def test_the_rows_are_those_counted_by_hand(con):
    from backends import connect
    db = connect("clickhouse")
    if db is None:
        pytest.skip("clickhouse is not reachable")
    con.execute("CREATE OR REPLACE TABLE cv_rows AS SELECT * FROM (VALUES ('x', 1::BIGINT, 1::BIGINT), ('y', -5, 10), ('y', 10, -5)) v(a, i, j)")
    db.load(con, ["cv_rows"])
    con.execute("DROP TABLE cv_rows")
    assert {sql: db.query(dialect("clickhouse").finish(sql)) for sql in ASKED} == {sql: rows for sql, (_, rows) in ASKED.items()}
