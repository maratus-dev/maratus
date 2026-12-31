"""`private` of a table: columns no request may read (e-mails, names, tokens). Every way out of the engine is tried here, and the data tells a leak: an address
stands in the tables and in no text of any answer. What stays is counted by hand: two customers share one address, so 3 addresses are 2 people."""
from __future__ import annotations

import asyncio
import copy
import json
import re

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, QueryError, build, load
from maratus.model.private import is_private

AS_OF = "2026-03-01"
TABLES = """
CREATE TABLE customers (customer_id INT, email VARCHAR, phone VARCHAR, country VARCHAR, first_order DATE);
INSERT INTO customers VALUES (1, 'ann@x.org', '+49', 'DE', '2026-01-05'), (2, 'bob@x.org', '+33', 'FR', '2026-01-20'),
                             (3, 'ann@x.org', NULL, 'DE', '2026-02-01'), (4, NULL, NULL, 'FR', '2026-02-02');
CREATE TABLE orders (order_id INT, customer_id INT, contact VARCHAR, day DATE, amount INT);
INSERT INTO orders VALUES (1, 1, 'ann@x.org', '2026-01-05', 100), (2, 1, 'Ann@x.org', '2026-01-25', 50), (3, 2, 'bob@x.org', '2026-01-20', 30),
                          (4, 3, 'ann@x.org', '2026-02-01', 40), (5, 4, NULL, '2026-02-02', 7);
CREATE TABLE people (login VARCHAR, country VARCHAR, first_at DATE);
INSERT INTO people VALUES ('ann@x.org', 'DE', '2026-01-05'), ('bob@x.org', 'FR', '2026-01-20'), ('bob@x.org', 'FR', '2026-01-20');
CREATE TABLE visits (visit_id INT, who VARCHAR, seen TIMESTAMP, spent INT);
INSERT INTO visits VALUES (1, 'ann@x.org', '2026-01-05 10:00', 100), (2, 'ann@x.org', '2026-01-25 10:00', 50), (3, 'bob@x.org', '2026-01-20 09:00', 30),
                          (4, 'zed@x.org', '2026-02-01 08:00', 40), (4, 'zed@x.org', '2026-02-01 08:00', 40);
"""
SHOP = """
tables:
  customers: {private: [email, phone]}
  orders: {key: order_id, private: [contact]}
entity: {table: customers, key: customer_id, anchor: first_order}
facts:
  orders: {date: day, entity: customer_id}
  customers: {date: first_order, entity: customer_id}
dimensions:
  country: {table: customers}
  has_phone: {table: customers, expr: phone IS NOT NULL}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
  contacts: {fact: orders, agg: count_distinct, expr: lower(contact)}
  emails: {fact: customers, agg: count_distinct, expr: email}
  reachable: {fact: customers, agg: count, where: email IS NOT NULL}
"""
# the entity is known by an address: its key, the column of the visits that joins it, and the sessions made of that are private with it
VISITS = """
tables:
  people: {private: [login]}
  visits: {key: visit_id}
entity: {table: people, key: login, anchor: first_at}
facts:
  visits: {date: seen, time: seen, entity: who, sessions: {sitting: {per: who, pause: 30 minutes}}}
  people: {date: first_at, entity: login}
dimensions:
  country: {table: people}
measures:
  revenue: {fact: visits, agg: sum, expr: spent}
  visitors: {fact: visits, agg: count_distinct, expr: who}
  sittings: {fact: visits, agg: count_distinct, expr: sitting}
  new_people: {fact: people, agg: count}
  arpu: {expr: revenue / visitors}
  median_arpu: {agg: median, of: arpu, per: entity}
modifiers:
  no_top: {trim: {measure: revenue, drop_largest: 1}}
"""


@pytest.fixture()
def db():
    con = duckdb.connect()
    con.execute(TABLES)
    yield con
    con.close()


