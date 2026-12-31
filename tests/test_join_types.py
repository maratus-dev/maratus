"""A join of two types (docs/design/safe-join.md): the database converts one side, and two values of a key may become one. Counted by hand:

    stores (id text)   '1' Moscow    '01' Kazan    '2' Perm       sales (store a number)   1: 100    1: 50    2: 30    9: 7

Each id is there once as text, and the join finds two rows for store 1. Revenue is 187 of 4 sales: Perm 30, and 157 in no city (store 1 is Moscow in one row and
Kazan in the other, store 9 is not there). Joined as they stand: Moscow 150, Kazan 150, Perm 30, none 7, 337 of 6 sales, in the total row too."""
from __future__ import annotations

import copy
import itertools

import duckdb
import pytest

from maratus import Engine, build
from maratus.join_types import column_types, compared_as
from maratus.one_row import with_repeats

SHOP = {"tables": {"stores": {"key": "id"}}, "facts": {"sales": {"table": "sales", "date": "day", "joins": {"stores": "store"}}},
        "dimensions": {"city": {"table": "stores"}},
        "measures": {"revenue": {"fact": "sales", "agg": "sum", "expr": "amount"}, "n": {"fact": "sales", "agg": "count"}}}
ASKED = {"measures": ["revenue", "n"], "by": ["city"], "totals": True, "as_of": "2026-01-31"}


def _shop(ids="('1', 'Moscow'), ('01', 'Kazan'), ('2', 'Perm')", store="INTEGER"):
    c = duckdb.connect()
    c.execute(f"CREATE TABLE stores AS SELECT * FROM (VALUES {ids}) t(id, city)")
    c.execute(f"CREATE TABLE sales AS SELECT CAST(store AS {store}) AS store, DATE '2026-01-05' AS day, amount FROM (VALUES (1, 100), (1, 50), (2, 30), (9, 7)) t(store, amount)")
    return c


def _keys(notes):
    return [n.code for n in notes if n.code.startswith("KEY") and n.code != "KEY_ROWS_DIFFER"]


@pytest.mark.parametrize("tables", [{}, {"stores": "(SELECT * FROM stores)", "sales": "(SELECT * FROM sales)"}])        # by the catalog, and what it does not list
def test_a_text_key_joined_with_numbers_multiplies_no_row(tables):
    c = _shop()
    plain = c.execute("SELECT sum(amount), count(*) FROM sales LEFT JOIN stores ON stores.id = sales.store").fetchone()
    assert plain == (337, 6) and c.execute("SELECT count(id) - count(DISTINCT id) FROM stores").fetchone() == (0,)          # the plausible wrong answer, and the check that passes it
    e = Engine(build(SHOP), tables, con=c)
    r = e.run(ASKED)
    assert {row[0]: row[1:3] for row in r.rows if not row[-1]} == {"Perm": (30, 1), None: (157, 3)} and r.rows[-1][1:3] == (187, 4)
    assert _keys(r.notes) == ["KEY_READ_ONCE"] and "stores: 1 of the values of id is another's as its join with sales.store compares them" in str(next(n for n in r.notes if n.code == "KEY_READ_ONCE"))
    assert any("stores: 1 of the values of id is another's" in p for p in e.check().problems)
    # city in one of the two: 150 of the sales are left out, and the answer says so before anything else
    r = e.run({"measures": ["revenue", "n"], "filters": {"city": ["Moscow", "Kazan"]}, "as_of": "2026-01-31"})
    assert r.rows == ((0, 0),) and r.notes[0].code == "KEY_ROWS_DIFFER" and "city reads stores.city, which has more than one value for 1 key (id) of stores" in str(r.notes[0])


def test_copies_that_agree_keep_their_value():
    e = Engine(build(SHOP), con=_shop("('1', 'Moscow'), (' 1', 'Moscow'), ('2', 'Perm')"))
    assert {row[0]: row[1] for row in e.run({**ASKED, "totals": False, "filters": {"city": {"empty": False}}}).rows} == {"Moscow": 150, "Perm": 30}


def test_two_types_alone_change_nothing():
    """Every id one number: the statement of an engine that checked is the plain one, by the letter. A key nobody had the time to count is read as if it repeated: the same rows."""
    c = _shop("('1', 'Moscow'), ('2', 'Perm')")
    checked, plain, late = Engine(build(SHOP), con=c), Engine(build(SHOP), con=c, check_keys=False), Engine(build(SHOP), con=c, profile_seconds=0)
    assert checked.compile(ASKED).sql == plain.compile(ASKED).sql and checked.model.repeats == {} == checked.model.rewritten
    assert _keys(checked.run(ASKED).notes) == [] and _keys(late.run(ASKED).notes) == ["KEYS_NOT_CHECKED"] and late.run(ASKED).rows == checked.run(ASKED).rows
    assert Engine(build(SHOP), con=_shop(), profile_seconds=0).run(ASKED).rows[-1][1:3] == (187, 4)


