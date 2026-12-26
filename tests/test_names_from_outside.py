"""Names the model cannot write: a table and columns out of a spreadsheet, and values a table does not keep (`source` in quotes, `columns` of a table; SEMANTICS section 1).
Counted by hand:

| Order ID | Line | Order Date | Client ID | Net Amount | select | of client | is the client's |
|----------|------|------------|-----------|------------|--------|-----------|-----------------|
| 1        | 1    | 5 January  | 7         | 100        | a      | Жуков    | 1st day         |
| 1        | 2    | 6 January  | 7         | 50         | b      | Жуков    | 2nd day         |
| 2        | 1    | 1 February | 8         | 25         | a      | O'Brien   | 1st day         |
| 2        | 2    | 9 February | 8         | 12         | a      | O'Brien   | 9th day         |

The first week of a life is 175 (100 + 50 + 25), and the day before each line's of the same client 100 and 25."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
import yaml
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, build
from maratus.dialect import DIALECTS
from maratus.osi import from_osi, to_osi

RAW = yaml.safe_load("""
name: excel
tables:
  sales:
    source: '"Sales 2024"'
    columns: {client_id: '"Client ID"', line_id: "\\"Order ID\\" || '-' || Line", double: '"Net Amount" * 2'}
    key: line_id
  clients: {source: main.Clients, columns: {client_id: '"Client ID"', first_seen: '"First Seen"'}, key: client_id}
entity: {table: clients, key: client_id, anchor: first_seen}
facts:
  sales: {date: '"Order Date"', entity: client_id, previous: {before: '"Net Amount"'}}
dimensions:
  client: {table: clients, expr: '"Full Name"'}
  kind: {table: sales, expr: '"select"'}
  big: {table: sales, expr: double > 60}
measures:
  net: {fact: sales, agg: sum, expr: '"Net Amount"'}
  big_net: {fact: sales, agg: sum, expr: '"Net Amount"', where: '"Net Amount" > 20 AND "select" = ''a'''}
  lines: {fact: sales, agg: count_distinct, expr: line_id}
  doubled: {fact: sales, agg: sum, expr: double}
  befores: {fact: sales, agg: sum, expr: before}
""")
AS_OF = {"as_of": "2024-12-31"}
JAN, FEB = dt.date(2024, 1, 1), dt.date(2024, 2, 1)


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute("""CREATE TABLE "Sales 2024" ("Order ID" INTEGER, Line INTEGER, "Order Date" DATE, "Client ID" INTEGER, "Net Amount" INTEGER, "select" VARCHAR);
                 INSERT INTO "Sales 2024" VALUES (1, 1, '2024-01-05', 7, 100, 'a'), (1, 2, '2024-01-06', 7, 50, 'b'), (2, 1, '2024-02-01', 8, 25, 'a'), (2, 2, '2024-02-09', 8, 12, 'a');
                 CREATE TABLE "Clients" ("Client ID" INTEGER, "Full Name" VARCHAR, "First Seen" DATE); INSERT INTO "Clients" VALUES (7, 'Жуков', '2024-01-05'), (8, 'O''Brien', '2024-02-01')""")
    return c


def with_(tables: dict | None = None, **sections: dict) -> dict:
    out = copy.deepcopy(RAW)
    for t, v in (tables or {}).items():
        out["tables"][t] = {**out["tables"].get(t, {}), **v}
    return {**out, **sections}


def test_a_spreadsheet_is_read_by_its_own_names(con):
    model = build(with_())
    ref = with_roles(model)

    def ask(req: dict) -> list[tuple]:
        got = con.execute(Engine(model).sql({**req, **AS_OF})).fetchall()
        assert sorted(got, key=str) == sorted(map(tuple, Evaluator(ref, con, Data(ref, con)).answer({**req, **AS_OF})), key=str)
        return got
    assert ask({"measures": ["net", "lines", "doubled", "big_net", "befores"]}) == [(187, 4, 374, 125, 125)]
    assert ask({"measures": ["net"], "by": ["month"]}) == [(JAN, 150), (FEB, 37)]
    assert ask({"measures": ["net@D7"], "by": ["client"]}) == [("O'Brien", 25), ("Жуков", 150)]
    assert ask({"measures": ["net"], "by": ["kind", "big"], "filters": {"client": ["Жуков"]}}) == [("a", True, 100), ("b", True, 50)]


def test_the_engine_checks_the_names_it_was_given(con):
    e = Engine(build(with_()), con=con)
    assert e.check().ok and dict(e.profile.keys) == {"sales": 0, "clients": 0} and dict(e.profile.sizes)["sales"] == 4
    assert ("sales", "client_id", "INTEGER") in e.profile.types
    typo = Engine(build(with_({"clients": {"columns": {"client_id": '"Clent ID"', "first_seen": '"First Seen"'}}})), con=con, check_keys=False).check()
    assert any('table clients: columns.client_id: "Clent ID" fails' in p for p in typo.problems)
    twice = Engine(build(with_({"sales": {"columns": {"client_id": '"Client ID"', "line": '"Order ID" * 10', "line_id": '"Order ID"', "double": '"Net Amount" * 2'}}})), con=con, check_keys=False).check()
    assert any("table sales: columns.line: the table has a column of that name; give this one another" in p for p in twice.problems)


@pytest.mark.parametrize("dialect", sorted(DIALECTS))
def test_every_database_quotes_them_its_own_way(dialect):
    sql = Engine(build(with_()), dialect=dialect).sql({"measures": ["net", "big_net", "lines"], "by": ["client"], **AS_OF})
    q = ("[Sales 2024]", "[Net Amount]") if dialect == "mssql" else ('"Sales 2024"', '"Net Amount"')
    assert all(x in sql for x in q)


REFUSED = [
    ({"sales": {"columns": {"client_id": "Client ID"}}}, "table sales: columns.client_id: Client ID is no column and no SQL over one; a name of the database with a space"),
    ({"sales": {"columns": {"client_id": "'7'"}}}, "is no column and no SQL over one"),
    ({"sales": {"columns": {"client_id": "sum(x)"}}}, "SUM(x) reads other rows"),
    ({"sales": {"columns": {"client_id": "{client}"}}}, "reads {client}; it reads the columns of sales only"),
    ({"sales": {"columns": {"client_id": "clients.client_id"}}}, "reads clients."),
    ({"sales": {"columns": {"Line": "Line + 1"}}}, "reads Line, the column it would stand beside under one name: give it another"),
    ({"sales": {"columns": {"client_id": '"Client ID"', "twice": "client_id * 2"}}}, "reads client_id, another of `columns`"),
    ({"buyers": {"table": "clients", "key": "client_id", "columns": {"a": "b"}}}, "buyers is a role of clients, whose rows it reads: write them on clients"),
    ({"sales": {"zoned": ["at"], "columns": {"client_id": '"Client ID"', "day": "date_trunc('day', at)"}}}, "columns.day: reads at, a moment read in a zone"),
]


@pytest.mark.parametrize(("tables", "said"), REFUSED, ids=[x[1][:40] for x in REFUSED])
def test_what_is_no_value_of_the_row_is_refused(tables, said):
    with pytest.raises(ModelError) as e:
        build(with_(tables, measures={"net": RAW["measures"]["net"]}, dimensions={}))
    assert said in str(e.value)


def test_a_column_made_so_is_the_date_through_a_join_and_tells_sessions(con):
    """The client's first day as the date of each line, by a join on the given name: both of January's lines and February's."""
    m = with_({"sales": {"joins": {"buyers": "client_id"}}, "buyers": {"table": "clients", "key": "client_id"}}, dimensions={"since": {"table": "buyers", "expr": "first_seen"}},
              facts={"sales": {"date": "{since}", "sessions": {"visit": {"pause": "1 day", "per": "client_id"}}}}, measures={"net": RAW["measures"]["net"], "visits": {"fact": "sales", "agg": "count_distinct", "expr": "visit"}})
    assert con.execute(Engine(build(m)).sql({"measures": ["net", "visits"], "by": ["day"], "period": ["2024-02-01", "2024-02-01"], **AS_OF})).fetchall() == [(FEB, 37, 1)]


