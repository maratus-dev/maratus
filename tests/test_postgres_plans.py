"""What PostgreSQL pulls up into the query around it is kept apart where its expressions would be written out too many times
(dialect_postgres_plans.py)."""
from __future__ import annotations

import copy
import re

import pytest
import sqlglot

from maratus import Engine, build
from maratus.dialect import dialect


def chain(steps: int, last: str = "x * x + x AS x", first: str = "a + 1 AS x") -> str:
    """Each step reads the column of the one before three times: 3 ** steps readings of `a` once all are pulled up."""
    sql = f"SELECT {first} FROM r"
    for i in range(steps):
        sql = f"SELECT {last} FROM ({sql}) AS s{i}"
    return sql


def written(sql: str, name: str = "postgres") -> str:
    return dialect(name).finish(sqlglot.parse_one(sql, read="duckdb"))


def test_a_long_chain_is_cut_and_a_short_one_is_not():
    assert written(chain(4)).count("OFFSET 0") == 0
    assert written(chain(12)).count("OFFSET 0") == 2           # 3 ** 6 nodes and more a step, twice in twelve steps
    assert "OFFSET" not in written(chain(12), "pg_duckdb") and "OFFSET" not in written(chain(12), "duckdb")


def test_a_step_of_the_plan_needs_no_cut():
    grouped = chain(12).replace("FROM r", "FROM r GROUP BY a").replace("FROM (", "FROM (", 1)
    assert written(grouped).count("OFFSET 0") == 2               # only the innermost is a step: the chain above it is as long
    aggregated = chain(5, "max(x) * max(x) + max(x) AS x")
    assert "OFFSET" not in written(aggregated)


def test_a_cte_read_once_is_pulled_up_and_one_read_twice_or_materialized_is_not():
    inner, outer = chain(5), "SELECT " + " + ".join(["c.x"] * 3) + " AS y FROM c"
    assert "AS x FROM r" in inner
    assert "OFFSET 0) SELECT" in written(f"WITH c AS ({inner}) {outer}")
    assert "OFFSET 0) SELECT" not in written(f"WITH c AS MATERIALIZED ({inner}) {outer}")
    assert "OFFSET 0) SELECT" not in written(f"WITH c AS ({inner}) {outer} UNION ALL SELECT x FROM c")


def test_only_the_source_it_grows_by_is_kept_apart():
    sql = written(f"SELECT s.x * s.x * s.x + n.b FROM ({chain(5)}) AS s CROSS JOIN (SELECT b + 1 AS b FROM n) AS n")
    assert sql.count("OFFSET 0") == 1 and "FROM n) AS n" in sql


def test_the_first_row_of_a_group_is_not_an_equality():
    inner = "SELECT k, v, row_number() OVER (PARTITION BY k ORDER BY v) AS n, count(*) OVER (PARTITION BY k) AS c FROM r"
    assert written(f"SELECT k FROM ({inner}) AS s WHERE s.n = 1 AND v > 2").endswith("WHERE s.n <= 1 AND v > 2")
    assert "WHERE n <= 1 AND" in written(f"WITH s AS ({inner}) SELECT k FROM s WHERE n = 1 AND v = 1") and "v = 1" in written(f"SELECT 1 FROM ({inner}) s WHERE v = 1")
    assert "AND s.n <= 1" in written(f"SELECT r.k FROM r LEFT JOIN ({inner}) AS s ON s.k = r.k AND s.n = 1")
    for same in ("c = 1", "n = 2", "n = 1 OR v = 2", "NOT n = 1"):
        assert "<=" not in written(f"SELECT k FROM ({inner}) AS s WHERE {same}")
    assert "<=" not in written(f"SELECT k FROM ({inner}) AS s WHERE n = 1", "pg_duckdb") + written(f"SELECT k FROM ({inner}) AS s WHERE n = 1", "duckdb")


def test_the_rows_are_the_same(con, backend):
    con.execute("CREATE OR REPLACE TABLE pp_r AS SELECT 0.25::DOUBLE AS a UNION ALL SELECT -1.5")
    r = (backend.load(["r"], prefix="pp_") or {"r": "pp_r"})["r"]

    def value(a: float) -> float:
        x = a + 1
        for _ in range(12):
            x = (x * x + x) / 4
        return x
    tree = sqlglot.parse_one(chain(12, "(x * x + x) / 4 AS x").replace("FROM r", f"FROM {r}"), read="duckdb")
    got = sorted(float(x) for (x,) in backend.query(dialect(backend.name).finish(tree)))
    assert got == pytest.approx(sorted([value(0.25), value(-1.5)]), rel=1e-12)


def test_the_interval_of_a_shrunk_rate_is_cut_on_postgres_alone(engine):
    """14.4 s for 9 rows on the test data without it, 0.1 s with it."""
    request = {"measures": ["s"], "by": ["month", "agency"], "formulas": {"s": "shrunk(orders@refunded, orders)"}, "intervals": True,
               "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
    cuts = {d: Engine(engine.model, dialect=d).compile(request).sql.count("OFFSET 0") for d in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino")}
    assert cuts.pop("postgres") >= 3 and not any(cuts.values())


def test_the_periods_a_window_ends_in_are_made_once():
    """Joined to the rows by a range they were made again for each row: 3.0 s for this request on the test data, 0.02 s once."""
    from test_differential import RAW
    model = build(copy.deepcopy(RAW))
    request = {"measures": ["best_recent@DAY0"], "by": ["cohort_week", "fiscal_quarter"], "as_of": "2026-04-07", "cohort": ["2026-02-09", "2026-04-21"]}
    made = {d: re.findall(r"\bp\d+e AS (MATERIALIZED )?\(", Engine(model, dialect=d).compile(request).sql) for d in ("duckdb", "postgres")}
    assert made == {"duckdb": [""], "postgres": ["MATERIALIZED "]}
