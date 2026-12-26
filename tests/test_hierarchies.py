"""Hierarchies of any depth (`hierarchy: {parent}` or `{closure, node, ancestor}` of a role in `tables`): a manager's
revenue with everyone under them. The references join the raw tables to the pairs of the tree written out by hand below
(PAIRS), never to a relation the engine made; every dialect is compiled."""
from __future__ import annotations

import copy
import json
import random
import re

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, QueryError, build, data_profile, hierarchy
from maratus import sqltree as t
from maratus.model.objects import Hierarchy
from maratus.osi.write import to_osi
from maratus.profile_file import load_profile, save_profile

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")
AS_OF = "2026-03-18"

MODEL = """
name: org
tables:
  employees: {key: employee_id}
  managers: {table: employees, key: employee_id, hierarchy: {parent: manager_id}, joins: {above: employee_id, offices: office_id}}
  above: {table: employees, key: employee_id, hierarchy: {parent: manager_id}}
  paired: {table: employees, key: employee_id, hierarchy: {closure: chain, node: person, ancestor: boss}}
  measured: {table: employees, key: employee_id, hierarchy: {closure: chain, node: person, ancestor: boss, distance: steps}}
  offices: {key: office_id}
  product_categories: {bridge: product_id, joins: {category_tree: category_id}}
  category_tree: {table: categories, key: category_id, hierarchy: {parent: parent_id}}
  regions: {table: places, key: place_id, hierarchy: {parent: parent_id}}
entity: {table: customers, key: customer_id, anchor: signup_date, joins: {regions: place_id}}
facts:
  sales:
    {date: sold_on, entity: customer_id, joins: {employees: employee_id, managers: employee_id, paired: employee_id, measured: employee_id, product_categories: product_id}}
  budgets: {date: month, joins: {managers: employee_id, employees: employee_id}}
  contracts: {from: starts, to: ends, entity: customer_id, joins: {managers: employee_id}}
dimensions:
  name: {table: employees}
  office: {table: offices}
  category: {table: category_tree, expr: name}
  region: {table: regions, expr: name}
  tier: {table: managers, expr: "CASE WHEN __depth = 1 THEN 'top' WHEN __depth IS NOT NULL THEN 'below' END"}
measures:
  revenue: {fact: sales, agg: sum, expr: amount}
  lines: {fact: sales, agg: count}
  buyers: {fact: sales, agg: count_distinct, expr: customer_id}
  middle: {fact: sales, agg: median, expr: amount}
  mean: {fact: sales, agg: avg, expr: amount}
  biggest: {fact: sales, agg: max, expr: amount}
  budget: {fact: budgets, agg: sum, expr: amount}
  used: {expr: revenue / budget}
  under_bob: {fact: sales, agg: sum, expr: amount, where: "{managers__depth} = 2 AND {name} <> 'Bob'"}
  running_contracts: {fact: contracts, agg: count, read: closing}
modifiers:
  own: {filters: {managers__distance: [0]}}
  direct: {filters: {managers__distance: [1]}}
  not_own: {where: "{managers__distance} > 0"}
"""

# two trees, four levels; Fay is a second Bob under Bob; Ivy's manager is in no row; Jan has sold nothing
EMPLOYEES = [(1, None, "Ann", 100.0, 1), (2, 1, "Bob", 90.0, 1), (3, 1, "Cid", 80.0, 2), (4, 2, "Dan", 70.0, None), (5, 4, "Eve", 60.0, 2),
             (6, 2, "Bob", 50.0, 2), (7, None, "Gus", 40.0, 3), (8, 7, "Hal", 30.0, 3), (9, 99, "Ivy", 20.0, 1), (10, 3, "Jan", 10.0, 1)]
# (node, ancestor, distance, the ancestor's level, 1 when no one is under the ancestor)
PAIRS = [(1, 1, 0, 1, 0), (2, 2, 0, 2, 0), (2, 1, 1, 1, 0), (3, 3, 0, 2, 0), (3, 1, 1, 1, 0), (4, 4, 0, 3, 0), (4, 2, 1, 2, 0), (4, 1, 2, 1, 0),
         (5, 5, 0, 4, 1), (5, 4, 1, 3, 0), (5, 2, 2, 2, 0), (5, 1, 3, 1, 0), (6, 6, 0, 3, 1), (6, 2, 1, 2, 0), (6, 1, 2, 1, 0),
         (7, 7, 0, 1, 0), (8, 8, 0, 2, 1), (8, 7, 1, 1, 0), (9, 9, 0, 1, 1), (10, 10, 0, 3, 1), (10, 3, 1, 2, 0), (10, 1, 2, 1, 0)]

