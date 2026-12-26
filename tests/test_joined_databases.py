"""A date and an owner through joins, and names out of a spreadsheet, on every database in reach: the examples counted by hand in test_joined_columns.py and
test_names_from_outside.py. ClickHouse holds them in plain columns, Nullable only where a value is empty (backends.py), so that a value its join makes up would show."""
from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from test_joined_columns import APRIL, AS_OF, MARCH, OWNED, RAW, ROWS, raw
from test_names_from_outside import RAW as EXCEL

from maratus import Engine, build
from maratus.features import compile_features

OF_ITS_OWN = {t: f"joined_{t}" for t in ("customers", "orders", "items")}
# a measure named as each table on the way: ClickHouse reads `items.*` as parts of a column `items`
NAMED = raw(OWNED, measures={"customers": {"fact": "orders", "agg": "count_distinct", "expr": "customer_id"}, "persons": {"fact": "persons", "agg": "count"}, "items": {"fact": "items", "agg": "count"}})


@pytest.fixture(scope="module")
def ask(backend: Any) -> Any:
    for t, name in OF_ITS_OWN.items():
        backend.duck.execute(f"DROP TABLE IF EXISTS {name}")
    text = ROWS
    for t, name in OF_ITS_OWN.items():
        text = text.replace(f"TABLE {t} ", f"TABLE {name} ").replace(f"INTO {t} ", f"INTO {name} ")
    backend.duck.execute(text)
    backend.load(list(OF_ITS_OWN), prefix="joined_")

    def rows(model: dict[str, Any], request: dict[str, Any]) -> set[tuple[Any, ...]]:
        return answer(backend, Engine(build(model), dialect=backend.name, tables=OF_ITS_OWN), request)
    return rows


def answer(backend: Any, engine: Engine, request: dict[str, Any]) -> set[tuple[Any, ...]]:
    return normal(backend.query(engine.sql({**AS_OF, **request})))


def normal(rows: list[tuple[Any, ...]]) -> set[tuple[Any, ...]]:
    """The rows, none twice, a midnight as its day."""
    def value(v: Any) -> Any:
        return v.date() if isinstance(v, dt.datetime) and v.time() == dt.time() else v
    got = [tuple(map(value, r)) for r in rows]
    assert len(set(got)) == len(got)
    return set(got)


