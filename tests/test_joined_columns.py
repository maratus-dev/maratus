"""A fact dated, or owned, through its joins (SEMANTICS section 1: columns through joins). Counted by hand first, on a normalised shop: a line of an order
has no date, its order has; the order names a customer's row, and the row the person.

| line    | price | order | bought (UTC)     | approved     | customer | person |
|---------|-------|-------|------------------|--------------|----------|--------|
| O1 / 1  | 10    | O1    | 1 March 10:00    | -            | C1       | P1     |
| O1 / 2  | 20    | O1    | 1 March 10:00    | -            | C1       | P1     |
| O2 / 1  | 40    | O2    | 5 March 23:30    | 6 March      | C2       | P1     |
| O3 / 1  | 80    | O3    | 10 April 09:00   | 10 April     | C3       | P2     |
| O9 / 1  | 160   | none  | -                | -            | -        | -      |

March is 70 and April 80; the line of the order that is not there has no date: 160 in the empty month, in no period, and in the whole (310). An inner join
says 150 for the whole."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, build
from maratus.dialect import DIALECTS
from maratus.osi import from_osi, to_osi

ROWS = """
CREATE TABLE customers (customer_id TEXT, person_id TEXT, city TEXT);
INSERT INTO customers VALUES ('C1', 'P1', 'Rio'), ('C2', 'P1', 'Natal'), ('C3', 'P2', 'Rio');
CREATE TABLE orders (order_id TEXT, customer_id TEXT, bought_at TIMESTAMP, bought_tz TIMESTAMPTZ, approved_at TIMESTAMP, status TEXT);
INSERT INTO orders VALUES
  ('O1', 'C1', '2026-03-01 10:00', '2026-03-01 10:00:00+00', NULL, 'done'),
  ('O2', 'C2', '2026-03-05 23:30', '2026-03-05 23:30:00+00', '2026-03-06 01:00', 'done'),
  ('O3', 'C3', '2026-04-10 09:00', '2026-04-10 09:00:00+00', '2026-04-10 09:05', 'lost');
CREATE TABLE items (order_id TEXT, item INTEGER, price INTEGER);
INSERT INTO items VALUES ('O1', 1, 10), ('O1', 2, 20), ('O2', 1, 40), ('O3', 1, 80), ('O9', 1, 160);
"""
RAW = yaml.safe_load("""
name: normalised
tables:
  customers: {key: customer_id}
  orders: {key: order_id, joins: {customers: customer_id}}
  items: {joins: {orders: order_id}}
facts:
  items: {date: "{order_date}", dates: {approved: "{approved}", either: "coalesce({approved}, {order_date})"}}
dimensions:
  order_date: {table: orders, expr: bought_at}
  approved: {table: orders, expr: approved_at}
  status: {table: orders}
  city: {table: customers}
measures:
  gmv: {fact: items, agg: sum, expr: price}
  items: {fact: items, agg: count}
  gmv_approved: {fact: items, agg: sum, expr: price, date: approved}
  gmv_either: {fact: items, agg: sum, expr: price, date: either}
""")
AS_OF = {"as_of": "2026-04-30"}
OWNED = yaml.safe_load("""
name: owned
tables:
  customers: {key: customer_id}
  orders: {key: order_id, joins: {customers: customer_id}}
  items: {joins: {orders: order_id}}
  persons: {groups: {of: orders, per: "{person}", columns: {first_at: {agg: min, expr: bought_at}}}}
entity: {table: persons, key: person, anchor: first_at}
facts:
  orders: {date: bought_at, entity: "{person}", previous: {before: bought_at}, row_number: {nth: "{person}"}}
  items: {date: "{order_date}", entity: "{person}"}
  persons: {date: first_at, entity: person}
dimensions:
  order_date: {table: orders, expr: bought_at}
  person: {table: customers, expr: person_id}
  status: {table: orders}
  city: {table: customers}
  spent: {measure: gmv, bins: [0, 75]}
measures:
  gmv: {fact: items, agg: sum, expr: price}
  orders: {fact: orders, agg: count}
  buyers: {fact: orders, agg: count_distinct, expr: "{person}"}
  new: {fact: persons, agg: count}
  second: {fact: orders, agg: count, where: "nth = 2"}
  days_between: {fact: orders, agg: sum, expr: "date_diff('day', before, bought_at)"}
  median_spent: {agg: median, of: gmv, per: entity}
