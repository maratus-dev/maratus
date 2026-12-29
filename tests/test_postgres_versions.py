"""PostgreSQL before 16 has no pg_input_is_valid: TRY_CAST goes by the form of the text there (Postgres.of_version). The form lets through what the server casts and
nothing else: compared on whichever server is reached, over every day a calendar has and has not."""
from __future__ import annotations

import pytest

from maratus.dialect import dialect

TEXTS = ["12.5", "-2.5", "7", " 7 ", "007", "1e3", "1E-3", ".5", "5.", ".", "+", "", " ", "abc", "1,000", "+5", "-0", "1e", "1 2", "2024", "2024-1-5", "2024-01-5", " 2024-01-05 ",
         "2024-02-29 23:30:00", "2024-02-29T23:30:00", "2024-02-29 23:30", "2024-02-29 23:30:00.123", "2024-02-29 24:30:00", "2024-02-29 23:60:00", "2024-02-29 10", "2024-02-29x", "2024-02-29 abc", "0000-01-01", "2024-00-10", "2024-13-01",
         "2024-01-00", "24-01-05", "2024/01/05", "2024/1/5 10:00", "2024/01-05", "2024-01/05", "2023/02/29", "2024-02-29 23:30:00Z", "2024-02-29 23:30:00+02", "2024-02-29 23:30:00-03:30", "x2024-02-29", "2024-02-29\n"]
DAYS = [f"{y}-{m:02}-{d:02}" for y in (1600, 1700, 1899, 1900, 1996, 2000, 2023, 2024, 2100, 2400) for m in range(1, 13) for d in range(27, 33)]


@pytest.fixture(scope="module")
def postgres():
    from backends import connect
    db = connect("postgres")
    if db is None:
        pytest.skip("postgres is not reachable")
    return db


@pytest.mark.parametrize("version, asks", [("14.25", False), ("15.8 (Debian 15.8-1)", False), ("16", True), ("19.1", True), (None, True)])
def test_the_statement_asks_the_server_only_where_it_can_answer(version, asks):
    d = dialect("postgres").of_version(version)
    for kind in ("DOUBLE", "INTEGER", "DATE", "TIMESTAMP"):
        assert ("PG_INPUT_IS_VALID" in d.finish(f"SELECT try_cast(c AS {kind}) AS v FROM t").upper()) is asks, (version, kind)
    assert "PG_INPUT_IS_VALID" in dialect("postgres").finish("SELECT try_cast(c AS DATE) AS v FROM t").upper()        # the dialect shared by all is as it was


@pytest.mark.database
@pytest.mark.parametrize("kind", ["DOUBLE", "INTEGER", "BIGINT", "DATE", "TIMESTAMP", "DECIMAL(18, 2)"])
def test_the_form_lets_through_what_the_server_casts(con, postgres, kind):
    """The statement for 15 on this server lets through DuckDB's days; where the server is 16 or later, all that it lets through itself. Not among the texts: 0x1F, a number since 16."""
    texts = [*TEXTS, *DAYS] if kind in ("DATE", "TIMESTAMP") else [*TEXTS, *DAYS, "nan", "NaN", "inf", "-Infinity", "1e30"]       # DATE 'infinity' is a day psycopg cannot hold
    con.execute("CREATE OR REPLACE TABLE pv_texts AS SELECT unnest(?::VARCHAR[]) AS c", [texts])
    postgres.load(con, ["pv_texts"])
    asked = f"SELECT c, try_cast(c AS {kind}) AS v FROM pv_texts ORDER BY c"
    old = dict(postgres.query(dialect("postgres").of_version("15").finish(asked)))
    if postgres.con.info.server_version >= 160_000:
        new = dict(postgres.query(dialect("postgres").finish(asked)))
        assert {c: (old[c], new[c]) for c in new if str(old[c]) != str(new[c])} == {}
    if kind in ("DATE", "TIMESTAMP"):
        assert {c for c in DAYS if old[c] is not None} == {c for (c,) in con.execute("SELECT c FROM pv_texts WHERE try_cast(c AS DATE) IS NOT NULL").fetchall()} & set(DAYS)
    con.execute("DROP TABLE pv_texts")