def test_a_line_has_the_date_of_its_order(ask):
    assert ask(RAW, {"measures": ["gmv"]}) == {(310,)}
    assert ask(RAW, {"measures": ["gmv", "items"], "by": ["month"]}) == {(MARCH, 70, 3), (APRIL, 80, 1), (None, 160, 1)}
    assert ask(RAW, {"measures": ["gmv"], "period": ["2026-03-01", "2026-03-31"]}) == {(70,)}
    assert ask(RAW, {"measures": ["gmv"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-04"}) == {(30,)}
    assert ask(RAW, {"measures": ["gmv@shift(-1, month)"], "by": ["month"], "filters": {"city": ["Natal"]}}) == {(APRIL, 40)}
    days = {d.day: rest for d, *rest in ask(RAW, {"measures": ["gmv_approved", "gmv_either"], "by": ["day"], "period": ["2026-03-01", "2026-03-31"]})}
    assert (days[1], days[5], days[6]) == ([0, 30], [0, 0], [40, 40])


def test_a_line_belongs_to_the_person_of_its_orders_customer(ask):
    assert ask(OWNED, {"measures": ["new", "buyers", "orders", "second", "days_between", "gmv"]}) == {(2, 2, 3, 1, 4, 310)}
    assert ask(OWNED, {"measures": ["gmv@D3", "gmv@D7", "new"], "by": ["cohort_month"]}) == {(MARCH, 30, 70, 1), (APRIL, 80, 80, 1)}
    assert ask(OWNED, {"measures": ["median_spent"]}) == {(75,)}
    assert ask(OWNED, {"measures": ["gmv@top"]}) == {(240,)}
    assert ask(OWNED, {"measures": ["orders"], "by": ["spent"]}) == {(0, 2), (75, 1)}
    assert ask(OWNED, {"measures": ["gmv"], "by": ["person"]}) == {("P1", 70), ("P2", 80), (None, 160)}


def test_a_measure_may_have_the_name_of_a_table_on_the_way(ask):
    """C1, C2 in March are two customers' rows of one person; the lines of the first week by the city of the order."""
    assert ask(NAMED, {"measures": ["customers", "orders", "persons", "items"], "by": ["month"]}) == {(MARCH, 2, 2, 1, 3), (APRIL, 1, 1, 1, 1), (None, 0, 0, 0, 1)}
    assert ask(NAMED, {"measures": ["customers", "items@D7"], "by": ["cohort_month", "city"]}) == {(MARCH, "Rio", 1, 2), (MARCH, "Natal", 1, 1), (APRIL, "Rio", 1, 1)}
    assert ask(NAMED, {"measures": ["items", "orders"], "by": ["status"], "filters": {"city": ["Rio"]}}) == {("done", 2, 1), ("lost", 1, 1)}


def features(backend: Any, model: dict[str, Any], request: dict[str, Any], dates: list[str], **more: Any) -> set[tuple[Any, ...]]:
    return normal(backend.query(compile_features(build(model), request, dates, OF_ITS_OWN, backend.name, **more).sql))


def test_features_of_a_person_two_tables_away(backend, ask):
    """On 4 March P1 has bought for 30, and nobody knows P2; the week of P1 is not over. On the 31st it is, with O2. P2 comes on 10 April, whose week is over on the 30th.
    The line without an order is nobody's: a row of its own, 160 on every day, with no order and no life."""
    got = features(backend, OWNED, {"measures": ["gmv", "orders", "gmv@D7"]}, ["2026-03-04", "2026-03-31", "2026-04-30"])
    four, thirty = dt.date(2026, 3, 4), dt.date(2026, 3, 31)
    last = dt.date(2026, 4, 30)
    nobody = {(day, None, 160, 0, 0) for day in (four, thirty, last)}
    assert got == nobody | {(four, "P1", 30, 1, None), (thirty, "P1", 70, 2, 70), (last, "P1", 70, 2, 70), (last, "P2", 80, 1, 80)}


def test_features_by_a_date_that_moves_with_the_day(backend, ask):
    """The lines dated by the last purchase of their customer, as far as is known: C1 buys again on 20 March. As of the 4th its lines are of 1 March, as of the 25th of the 20th, both
    within ten days; as of the 31st of the 20th still, which is not. Read once for the three days they would all be of the 20th, and the 4th have no row."""
    backend.duck.execute("CREATE OR REPLACE TABLE joined_again AS SELECT * FROM joined_orders UNION ALL SELECT 'O4', 'C1', TIMESTAMP '2026-03-20 08:00', TIMESTAMPTZ '2026-03-20 08:00:00+00', NULL, 'done'")
    backend.load(["joined_again"])
    m = raw(tables={"orders": {"source": "joined_again", "key": "order_id", "joins": {"customers": "customer_id", "lasts": "customer_id"}},
                    "lasts": {"groups": {"of": "orders", "per": "customer_id", "columns": {"last_at": {"agg": "max", "expr": "bought_at"}}}}},
            dimensions={"last_bought": {"table": "lasts", "expr": "last_at"}}, facts={"orders": {"date": "bought_at"}, "items": {"date": "{last_bought}"}},
            measures={"gmv_approved": None, "gmv_either": None})
    days, tables = ["2026-03-04", "2026-03-25", "2026-03-31"], {t: n for t, n in OF_ITS_OWN.items() if t != "orders"}
    f = compile_features(build(m), {"measures": ["gmv@last(10, day)"], "by": ["city"]}, days, tables, backend.name)
    assert normal(backend.query(f.sql)) == {(dt.date(2026, 3, 4), "Rio", 30), (dt.date(2026, 3, 25), "Rio", 30)}


def test_a_sample_draws_persons_and_all_their_lines(ask):
    """The md5 of P2 begins with 5890595e and that of P1 with 5f2b9323; 0.35 of 2^32 is 59999999, so P2 alone is drawn: 80 / 0.35 of the lines, and one order and one person in 0.35.
    By the customers' rows, or with the line of nobody, it would be another number."""
    (row,) = ask(OWNED, {"measures": ["gmv", "orders", "buyers"], "sample": 0.35})
    assert row[:3] == (pytest.approx(80 / 0.35), pytest.approx(1 / 0.35), pytest.approx(1 / 0.35))


def test_a_stored_sample_holds_the_date_and_the_person(backend, ask):
    """Its table has the values the joins gave: read alone, it answers as the sample drawn at the request."""
    m = raw(OWNED, samples={"some": {"fraction": 0.35, "facts": ["items", "orders"]}})
    engine = Engine(build(m), dialect=backend.name, tables=OF_ITS_OWN)
    if backend.name not in ("duckdb", "postgres", "pg_duckdb"):
        assert "joined__person" in engine.rollup_sql("some_items", "2026-04-30")
        return
    con = backend.duck if backend.other is None else backend.other.con
    for t in ("some_items", "some_orders"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
        con.execute(f"CREATE TABLE {t} AS {engine.rollup_sql(t, '2026-04-30')}")
    request = {"measures": ["gmv", "orders", "gmv@D7"], "sample": "some", **AS_OF}
    read = Engine(build(m), dialect=backend.name, tables=OF_ITS_OWN, rollups=dict.fromkeys(("some_items", "some_orders"), dt.date(2026, 4, 30)))
    assert {u.verdict for u in read.compile(request).rollups} == {"read"}
    ((gmv, orders, week, *_),) = backend.query(read.sql(request))
    assert (gmv, orders, week) == tuple(pytest.approx(x / 0.35) for x in (80, 1, 80))


def test_an_experiment_counts_the_orders_after_the_exposure(backend, ask):
    """P1 saw the control at noon of 1 March, two hours after O1: of its lines only those of O2 count, 40 and one order. P2 saw the treatment an hour before O3: 80 and one.
    The date of a line is its order's and so is its time; a line of an order cut from the orders' own count keeps its date. With dates alone the first day is whole: 70, two orders."""
    backend.duck.execute("CREATE OR REPLACE TABLE joined_seen AS SELECT * FROM (VALUES ('P1', 'control', TIMESTAMP '2026-03-01 12:00'), ('P2', 'treatment', TIMESTAMP '2026-04-10 08:00')) "
                         "t(person_id, variant, seen_at)")
    backend.load(["joined_seen"])
    trial = {"trial": {"table": "seen", "entity": "person_id", "variant": "variant", "exposed": "seen_at", "control": "control", "split": {"control": 0.5, "treatment": 0.5}}}
    timed = {"items": {**OWNED["facts"]["items"], "time": "{order_date}"}, "orders": {**OWNED["facts"]["orders"], "time": "bought_at"}}
    for facts, control in ((timed, (40, 1)), ({}, (70, 2))):
        engine = Engine(build(raw(OWNED, experiments=trial, facts=facts, tables={"seen": {"source": "joined_seen"}})), dialect=backend.name, tables=OF_ITS_OWN)
        rows = backend.query(engine.sql({"experiment": "trial", "measures": ["gmv@D14", "orders@D14"], **AS_OF}))
        assert {tuple(r[:4]) for r in rows} == {("control", 1, *control), ("treatment", 1, 80, 1)}


def test_a_spreadsheet_is_read_by_its_own_names(backend):
    """Views with the names a spreadsheet gives, over tables with plain ones."""
    backend.duck.execute("CREATE OR REPLACE TABLE outside_sales AS SELECT * FROM (VALUES (1, 1, DATE '2024-01-05', 7, 100, 'a'), (1, 2, DATE '2024-01-06', 7, 50, 'b'), "
                         "(2, 1, DATE '2024-02-01', 8, 25, 'a'), (2, 2, DATE '2024-02-09', 8, 12, 'a')) t(oid, line, day, cid, net, kind)")
    backend.duck.execute("CREATE OR REPLACE TABLE outside_clients AS SELECT * FROM (VALUES (7, 'Ann', DATE '2024-01-05'), (8, 'O''Brien', DATE '2024-02-01')) t(cid, name, seen)")
    backend.load(["outside_sales", "outside_clients"])
    views = {"Sales 2024": 'oid AS "Order ID", line AS "Line", day AS "Order Date", cid AS "Client ID", net AS "Net Amount", kind AS "select" FROM outside_sales',
             "Clients 2024": 'cid AS "Client ID", name AS "Full Name", seen AS "First Seen" FROM outside_clients'}
    for name, sql in views.items():
        execute(backend, f'DROP VIEW IF EXISTS "{name}"')
        execute(backend, f'CREATE VIEW "{name}" AS SELECT {sql}')
    try:
        tables = {**EXCEL["tables"], "clients": {**EXCEL["tables"]["clients"], "source": '"Clients 2024"'}}
        tables["sales"] = {**tables["sales"], "columns": {**tables["sales"]["columns"], "line_id": '"Order ID" * 10 + "Line"'}}
        engine = Engine(build({**EXCEL, "tables": tables}), dialect=backend.name)
        assert answer(backend, engine, {"measures": ["net", "lines", "doubled", "big_net", "befores"], "as_of": "2024-12-31"}) == {(187, 4, 374, 125, 125)}
        assert answer(backend, engine, {"measures": ["net@D7"], "by": ["client"], "as_of": "2024-12-31"}) == {("O'Brien", 25), ("Ann", 150)}
        assert answer(backend, engine, {"measures": ["net"], "by": ["kind"], "as_of": "2024-12-31"}) == {("a", 137), ("b", 50)}
    finally:
        for name in views:
            execute(backend, f'DROP VIEW IF EXISTS "{name}"')


def execute(backend: Any, sql: str) -> None:
    match backend.name:
        case "duckdb":
            backend.duck.execute(sql)
        case "clickhouse":
            backend.other.client.command(sql)
        case _:
            backend.other.con.cursor().execute(sql)