SALES = [  # employee, customer, amount, day, product; `name` and `manager_id` are the sales' own columns, not the employees'
    (5, 1, 100.0, "2026-01-05", 1), (5, 2, 50.0, "2026-01-06", 2), (4, 1, 30.0, "2026-01-31", 1), (2, 3, 7.0, "2026-02-01", 3), (6, 3, 11.0, "2026-02-02", 1),
    (8, 1, 1000.0, "2026-02-03", 2), (7, 4, 13.0, "2026-02-28", None), (1, 4, 3.0, "2026-03-01", 3), (1, None, 2.0, "2026-03-02", 1), (9, 2, 17.0, "2026-03-03", 4),
    (77, 5, 5.0, "2026-03-04", 1), (None, 5, 19.0, "2026-03-05", 2), (3, 5, None, "2026-03-06", 1), (5, 4, 400.0, "2026-03-19", 1), (5, 4, 23.0, "2026-03-18", 1)]


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE employees(employee_id INTEGER, manager_id INTEGER, name VARCHAR, amount DOUBLE, office_id INTEGER)")
    c.executemany("INSERT INTO employees VALUES (?, ?, ?, ?, ?)", EMPLOYEES)
    c.execute("CREATE TABLE pairs(node INTEGER, ancestor INTEGER, distance INTEGER, depth INTEGER, leaf INTEGER)")
    c.executemany("INSERT INTO pairs VALUES (?, ?, ?, ?, ?)", PAIRS)
    c.execute("CREATE TABLE chain AS SELECT node AS person, ancestor AS boss, distance AS steps FROM pairs")
    c.execute("CREATE TABLE offices AS SELECT * FROM (VALUES (1, 'Oslo'), (2, 'Rome'), (3, 'Oslo')) t(office_id, office)")
    c.execute("CREATE TABLE sales(employee_id INTEGER, customer_id INTEGER, amount DOUBLE, sold_on DATE, product_id INTEGER, name VARCHAR, manager_id INTEGER)")
    c.executemany("INSERT INTO sales VALUES (?, ?, ?, ?, ?, 'sale', 7)", SALES)
    c.execute("CREATE TABLE budgets AS SELECT * FROM (VALUES (2, 500.0, DATE '2026-01-01'), (4, 100.0, DATE '2026-01-01'), (1, 50.0, DATE '2026-02-01'), "
              "(8, 10.0, DATE '2026-02-01')) t(employee_id, amount, month)")
    c.execute("CREATE TABLE contracts AS SELECT * FROM (VALUES (5, 1, DATE '2026-01-01', NULL::DATE), (4, 2, DATE '2026-01-10', DATE '2026-02-10'), "
              "(8, 3, DATE '2026-02-01', NULL), (1, 4, DATE '2026-03-18', NULL)) t(employee_id, customer_id, starts, ends)")
    # shoes and boots under clothes, books apart; product 1 is in shoes and in boots (both under clothes), 2 in books, 3 in clothes itself, 4 in none
    c.execute("CREATE TABLE categories AS SELECT * FROM (VALUES (1, NULL, 'clothes'), (2, 1, 'shoes'), (3, 2, 'boots'), (4, NULL, 'books')) t(category_id, parent_id, name)")
    c.execute("CREATE TABLE product_categories AS SELECT * FROM (VALUES (1, 2), (1, 3), (2, 4), (3, 1)) t(product_id, category_id)")
    c.execute("CREATE TABLE places AS SELECT * FROM (VALUES (1, NULL, 'Europe'), (2, 1, 'Norway'), (3, 2, 'Bergen'), (4, 1, 'Italy')) t(place_id, parent_id, name)")
    c.execute("CREATE TABLE customers AS SELECT * FROM (VALUES (1, 3, DATE '2026-01-01'), (2, 2, DATE '2026-01-03'), (3, 4, DATE '2026-02-01'), (4, 1, DATE '2026-02-20'), "
              "(5, NULL, DATE '2026-03-04')) t(customer_id, place_id, signup_date)")
    return c


@pytest.fixture(scope="module")
def raw():
    return yaml.safe_load(MODEL)


@pytest.fixture(scope="module")
def org(con, raw):
    return Engine(build(raw), con=con)


def same(got, want):
    def key(r):
        return tuple((v is None, "" if v is None else float(v) if isinstance(v, (int, float)) else str(v)) for v in r)
    got, want = sorted(map(tuple, got), key=key), sorted(map(tuple, want), key=key)
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want, strict=True):
        assert len(g) == len(w)
        for a, b in zip(g, w, strict=True):
            assert a == (pytest.approx(b, rel=1e-9) if isinstance(b, float) else b), (g, w)


# the sales up to as_of with the people above each seller: one row per sale and ancestor, an empty ancestor for a sale of no known seller
ABOVE = f"""(SELECT s.rowid AS rid, s.*, p.ancestor, p.distance, p.depth, p.leaf, e.name AS boss, e.office_id FROM sales s LEFT JOIN pairs p ON p.node = s.employee_id
             LEFT JOIN employees e ON e.employee_id = p.ancestor WHERE s.sold_on <= DATE '{AS_OF}')"""
ONCE = f"(SELECT DISTINCT rid, amount, customer_id, sold_on, boss FROM {ABOVE})"        # Fay's sale is under two people called Bob: once


