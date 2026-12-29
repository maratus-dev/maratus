"""A model whose tables, columns or types the database does not have (binds.py): said by name when the engine is made, by `check`, and by the request that dies of it."""
from __future__ import annotations

import warnings
from typing import Any

import duckdb
import pytest

from maratus import Engine, ModelWarning, QueryError
from maratus.binds import fault
from maratus.model import build

# Four sales, one of a text that is no date: 10 in January, 20 and 30 in February, 40 on no day.
SALES = "(1, 1, '2026-01-05', 10.0), (2, 1, '2026-02-01', 20.0), (3, 2, '2026-02-02', 30.0), (4, 2, 'n/a', 40.0)"


def model(sales: dict[str, Any] | None = None, measures: dict[str, Any] | None = None, table: str = "sales") -> dict[str, Any]:
    return {"tables": {table: {"key": "sale"}, "people": {"key": "person"}}, "entity": {"table": "people", "key": "person", "anchor": "since"},
            "facts": {"sales": {"table": table, "date": "sold", "entity": "person", **(sales or {})}, "people": {"table": "people", "date": "since", "entity": "person"}},
            "measures": {"paid": {"fact": "sales", "agg": "sum", "expr": "amount"}, "newcomers": {"fact": "people", "agg": "count"}, **(measures or {})}}


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE sales AS SELECT * FROM (VALUES {SALES}) t(sale, person, sold_txt, amount)")
    con.execute("ALTER TABLE sales ADD COLUMN sold DATE")
    con.execute("UPDATE sales SET sold = TRY_CAST(sold_txt AS DATE)")
    con.execute("CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-02-01')) t(person, since)")
    return con


def made(raw: dict[str, Any], con: Any, **more: Any) -> tuple[Engine, list[str]]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ModelWarning)
        engine = Engine(build(raw), con=con, **more)
    assert all(w.filename == __file__ for w in caught)               # the caller's line, not the package's
    return engine, [str(w.message) for w in caught]


CASES = [
    (model({"date": "sold_txt"}), "paid", ["fact sales: date: sold_txt is no date to the database", 'date: "CAST(sold_txt AS DATE)"']),
    (model(measures={"paid": {"fact": "sales", "agg": "sum", "expr": "amont"}}), "paid", ["table sales: column amont, read by measure paid, is not there", "did you mean amount?"]),
    (model(table="saless"), "paid", ["table saless (saless) cannot be read", "did you mean sales?"]),
    (model(measures={"mean": {"fact": "sales", "agg": "avg", "expr": "sold_txt"}}), "mean", ["measure mean: fails", "avg(VARCHAR)"])]


def test_a_column_far_from_the_name_is_not_suggested():
    """DuckDB lists as candidates whatever the table has: of them only a name near the one asked, not merely the first."""
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INT, signup DATE, birth_year INT, branch_id INT, city TEXT)")
    for asked, meant in (("brnch", "branch_id"), ("id", None), ("town", None), ("birthyear", "birth_year"), ("customer", "customer_id"), ("Signup_date", "signup")):
        for sql in (f"SELECT customers.{asked} FROM customers", f"SELECT {asked} FROM customers"):
            said = fault(lambda sql=sql: con.execute(sql))
            assert said is not None and f'"{asked}"' in said and said.partition("; did you mean ")[2] == (f"{meant}?" if meant else ""), said


@pytest.mark.parametrize(("raw", "measure", "words"), CASES, ids=["text date", "no column", "no table", "average of text"])
def test_what_does_not_fit_is_said_at_once_by_check_and_by_the_request(con: Any, raw: dict[str, Any], measure: str, words: list[str]):
    engine, (warned,) = made(raw, con)
    problems = "\n".join(engine.check().problems)
    with pytest.raises(QueryError) as refused:
        engine.run({"measures": [measure], "as_of": "2026-02-28"})
    assert refused.value.code == "MODEL_MISFIT" and isinstance(refused.value.__cause__, duckdb.Error)
    for text in (warned, problems, str(refused.value)):
        assert all(w in text for w in words), text
    assert engine.run({"measures": ["newcomers"], "as_of": "2026-02-28"}).rows == ((2,),)          # what does not read it answers


def test_a_model_that_fits_says_nothing(con: Any):
    engine, warned = made(model(), con)
    assert warned == [] and engine.misfits() == [] and engine.run({"measures": ["paid"], "as_of": "2026-02-28"}).rows == ((100,),)


def test_the_cure_named_answers(con: Any):
    engine, warned = made(model({"date": "TRY_CAST(sold_txt AS DATE)"}), con)
    assert warned == [] and engine.run({"measures": ["paid"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-02-28"}).rows[-1][-1] == 50
    # a text the cast cannot read is the data's, not the model's: the database's own words
    engine, warned = made(model({"date": "CAST(sold_txt AS DATE)"}), con)
    assert warned == []
    with pytest.raises(duckdb.ConversionException, match="n/a"):
        engine.run({"measures": ["paid"], "as_of": "2026-02-28"})


def test_an_anchor_kept_as_text_is_cured_in_its_table(con: Any):
    con.execute("CREATE OR REPLACE TABLE people AS SELECT person, CAST(since AS VARCHAR) AS since FROM people")
    _, (warned,) = made(model(), con)
    assert "SELECT * REPLACE (CAST(since AS DATE) AS since) FROM {people_raw}" in warned and "`people_raw: {source: people}`" in warned
    raw = model()
    raw["tables"] |= {"people": {"key": "person", "sql": "SELECT * REPLACE (CAST(since AS DATE) AS since) FROM {people_raw}"}, "people_raw": {"source": "people"}}
    engine, warned_ = made(raw, con)
    assert warned_ == [] and [x[-1] for x in engine.run({"measures": ["paid"], "by": ["cohort_month"], "as_of": "2026-02-28"}).rows][:2] == [30, 30]           # the 40 of no day are of no cohort


def test_an_engine_that_reads_nothing_when_made_says_it_at_the_request(con: Any):
    raw = model(measures={"paid": {"fact": "sales", "agg": "sum", "expr": "amont"}})
    for more in ({"check_keys": False}, {"profile_seconds": 0}):
        engine, warned = made(raw, con, **more)
        assert warned == []
        with pytest.raises(QueryError, match="column amont, read by measure paid, is not there"):
            engine.run({"measures": ["paid"], "as_of": "2026-02-28"})