modifiers:
  top: {trim: {measure: gmv, drop_below: 0.6}}
""")
MARCH, APRIL = dt.date(2026, 3, 1), dt.date(2026, 4, 1)


def raw(of: dict = RAW, **changes: dict) -> dict:
    """The model with some entries of its sections written another way (None: taken out)."""
    out = copy.deepcopy(of)
    for section, entries in changes.items():
        out[section] = {n: v for n, v in {**out.get(section, {}), **entries}.items() if v is not None}
    return out


def shop(rows: str = "") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(ROWS + rows)
    return con


def asked(model: dict, req: dict, con: duckdb.DuckDBPyConnection | None = None) -> list[tuple]:
    """The engine's rows, equal to those of the reference, which walks from row to row."""
    con = con or shop()
    built = build(copy.deepcopy(model))
    got = con.execute(Engine(built).sql({**AS_OF, **req})).fetchall()
    ref, key = with_roles(built), lambda r: tuple((v is None, str(v)) for v in r)
    assert sorted(map(tuple, got), key=key) == sorted(map(tuple, Evaluator(ref, con, Data(ref, con)).answer({**AS_OF, **req})), key=key)
    return got


def test_a_line_has_the_date_of_its_order():
    assert asked(RAW, {"measures": ["gmv"]}) == [(310,)]
    assert asked(RAW, {"measures": ["gmv", "items"], "by": ["month"]}) == [(MARCH, 70, 3), (APRIL, 80, 1), (None, 160, 1)]
    assert asked(RAW, {"measures": ["gmv"], "period": ["2026-03-01", "2026-03-31"]}) == [(70,)]
    assert asked(RAW, {"measures": ["gmv"], "as_of": "2026-03-04", "period": ["2026-03-01", "2026-03-31"]}) == [(30,)]
    assert asked(RAW, {"measures": ["gmv@shift(-1, month)"], "by": ["month"], "filters": {"city": ["Natal"]}}) == [(APRIL, 40)]


def test_another_date_of_a_row_and_sql_over_two():
    """O1 was never approved: by `either` its day is the day it was bought."""
    days = {d.day: rest for d, *rest in asked(RAW, {"measures": ["gmv_approved", "gmv_either"], "by": ["day"], "period": ["2026-03-01", "2026-03-31"]})}
    assert (days[1], days[5], days[6]) == ([0, 30], [0, 0], [40, 40])


def test_the_answer_says_that_a_line_has_no_date():
    e = Engine(build(raw()), con=shop())
    notes = {n.code: str(n) for n in e.run({"measures": ["gmv"], "period": ["2026-03-01", "2026-03-31"], **AS_OF}).notes}
    assert notes["ROWS_WITHOUT_DATE"].startswith("items: 1 row has no date")
    late = {n.code: str(n) for n in e.run({"measures": ["gmv"], "period": ["2026-04-01", "2026-04-30"], **AS_OF}).notes}
    assert "2026-04-10" in late["DATA_ENDS"]                    # where the lines end is where their orders do
    assert e.check().ok


def test_a_date_that_is_not_there_is_named_once():
    """The column is the orders', and so is the fault: the lines, which only join them, are not said to be unreadable."""
    m = raw(dimensions={"order_date": {"table": "orders", "expr": "bought_on"}})
    problems = Engine(build(m), con=shop()).check().problems
    assert len(problems) == 1 and "table orders: column bought_on, read by dimension order_date, is not there" in problems[0]
    text = shop("ALTER TABLE orders ALTER bought_at TYPE TEXT;")
    assert any('`date: "CAST({order_date} AS DATE)"`' in p for p in Engine(build(raw()), con=text).check().problems)


def test_an_order_written_twice_dates_its_lines_once():
    """O1 comes twice: alike, its lines are 30 on 1 March, not 60; with two dates it has none, and its lines are on no day."""
    for again, march in (("2026-03-01 10:00", 70), ("2026-03-02 10:00", 40)):
        con = shop(f"INSERT INTO orders VALUES ('O1', 'C1', '{again}', '{again}:00+00', NULL, 'done');")
        answer = Engine(build(raw()), con=con).run({"measures": ["gmv"], "period": ["2026-03-01", "2026-03-31"], **AS_OF})
        assert answer.rows == ((march,),)
        assert "KEY_READ_ONCE" in [n.code for n in answer.notes] and "KEY_REPEATED" not in [n.code for n in answer.notes]