@pytest.mark.parametrize("role", ["managers", "paired", "measured"])
def test_a_manager_with_everyone_under_them(con, org, role):
    """Every kind of aggregate, each over the distinct sales of the node and everyone under it; the total counts a sale once."""
    r = org.run({"measures": ["revenue", "lines", "buyers", "middle", "mean", "biggest"], "by": [f"{role}__name"], "totals": True, "as_of": AS_OF})
    aggs = "sum(amount), count(*), count(DISTINCT customer_id), median(amount), avg(amount), max(amount)"
    same(r.rows, con.execute(f"SELECT boss, {aggs}, false FROM {ONCE} GROUP BY 1 UNION ALL "
                             f"SELECT NULL, {aggs}, true FROM sales WHERE sold_on <= DATE '{AS_OF}'").fetchall())
    assert {x[0]: x[1] for x in r.rows if x[0]}["Ann"] == 226       # 100 + 50 + 30 + 7 + 11 + 3 + 2 + 23, by hand
    assert [n.code for n in r.notes] == ["MANY_VALUES", *(["HIERARCHY_BROKEN"] if role == "managers" else []), "ORPHANS_IN_DATA"]      # Ivy's manager is in no row
    assert "holds a node with everyone under it" in str(r.notes[0])


@pytest.mark.parametrize("role", ["managers", "paired", "measured"])
def test_level_distance_and_leaves(con, org, role):
    """The level of a node, the steps to it and whether it is a leaf, as keys of a breakdown."""
    r = org.run({"measures": ["revenue", "lines"], "by": [f"{role}__name", f"{role}__depth", f"{role}__is_leaf"], "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT boss, depth, leaf, sum(amount), count(*) FROM {ABOVE} GROUP BY 1, 2, 3").fetchall())
    r = org.run({"measures": ["lines"], "by": [f"{role}__distance"], "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT distance, count(DISTINCT rid) FROM {ABOVE} GROUP BY 1").fetchall())


def test_own_value_beside_the_value_with_all_under(con, org):
    """A budget written on inner nodes and sales on leaves: a node's own number and the number with all under it are two
    measures, and the names say which; a formula takes both of its measures the same way."""
    r = org.run({"measures": ["revenue", "revenue@own", "budget", "budget@own", "used", "used@own"], "by": ["managers__name", "managers__depth"], "as_of": AS_OF})
    want = con.execute(f"""
        WITH s AS (SELECT boss, depth, sum(amount) AS a, CASE WHEN count(*) FILTER (WHERE distance = 0) > 0 THEN sum(amount) FILTER (WHERE distance = 0) ELSE 0 END AS own,
                          1 AS sold FROM {ABOVE} GROUP BY 1, 2),
             b AS (SELECT e.name AS boss, p.depth, sum(b.amount) AS a, sum(b.amount) FILTER (WHERE p.distance = 0) AS own
                   FROM budgets b JOIN pairs p ON p.node = b.employee_id JOIN employees e ON e.employee_id = p.ancestor GROUP BY 1, 2)
        SELECT boss, depth, CASE WHEN sold = 1 THEN s.a ELSE 0 END, CASE WHEN sold = 1 THEN s.own ELSE 0 END, coalesce(b.a, 0), coalesce(b.own, 0), s.a / b.a,
               coalesce(s.own, 0) / b.own
        FROM s FULL JOIN b USING (boss, depth)""").fetchall()
    same(r.rows, want)
    ann = {x[0]: x for x in r.rows}["Ann"]
    assert ann[2:6] == (226, 5, 650, 50)


def test_direct_reports_and_one_level(con, org):
    """The people right under a node, and the nodes of one level: each row of the data is in one row of the answer, so the
    total is what the rows add up to; a buyer who bought under two bosses is in both rows, which is said of the buyers alone."""
    r = org.run({"measures": ["revenue@direct", "buyers@direct"], "by": ["managers__name"], "totals": True, "as_of": AS_OF})
    under = f"(SELECT * FROM {ABOVE} WHERE distance = 1)"
    want = con.execute(f"SELECT boss, sum(amount), count(DISTINCT customer_id), false FROM {under} GROUP BY 1 UNION ALL "
                       f"SELECT NULL, sum(amount), count(DISTINCT customer_id), true FROM {under}").fetchall()
    same(r.rows, want)
    assert [n.code for n in r.notes] == ["HIERARCHY_BROKEN", "ORPHANS_IN_DATA", "ROWS_ABOVE_TOTAL"]
    assert "buyers@direct" in str(r.notes[-1]) and "revenue@direct" not in str(r.notes[-1])
    level = {"measures": ["revenue"], "by": ["managers__name"], "filters": {"managers__depth": [2]}, "totals": True, "as_of": AS_OF}
    r = org.run(level)
    second = f"(SELECT * FROM {ABOVE} WHERE depth = 2)"
    same(r.rows, con.execute(f"SELECT boss, sum(amount), false FROM {second} GROUP BY 1 UNION ALL SELECT NULL, sum(amount), true FROM {second}").fetchall())
    assert "MANY_VALUES" not in [n.code for n in r.notes]
    r = org.run({**level, "filters": {"managers__depth": [2, 3]}})         # two levels: a sale of a third-level seller is under both
    assert "MANY_VALUES" in [n.code for n in r.notes]


