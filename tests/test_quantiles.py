"""A continuous quantile (a median, `quantile(q)`, a trim's threshold) is a DOUBLE on every database: DuckDB's
quantile_cont of a DECIMAL is rounded to the column's scale, PostgreSQL's percentile_cont takes double precision only,
ClickHouse's interpolated quantiles return Float64. The engine casts to DOUBLE first, so the four agree to the last place."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, build


def _engine(dialect: str) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"p90_cents": {"fact": "orders", "agg": "quantile(0.9)", "expr": "CAST(amount AS DECIMAL(12, 2))"},
                        "median_cents": {"fact": "orders", "agg": "median", "expr": "CAST(amount AS DECIMAL(12, 2))"}}
    return Engine(build(raw), dialect=dialect)


def test_a_quantile_of_a_decimal_column_is_not_rounded_to_its_scale(con, backend):
    want = con.execute("""
        SELECT CAST(date_trunc('month', order_date) AS DATE),
               quantile_cont(CAST(CAST(amount AS DECIMAL(12, 2)) AS DOUBLE), 0.9),
               quantile_cont(CAST(CAST(amount AS DECIMAL(12, 2)) AS DOUBLE), 0.5)
        FROM orders GROUP BY 1 ORDER BY 1""").fetchall()
    # the data tells the two apart: some month's quantile has more places than the column's two
    assert any(abs(round(v, 2) - v) > 1e-9 for r in want for v in r[1:])
    got = backend.query(_engine(backend.name).compile({"measures": ["p90_cents", "median_cents"], "by": ["month"]}).sql)
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0]
        assert [float(v) for v in g[1:]] == pytest.approx(list(w[1:]), rel=1e-12, abs=1e-12), (g, w)