def test_a_moment_of_the_joined_table_is_read_in_the_zone_asked():
    """Bought at 23:30 on 5 March in UTC: 02:30 on the 6th in Moscow."""
    m = raw(tables={"orders": {"key": "order_id", "joins": {"customers": "customer_id"}, "zoned": ["bought_tz"]}}, dimensions={"order_date": {"table": "orders", "expr": "bought_tz"}})
    con = shop()
    assert asked(m, {"measures": ["gmv"], "by": ["day"], "filters": {"city": ["Natal"]}}, con) == [(dt.date(2026, 3, 5), 40)]
    assert asked(m, {"measures": ["gmv"], "by": ["day"], "filters": {"city": ["Natal"]}, "timezone": "Europe/Moscow"}, con) == [(dt.date(2026, 3, 6), 40)]
    assert asked(m, {"measures": ["gmv"], "by": ["hour"], "filters": {"city": ["Natal"]}, "timezone": "Europe/Moscow"}, con) == [(dt.datetime(2026, 3, 6, 2), 40)]


def test_the_last_day_of_the_data_is_the_orders():
    """The last line is of 10 April: as of the end of June the lines are known up to that day, and a month back from it is 10 March."""
    m = raw(facts={"items": {"date": "{order_date}", "watermark": True}}, measures={"gmv_approved": None, "gmv_either": None})
    assert asked(m, {"measures": ["gmv"], "by": ["month"], "as_of": "2026-06-30", "period": ["2026-03-01", "2026-06-30"]})[:3] == [(MARCH, 70), (APRIL, 80), (dt.date(2026, 5, 1), None)]
    assert asked(m, {"measures": ["gmv@last(35, day)"], "as_of": "2026-06-30"}) == asked(m, {"measures": ["gmv"], "period": ["2026-03-07", "2026-04-10"]})


def test_an_interval_holds_between_two_dates_of_a_joined_table():
    """O2 waits from 5 March to the 6th, O3 for five minutes of 10 April; O1 was never approved: its two lines wait from 1 March on. At the end of 5 March three lines
    wait, of 70; at the end of the 6th two, of 30."""
    m = raw(facts={"items": None, "waits": {"table": "items", "from": "{order_date}", "to": "{approved}"}},
            measures={**dict.fromkeys(RAW["measures"]), "waiting": {"fact": "waits", "agg": "sum", "expr": "price"}})
    assert asked(m, {"measures": ["waiting"], "by": ["day"], "period": ["2026-03-05", "2026-03-06"]}) == [(dt.date(2026, 3, 5), 70), (dt.date(2026, 3, 6), 30)]


def test_what_a_statement_does_not_read_it_does_not_join():
    e = Engine(build(raw()))
    sql = e.sql({"measures": ["gmv"], "by": ["month"], **AS_OF})
    assert sql.count("orders AS orders") == 1 and "joined__approved" not in sql
    assert "joined__approved" in e.sql({"measures": ["gmv_approved"], "by": ["month"], **AS_OF})


def test_rollup_rows_behind_a_cell_and_known_then():
    """What else reads the rows of the lines: a rollup is built from them, a drill lists them, and an order loaded later is not known yet."""
    m = raw(facts={"orders": {"date": "bought_at", "loaded_at": "bought_at"}}, rollups={"by_day": {"measures": ["gmv"], "dimensions": ["status"]}})
    con = shop()
    e = Engine(build(m), con=con)
    con.execute(f"CREATE TABLE by_day AS {e.rollup_sql('by_day', as_of='2026-04-30')}")
    read = Engine(build(m), con=con, rollups={"by_day": dt.date(2026, 4, 30)})
    req = {"measures": ["gmv"], "by": ["month", "status"], **AS_OF}
    assert "by_day" in read.sql(req) and con.execute(read.sql(req)).fetchall() == con.execute(e.sql(req)).fetchall()
    behind = e.rows({"measures": ["gmv"], "by": ["month"], **AS_OF}, {"month": "2026-03-01"})
    assert behind.columns[0] == "order_date" and [(r[0].day, r[-1]) for r in behind.rows] == [(1, 10), (1, 20), (5, 40)]
    assert con.execute(e.sql({"measures": ["gmv"], "by": ["month"], "known_as_of": "2026-03-04", "as_of": "2026-04-30"})).fetchall() == [(MARCH, 30), (None, 280)]