def test_everyone_below_one_person(con, org):
    """A filter on an ancestor keeps the sales under it, once each; `above`, a second hierarchy joined by the first, keeps
    the nodes under it: Bob's people, without the people above Bob."""
    r = org.run({"measures": ["revenue", "lines"], "filters": {"managers__name": ["Bob", "Dan"]}, "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT sum(amount), count(*) FROM sales WHERE sold_on <= DATE '{AS_OF}' AND employee_id IN "
                             "(SELECT node FROM pairs WHERE ancestor IN (2, 4, 6))").fetchall())
    r = org.run({"measures": ["revenue"], "by": ["managers__name"], "filters": {"above__name": ["Dan"]}, "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT boss, sum(amount) FROM {ABOVE} WHERE ancestor IN (SELECT node FROM pairs WHERE ancestor = 4) GROUP BY 1").fetchall())
    assert {x[0] for x in r.rows} == {"Dan", "Eve"}


def test_the_name_goes_through_every_place_of_a_request(con, org):
    """`by`, a filter's other forms, `or`, a measure's own condition, a modifier's `where`, having, subtotals, @share,
    @total and @by, a derived measure; a table joined by the ancestor; a dimension the user writes over the levels."""
    r = org.run({"measures": ["revenue"], "by": ["managers__name"], "filters": {"or": [{"managers__depth": [1]}, {"managers__name": ["Dan"]}]}, "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT boss, sum(amount) FROM (SELECT DISTINCT rid, amount, boss FROM {ABOVE} WHERE depth = 1 OR boss = 'Dan') GROUP BY 1").fetchall())
    r = org.run({"measures": ["under_bob"], "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT sum(s.amount) FROM {ABOVE} s JOIN employees e USING (employee_id) WHERE depth = 2 AND e.name <> 'Bob'").fetchall())
    r = org.run({"measures": ["revenue@not_own"], "by": ["managers__name"], "having": {"revenue@not_own": {"gt": 100}}, "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT boss, sum(amount) FROM (SELECT DISTINCT rid, amount, boss FROM {ABOVE} WHERE distance > 0) GROUP BY 1 HAVING sum(amount) > 100").fetchall())
    r = org.run({"measures": ["revenue", "revenue@total(managers__name)", "revenue@share(own)"], "by": ["managers__name"], "as_of": AS_OF})
    whole = con.execute(f"SELECT sum(amount) FROM sales WHERE sold_on <= DATE '{AS_OF}'").fetchone()[0]
    own = dict(con.execute(f"SELECT boss, sum(amount) FROM {ABOVE} WHERE distance = 0 GROUP BY 1").fetchall())
    same(r.rows, [(b, a, whole, own.get(b, 0) / a if a is not None else None) for b, a in con.execute(f"SELECT boss, sum(amount) FROM {ONCE} GROUP BY 1").fetchall()])
    r = org.run({"measures": ["revenue"], "by": ["office", "managers__name"], "subtotals": True, "totals": True, "as_of": AS_OF})
    rows = f"(SELECT DISTINCT a.rid, a.amount, o.office, a.boss FROM {ABOVE} a LEFT JOIN offices o USING (office_id))"
    want = con.execute(f"""SELECT office, boss, sum(amount), false, false FROM {rows} GROUP BY 1, 2
        UNION ALL SELECT office, NULL, sum(amount), false, true FROM (SELECT DISTINCT rid, amount, office FROM {rows}) GROUP BY 1
        UNION ALL SELECT NULL, NULL, {whole}, true, true""").fetchall()
    same([x[:3] for x in r.rows], [x[:3] for x in want])
    r = org.run({"measures": ["revenue"], "by": ["tier"], "as_of": AS_OF})
    same(r.rows, con.execute(f"SELECT CASE WHEN depth = 1 THEN 'top' WHEN depth > 1 THEN 'below' END AS t, sum(amount) FROM "
                             f"(SELECT DISTINCT rid, amount, CASE WHEN depth > 1 THEN 2 ELSE depth END AS depth FROM {ABOVE}) GROUP BY 1").fetchall())