def raw(text: str = SHOP, **sections: dict) -> dict:
    out = yaml.safe_load(text)
    for section, entries in sections.items():
        out[section] = {**out.get(section, {}), **copy.deepcopy(entries)}
    return out


def ask(*measures: str, **keys) -> dict:
    return {"measures": list(measures), "as_of": AS_OF, **keys}


def test_it_is_counted_joined_by_and_asked_whether_it_is_there(db):
    """DE: orders 1, 2, 4 with one address in two writings, customers 1 and 3 with the same; FR: one address, and a customer without one."""
    got = Engine(build(raw()), con=db).run(ask("revenue", "contacts", "emails", "reachable", by=["country"])).rows
    assert sorted(got) == [("DE", 190, 1, 1, 2), ("FR", 37, 1, 1, 1)]
    want = db.execute("""SELECT country, (SELECT sum(amount) FROM orders o JOIN customers x USING (customer_id) WHERE x.country = c.country), count(DISTINCT email), count(email)
                         FROM customers c GROUP BY country ORDER BY 1""").fetchall()
    assert [(c, r, e, n) for c, r, _, e, n in sorted(got)] == want
    by_phone = Engine(build(raw()), con=db).run(ask("revenue", by=["has_phone"])).rows
    assert sorted(by_phone) == [(False, 47), (True, 180)]


@pytest.mark.parametrize(("section", "entry"), [
    ("dimensions", {"table": "customers", "expr": "email"}),
    ("dimensions", {"table": "customers", "expr": "split_part(EMAIL, '@', 2)"}),
    ("dimensions", {"table": "customers", "expr": 'md5("email")'}),
    ("dimensions", {"facts": {"orders": "contact"}}),
    ("dimensions", {"fact": "orders", "take": "last", "expr": "contact"}),
    ("dimensions", {"fact": "orders", "take": "last", "expr": "amount", "where": "contact LIKE 'a%'"}),
    ("measures", {"fact": "customers", "agg": "max", "expr": "email"}),
    ("measures", {"fact": "customers", "agg": "sum", "expr": "length(phone)"}),
    ("measures", {"fact": "customers", "agg": "count", "where": "email = 'ann@x.org'"}),
    ("measures", {"fact": "customers", "agg": "count_distinct", "expr": "CASE WHEN email LIKE 'a%' THEN customer_id END"}),
    ("measures", {"fact": "customers", "agg": "count_distinct", "expr": "email LIKE 'a%'"}),
    ("modifiers", {"where": "{country} = 'DE' AND contact LIKE 'a%'"}),
    ("funnels", {"fact": "orders", "within": "7 days", "steps": {"a": "contact LIKE 'a%'", "b": "amount > 1"}}),
    ("facts", {"table": "orders", "date": "day", "entity": "customer_id", "previous": {"before": "contact"}}),
    ("facts", {"table": "orders", "date": "day", "entity": "customer_id", "ties": "contact"}),
])
def test_what_would_show_it_is_refused_when_the_model_is_loaded(section, entry):
    with pytest.raises(ModelError, match=r"(?i)reads (email|phone|contact), a private column"):
        build(raw(**{section: {"x": entry}}))
    open_ = raw(**{section: {"x": entry}})
    del open_["tables"]["customers"], open_["tables"]["orders"]["private"]
    build(open_)                      # the same model without `private` is one


def test_handed_on_only_a_condition_of_other_columns_is_counted(db):
    """The addresses of the large orders: the address goes through the CASE and decides nothing in it."""
    e = Engine(build(raw(measures={"big": {"fact": "orders", "agg": "count_distinct", "expr": "CASE WHEN amount >= 40 THEN lower(contact) END"}})), con=db)
    assert e.run(ask("big")).rows == ((1,),)


# what is made of a private column

