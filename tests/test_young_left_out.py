"""YOUNG_COHORTS of a life window: customers too young for it are left out of the answer, and the answer says so (docs/design/young-cohorts.md, decision 5).

Three customers, five orders. As of 29 March D30 is lived by those who came by 28 February: customers 1 and 2, who spent 100 + 50 + 30 = 180, 90 each. Customer 3
came on 20 March and spent 40: counted, the number would be 220 / 3 = 73.33."""
from __future__ import annotations

import duckdb
import pytest

from maratus import Engine

DAY = "2026-03-29"
SPEND = "spend_per_customer@D30"
MODEL = {
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order"},
    "facts": {"orders": {"date": "day", "entity": "customer_id"}, "customers": {"date": "first_order", "entity": "customer_id"},
              "spend": {"table": "ads", "date": "day"}},
    "dimensions": {"country": {"table": "customers", "expr": "country"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "new_customers": {"fact": "customers", "agg": "count"},
                 "spend_per_customer": {"expr": "revenue / new_customers"}, "cost": {"fact": "spend", "agg": "sum", "expr": "cost"}, "roas": {"expr": "revenue / cost"}},
}
LEFT_OUT = f"{SPEND}: customers whose first_order is after 2026-02-28 are not counted: they have not lived D30 by as_of ({DAY}), so there is no value for them yet"


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE customers (customer_id INT, first_order DATE, country VARCHAR);
        CREATE TABLE orders (customer_id INT, day DATE, amount DECIMAL(10, 2));
        CREATE TABLE ads (day DATE, cost DECIMAL(10, 2));
        INSERT INTO customers VALUES (1, '2026-01-05', 'DE'), (2, '2026-01-20', 'FR'), (3, '2026-03-20', 'DE');
        INSERT INTO orders VALUES (1, '2026-01-05', 100), (1, '2026-01-25', 50), (2, '2026-01-20', 30), (2, '2026-03-29', 500), (3, '2026-03-20', 40);
        INSERT INTO ads VALUES ('2026-01-10', 60), ('2026-03-10', 30)""")
    yield con
    con.close()


@pytest.fixture(scope="module")
def engine(con):
    return Engine.from_dict(MODEL, con=con)


def young(notes) -> list[str]:
    return [str(n) for n in notes if n.code == "YOUNG_COHORTS"]


@pytest.mark.parametrize(("keys", "values"), [
    ({"by": "cohort_month"}, [90]),
    ({"by": "cohort_week"}, [150, 30]),
    ({}, [90]),
    ({"by": "country"}, [150, 30]),
    ({"by": "cohort_month", "totals": True}, [90, 90]),
])
def test_the_young_are_not_counted_and_the_answer_says_so_once(engine, keys, values):
    r = engine.run(SPEND, as_of=DAY, **keys)
    assert [float(row[r.columns.index(SPEND)]) for row in r.rows] == values
    assert young(r.notes) == [LEFT_OUT]
    assert not {"AFTER_AS_OF", "PARTLY_LIVED"} & {n.code for n in r.notes}


def test_another_note_of_the_same_customers_is_enough(engine):
    beside = engine.run(["new_customers", SPEND], by="cohort_month", as_of=DAY).notes            # March has a row, empty
    partly = engine.run("spend_per_customer@D7", by="cohort_month", as_of=DAY).notes             # March's part up to the 23rd
    assert [n.code for n in beside] == ["AFTER_AS_OF"] and [n.code for n in partly] == ["PARTLY_LIVED"]


def test_the_note_takes_the_place_of_one_that_names_a_row_the_answer_does_not_have(engine):
    """As of 20 March the last day old enough is 19 February: PARTLY_LIVED names February's row, and nobody came in February."""
    assert [n.code for n in engine.compile(SPEND, by="cohort_month", as_of="2026-03-20").notes] == ["PARTLY_LIVED"]
    (note,) = engine.run(SPEND, by="cohort_month", as_of="2026-03-20").notes
    assert note.code == "YOUNG_COHORTS" and "after 2026-02-19 are not counted" in note


def test_nobody_young_no_note(engine, con):
    """As of 26 March D7 is lived by those of 20 March, the last; as of 18 April D30 by all three: (180 + 40) / 3."""
    assert not young(engine.run("spend_per_customer@D7", as_of="2026-03-26").notes)
    all_three = engine.run(SPEND, as_of="2026-04-18")
    assert float(all_three.rows[0][0]) == pytest.approx(220 / 3) and not young(all_three.notes)
    assert not young(engine.run(SPEND, as_of=DAY, cohort=["2026-01-01", "2026-02-28"]).notes)
    assert not young(engine.run("spend_per_customer@DAY0", as_of=DAY).notes) and not young(engine.run("spend_per_customer", as_of=DAY).notes)
    # not run, or run with nothing known of the data: as a rule
    assert young(engine.compile(SPEND, as_of="2026-04-18").notes) and young(Engine.from_dict(MODEL, con=con, check_keys=False).run(SPEND, as_of="2026-04-18").notes)


def test_what_is_left_out_beside_what_is_not(engine):
    """LIFE_MIXED says it of a formula that counts them on one side only; a fact without customers is told of by its own rows: 30 of cost on 10 March."""
    mixed = {"x": "revenue@D30 / new_customers"}
    assert [n.code for n in engine.run("x", as_of=DAY, formulas=mixed).notes] == ["LIFE_MIXED"]
    assert young(engine.run(["x", SPEND], as_of=DAY, formulas=mixed).notes) == [LEFT_OUT]
    r = engine.run(["roas@D30", "revenue@D7"], as_of=DAY)
    assert float(r.rows[0][0]) == 180 / 60
    assert [n.split(":")[0] for n in young(r.notes)] == ["roas@D30"]          # nobody came after 22 March, the last day old enough for D7
    assert "customers whose first_order is after 2026-02-28 and rows of spend dated after 2026-02-28 are not counted" in young(r.notes)[0]


def test_every_database_says_the_same(con):
    said = {d: young(Engine.from_dict(MODEL, dialect=d).compile(SPEND, as_of=DAY).notes) for d in ("duckdb", "postgres", "clickhouse", "mssql", "trino", "oracle")}
    assert all(notes == [LEFT_OUT] for notes in said.values()), said