def test_a_line_belongs_to_the_person_of_its_orders_customer():
    """P1 bought on 1 and 5 March under two customer ids. One life: 70 in its first week, one new person, one second order, four days after the first (C2 alone
    would be a person of 5 March: three persons, no second order). The line without an order is nobody's: in the whole, 310, and in no life."""
    assert asked(OWNED, {"measures": ["new", "buyers", "orders", "second", "days_between", "gmv"]}) == [(2, 2, 3, 1, 4, 310)]
    assert asked(OWNED, {"measures": ["gmv@D3", "gmv@D7", "new"], "by": ["cohort_month"]}) == [(MARCH, 30, 70, 1), (APRIL, 80, 80, 1)]
    assert asked(OWNED, {"measures": ["median_spent"]}) == [(75,)]
    assert asked(OWNED, {"measures": ["gmv@top"]}) == [(240,)]                    # 80 of P2, and 160 of nobody, whom no trim ranks
    assert asked(OWNED, {"measures": ["orders"], "by": ["spent"]}) == [(0, 2), (75, 1)]
    assert asked(OWNED, {"measures": ["new"], "as_of": "2026-03-20"}) == [(1,)]


def test_the_answer_names_the_person_as_the_model_does():
    e = Engine(build(raw(OWNED)), con=shop())
    answer = e.run({"measures": ["gmv@top"], **AS_OF})
    said = " ".join(map(str, answer.notes))
    assert "items: 1 row has no {person}" in said and "joined__" not in said + str(e.check()) + str(e.catalog())
    behind = e.rows({"measures": ["gmv@D7"], "by": ["cohort_month"], **AS_OF}, {"cohort_month": "2026-03-01"})
    assert behind.columns[:3] == ("person", "order_date", "first_at") and [r[-1] for r in behind.rows] == [10, 20, 40]


def test_a_statement_joins_the_customers_when_it_reads_the_person():
    e = Engine(build(raw(OWNED)))
    assert "customers" not in e.sql({"measures": ["gmv"], "by": ["month"], **AS_OF})
    assert e.sql({"measures": ["gmv"], "by": ["person"], **AS_OF}).count("customers AS customers") == 1


def test_another_entity_and_sessions_through_a_join():
    """The household beside the person; and lines less than six days apart by one person, a visit: O1 and O2 are one, O3 another."""
    m = raw(OWNED, tables={"cities": {"key": "city"}}, facts={"items": {"date": "{order_date}", "entity": "{person}", "entities": {"places": "{city}"},
                                                                       "sessions": {"visit": {"pause": "6 days", "per": "{person}"}}}},
            entities={"places": {"table": "cities", "key": "city", "anchor": "since"}},
            measures={"places": {"fact": "items", "agg": "count_distinct", "expr": "{city}"}, "visits": {"fact": "items", "agg": "count_distinct", "expr": "visit"}})
    con = shop("CREATE TABLE cities (city TEXT, since DATE); INSERT INTO cities VALUES ('Rio', '2026-03-01'), ('Natal', '2026-03-01');")
    assert asked(m, {"measures": ["gmv@D7", "places", "visits"], "entity": "places"}, con) == [(70, 2, 2)]