def test_what_is_made_of_it_is_private_too():
    m = build(raw(tables={
        "customers": {"private": ["mail", "phone"], "columns": {"mail": "email", "domain": "split_part(email, '@', 2)", "known": "email IS NOT NULL"}},
        "contacts": {"groups": {"of": "orders", "per": "contact", "columns": {"last_seen": {"agg": "max", "expr": "day"}, "named": {"agg": "last", "expr": "contact"},
                                                                              "ways": {"agg": "count_distinct", "expr": "contact"}}}},
        "all_ways": {"union": {"column": "kind", "columns": ["way", "at"], "parts": {"orders": {"columns": {"way": "contact", "at": "day"}},
                                                                                 "customers": {"columns": {"way": "phone", "at": "first_order"}}}}},
        "wide": {"sql": "SELECT o.*, c.phone, c.country FROM {orders} AS o JOIN {customers} AS c ON c.customer_id = o.customer_id"},
        "counts": {"sql": "SELECT country, count(DISTINCT phone) AS phones FROM {customers} AS c WHERE phone IS NOT NULL GROUP BY country"}},
        measures={"emails": {"fact": "customers", "agg": "count_distinct", "expr": "mail"}}))
    private = {(t, c) for t, cs in {"customers": "email mail domain known", "contacts": "contact last_seen named ways", "all_ways": "way at kind",
                                    "wide": "contact phone country amount", "counts": "country phones"}.items() for c in cs.split() if is_private(m, t, c)}
    assert private == {("customers", "email"), ("customers", "mail"), ("customers", "domain"), ("contacts", "contact"), ("contacts", "named"), ("all_ways", "way"),
                       ("wide", "contact"), ("wide", "phone")}


def test_a_column_joined_to_a_private_key_holds_its_values():
    m = build(raw(VISITS))
    assert is_private(m, "visits", "who") and is_private(m, "visits", "sitting") and not is_private(m, "visits", "visit_id")
    with pytest.raises(ModelError, match=r"dimension x: reads who, a private column of visits \(joined to people.login\)"):
        build(raw(VISITS, dimensions={"x": {"table": "visits", "expr": "who"}}))
    with pytest.raises(ModelError, match="dimension x: reads sitting, a private column"):
        build(raw(VISITS, dimensions={"x": {"table": "visits", "expr": "sitting"}}))


@pytest.mark.parametrize("sql", [
    "SELECT customer_id, email AS note FROM {customers} AS c",
    "SELECT customer_id, lower(email) AS email FROM {customers} AS c",
    "SELECT customer_id, c AS whole FROM {customers} AS c",
    "SELECT * RENAME (email AS note) FROM {customers} AS c",
    "SELECT x.a, x.b FROM (SELECT customer_id, email FROM {customers} AS c) AS x(a, b)",
    "SELECT country AS name FROM {customers} AS c UNION ALL SELECT email FROM {customers} AS d",
    "SELECT customer_id FROM {customers} AS c WHERE email LIKE 'a%'",
    "SELECT max(email) AS m FROM {customers} AS c",
    "SELECT country, string_agg(email, ',') AS m FROM {customers} AS c GROUP BY country",
])
def test_a_table_given_by_sql_does_not_give_it_another_name(sql):
    with pytest.raises(ModelError, match="table v: sql: "):
        build(raw(tables={"v": {"sql": sql}}))


# the ways out of the engine

def leaks(x: object) -> bool:
    return "@x.org" in json.dumps(x, default=str, ensure_ascii=False)


def test_the_rows_behind_a_cell(db):
    shop, visits = Engine(build(raw()), con=db), Engine(build(raw(VISITS)), con=db)
    r = shop.rows(ask("contacts", by=["country"]), {"country": "DE"})
    assert r.columns == ("customer_id", "day", "contacts") and [x[2] for x in r.rows] == [1, 1, 1] and "PRIVATE" in [n.code for n in r.notes]
    r = shop.rows(ask("contacts@last(10, day)", by=["day"]), {"day": "2026-02-02"})
    assert not leaks(r.rows) and [x[2] for x in r.rows] == [1, 1, None]              # orders 2, 4 and 5
    r = visits.rows(ask("revenue", by=["country"]), {"country": "DE"})
    assert r.columns == ("seen", "revenue") and [x[1] for x in r.rows] == [100, 50]             # not whose they are
    with pytest.raises(QueryError, match="is private"):
        visits.rows(ask("median_arpu"), {})
    r = visits.difference_rows(ask("revenue"), ask("revenue", filters={"country": ["DE"]}))
    assert r.columns[:3] == ("side", "visit_id", "seen") and not leaks(r.rows)
    keyless = raw(VISITS, tables={"visits": {"key": "who"}})
    assert "who" not in Engine(build(keyless), con=db).difference_rows(ask("revenue"), ask("revenue", filters={"country": ["DE"]})).columns


