"""A fact whose `entity` was forgotten: its rows are read by their own dates in a cohort and a life window, as SEMANTICS section 4 says of a fact without
an entity. No number changes; `check` and the answer say it where the fact's table has a column that names the entity, and say nothing of ad spend."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest

from maratus import Engine
from maratus.model_schema import build as schema_of

CODE = "ENTITY_NOT_DECLARED"
JAN, FEB = dt.date(2026, 1, 1), dt.date(2026, 2, 1)
# Member 1 joined on 5 January and paid 100 that day and 500 on 20 February, day 46 of the life; member 2 joined on 10 February and paid 40.
TABLES = """
CREATE TABLE members AS SELECT * FROM (VALUES (1, DATE '2026-01-05'), (2, DATE '2026-02-10')) t(member_id, joined);
CREATE TABLE payments AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 100, 1), (1, DATE '2026-02-20', 500, 2), (2, DATE '2026-02-10', 40, 1)) t(MEMBER_ID, paid_on, amount, payer);
CREATE TABLE ad_spend AS SELECT * FROM (VALUES (DATE '2026-01-03', 30), (DATE '2026-02-03', 70)) t(day, cost)"""
MODEL = {
    "entity": {"table": "members", "key": "member_id", "anchor": "joined"},
    "facts": {"payments": {"date": "paid_on"}, "members": {"date": "joined", "entity": "member_id"}, "spend": {"table": "ad_spend", "date": "day"}},
    "measures": {"revenue": {"fact": "payments", "agg": "sum", "expr": "amount"}, "new_members": {"fact": "members", "agg": "count"},
                 "spend_per_new": {"expr": "revenue / new_members"}, "cost": {"fact": "spend", "agg": "sum", "expr": "cost"}, "cac": {"expr": "cost / new_members"}}}
D30 = {"measures": ["revenue@D30"], "by": ["cohort_month"], "as_of": "2026-04-30"}


@pytest.fixture
def con():
    with duckdb.connect() as c:
        c.execute(TABLES)
        yield c


def engine(con, payments: dict | None = None, **kept) -> Engine:
    """The engine of the model with these keys more on the fact payments."""
    model = copy.deepcopy(MODEL)
    model["facts"]["payments"] |= payments or {}
    return Engine.from_dict(model, con=con, **kept)


def told(notes) -> list[str]:
    return [str(n) for n in notes if n.code == CODE]


def checked(e: Engine) -> list[str]:
    return [n for n in e.check().notes if "declares no entity" in n]


def test_a_forgotten_entity_is_told_beside_the_number_and_the_number_stays(con):
    """By hand: February holds 500 + 40 by the payments' own dates; declared, member 1's 500 is day 46 of a January life, so February holds 40."""
    forgot, declared = engine(con).run(D30), engine(con, {"entity": "member_id"}).run(D30)
    assert forgot.rows == ((JAN, 100), (FEB, 540)) and declared.rows == ((JAN, 100), (FEB, 40))
    (said,) = told(forgot.notes)
    assert said.startswith("revenue@D30: ") and "fact payments" in said and "`entity: member_id`" in said and "`entity: null`" in said
    assert not told(declared.notes)


@pytest.mark.parametrize("request_", [{"measures": ["spend_per_new@D30"], "by": ["cohort_month"]}, {"measures": ["revenue"], "by": ["cohort_month"]},
                                      {"measures": ["revenue"], "cohort": ["2026-02-01", "2026-02-28"]}, {"measures": ["revenue@D30"], "period": ["2026-02-01", "2026-02-28"]}])
def test_every_way_of_reading_a_cohort_tells(con, request_):
    assert len(told(engine(con).run({**request_, "as_of": "2026-04-30"}).notes)) == 1


def test_an_answer_without_a_cohort_does_not_tell(con):
    assert not told(engine(con).run({"measures": ["revenue"], "by": ["month"], "as_of": "2026-04-30"}).notes)


def test_ad_spend_stays_silent(con):
    """Cost belongs to the day it was spent, and its table has no column of a member: 30 / 1 and 70 / 1."""
    e = engine(con, {"entity": "member_id"})
    got = e.run({"measures": ["cac", "cost@D30"], "by": ["cohort_month"], "as_of": "2026-04-30"})
    assert got.rows == ((JAN, 30, 30), (FEB, 70, 70)) and not told(got.notes) and not checked(e)


def test_check_names_the_fact_and_the_line_to_write(con):
    report = engine(con).check()
    (said,) = checked(engine(con))
    assert report.ok and said.startswith("fact payments: ") and "`entity: member_id`" in said and "`entity: null`" in said
    assert not checked(engine(con, {"entity": "member_id"}))


def test_entity_null_says_it_is_meant(con):
    e = engine(con, {"entity": None})
    got = e.run(D30)
    assert got.rows == ((JAN, 100), (FEB, 540)) and not told(got.notes) and not checked(e)
    assert "null" in schema_of({})["$defs"]["fact"]["properties"]["entity"]["type"]


def test_a_measure_of_the_event_s_own_day_says_it_too(con):
    """`life: false`: the measure's rows belong to their own day, whatever the fact declares."""
    model = copy.deepcopy(MODEL)
    model["measures"]["revenue"]["life"] = False
    e = Engine.from_dict(model, con=con)
    assert not told(e.run({"measures": ["revenue"], "by": ["cohort_month"], "as_of": "2026-04-30"}).notes) and not checked(e)