REFUSED = [
    ({"facts": {"items": {"date": "{order_dat}"}}}, "fact items: date: {order_dat} is no dimension of the model, did you mean {order_date}?"),
    ({"tables": {"items": {}}}, "{order_date} is a dimension of orders, which a row of items does not reach: join it"),
    ({"facts": {"items": {"date": "{line}"}}, "dimensions": {"line": {"table": "items", "expr": "item"}}}, "{line} is a dimension of items, the fact's own table"),
    ({"facts": {"items": {"date": "{bin}"}}, "dimensions": {"bin": {"table": "orders", "expr": "order_id", "bins": [1, 2]}}}, "{bin} is in bins"),
    ({"tables": {"orders": {"bridge": "order_id", "joins": {"customers": "customer_id"}}}}, "orders is a bridge, several rows for one of items"),
    ({"tables": {"orders": {"key": "order_id", "zoned": ["bought_tz"]}}, "dimensions": {"order_date": {"table": "orders", "expr": "coalesce(bought_tz, approved_at)"}, "city": None}},
     "{order_date} is SQL over bought_tz, a column of instants"),
    ({"tables": {"firsts": {"groups": {"of": "items", "per": "order_id", "columns": {"least": {"agg": "min", "expr": "price"}}}}, "items": {"joins": {"firsts": "order_id"}}},
      "facts": {"items": {"date": "{least}"}}, "dimensions": {"least": {"table": "firsts"}, "city": None, "status": None, "order_date": None, "approved": None}},
     "made of the rows it would stand on (items -> firsts -> items)"),
]


def test_a_person_the_rows_do_not_reach_is_refused_by_name():
    with pytest.raises(ModelError, match=r"fact items: entity: \{who\} is no dimension of the model"):
        build(raw(OWNED, facts={"items": {"date": "{order_date}", "entity": "{who}"}}))
    with pytest.raises(ModelError, match=r"first_at.*persons is reached by \{person\}, itself read through a join"):
        build(raw(OWNED, dimensions={"first_at": {"table": "persons"}}, facts={"items": {"date": "{first_at}", "entity": "{person}"}}))
    with pytest.raises(ModelError, match=r"expected a plain name, or a \{dimension\} of a table the rows join, got 'a b'"):
        build(raw(OWNED, facts={"items": {"date": "{order_date}", "entity": "a b"}}))


@pytest.mark.parametrize(("changes", "said"), REFUSED, ids=[x[1][:30] for x in REFUSED])
def test_a_way_the_model_cannot_walk_is_refused_by_name(changes, said):
    with pytest.raises(ModelError) as e:
        build(raw(**{"measures": {"gmv_approved": None, "gmv_either": None}, **changes}))
    assert said in str(e.value)


@pytest.mark.parametrize("dialect", sorted(DIALECTS))
def test_every_database_has_its_sql(dialect):
    sql = Engine(build(raw()), dialect=dialect).sql({"measures": ["gmv", "gmv_either"], "by": ["month", "city"], "period": ["2026-03-01", "2026-03-31"], "totals": True, **AS_OF})
    assert "joined__order_date" in sql and "{" not in sql
    sql = Engine(build(raw(OWNED)), dialect=dialect).sql({"measures": ["gmv@D7", "median_spent", "gmv@top", "second"], "by": ["cohort_month", "city"], **AS_OF})
    assert "joined__person" in sql and "{" not in sql


def test_a_document_keeps_the_date():
    req = {"measures": ["gmv", "gmv_approved"], "by": ["month"], **AS_OF}
    for trust in (True, False):
        again = from_osi(yaml.safe_load(to_osi(raw()).yaml()), trust=trust)
        assert Engine(build(again.model)).sql(req) == Engine(build(raw())).sql(req), again.notes


ORDER = st.tuples(st.integers(0, 40), st.one_of(st.none(), st.integers(-3, 3)), st.sampled_from(["C1", "C2", "C3", "C4", None]), st.sampled_from(["done", "lost", None]))
LINE = st.tuples(st.one_of(st.none(), st.integers(0, 7)), st.integers(1, 9))
ASKED = st.fixed_dictionaries(
    {"measures": st.lists(st.sampled_from(["gmv", "items", "gmv_approved", "gmv_either", "gmv@shift(-1, week)", "gmv@last(7, day)", "gmv@total(status)", "gmv@big"]), min_size=1, max_size=3, unique=True),
     "by": st.lists(st.sampled_from(["day", "week", "month", "status", "city"]), max_size=2, unique=True), "as_of": st.sampled_from(["2026-03-20", "2026-04-30"])},
    optional={"period": st.sampled_from([["2026-03-05", "2026-03-25"], ["2026-02-01", "2026-03-31"]]), "filters": st.sampled_from([{"city": ["Rio"]}, {"status": {"empty": True}}]),
              "totals": st.just(True)}).map(lambda r: r if r["by"] else {k: v for k, v in r.items() if k != "totals"})