def test_a_request_defines_no_way_to_it(db):
    e = Engine(build(raw()), con=db)
    assert e.run(ask("x", define={"x": {"of": "contacts", "agg": "count"}})).rows == ((4,),)
    for agg in ("max", "min"):
        with pytest.raises(QueryError, match=f"define.x.agg: the values contacts counts are private.*{agg} would show one"):
            e.run(ask("x", define={"x": {"of": "contacts", "agg": agg}}))
    for request in (ask("revenue", by=["email"]), ask("revenue", filters={"contact": ["ann@x.org"]}), ask("max(contact)")):
        with pytest.raises(QueryError):
            e.run(request)
    with pytest.raises(QueryError):
        e.values("email")


def test_a_feature_table_is_not_of_a_private_entity(db):
    e = Engine(build(raw(VISITS)), con=db)
    for given in ({"dates": ["2026-02-01"]}, {"spine": [("ann@x.org", "2026-02-01")]}):
        with pytest.raises(QueryError, match="its key, which is private"):
            e.features({"measures": ["revenue"]}, **given)
    assert not leaks(e.features({"measures": ["revenue"], "by": ["country"]}, dates=["2026-02-02"]).rows)


def test_the_profile_the_checks_and_the_catalog(db):
    for text in (SHOP, VISITS):
        e = Engine(build(raw(text)), con=db)
        report = e.contracts()
        assert not leaks([str(report), repr(e.profile), str(e.check()), e.catalog(), e.describe(), e.overview(), e.request_schema()])
        assert "who" not in json.dumps(e.catalog()["measures"]).split('"')
    assert any("copies" in r for c in report.results for r in c.rows) and any(set(r) == {"rows"} for c in report.results for r in c.rows)     # counted, not named


def test_a_database_error_is_not_quoted(db):
    """A login that is no number, compared with numbers: DuckDB's error holds the value it could not convert."""
    db.execute("CREATE TABLE calls AS SELECT 49 AS who, DATE '2026-01-05' AS day, 5 AS minutes")
    text = """
tables: {people: {key: login, private: [login]}}
facts: {calls: {date: day, joins: {people: who}}}
dimensions: {country: {table: people}}
measures: {minutes: {fact: calls, agg: sum, expr: minutes}}
"""
    open_ = yaml.safe_load(text)
    del open_["tables"]["people"]["private"]
    q = ask("minutes", by=["country"])
    with pytest.raises(duckdb.Error, match="@x.org"):
        Engine(build(open_), con=db, check_keys=False).run(q)
    for way in ("run", "df"):
        with pytest.raises(QueryError, match="its words are not repeated") as e:
            getattr(Engine(build(yaml.safe_load(text)), con=db, check_keys=False), way)(q)
        assert "@x.org" not in str(e.value) and e.value.__suppress_context__


@pytest.mark.parametrize(("sql", "read"), [
    ("SELECT count(DISTINCT lower(contact)) FROM orders", True),
    ("SELECT sum(amount) FROM orders", True),
    ("SELECT sum(amount) FROM orders WHERE contact LIKE 'a%'", False),
    ("SELECT contact, sum(amount) FROM orders GROUP BY contact", False),
    ("SELECT sum(o.amount) FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE c.email = 'ann@x.org'", False),
    ("WITH u AS (SELECT * FROM orders WHERE contact > 'b') SELECT sum(amount) FROM u", False),
    ("SELECT sum(amount) FROM orders WHERE orders::VARCHAR LIKE '%ann%'", False),
])
def test_a_query_from_outside(db, sql, read):
    e = Engine(build(raw()), con=db)
    if read:
        assert e.read_sql(sql).request["measures"]
    else:
        for call in (e.read_sql, e.difference_sql):
            with pytest.raises(QueryError, match="read_sql: the query is not read: it "):
                call(sql)


