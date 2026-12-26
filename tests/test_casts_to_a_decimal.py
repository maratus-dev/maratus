"""CAST(x AS DECIMAL(p, s)) rounds half away from zero on every database, of a double, of a DECIMAL with more places and of a text:
ClickHouse cuts the digits off. The answers are written by hand."""
from __future__ import annotations

from decimal import Decimal

import pytest
import sqlglot

from maratus.dialect import dialect

# a value and the same in three places; 0.0025 and 1.0045 are a little below the tie as doubles, 1234567.8915 times a million million is
VALUES = {"-0.1239": "-0.124", "-0.1235": "-0.124", "0.1234": "0.123", "0.0005": "0.001", "0.0025": "0.003", "2.0005": "2.001", "1.0045": "1.005",
          "1234567.8915": "1234567.892", "7": "7", "-0.0004": "0"}


@pytest.fixture(scope="module")
def cast(con, backend):
    con.execute("CREATE OR REPLACE TABLE cd_rows AS SELECT * FROM (VALUES " + ", ".join(f"({i}, CAST('{v}' AS DOUBLE), CAST({v} AS DECIMAL(18, 6)), '{v}')" for i, v in enumerate(VALUES))
                + ", (99, NULL, NULL, NULL)) r(id, d, m, t)")
    con.execute("CREATE OR REPLACE TABLE cd_given AS SELECT id, d, t FROM cd_rows")       # the DECIMAL is made there, of the text
    backend.load(["cd_given"])

    def rows(x: str, to: str = "DECIMAL(18, 3)") -> list:
        sql = sqlglot.parse_one(f"SELECT CAST({x} AS {to}) AS v FROM cd_given ORDER BY id", read="duckdb")
        got = backend.other.query(dialect(backend.name).finish(sql)) if backend.other else con.execute(dialect("duckdb").finish(sql)).fetchall()
        return [r[0] if r[0] is None else Decimal(str(r[0])) for r in got]
    return rows


@pytest.mark.parametrize("x", ["d", "t", "CAST(t AS DECIMAL(18, 6))", "CAST(d AS DECIMAL(18, 6))"])
def test_a_cast_to_a_decimal_rounds(cast, x):
    want = [Decimal(v) for v in VALUES.values()]
    assert cast(x) == [*want, None]
    assert cast(f"-({x.replace('t', 'CAST(t AS DECIMAL(18, 6))') if x == 't' else x})") == [*(-v for v in want), None]


def test_to_whole_numbers_and_to_many_places(cast):
    assert cast("d", "DECIMAL(18, 0)")[:4] == [0, 0, 0, 0] and cast("d * 4", "DECIMAL(18, 0)")[7] == 4938272
    assert cast("t", "DECIMAL(38, 18)")[7] == Decimal("1234567.8915")


@pytest.mark.parametrize(("places", "halves"), [
    ("", {"2.5": 3, "-2.5": -3, "11557.5": 11558, "-11557.5": -11558, "1234567.5": 1234568, "0.4999999": 0, "99999999.5": 100000000}),
    (", 1", {"0.25": 0.3, "11557.25": 11557.3, "-1234567.75": -1234567.8, "0.0499999": 0.0}),
    (", 6", {"0.1234568": 0.123457, "11557.4999999999": 11557.5})])
def test_a_half_is_rounded_away_from_zero_whatever_its_size(backend, places, halves):
    """round(x, n) of a double: pg_duckdb made 11557 of 11557.5, since DuckDB has no 18 places after so large a number."""
    asked = ", ".join(f"round(CAST('{v}' AS DOUBLE){places}) AS r{i}" for i, v in enumerate(halves))
    sql = dialect(backend.name).finish(sqlglot.parse_one(f"SELECT {asked} FROM (SELECT 1 AS one) AS o", read="duckdb"))
    import duckdb
    (got,) = backend.other.query(sql) if backend.other else duckdb.sql(sql).fetchall()
    assert [float(x) for x in got] == pytest.approx([float(v) for v in halves.values()], abs=1e-9)