@settings(max_examples=60, deadline=None)
@given(orders=st.lists(ORDER, max_size=7), lines=st.lists(LINE, max_size=12), req=ASKED)
def test_a_join_answers_as_the_columns_copied_to_the_lines_do(orders, lines, req):
    """Whatever the rows and the request: the model with the date through a join, and the same model over lines that were given the dates by hand."""
    con = shop("DELETE FROM orders; DELETE FROM items;")
    for n, (day, later, customer, status) in enumerate(orders):
        bought = dt.datetime(2026, 2, 25, 22) + dt.timedelta(days=day)
        con.execute("INSERT INTO orders VALUES (?, ?, ?, NULL, ?, ?)", [f"O{n}", customer, bought, None if later is None else bought + dt.timedelta(days=later), status])
    for n, (order, price) in enumerate(lines):
        con.execute("INSERT INTO items VALUES (?, ?, ?)", [None if order is None else f"O{order}", n, price])
    con.execute("CREATE TABLE copied AS SELECT i.*, o.bought_at AS d, o.approved_at AS a FROM items i LEFT JOIN orders o USING (order_id)")
    more = {"modifiers": {"big": {"trim": {"measure": "gmv", "drop_below": 0.5, "per": "status"}}}}
    through = build(raw(**more))
    copied = build(raw(tables={"items": {"source": "copied", "joins": {"orders": "order_id"}}}, facts={"items": {"date": "d", "dates": {"approved": "a", "either": "coalesce(a, d)"}}}, **more))
    assert con.execute(Engine(through).sql(req)).fetchall() == con.execute(Engine(copied).sql(req)).fetchall()


LIVED = st.fixed_dictionaries(
    {"measures": st.lists(st.sampled_from(["gmv", "gmv@D7", "gmv@D30", "orders@D7", "buyers", "new", "second", "days_between", "median_spent", "gmv@top"]), min_size=1, max_size=3, unique=True),
     "by": st.lists(st.sampled_from(["month", "cohort_week", "life_week", "city", "spent", "person"]), max_size=2, unique=True), "as_of": st.sampled_from(["2026-03-20", "2026-04-30"])},
    optional={"period": st.sampled_from([["2026-03-05", "2026-03-25"]]), "filters": st.sampled_from([{"city": ["Rio"]}, {"person": ["P1"]}, {"spent": [0]}])})


@settings(max_examples=60, deadline=None)
@given(orders=st.lists(ORDER, max_size=7), lines=st.lists(LINE, max_size=12), req=LIVED)
def test_an_owner_through_a_join_answers_as_one_copied_does(orders, lines, req):
    con = shop("DELETE FROM orders; DELETE FROM items;")
    for n, (day, _, customer, status) in enumerate(orders):
        con.execute("INSERT INTO orders VALUES (?, ?, ?, NULL, NULL, ?)", [f"O{n}", customer, dt.datetime(2026, 2, 25, 22) + dt.timedelta(days=day, seconds=n), status])
    for n, (order, price) in enumerate(lines):
        con.execute("INSERT INTO items VALUES (?, ?, ?)", [None if order is None else f"O{order}", n, price])
    con.execute("CREATE TABLE o AS SELECT o.*, c.person_id AS who FROM orders o LEFT JOIN customers c USING (customer_id); "
                "CREATE TABLE i AS SELECT i.*, o.bought_at AS d, o.who FROM items i LEFT JOIN o USING (order_id)")
    copied = raw(OWNED, tables={"orders": {"source": "o", "key": "order_id", "joins": {"customers": "customer_id"}}, "items": {"source": "i", "joins": {"orders": "order_id"}},
                                "persons": {"groups": {"of": "orders", "per": "who", "columns": {"first_at": {"agg": "min", "expr": "bought_at"}}}}},
                 facts={"orders": {"date": "bought_at", "entity": "who", "previous": {"before": "bought_at"}, "row_number": {"nth": "who"}},
                        "items": {"date": "d", "entity": "who"}, "persons": {"date": "first_at", "entity": "who"}})
    copied["entity"] = {"table": "persons", "key": "who", "anchor": "first_at"}
    key = lambda r: tuple((v is None, str(v)) for v in r)
    assert sorted(con.execute(Engine(build(raw(OWNED))).sql(req)).fetchall(), key=key) == sorted(con.execute(Engine(build(copied)).sql(req)).fetchall(), key=key)