def test_the_mcp_server_does_not_name_it(db):
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server
    q = ask("revenue@no_top", "visitors", "new_people", by=["country"])
    calls = [("catalog", {}), ("catalog", {"names": ["visitors", "revenue"]}), ("catalog", {"search": "visit"}), ("query", {"request": q, "sql": True}), ("query", {"request": q, "run": False}),
             ("rows", {"request": ask("visitors"), "sql": True}), ("why", {"ask": "definitions", "request": ask("revenue"), "end": ask("revenue", filters={"country": ["DE"]}), "sql": True})]

    async def run() -> list[str]:
        async with Client(server(Engine(build(raw(VISITS)), con=db))) as c:
            return ["".join(getattr(x, "text", "") for x in (await c.call_tool(n, a)).content) for n, a in calls]
    for (name, given), text in zip(calls, asyncio.run(run()), strict=True):
        assert "@x.org" not in text and '"who' not in text and "login" not in text and " who " not in text, (name, given, text)
        if given.get("sql") or given.get("run") is False:
            assert json.loads(text)["sql"] is None and "PRIVATE" in text
        else:
            assert "SELECT" not in text


# how it is written

def test_a_misspelt_column_is_reported(db):
    """It would hide nothing."""
    bad = raw(tables={"customers": {"private": ["emial"]}}, dimensions={"mail": {"table": "customers", "expr": "email"}})
    with pytest.warns(match="emial"):
        e = Engine(build(bad), con=db)
    assert any("table customers: column emial, read by table customers: private, is not there" in p for p in e.check().problems)
    with pytest.raises(ModelError, match="table g: private: nobody is no column of it"):
        build(raw(tables={"g": {"private": ["nobody"], "groups": {"of": "orders", "per": "customer_id", "columns": {"n": {"agg": "count"}}}}}))


@pytest.mark.parametrize(("entry", "said"), [({"private": "email"}, "a list of its columns"), ({"private": []}, "a list of its columns"), ({"private": ["lower(email)"]}, "expected a plain name"),
                                             ({"table": "customers", "key": "customer_id", "private": ["email"]}, "write it on customers")])
def test_the_key_takes_names_of_columns(entry, said):
    with pytest.raises(ModelError, match=f"table x: private.*{said}"):
        build(raw(tables={"x": entry}))


def test_an_extending_model_adds_to_it_and_a_map_renames_it(tmp_path, db):
    (tmp_path / "base.yaml").write_text(SHOP, encoding="utf-8")
    own = tmp_path / "own.yaml"
    own.write_text("extends: base.yaml\ntables: {customers: {private: [first_name]}}\n", encoding="utf-8")
    m = load(own)
    assert all(is_private(m, "customers", c) for c in ("email", "phone", "first_name"))
    own.write_text("extends: base.yaml\nmap: {customers.email: contact_email}\n", encoding="utf-8")
    m = load(own)
    assert is_private(m, "customers", "contact_email") and not is_private(m, "customers", "email")


def test_two_tables_of_one_source_and_the_osi_document_keep_it():
    from maratus.osi import from_osi, to_osi
    m = build(raw(tables={"customers": {"source": "crm.customers", "private": ["email", "phone"]}, "clients": {"source": "crm.customers", "key": "customer_id"}}))
    assert is_private(m, "clients", "email")
    out = to_osi(raw())
    assert any("table customers: private: email" in n for n in out.notes)
    assert is_private(build(from_osi(out.document).model), "customers", "email")