def test_a_rounded_number_joins_two_whole_ones():
    """2^53 and 2^53 + 1 are one DOUBLE: a column of whole numbers with empty values often comes as one."""
    c = duckdb.connect()
    c.execute("""CREATE TABLE stores AS SELECT * FROM (VALUES (9007199254740992, 'Moscow'), (9007199254740993, 'Moscow'), (2, 'Perm')) t(id, city);
                 CREATE TABLE sales AS SELECT * FROM (VALUES (CAST(9007199254740992 AS DOUBLE), DATE '2026-01-05', 100), (2, DATE '2026-01-05', 30)) t(store, day, amount)""")
    assert Engine(build(SHOP), con=c).run(ASKED).rows == (("Moscow", 100, 1, False), ("Perm", 30, 1, False), (None, 130, 2, True))


# --- two texts, compared otherwise than as they are written. The fact's column is NOCASE, the key's is not: 'a' and 'A' are two keys and both find the sale of 10.
# Right: 15 of 2 sales; joined as they stand 25 of 3. Under NOCASE.NOACCENT the same of 'a' and 'Á', under NOACCENT alone 'a' and 'A' stay two and 'a' finds one.
@pytest.mark.parametrize(("collation", "ids", "want"), [
    ("nocase", "('a', 'X'), ('A', 'X'), ('b', 'Y')", {"X": (10, 1), "Y": (5, 1)}), ("NOCASE", "('a', 'X'), ('A', 'Z'), ('b', 'Y')", {None: (10, 1), "Y": (5, 1)}),
    ("noaccent.nocase", "('a', 'X'), ('Á', 'X'), ('b', 'Y')", {"X": (10, 1), "Y": (5, 1)}), ("noaccent", "('a', 'X'), ('A', 'Z'), ('b', 'Y')", {"X": (10, 1), "Y": (5, 1)})])
def test_a_column_that_ignores_case_joined_with_a_key_that_does_not(collation, ids, want):
    c = duckdb.connect()
    c.execute(f"""CREATE TABLE stores AS SELECT * FROM (VALUES {ids}) t(id, city); CREATE TABLE sales(store VARCHAR COLLATE {collation}, day DATE, amount INTEGER);
                  INSERT INTO sales VALUES ('a', DATE '2026-01-05', 10), ('b', DATE '2026-01-06', 5); CREATE VIEW seen AS SELECT * FROM sales""")
    for tables in ({}, {"sales": "seen", "stores": "(SELECT * FROM stores)"}):                 # a view and a query keep the collation, and no catalog tells of it
        e = Engine(build(SHOP), tables, con=c)
        r = e.run(ASKED)
        assert {row[0]: row[1:3] for row in r.rows if not row[-1]} == want and r.rows[-1][1:3] == (15, 2)
        assert _keys(r.notes) == ([] if collation == "noaccent" else ["KEY_READ_ONCE"]) and e.run(ASKED).rows == Engine(build(SHOP), tables, con=c, profile_seconds=0).run(ASKED).rows
    c.execute("DELETE FROM stores WHERE id NOT IN ('a', 'b')")
    assert Engine(build(SHOP), con=c).compile(ASKED).sql == Engine(build(SHOP), con=c, check_keys=False).compile(ASKED).sql          # nothing repeats: the plain statement


# --- the entity: every column that names it is compared with every other
PEOPLE = {"tables": {"customers": {}, "tags": {"bridge": "customer"}, "regions": {"key": "id"}},
          "entity": {"table": "customers", "key": "id", "anchor": "first_day", "joins": {"regions": "region"}},
          "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer", "joins": {"tags": "customer"}},
                    "plans": {"table": "plans", "from": "since", "until_next": "customer", "entity": "customer"},
                    "visits": {"table": "visits", "date": "day", "entity": "customer"}, "signed": {"table": "customers", "date": "first_day", "entity": "id"}},
          "dimensions": {"country": {"table": "customers"}, "region": {"table": "regions", "expr": "name"}, "tag": {"table": "tags"}, "plan": {"fact": "plans", "expr": "plan"},
                         "first_page": {"fact": "visits", "take": "first", "expr": "page"}, "seen": {"measure": "visits_n"}},
          "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "visits_n": {"fact": "visits", "agg": "count"}, "customers": {"fact": "signed", "agg": "count"},
                       "on_plan": {"fact": "plans", "agg": "count", "read": "closing"}, "visitors": {"fact": "visits", "agg": "count_distinct", "expr": "customer"},
                       "per_customer": {"agg": "avg", "of": "revenue", "per": "entity"}}}