def test_periods_life_windows_and_states(con, org):
    """A period that ends inside a month, by month; a life window of the buyer; a state on the day read."""
    q = {"measures": ["revenue"], "by": ["month", "managers__name"], "period": ["2026-01-06", "2026-03-10"], "as_of": AS_OF, "fill": False}
    same([(str(m)[:10], n, v) for m, n, v in org.run(q).rows],
         con.execute(f"SELECT CAST(date_trunc('month', sold_on) AS DATE)::VARCHAR, boss, sum(amount) FROM {ONCE} "
                     "WHERE sold_on BETWEEN DATE '2026-01-06' AND DATE '2026-03-10' GROUP BY 1, 2").fetchall())
    r = org.run({"measures": ["revenue@D7"], "by": ["managers__name"], "as_of": AS_OF})
    same([x for x in r.rows if x[1]], con.execute(f"SELECT boss, sum(amount) FROM {ONCE} o JOIN customers c USING (customer_id) WHERE sold_on BETWEEN c.signup_date "
                                 f"AND c.signup_date + 6 AND c.signup_date + 6 <= DATE '{AS_OF}' GROUP BY 1 HAVING sum(amount) > 0").fetchall())
    r = org.run({"measures": ["running_contracts"], "by": ["managers__name"], "period": ["2026-02-01", "2026-03-18"], "as_of": AS_OF})
    same([x for x in r.rows if x[1]], con.execute(f"""SELECT e.name, count(DISTINCT c.customer_id) FROM contracts c JOIN pairs p ON p.node = c.employee_id JOIN employees e ON e.employee_id = p.ancestor
        WHERE c.starts <= DATE '{AS_OF}' AND (c.ends IS NULL OR c.ends > DATE '{AS_OF}') GROUP BY 1""").fetchall())


def test_a_tree_behind_a_bridge_and_on_the_entity(con, org):
    """A product in several categories, each in a tree: a sale is under clothes once, whichever of its categories lead there.
    The region of the buyer, with every place in it, for any fact of the entity."""
    r = org.run({"measures": ["revenue"], "by": ["category"], "totals": True, "as_of": AS_OF})
    under = "(VALUES (1, 'clothes'), (2, 'clothes'), (2, 'shoes'), (3, 'clothes'), (3, 'shoes'), (3, 'boots'), (4, 'books')) t(category_id, name)"
    want = con.execute(f"""SELECT name, sum(amount), false FROM (SELECT DISTINCT s.rowid, s.amount, t.name FROM sales s LEFT JOIN product_categories USING (product_id)
        LEFT JOIN {under} USING (category_id) WHERE sold_on <= DATE '{AS_OF}') GROUP BY 1
        UNION ALL SELECT NULL, sum(amount), true FROM sales WHERE sold_on <= DATE '{AS_OF}'""").fetchall()
    same(r.rows, want)
    r = org.run({"measures": ["revenue", "running_contracts"], "by": ["region"], "period": ["2026-01-01", AS_OF], "as_of": AS_OF})
    within = "(VALUES (1, 'Europe'), (2, 'Europe'), (2, 'Norway'), (3, 'Europe'), (3, 'Norway'), (3, 'Bergen'), (4, 'Europe'), (4, 'Italy')) t(place_id, region)"
    want = con.execute(f"""WITH who AS (SELECT customer_id, region FROM customers LEFT JOIN {within} USING (place_id)),
            s AS (SELECT region, sum(amount) AS a FROM sales LEFT JOIN who USING (customer_id) WHERE sold_on <= DATE '{AS_OF}' GROUP BY 1),
            c AS (SELECT region, count(*) AS n FROM contracts JOIN who USING (customer_id) WHERE starts <= DATE '{AS_OF}' AND (ends IS NULL OR ends > DATE '{AS_OF}') GROUP BY 1)
        SELECT region, a, coalesce(n, 0) FROM s LEFT JOIN c USING (region)""").fetchall()
    same(r.rows, want)


def broken(raw, con, rows, spec=None, chain=None):
    """An engine over other employees (a copy of the tables), its sales as they are."""
    c = con.cursor()
    name = f"broken_{abs(hash((str(rows), str(spec), str(chain))))}"
    c.execute(f"CREATE OR REPLACE TABLE {name}_e(employee_id INTEGER, manager_id INTEGER, name VARCHAR)")
    c.executemany(f"INSERT INTO {name}_e VALUES (?, ?, ?)", rows)
    c.execute(f"CREATE OR REPLACE TABLE {name}_c(person INTEGER, boss INTEGER, steps INTEGER)")
    if chain:
        c.executemany(f"INSERT INTO {name}_c VALUES (?, ?, ?)", chain)
    m = {"tables": {"employees": {"key": "employee_id"}, "managers": {"table": "employees", "key": "employee_id", "hierarchy": spec or {"parent": "manager_id"}}},
         "facts": {"sales": {"date": "sold_on", "joins": {"managers": "employee_id"}}}, "dimensions": {"name": {"table": "employees"}},
         "measures": {"revenue": {"fact": "sales", "agg": "sum", "expr": "amount"}}}
    return Engine(build(m), {"employees": f"{name}_e", "chain": f"{name}_c"}, con=con)


Q = {"measures": ["revenue"], "by": ["managers__name", "managers__depth"], "as_of": AS_OF}


def faults(e):
    return {f: n for _, f, n in e.profile.hierarchies if n}