def test_the_seven_databases_compile_the_rows():
    from maratus.drill import compile_rows
    for d in ("duckdb", "postgres", "clickhouse", "trino", "oracle", "mssql", "pg_duckdb"):
        sql = compile_rows(build(raw()), ask("contacts", by=["country"]), {"country": "DE"}, dialect=d).sql
        assert re.search(r"CASE WHEN NOT \(+lower(?:UTF8\(toString)?\(contact\)+ IS NULL\)? THEN 1 END", sql, re.IGNORECASE)


@pytest.mark.parametrize("expr", ["COLUMNS('ema.*')", "max(columns(*))", "to_json(struct_pack(x := customers.*))"])
def test_columns_read_by_a_pattern_are_refused_beside_a_private_one(expr):
    with pytest.raises(ModelError, match=r"dimension x: reads columns by .*, which does not name them"):
        build(raw(dimensions={"x": {"table": "customers", "expr": expr}}))
    build(raw(dimensions={"x": {"table": "customers", "expr": "regexp_matches(country, 'D.*')"}}))         # a pattern of a text is none of columns


# ---- a list nobody wrote

def _warned(raw: str, *more: str) -> list[str]:
    con = duckdb.connect()
    con.execute(TABLES + "".join(more))
    return [n for n in Engine(build(yaml.safe_load(raw)), con=con).check().notes if "private" in n]


def test_check_names_the_columns_that_look_private_where_no_list_is_written():
    """The shop without its lists: the customers' email and phone are named with the line to write, and written so they are kept and the note is gone. `contact` holds addresses too: a name
    does not say it. Of a table with a list nothing is said, whatever else it holds."""
    bare = SHOP.replace("customers: {private: [email, phone]}", "customers: {key: customer_id}").replace(", private: [contact]", "")
    said, = _warned(bare)
    assert said.startswith("table customers: email, phone look private by their names, and the table declares no `private`")
    line = re.search(r"write under `tables`: `(.*?)` \(", said)[1]
    written = yaml.safe_load(line)
    assert written == {"customers": {"private": ["email", "phone"]}}
    model = yaml.safe_load(bare)
    model["tables"] |= written
    assert is_private(build(model), "customers", "email") and _warned(yaml.safe_dump(model)) == [] == _warned(SHOP)
    assert _warned(SHOP.replace("[email, phone]", "[email]")) == []


def test_a_name_that_only_holds_the_word_is_not_named():
    """Whether, when and how many: columns about an address or a phone, not one. A name is read by its last words, and by what its type can hold."""
    other = """ALTER TABLE orders ADD COLUMN email_sent BOOLEAN; ALTER TABLE orders ADD COLUMN has_phone BOOLEAN; ALTER TABLE orders ADD COLUMN password_changed_at TIMESTAMP;
               ALTER TABLE orders ADD COLUMN max_token INT; ALTER TABLE orders ADD COLUMN token_count INT; ALTER TABLE orders ADD COLUMN microphone VARCHAR; ALTER TABLE orders ADD COLUMN product_name VARCHAR;"""
    bare = SHOP.replace(", private: [contact]", "")
    assert _warned(bare, other) == []
    mine = 'ALTER TABLE orders ADD COLUMN "buyerEmail" VARCHAR; ALTER TABLE orders ADD COLUMN phone_2 BIGINT; ALTER TABLE orders ADD COLUMN c_first_name VARCHAR; ALTER TABLE orders ADD COLUMN api_token VARCHAR;'
    said, = _warned(bare, other, mine)
    assert "`orders: {private: [api_token, buyeremail, c_first_name, phone_2]}`" in said


def test_a_table_read_twice_is_named_once():
    """A role of a table has no list of its own: the line is written on the table."""
    bare = SHOP.replace("customers: {private: [email, phone]}", "customers: {key: customer_id}\n  payers: {table: customers, key: customer_id}").replace(", private: [contact]", "")
    said, = _warned(bare)
    assert said.startswith("table customers:")