def test_a_pack_and_a_document_keep_them():
    req = {"measures": ["net@D7", "lines"], "by": ["month"], **AS_OF}
    for trust in (True, False):
        again = from_osi(yaml.safe_load(to_osi(with_()).yaml()), trust=trust)
        assert Engine(build(again.model)).sql(req) == Engine(build(with_())).sql(req), again.notes


def test_a_join_by_two_columns_goes_by_one_made_of_them():
    """A price is of a product in a month: 2 x 10 + 1 x 20 + 3 x 5 = 55. By the product alone A has two prices: a price they do not share, and 15 for the whole. The line
    without a month has no price, and is a line all the same: 4 of them, 11 pieces."""
    c = duckdb.connect()
    c.execute("""CREATE TABLE sold (product TEXT, month INTEGER, day DATE, qty INTEGER);
                 INSERT INTO sold VALUES ('A', 1, '2024-01-10', 2), ('A', 2, '2024-02-10', 1), ('B', 1, '2024-01-11', 3), ('B', NULL, '2024-01-12', 5);
                 CREATE TABLE prices (product TEXT, month BIGINT, price INTEGER); INSERT INTO prices VALUES ('A', 1, 10), ('A', 2, 20), ('B', 1, 5)""")
    raw = {"name": "priced", "tables": {"prices": {"key": ["product", "month"]}, "sold": {"joins": {"prices": ["product", "month"]}}}, "facts": {"sold": {"date": "day"}},
           "dimensions": {"price": {"table": "prices"}},
           "measures": {"paid": {"fact": "sold", "agg": "sum", "expr": "qty * {price}"}, "pieces": {"fact": "sold", "agg": "sum", "expr": "qty"}, "lines": {"fact": "sold", "agg": "count"}}}
    for key, joins, said in ((["product", "month"], {}, "a key is one column"), ("product", {"prices": ["product", "month"]}, "`prices: {key: pair}`, `joins: {prices: pair}`")):
        with pytest.raises(ModelError) as e:
            build({**raw, "tables": {"prices": {"key": key}, "sold": {"joins": joins}}})
        assert said in str(e.value) and "|| ''-'' || month'" in str(e.value)
    pair = {"pair": "product || '-' || month"}
    model = build({**raw, "tables": {"prices": {"key": "pair", "columns": pair}, "sold": {"joins": {"prices": "pair"}, "columns": pair}}})
    req = {"measures": ["paid", "pieces", "lines"], **AS_OF}
    e, ref = Engine(model, con=c), with_roles(model)
    assert e.check().ok and e.run(req).rows == ((55, 11, 4),) and [tuple(r) for r in Evaluator(ref, c, Data(ref, c)).answer(req)] == [(55, 11, 4)]
