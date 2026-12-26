"""What does not fit is said on every database in reach (test_binds.py has the rules, on DuckDB), its cure answers there, and a psycopg connection is left as it was."""
from __future__ import annotations

import re
import warnings
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

from maratus import Engine, ModelWarning, QueryError
from maratus.binds import dates_of_text
from maratus.model import build

# 10 on 5 January, 20 on 7 February; the same days written two ways; `mixed` has a text that is no date
SALES = "(1, 1, DATE '2026-01-05', '2026-01-05', '05.01.2026', '2026-01-05', 10::DOUBLE), (2, 2, DATE '2026-02-07', '2026-02-07', '07.02.2026', 'n/a', 20::DOUBLE)"
JANUARY = {"measures": ["paid"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28"}


def model(table: str, date: str = "sold", expr: str = "amount", agg: str = "sum") -> dict[str, Any]:
    return {"tables": {"sales": {"source": table}}, "facts": {"sales": {"table": "sales", "date": date}}, "measures": {"paid": {"fact": "sales", "agg": agg, "expr": expr}}}


@pytest.fixture(scope="module")
def table(backend: Any) -> str:
    backend.duck.execute(f"CREATE OR REPLACE TABLE bind_sales AS SELECT * FROM (VALUES {SALES}) t(sale, buyer, sold, iso, dotted, mixed, amount)")
    backend.load(["bind_sales"])
    return "bind_sales"


def connection(backend: Any) -> Any:
    return backend.duck if backend.other is None else getattr(backend.other, "con", None) or backend.other.client


def made(raw: dict[str, Any], dialect: str, con: Any, **more: Any) -> tuple[Engine, list[str]]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ModelWarning)
        engine = Engine(build(raw), dialect=dialect, con=con, **more)
    return engine, [str(w.message) for w in caught if issubclass(w.category, ModelWarning)]


def paid(engine: Engine) -> list[float]:
    return [float(r[0]) for r in engine.run(JANUARY).rows]


@pytest.mark.parametrize(("more", "words"), [({"date": "iso"}, "fact sales: date: iso is no date to the database"), ({"expr": "amont"}, "column amont, read by measure paid, is not there"),
                                             ({"expr": "iso", "agg": "avg"}, "measure paid: fails: ")], ids=["text_date", "no_column", "average_of_text"])
def test_what_does_not_fit_is_said_when_the_engine_is_made_and_by_the_request(backend: Any, table: str, more: dict[str, str], words: str):
    if backend.name == "mssql" and "date" in more:
        pytest.skip("SQL Server converts the text to a date by itself")
    if backend.name == "trino" and more.get("agg") == "avg":
        pytest.skip("the average is of CAST(x AS DOUBLE) there: a text fails when a row has it, not over no rows")
    engine, warned = made(model(table, **more), backend.name, connection(backend))
    assert len(warned) == 1 and words in warned[0] and "Received ClickHouse" not in warned[0]
    with pytest.raises(QueryError) as refused:
        engine.run(JANUARY)
    assert refused.value.code == "MODEL_MISFIT" and words in str(refused.value)
    engine, warned = made(model(table), backend.name, connection(backend))
    assert warned == [] and paid(engine) == [10]


def test_the_cure_a_date_of_text_is_told_answers_on_its_database(backend: Any, table: str):
    whole, other, _ = dates_of_text("iso", backend.name)
    _, warned = made(model(table, date="iso"), backend.name, connection(backend))
    if backend.name != "mssql":
        assert f'`date: "{whole}"`' in warned[0] and f'`"{other}"`' in warned[0]
    for date in (whole, other.replace("iso", "dotted")):
        engine, warned = made(model(table, date=date), backend.name, connection(backend))
        assert warned == [] and paid(engine) == [10], date


def test_an_anchor_of_text_is_cured_in_its_table(backend: Any, table: str):
    raw = model(table)
    raw["entity"], raw["tables"]["people"], raw["facts"]["sales"]["entity"] = {"table": "people", "key": "buyer", "anchor": "iso"}, {"source": table, "key": "buyer"}, "buyer"
    if backend.name == "mssql":
        pytest.skip("SQL Server converts the text to a date by itself")
    _, (warned,) = made(raw, backend.name, connection(backend))
    cure = {k: v for text in re.findall(r"`([^`]+)`", warned) for k, v in yaml.safe_load(text.replace(", ... FROM", " FROM")).items()}
    raw["tables"] |= {"people": cure["people"], "people_raw": {"source": table}}
    engine, warned_ = made(raw, backend.name, connection(backend), profile_seconds=60)
    assert warned_ == [] and engine.run({"measures": ["paid"], "by": ["cohort_month"], "as_of": "2026-02-28"}).rows


def test_a_text_that_is_no_date_does_what_the_note_says(backend: Any, table: str):
    note, date = dates_of_text("mixed", backend.name)[2], "CAST(mixed AS DATE)"
    if "TRY_CAST" in note:
        date = "TRY_CAST(mixed AS DATE)"
    elif "left empty" not in note:
        pytest.skip("such a text stops the statement, and the note promises nothing")
    assert paid(made(model(table, date=date), backend.name, connection(backend))[0]) == [10]


# --- the state of a psycopg connection: the caller's transaction is the caller's

IDLE, OPEN, ABORTED = 0, 2, 3


@pytest.fixture
def own(backend: Any, table: str) -> Iterator[Any]:
    """A connection as psycopg makes it, without autocommit, in the schema of the tests."""
    if backend.name not in ("postgres", "pg_duckdb"):
        pytest.skip("a psycopg connection")
    import psycopg
    from backends import PG
    with psycopg.connect(PG) as con:
        con.execute(f"SET search_path = {backend.other.schema}")
        con.commit()
        yield con
        con.rollback()


def state(con: Any) -> int:
    return int(con.info.transaction_status)


def test_the_checks_leave_the_transaction_as_it_was(backend: Any, table: str, own: Any, caplog: Any):
    bad = model(table, date="iso", expr="amont")
    for before in (IDLE, OPEN):
        if before == OPEN:
            own.execute("CREATE TEMP TABLE mine AS SELECT 1 AS x")            # the caller's own work, not committed
        engine, (warned,) = made(bad, backend.name, own)
        assert state(own) == before and "iso is no date" in warned and "amont" in warned and "aborted" not in warned
        assert "amont" in str(engine.check()) and state(own) == before
        with pytest.raises(QueryError) as refused:
            engine.run(JANUARY)
        assert refused.value.code == "MODEL_MISFIT" and state(own) == before
        with pytest.raises(Exception, match="division by zero"):
            Engine(build(model(table, expr="amount / (sale - sale)")), dialect=backend.name, con=own, check_keys=False)._rows("SELECT 1 / 0")       # a failure of the data
        assert state(own) == before
    assert own.execute("SELECT x FROM mine").fetchall() == [(1,)]
    assert not [r for r in caplog.records if "ignored in rollback" in r.getMessage()]


def test_an_aborted_transaction_is_said_and_nothing_else(backend: Any, table: str, own: Any, caplog: Any):
    with pytest.raises(Exception, match="nowhere"):
        own.execute("SELECT * FROM nowhere")
    assert state(own) == ABORTED
    engine, (warned,) = made(model(table), backend.name, own)
    assert "aborted" in warned and "neither the model nor the data was checked" in warned and "cannot be read" not in warned
    with pytest.raises(Exception, match="transaction is aborted") as e:
        engine.run(JANUARY)
    assert not isinstance(e.value, QueryError) and state(own) == ABORTED
    own.rollback()
    assert paid(engine) == [10]
    assert not [r for r in caplog.records if "ignored in rollback" in r.getMessage()]


def test_an_answer_keeps_the_transaction_it_is_asked_in(backend: Any, table: str, own: Any):
    """Two answers in one repeatable-read transaction see one state of the data: the first opens it, neither ends it."""
    import psycopg
    if backend.name == "pg_duckdb":
        pytest.skip("each statement there has a transaction of its own, for its setting")
    own.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    engine, _ = made(model(table), backend.name, own)
    assert paid(engine) == [10] and state(own) == OPEN
    backend.other.con.execute(f"INSERT INTO {table} (sale, sold, amount) VALUES (3, DATE '2026-01-06', 5)")
    try:
        assert paid(engine) == [10] and state(own) == OPEN
        own.rollback()
        assert paid(engine) == [15]
    finally:
        own.rollback()
        backend.other.con.execute(f"DELETE FROM {table} WHERE sale = 3")