# customer 1 bought for 100 and 50, went from free to paid on the 2nd (his first order that day), visited pages a, b; customer 2 bought for 30, stays free, visited a.
# He is '01' in some rows wherever a column is text.
RIGHT = [({"measures": ["revenue"], "by": ["country"]}, {"DE": 180}), ({"measures": ["revenue"], "by": ["region"]}, {"north": 150, "south": 30}),
         ({"measures": ["revenue"], "by": ["tag"]}, {"x": 150, "y": 30}), ({"measures": ["revenue"], "by": ["plan"]}, {"paid": 150, "free": 30}),
         ({"measures": ["revenue"], "by": ["first_page"]}, {"a": 180}), ({"measures": ["revenue"], "by": ["seen"]}, {1: 30, 2: 150}), ({"measures": ["on_plan"], "by": ["plan"]}, {"paid": 1, "free": 1}),
         ({"measures": ["customers"], "by": ["country"]}, {"DE": 2}), ({"measures": ["per_customer"], "by": ["country"]}, {"DE": 90}), ({"measures": ["visitors"], "by": ["country"]}, {"DE": 2})]


def _people(entity, orders, others):
    def of(v, t):
        return f"'{v}'" if t == "VARCHAR" else str(int(v))
    c, again = duckdb.connect(), "01" if others == "VARCHAR" else "1"
    copy_ = f", ({of('01', entity)}, DATE '2026-01-01', 'DE', 7)" if entity == "VARCHAR" else ""
    c.execute(f"""CREATE TABLE customers AS SELECT * FROM (VALUES ({of('1', entity)}, DATE '2026-01-01', 'DE', 7), ({of('2', entity)}, DATE '2026-01-01', 'DE', 8){copy_}) t(id, first_day, country, region);
                  CREATE TABLE regions AS SELECT * FROM (VALUES ('7', 'north'), ('07', 'north'), ('8', 'south')) t(id, name);
                  CREATE TABLE orders AS SELECT * FROM (VALUES ({of('1', orders)}, DATE '2026-01-02', 100), ({of('1', orders)}, DATE '2026-01-03', 50), ({of('2', orders)}, DATE '2026-01-04', 30)) t(customer, day, amount);
                  CREATE TABLE plans AS SELECT * FROM (VALUES ({of('1', others)}, DATE '2026-01-01', 'free'), ({of(again, others)}, DATE '2026-01-02', 'paid'), ({of('2', others)}, DATE '2026-01-01', 'free')) t(customer, since, plan);
                  CREATE TABLE visits AS SELECT * FROM (VALUES ({of('1', others)}, DATE '2026-01-01', 'a'), ({of(again, others)}, DATE '2026-01-02', 'b'), ({of('2', others)}, DATE '2026-01-01', 'a')) t(customer, day, page);
                  CREATE TABLE tags AS SELECT * FROM (VALUES ({of('1', others)}, 'x'), ({of(again, others)}, 'x'), ({of('2', others)}, 'y')) t(customer, tag)""")
    return c


@pytest.mark.parametrize("types", [x for x in itertools.product(("INTEGER", "VARCHAR"), repeat=3) if x != ("VARCHAR",) * 3], ids="-".join)
def test_an_entity_is_one_however_its_columns_write_it(types):
    """The entity's key, a role two joins away, a bridge, a state until the next row, a first value, a dimension from a measure, a nested measure, a distinct count."""
    e = Engine(build(PEOPLE), con=_people(*types))
    for q, want in RIGHT:
        r = e.run({**q, "as_of": "2026-01-31"})
        assert dict(r.rows) == want, (q, r.rows)
    if types[1:] == ("INTEGER", "VARCHAR"):
        assert "KEY_READ_ONCE" in _keys(e.run({"measures": ["revenue"], "by": ["plan"], "as_of": "2026-01-31"}).notes) and any("plans: 1 of the values of customer" in p for p in e.check().problems)


