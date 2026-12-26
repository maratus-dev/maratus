"""What keeps a test worker small (22 Dec 2026): DuckDB's threads and memory, the reference's bounded memo."""
from __future__ import annotations

from decimal import Decimal

import duckdb


def test_every_duckdb_connection_has_two_threads_and_bounded_memory():
    """conftest.py gives every connection of the tests the settings the queue gives the threads; a direct run too."""
    from conftest import DUCKDB_CONFIG
    c = duckdb.connect()
    try:
        threads, limit = c.execute("SELECT current_setting('threads'), current_setting('memory_limit')").fetchone()
    finally:
        c.close()
    amount, unit = limit.split()
    size = float(amount) * {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}[unit]
    assert threads == 2
    assert DUCKDB_CONFIG["memory_limit"] == "2GiB"
    assert size == 2 * 1024 ** 3, limit


def test_the_reference_calc_memo_is_bounded_and_tells_sql_types_apart(monkeypatch):
    """A worker's memo of calculated values keeps a bounded number of rows, and 1, 1.0, True and Decimal(1) are
    different keys as they are in SQL."""
    import reference
    con = duckdb.connect()
    monkeypatch.setattr(reference.calculator, "CALCULATED_MAX", 3)
    reference.CALCULATED.clear()
    try:
        assert len({reference._typed(v) for v in (1, 1.0, True, Decimal(1))}) == 4
        for n in range(5):
            assert reference.calc(con, "x + 1", ["x"], [(n,)]) == [n + 1]
            assert reference.calc(con, "x + 1", ["x"], [(n,)]) == [n + 1]          # the second reads the memo
        assert len(reference.CALCULATED) == 3
        assert reference.calc(con, "x + 1", ["x"], [(0,)]) == [1]                  # left the memo: computed again
        assert "taken" in reference.Data.PER_REQUEST
    finally:
        reference.CALCULATED.clear()
        con.close()