def test_a_circle_ends_and_is_said(con, raw):
    """1 -> 4 -> 2 -> 1 and 5 under 4: the statement ends, each counts once under every node it meets, the level is empty;
    the answer says so, and `check` calls it a problem. A tree beside it keeps its numbers and levels."""
    e = broken(raw, con, [(1, 4, "Ann"), (2, 1, "Bob"), (4, 2, "Dan"), (5, 4, "Eve"), (7, None, "Gus"), (8, 7, "Hal")])
    assert faults(e) == {"circle": 4}
    r = e.run(Q)
    met = {1: "Ann Bob Dan", 2: "Ann Bob Dan", 4: "Ann Bob Dan", 5: "Ann Bob Dan Eve"}
    want: dict = {}
    for seller, _, amount, day, _ in SALES:
        if day <= AS_OF:
            for boss, depth in [(b, None) for b in met.get(seller, "").split()] or {7: [("Gus", 1)], 8: [("Gus", 1), ("Hal", 2)]}.get(seller, [(None, None)]):
                want[boss, depth] = want.get((boss, depth), 0) + (amount or 0)
    same(r.rows, [(*k, v) for k, v in want.items()])
    note = next(n for n in r.notes if n.code == "HIERARCHY_BROKEN")
    assert "4 employee_id are in a circle or under one" in str(note)
    assert any("in a circle" in p for p in e.check().problems)
    itself = broken(raw, con, [(1, 1, "Ann"), (2, 1, "Bob")])           # a root written as its own parent is a root (DAX's PATH takes a blank one)
    assert faults(itself) == {} and {x[0]: x[1] for x in itself.run(Q).rows}["Ann"] == 1


def test_levels_two_parents_and_missing_ones_are_said(con, raw):
    chain = [(i, i - 1 or None, f"n{i}") for i in range(1, 7)]
    e = broken(raw, con, chain, {"parent": "manager_id", "max_levels": 4})
    assert faults(e) == {"deep": 2}
    assert {x[1] for x in e.run({**Q, "by": ["managers__distance", "managers__depth"]}).rows if x[0] == 0} == {1, 2, 3, 4, None}
    assert "raise `max_levels`" in " ".join(e.run(Q).notes)
    assert faults(broken(raw, con, chain, {"parent": "manager_id", "max_levels": 6})) == {}
    two = broken(raw, con, [(1, None, "Ann"), (2, None, "Bob"), (5, 1, "Eve"), (5, 2, "Eve")])
    assert faults(two) == {"several": 1}
    got = {x[0]: x[1] for x in two.run({**Q, "by": ["managers__name"]}).rows}
    assert (got["Ann"], got["Bob"], got["Eve"]) == (178, 180, 173)      # Eve's 173 under both, once; and once by her own name
    gone = broken(raw, con, [(1, None, "Ann"), (2, 50, "Bob")])
    assert faults(gone) == {"missing": 1}
    assert not gone.check().problems and any("no row of employees has" in n for n in gone.check().notes)


def climbed(rows, levels):
    """(node, ancestor, distance, level, leaf) of {(node, parent)}, a set of nodes at a time: the least distance; a level
    only where some way up ends (a parent that is no node, or itself) within `max_levels`."""
    up: dict = {}
    for k, p in rows:
        up.setdefault(k, set()).add(p)
    far, rooted = {}, {}
    for n in up:
        now, d = {n}, 0
        while now and d < levels:
            for a in now:
                far.setdefault((n, a), d)
                rooted[n] = rooted.get(n, False) or any(p == a or p not in up for p in up[a])
            now, d = {p for a in now for p in up[a] if p in up and p != a} - {a for m, a in far if m == n}, d + 1
    own = {n: 1 + max(d for (m, _), d in far.items() if m == n) if rooted[n] else None for n in up}
    held = {a for (_, a), d in far.items() if d}
    return sorted(((n, a, d, own[a], int(a not in held)) for (n, a), d in far.items()), key=str)


@pytest.mark.parametrize("paths", [False, True])
def test_the_walk_stays_small_on_any_graph(con, paths):
    """Two parents above one circle: a walk that keeps every way doubles at each turn (2^50 rows in 100 steps). Then random
    graphs with circles, second parents, missing ones and roots that are their own parent, against plain Python."""
    c, h = con.cursor(), Hierarchy(table="graph", key="k", parent="p")
    c.execute("CREATE OR REPLACE TEMP TABLE graph(k INTEGER, p INTEGER)")

    def walked(rows):
        c.execute("DELETE FROM graph")
        c.executemany("INSERT INTO graph VALUES (?, ?)", rows)
        return sorted(c.execute(t.duckdb_text(hierarchy._levelled(hierarchy._walked(h, lambda x: x, paths)))).fetchall(), key=str)
    rows = [(1, 2), (1, 3), (2, 1), (3, 1), (4, 1)]
    assert walked(rows) == climbed(rows, 100)
    for seed in range(60):
        r = random.Random(seed)
        n = r.randint(1, 9)
        rows = [(k, r.choice([None, 99, *range(n)])) for k in range(n) for _ in range(r.choice([1, 1, 1, 2]))]
        assert walked(rows) == climbed(rows, 100), rows


