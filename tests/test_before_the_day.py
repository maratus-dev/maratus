"""A dimension of a state read just before a row (`before: true`) whose rows start on days without a time, on a fact dated by
times (a hospital's new users of a drug, 23 Dec 2026): just before the day of the row. Compared with its time, every
prescription found itself in force already, and there were no new users at all."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator, with_roles

from maratus import Engine, build

# Ann: new on 1 March, again on 10 April (the supply of 1 March lasts 60 days) and twice on 1 June (the supply of 10 April ends on 9 June).
# Bob: twice on 5 March, new both times: neither is before the day. Cid: new on 1 March; on 30 April, the day the supply ends, still supplied.
ROWS = """(VALUES ('ann', TIMESTAMP '2026-03-01 08:00'), ('ann', TIMESTAMP '2026-04-10 09:30'), ('ann', TIMESTAMP '2026-06-01 10:00'), ('ann', TIMESTAMP '2026-06-01 18:00'),
                  ('bob', TIMESTAMP '2026-03-05 08:00'), ('bob', TIMESTAMP '2026-03-05 12:00'),
                  ('cid', TIMESTAMP '2026-03-01 00:00'), ('cid', TIMESTAMP '2026-04-30 07:00')) t(patient, start)"""
AS_OF = "2026-12-31"


def _model(start: str = "CAST(start AS DATE)", **fact: Any) -> dict[str, Any]:
    return {"tables": {"patients": {"key": "patient"}}, "entity": {"table": "patients", "key": "patient"},
            "facts": {"scripts": {"table": "scripts", "date": "start", "entity": "patient"},
                      "supplied": {"table": "scripts", "from": start, "to": "CAST(start AS DATE) + 60", "entity": "patient"}, **fact},
            "dimensions": {"supplied_before": {"fact": "supplied", "agg": "count", "before": True},
                           "supply_before": {"fact": "supplied", "expr": "CAST(start AS DATE)", "type": "date", "before": True}},
            "measures": {"written": {"fact": "scripts", "agg": "count"}, "begun": {"fact": "supplied", "agg": "count", "read": "started"},
                         "ran_out": {"fact": "supplied", "agg": "count", "read": "ended"},
                         "at_nine": {"fact": "supplied", "agg": "count", "read": "closing", "at": "09:00"}}}


@pytest.fixture
def db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE scripts AS SELECT * FROM {ROWS}")
    con.execute("CREATE TABLE patients AS SELECT DISTINCT patient FROM scripts")
    return con


def _both(db: Any, raw: dict[str, Any], q: dict[str, Any]) -> list[tuple[Any, ...]]:
    m = with_roles(build(raw))
    rows = [tuple(r) for r in Engine(m, con=db).run({**q, "as_of": AS_OF}).rows]
    want = [tuple(r) for r in Evaluator(m, db, Data(m, db)).answer({"by": [], **q, "as_of": AS_OF})]
    assert rows == want, (rows, want)
    return rows


@pytest.mark.parametrize("start", ["CAST(start AS DATE)", "date_trunc('day', start)"])
def test_new_users_are_those_without_a_supply_before_the_day(db, start):
    assert _both(db, _model(start), {"measures": ["written"], "by": ["supplied_before"]}) == [(0, 4), (1, 4)]      # by the time of day: (0, 1), (1, 2), (2, 3), (3, 2)
    got = _both(db, _model(start), {"measures": ["written"], "by": ["supply_before"], "filters": {"supplied_before": 1}})
    assert [(str(d), n) for d, n in got] == [("2026-03-01", 2), ("2026-04-10", 2)]


def test_a_row_of_the_same_fact_and_the_end_of_one(db):
    """Starts are read as the prescriptions are; a supply that runs out is labelled at its own end, still in force just before it."""
    assert _both(db, _model(), {"measures": ["begun"], "by": ["supplied_before"]}) == [(0, 4), (1, 4)]
    assert min(n for n, _ in _both(db, _model(), {"measures": ["ran_out"], "by": ["supplied_before"]})) == 1


def test_a_state_read_at_a_time_of_day(db):
    """On 1 March at nine Ann's and Cid's first supplies hold, and nothing did before the day; just before nine each held itself."""
    q = {"measures": ["at_nine"], "by": ["supplied_before"], "period": ["2026-03-01", "2026-03-01"]}
    assert _both(db, _model(), q) == [(0, 2)]


def test_a_column_of_days_is_noted(db):
    """A column alone is compared as it is; the profile knows it holds days, and the answer says what that does."""
    db.execute("ALTER TABLE scripts ADD COLUMN day DATE")
    db.execute("UPDATE scripts SET day = CAST(start AS DATE)")
    raw = _model("day")
    r = Engine(build(raw), con=db).run({"measures": ["written"], "by": ["supplied_before"], "as_of": AS_OF})
    assert [tuple(x) for x in r.rows] == [(0, 1), (1, 2), (2, 3), (3, 2)]
    assert ["supplied_before is read just before scripts.start" in str(n) for n in r.notes if n.code == "COLUMN_TYPE"] == [True]
    r = Engine(build(_model()), con=db).run({"measures": ["written"], "by": ["supplied_before"], "as_of": AS_OF})
    assert not [n for n in r.notes if n.code == "COLUMN_TYPE"]


def test_it_compiles_on_every_database():
    m = build(_model())
    for name in ("duckdb", "postgres", "clickhouse", "trino", "mssql", "oracle", "pg_duckdb"):
        assert Engine(m, dialect=name).compile({"measures": ["written", "at_nine"], "by": ["supplied_before"], "as_of": AS_OF, "period": ["2026-03-01", "2026-03-31"]}).sql