def test_the_column_by_which_another_fact_of_the_table_names_the_entity(con):
    """Of two facts on one table the second names the entity by `payer`: the first is told of that column, with a profile or without."""
    model = copy.deepcopy(MODEL)
    model["facts"]["paid"] = {"table": "payments", "date": "paid_on", "entity": "payer"}
    e = Engine.from_dict(model, con=con)
    assert "`entity: payer`" in told(e.run(D30).notes)[0] and "`entity: payer`" in checked(e)[0]
    assert "`entity: payer`" in told(Engine.from_dict(model, con=con, check_keys=False).run(D30).notes)[0]


def test_a_key_named_id_says_nothing_of_another_table_s_id():
    """The `id` of payments is the payment's: no advice to take it for the member's."""
    with duckdb.connect() as c:
        c.execute("CREATE TABLE members AS SELECT 1 AS id, DATE '2026-01-05' AS joined; CREATE TABLE payments AS SELECT 7 AS id, DATE '2026-01-05' AS paid_on, 100 AS amount")
        model = copy.deepcopy(MODEL)
        del model["facts"]["spend"], model["measures"]["cost"], model["measures"]["cac"]
        model["entity"]["key"] = model["facts"]["members"]["entity"] = "id"
        e = Engine.from_dict(model, con=c)
        assert not told(e.run(D30).notes) and not checked(e)


# User 1 signed up on 5 January and ordered 100 that day and 500 on 20 February, day 46 of the life; user 2 signed up on 10 February and ordered 40.
USERS = """
CREATE TABLE {users} AS SELECT * FROM (VALUES (1, DATE '2026-01-05'), (2, DATE '2026-02-10')) t({key}, joined);
CREATE TABLE orders AS SELECT * FROM (VALUES (10, 1, DATE '2026-01-05', 100), (11, 1, DATE '2026-02-20', 500), (12, 2, DATE '2026-02-10', 40)) t(id, {column}, day, amount);
CREATE TABLE ad_spend AS SELECT 7 AS campaign_id, 7 AS id, DATE '2026-02-03' AS day, 70 AS cost"""


def shop(con, orders: str = "", users: str = "users", key: str = "id", column: str = "user_id", source: str = "") -> Engine:
    """The engine of users and orders from YAML text, with these words more on the fact orders."""
    con.execute(USERS.format(users=source or users, key=key, column=column))
    tables = f"tables: {{{users}: {{key: {key}, source: {source}}}}}\n" if source else ""
    return Engine.from_text(f"""{tables}entity: {{table: {users}, key: {key}, anchor: joined}}
facts:
  orders:
    date: day
{orders}
  people: {{table: {users}, date: joined, entity: {key}}}
  ads: {{table: ad_spend, date: day}}
measures:
  revenue: {{fact: orders, agg: sum, expr: amount}}
  cost: {{fact: ads, agg: sum, expr: cost}}
""", con=con)


@pytest.fixture
def empty():
    with duckdb.connect() as c:
        c.execute("CREATE SCHEMA raw")
        yield c


def test_users_and_orders_by_user_id(empty):
    """By hand, as the members above: February is 500 + 40 by the orders' own dates, 40 with `entity: user_id`."""
    e = shop(empty)
    got = e.run(D30)
    assert got.rows == ((JAN, 100), (FEB, 540))
    assert "`entity: user_id`" in told(got.notes)[0] and "`entity: user_id`" in checked(e)[0] and len(checked(e)) == 1


def test_users_and_orders_with_the_entity_written(empty):
    e = shop(empty, "    entity: user_id")
    got = e.run(D30)
    assert got.rows == ((JAN, 100), (FEB, 40)) and not told(got.notes) and not checked(e)


@pytest.mark.parametrize(("users", "key", "column", "source"), [
    ("users", "id", "users_id", ""), ("users", "id", "UserId", ""), ("companies", "id", "company_id", ""), ("addresses", "id", "address_id", ""), ("dim_users", "id", "user_id", ""),
    ("stg_users", "uuid", "user_uuid", ""), ("people_of", "key", "user_key", "raw.users"), ("members", "member_id", "member", "")])
def test_the_column_named_after_the_entity_s_table(empty, users, key, column, source):
    e = shop(empty, "", users, key, column, source)
    line = f"`entity: {column.lower()}`"
    assert line in told(e.run(D30).notes)[0] and line in checked(e)[0]


def test_columns_that_name_no_user_stay_silent(empty):
    """orders.id is the order's, and the campaign_id of ad spend names no user."""
    e = shop(empty, column="campaign_id")
    assert not told(e.run({**D30, "measures": ["revenue@D30", "cost@D30"]}).notes) and not checked(e)


def test_a_blank_entity_is_a_slip_and_a_written_null_is_meant(empty):
    slip = shop(empty, "    entity:")
    assert slip.run(D30).rows == ((JAN, 100), (FEB, 540)) and told(slip.run(D30).notes) and checked(slip)
    empty.execute("DROP TABLE users; DROP TABLE orders; DROP TABLE ad_spend")
    meant = shop(empty, "    entity: null")
    assert meant.run(D30).rows == ((JAN, 100), (FEB, 540)) and not told(meant.run(D30).notes) and not checked(meant)


def test_a_blank_entity_over_a_base_still_takes_the_base_s_away(empty, tmp_path):
    """The number of an extending model stays what it was: a blank there is over the base's column, as null is."""
    shop(empty)
    (tmp_path / "base.yaml").write_text("entity: {table: users, key: id, anchor: joined}\nfacts: {orders: {date: day, entity: user_id}}\n"
                                        "measures: {revenue: {fact: orders, agg: sum, expr: amount}}\n", encoding="utf-8")
    (tmp_path / "own.yaml").write_text("extends: base.yaml\nfacts:\n  orders:\n    entity:\n", encoding="utf-8")
    assert Engine.from_file(tmp_path / "own.yaml", con=empty).run(D30).rows == ((JAN, 100), (FEB, 540))