def test_a_closure_table_is_checked(con, raw):
    """A pair missing, a node not its own ancestor, two parents, an end that is no node, a circle: each is counted."""
    people = [(1, None, "Ann"), (2, None, "Bob"), (4, None, "Dan"), (5, None, "Eve")]
    whole = [(1, 1, 0), (2, 2, 0), (2, 1, 1), (4, 4, 0), (4, 2, 1), (4, 1, 2)]
    spec = {"closure": "chain", "node": "person", "ancestor": "boss"}
    for steps in ({}, {"distance": "steps"}):
        assert faults(broken(raw, con, people, {**spec, **steps}, whole)) == {}
        assert faults(broken(raw, con, people, {**spec, **steps}, [*whole, (4, 1, 2)])) == {}                    # a pair written twice counts once
        assert faults(broken(raw, con, people, {**spec, **steps}, [p for p in whole if p[:2] != (2, 2)])) == {"alone": 1}
        assert faults(broken(raw, con, people, {**spec, **steps}, [p for p in whole if p[:2] != (4, 1)])) == {"several": 1}
        assert faults(broken(raw, con, people, {**spec, **steps}, [*whole, (5, 5, 0), (4, 5, 1)])) == {"several": 1}
        assert faults(broken(raw, con, people, {**spec, **steps}, [*whole, (9, 9, 0), (None, 1, 0), (1, None, 0)])) == {"missing": 1}
    assert faults(broken(raw, con, people, spec, [*whole, (1, 2, 1)]))["circle"] == 2
    e = broken(raw, con, people, spec, [p for p in whole if p[:2] != (2, 2)])
    r = e.run({**Q, "by": ["managers__name"]})
    assert {x[0]: x[1] for x in r.rows}["Bob"] == 30 and "not paired with itself" in " ".join(r.notes)      # Dan's; Bob's own 7 under Ann only


def test_an_unread_profile_is_said(con, raw, org, tmp_path):
    e = Engine(build(raw), con=con, check_keys=False)
    assert [n.code for n in e.run(Q).notes] == ["MANY_VALUES", "KEYS_NOT_CHECKED", "HIERARCHY_NOT_CHECKED"]
    assert "HIERARCHY_NOT_CHECKED" in [n.code for n in Engine(build(raw), con=con, profile_seconds=0).run(Q).notes]
    save_profile(org.profile, tmp_path / "p.json")
    assert load_profile(tmp_path / "p.json").hierarchies == org.profile.hierarchies != ()
    given = Engine(build(raw), con=con, profile=load_profile(tmp_path / "p.json"))
    assert "HIERARCHY_NOT_CHECKED" not in [n.code for n in given.run(Q).notes]
    elsewhere = Engine(build(raw), {"employees": "(SELECT * FROM employees)"}, con=con, profile=org.profile)     # another relation: not what was checked
    assert "HIERARCHY_NOT_CHECKED" in [n.code for n in elsewhere.run(Q).notes]
    assert "managers: missing 1" in data_profile.describe(org.profile)


def test_every_dialect_writes_it(raw):
    """Compiled on the seven databases: recursion where the database recurses, an array on Trino; one statement."""
    model = build(raw)
    q = {"measures": ["revenue", "revenue@own", "buyers"], "by": ["managers__name", "managers__depth"], "filters": {"managers__is_leaf": [0]}, "totals": True, "as_of": AS_OF}
    for d in DIALECTS:
        for role in ("managers", "paired", "measured"):
            sql = Engine(model, dialect=d).sql(json.loads(json.dumps(q).replace("managers", role).replace("revenue@own", "lines")))
            assert ";" not in sql
        sql = Engine(model, dialect=d).sql(q)
        assert ("RECURSIVE" in sql) == (d not in ("mssql", "oracle", "trino")), sql
        assert ("MAXRECURSION 0" in sql) == (d == "mssql") and ("REDUCE(SEQUENCE(1, 99)" in sql) == (d == "trino")


def test_values_and_filters_are_looked_up_in_the_nodes(con, org):
    r = org.run({"measures": ["revenue"], "filters": {"managers__name": ["ann"]}, "as_of": AS_OF})
    assert "the data writes it 'Ann'" in " ".join(r.notes)
    assert [tuple(x) for x in org.values("managers__depth")] == [(1, 3), (2, 3), (3, 3), (4, 1)]
    assert [tuple(x) for x in org.values("managers__is_leaf")] == [(0, 5), (1, 5)]