@pytest.mark.parametrize("nocase", [x for x in itertools.product((False, True), repeat=3) if any(x)], ids=str)
def test_an_entity_is_one_whatever_case_its_columns_ignore(nocase):
    """The same people: customer a is 'A' in some rows of a table, and one column or another that names him is NOCASE."""
    plain = _people("VARCHAR", "VARCHAR", "VARCHAR")
    e = plain.execute
    for t, column, ignores in (("customers", "id", nocase[0]), ("orders", "customer", nocase[1]), *((t, "customer", nocase[2]) for t in ("plans", "visits", "tags"))):
        e(f"UPDATE {t} SET {column} = CASE {column} WHEN '1' THEN 'a' WHEN '01' THEN 'A' ELSE 'b' END")
        if ignores:
            e(f"ALTER TABLE {t} ALTER {column} TYPE VARCHAR COLLATE NOCASE")
    for q, want in RIGHT:
        r = Engine(build(PEOPLE), con=plain).run({**q, "as_of": "2026-01-31"})
        assert dict(r.rows) == want, (q, r.rows)


def test_a_text_beside_a_char_on_trino_and_types_sql_server_is_asked_for():
    assert compared_as("varchar(10)", "char(3)", "trino") == "CHAR" and compared_as("char(3)", "varchar(10)", "trino") is None and compared_as("varchar(10)", "char(3)", "postgres") is None
    m = with_repeats(build(SHOP), {}, [("stores", "id", "varchar"), ("stores", "city", "varchar")], "trino", [("stores", "id", "CHAR", False, "sales", "store", 1)])
    sql = Engine(m, dialect="trino").compile(ASKED).sql
    assert "GROUP BY RTRIM(__r.id)" in sql, sql
    sent = []
    found = column_types(build(SHOP), {("sales", "store"): "int"}, lambda t: f"(SELECT * FROM other.{t} WHERE city <> 'x')", lambda s: (sent.append(s), [("id", "varchar(10)")])[1], "mssql")
    assert found == {("sales", "store"): "int", ("stores", "id"): "varchar(10)"} and len(sent) == 1
    assert "sys.dm_exec_describe_first_result_set(N'SELECT __r.id FROM (SELECT * FROM other.stores WHERE city <> ''x'') AS __r', NULL, 0)" in sent[0]


def test_what_each_database_converts():
    text = {d: compared_as("varchar", "integer", d) for d in ("duckdb", "mssql", "oracle", "postgres", "pg_duckdb", "clickhouse", "trino")}
    assert text == {"duckdb": "integer", "mssql": "BIGINT", "oracle": "BIGINT", **dict.fromkeys(("postgres", "pg_duckdb", "clickhouse", "trino"))}          # these refuse the join, aloud
    same = [("integer", "varchar"), ("integer", "bigint"), ("integer", "double"), ("double", "bigint"), ("date", "timestamp"), ("timestamp", "date"), ("varchar", "char(5)"), ("varchar", "enum('a')")]
    assert [x for x in same if compared_as(*x, "duckdb") is not None] == []                                  # the other side is converted, or no two values are one
    assert compared_as("bigint", "double precision", "postgres") == "DOUBLE" == compared_as("bigint", "real", "postgres") and compared_as("bigint", "real", "mssql") == "FLOAT"
    assert compared_as("number", "float", "oracle") is None and compared_as("number", "binary_double", "oracle") == "DOUBLE"
    assert compared_as("varchar", "uuid", "duckdb") == "uuid" and compared_as("timestamp", "timestamp with time zone", "duckdb") == "TIMESTAMP WITH TIME ZONE"


@pytest.mark.parametrize("dialect", ["mssql", "oracle"])
def test_the_databases_that_convert_text_can_be_asked(dialect):
    types = [("customers", "id", "varchar"), ("customers", "first_day", "date"), ("customers", "country", "varchar"), ("customers", "region", "int"), ("orders", "customer", "int"),
             ("plans", "customer", "varchar"), ("plans", "since", "date"), ("plans", "plan", "varchar")]
    raw = copy.deepcopy(PEOPLE)
    m = with_repeats(build(raw), {}, types, dialect, [("customers", "id", "BIGINT", True, "", "", 1), ("plans", "customer", "BIGINT", True, "", "", 0)])
    sql = Engine(m, dialect=dialect).compile({"measures": ["revenue"], "by": ["country", "plan"], "as_of": "2026-01-31"}).sql
    assert ("DEFAULT NULL ON CONVERSION ERROR" if dialect == "oracle" else "TRY_CAST") in sql and "REPLACE (" not in sql and m.rewritten["plans"].others == ("since", "plan")