REFUSED = [
    ({"employees": {"key": "employee_id", "hierarchy": {"parent": "manager_id"}}}, "it is a role of the table that holds the nodes"),
    ({"m": {"table": "employees", "hierarchy": {"parent": "manager_id"}}}, "give `key`"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {}}}, "give `parent`"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"parent": "manager_id", "closure": "chain"}}}, "not both"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"parent": "manager_id", "node": "x"}}}, "names a column of a closure table"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"parent": "employee_id"}}}, "is the key employee_id itself"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"parent": "manager_id", "max_levels": 1}}}, "from 2 to 1000"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"parent": "manager_id", "max_levels": True}}}, "from 2 to 1000"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"closure": "chain", "node": "person"}}}, "closure needs `ancestor`"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"closure": "chain", "node": "person", "ancestor": "person"}}}, "are 2 columns"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"closure": "chain", "node": "person", "ancestor": "boss", "max_levels": 5}}}, "leave it out"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"closure": "employees", "node": "person", "ancestor": "boss"}}}, "the table of the nodes"),
    ({"m": {"table": "employees", "key": "employee_id", "bridge": "x", "hierarchy": {"parent": "manager_id"}}}, "not both"),
    ({"m": {"table": "employees", "key": "employee_id", "hierarchy": {"parent": "manager_id", "root": 1}}}, "unknown key 'root'"),
]


@pytest.mark.parametrize("tables, why", REFUSED)
def test_a_wrong_hierarchy_is_refused_at_load(tables, why):
    with pytest.raises(ModelError, match=".*") as e:
        build({"tables": {"employees": {"key": "employee_id"}, **tables}})
    assert why in str(e.value)


def test_names_of_its_own_are_kept(raw):
    for d in ({"managers__depth": {"table": "employees", "expr": "level"}}, {"depth": {"table": "employees"}}):
        with pytest.raises(ModelError, match="the hierarchy"):
            build({**raw, "dimensions": {**raw["dimensions"], **d}})
    with pytest.raises(QueryError):
        Engine(build(raw)).sql({"measures": ["revenue"], "by": ["employees__depth"], "as_of": AS_OF})
    with pytest.raises(ModelError, match="several values per row"):       # a value of a row, where a row has one: refused as through any bridge
        build({**raw, "funnels": {"f": {"fact": "sales", "within": "7 days", "steps": {"a": "{managers__name} = 'Ann'", "b": "{name} = 'Bob'"}}},
               "dimensions": {**raw["dimensions"], "managers__name": {"table": "managers", "expr": "name"}}})


def test_osi_keeps_it_in_the_extension(raw):
    """Never a table with columns the database has not."""
    out = to_osi(copy.deepcopy(raw))
    names = [d["name"] for d in out.document["datasets"]]
    assert "managers" not in names and "employees" in names and "__node" not in json.dumps(out.document["datasets"])
    assert not [r for r in out.document["relationships"] if r["to"] in raw["tables"] and "hierarchy" in raw["tables"][r["to"]]]
    assert any("table managers: a hierarchy has no form" in n for n in out.notes) and any("dimension category" in n for n in out.notes)


def test_a_map_renames_what_it_reads(con, raw, tmp_path):
    """A model built on this one over tables of other names: the parent, the closure and its columns follow."""
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    model = build({"extends": str(tmp_path / "base.yaml"), "map": {"employees": "people", "employees.manager_id": "boss_id", "employees.employee_id": "person_id",
                                                                   "chain": "lines_up", "chain.boss": "over_id", "chain.steps": "far"}})
    m, p = model.hierarchies["managers"], model.hierarchies["measured"]
    assert (m.table, m.key, m.parent) == ("people", "person_id", "boss_id")
    assert (p.table, p.key, p.closure, p.node, p.ancestor, p.distance) == ("people", "person_id", "lines_up", "person", "over_id", "far")
    c = con.cursor()
    c.execute("CREATE OR REPLACE TABLE people AS SELECT employee_id AS person_id, manager_id AS boss_id, name, amount, office_id FROM employees")
    c.execute("CREATE OR REPLACE TABLE lines_up AS SELECT person, boss AS over_id, steps AS far FROM chain")
    q = {"measures": ["revenue"], "by": ["managers__name", "measured__distance"], "as_of": AS_OF}
    same(Engine(model, con=c).run(q).rows, Engine(build(raw), con=c).run(q).rows)


def test_a_tree_of_a_table_with_a_physical_name(con, raw, org):
    """`source:` on the table of the nodes and on the closure: every role reads the physical tables, never the model's names."""
    con.execute("CREATE SCHEMA IF NOT EXISTS hr")
    for name in ("employees", "chain"):
        con.execute(f"CREATE OR REPLACE TABLE hr.{name}_v2 AS FROM {name}")
    named = copy.deepcopy(raw)
    named["tables"]["employees"]["source"] = "hr.employees_v2"
    named["tables"]["chain"] = {"source": "hr.chain_v2"}
    e = Engine(build(named), con=con)
    for role in ("managers", "paired", "measured"):
        req = {"measures": ["revenue", "lines"], "by": [f"{role}__name", f"{role}__depth"], "as_of": AS_OF, "totals": True}
        sql = e.compile(req).sql
        assert '"hr"."employees_v2"' in sql and not re.search(r"(FROM|JOIN) (employees|chain)\b", sql), sql
        assert ('"hr"."chain_v2"' in sql) == (role != "managers")
        same(e.run(req).rows, org.run(req).rows)
    assert e.check() == org.check()
