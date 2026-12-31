"""The safe join (docs/design/safe-join.md): a key that repeats in a table joined by it multiplies no row. Counted by hand:

    campaigns   1 paid / north    2 organic / north    2 organic / north (loaded twice)    3 paid / south    3 social / south
    agencies    north Ann         south Bob            south Bill
    orders      o1 of 1: 100      o2 of 2: 50          o3 of 3: 30                          o4 of no campaign: 7

Revenue is 187. By channel: paid 100, organic 50, empty 37 (o3, whose campaign is paid in one row and social in the other, and o4). A plain join
says paid 130, organic 100, social 30, empty 7: 267."""
from __future__ import annotations

import copy
import re

import duckdb
import pytest

from maratus import Engine, build
from maratus.model.query_keys import unique_by_query
from maratus.one_row import with_repeats

RAW = {
    "tables": {"campaigns": {"key": "id", "joins": {"agencies": "agency"}}, "agencies": {"key": "code"}, "customers": {},
               "acq": {"table": "campaigns", "key": "id"}, "tags": {"bridge": "campaign"}},
    "entity": {"table": "customers", "key": "id", "anchor": "first_day", "joins": {"acq": "campaign"}},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer", "joins": {"campaigns": "campaign", "tags": "campaign"}},
              "signed": {"table": "customers", "date": "first_day", "entity": "id"}},
    "dimensions": {"channel": {"table": "campaigns"}, "manager": {"table": "agencies"}, "acq_channel": {"table": "acq", "expr": "channel"},
                   "country": {"table": "customers"}, "tag": {"table": "tags"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                 "customers": {"fact": "signed", "agg": "count"}, "arpu": {"expr": "revenue / customers"}},
}
CAMPAIGNS = "(1, 'paid', 'north', true), (2, 'organic', 'north', true), (2, 'organic', 'north', true), (3, 'paid', 'south', true), (3, 'social', 'south', true)"
AGENCIES = "('north', 'Ann'), ('south', 'Bob'), ('south', 'Bill')"
CUSTOMERS = "(1, DATE '2026-03-01', 'DE', 1), (1, DATE '2026-03-01', 'DE', 1), (2, DATE '2026-03-02', 'FR', 3), (2, DATE '2026-03-02', 'IT', 3), (NULL, DATE '2026-03-02', 'DE', 1)"
AS_OF = "2026-03-31"


def shop(campaigns=CAMPAIGNS, agencies=AGENCIES, customers=CUSTOMERS):
    c = duckdb.connect()
    c.execute(f"""CREATE TABLE campaigns AS SELECT * FROM (VALUES {campaigns}) t(id, channel, agency, active);
                  CREATE TABLE agencies AS SELECT * FROM (VALUES {agencies}) t(code, manager);
                  CREATE TABLE customers AS SELECT * FROM (VALUES {customers}) t(id, first_day, country, campaign);
                  CREATE TABLE tags AS SELECT * FROM (VALUES (1, 'x'), (1, 'y'), (2, 'x')) t(campaign, tag);
                  CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2026-03-02', 1, 1, 100.0), (2, DATE '2026-03-03', 1, 2, 50.0),
                      (3, DATE '2026-03-04', 2, 3, 30.0), (4, DATE '2026-03-05', 2, NULL, 7.0)) t(id, day, customer, campaign, amount)""")
    return c


CLEAN = {"campaigns": "(1, 'paid', 'north', true), (2, 'organic', 'north', true), (3, 'paid', 'south', true)", "agencies": "('north', 'Ann'), ('south', 'Bob')",
         "customers": "(1, DATE '2026-03-01', 'DE', 1), (2, DATE '2026-03-02', 'FR', 3)"}


@pytest.fixture(scope="module")
def broken():
    c = shop()
    yield c
    c.close()


def _ask(con, by, measures=("revenue", "orders"), **more):
    r = Engine(build(RAW), con=con).run({"measures": list(measures), "by": by, "as_of": AS_OF, **more})
    return {row[0] if len(by) == 1 else row[:len(by)]: row[len(by):] for row in r.rows}, [n.code for n in r.notes if n.code.startswith("KEY") and n.code != "KEY_ROWS_DIFFER"]


def test_a_repeated_key_multiplies_no_row(broken):
    plain = dict(broken.execute("SELECT channel, sum(amount) FROM orders o LEFT JOIN campaigns k ON k.id = o.campaign GROUP BY 1").fetchall())
    assert plain == {"paid": 130, "organic": 100, "social": 30, None: 7}                                   # the plausible wrong answer
    assert _ask(broken, ["channel"], totals=False) == ({"paid": (100, 1), "organic": (50, 1), None: (37, 2)}, ["KEY_READ_ONCE"])
    # a filter that leaves out social keeps the orders whose channel is not known, as it keeps any empty value; one on paid does not have them
    assert _ask(broken, [], ["revenue"], filters={"channel": {"not": ["social"]}})[0] == {(): (187,)}
    assert _ask(broken, ["channel"], ["revenue"], filters={"channel": ["paid"]})[0] == {"paid": (100,)}


def test_two_tables_away_a_role_and_the_entity(broken):
    """Campaign 3 is of the south in both its rows, so its agency is known; the south has two managers, so its manager is not. Customer 1 was brought by
    campaign 1 (paid), customer 2 by campaign 3 (paid or social); his country is FR or IT."""
    assert _ask(broken, ["manager"], ["revenue"]) == ({"Ann": (150,), None: (37,)}, ["KEY_READ_ONCE", "KEY_READ_ONCE"])
    assert _ask(broken, ["acq_channel"], ["revenue"])[0] == {"paid": (150,), None: (37,)}
    assert _ask(broken, ["country"], ["revenue"])[0] == {"DE": (150,), None: (37,)}


def test_an_entity_is_one_in_every_reading(broken):
    """The entity's table as a fact: customers 1 and 2, and a row without a key, which repeats nothing: 3, not 5."""
    assert _ask(broken, [], ["customers"]) == ({(): (3,)}, ["KEY_READ_ONCE"])
    got, _ = _ask(broken, ["cohort_day"], ["revenue@D7"])
    assert sorted((str(k), *v) for k, v in got.items()) == [("2026-03-01", 150), ("2026-03-02", 37)]


def test_a_bridge_stays_many_to_many(broken):
    """Campaign 1 has two tags by design: its order is in both groups, once in the total."""
    got, codes = _ask(broken, ["tag"], ["revenue"], totals=True)
    assert codes == [] and {k: v[0] for k, v in got.items() if k is not None} == {"x": 150, "y": 100}


def test_the_rows_behind_a_cell_and_a_feature_table(broken):
    e = Engine(build(RAW), con=broken)
    rows = e.rows({"measures": ["revenue"], "by": ["channel"], "as_of": AS_OF}, {"channel": "organic"})
    assert [r[-1] for r in rows.rows] == [50] and "KEY_READ_ONCE" in [n.code for n in rows.notes]
    for f in (e.features({"measures": ["revenue"]}, dates=[AS_OF]), e.features({"measures": ["revenue"]}, spine=[[1, "2026-04-01"], [2, "2026-04-01"]])):
        assert sorted((r[f.columns.index("id")], r[-1]) for r in f.rows) == [(1, 150), (2, 37)], f.rows


def test_the_rows_of_another_fact_are_its_own():
    """A key declared on a fact's table (orders) that is no key of it: its lines are each counted, and said to be; read by its key from another fact, one row."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["orders"] = {"key": "id"}
    raw["facts"]["refunds"] = {"table": "refunds", "date": "day", "joins": {"orders": "order_id"}}
    raw["dimensions"]["order_campaign"] = {"table": "orders", "expr": "campaign"}
    raw["measures"]["refunded"] = {"fact": "refunds", "agg": "sum", "expr": "amount"}
    c = shop(**CLEAN)
    c.execute("INSERT INTO orders VALUES (1, DATE '2026-03-02', 1, 1, 11.0); CREATE TABLE refunds AS SELECT 1 AS order_id, DATE '2026-03-06' AS day, 10.0 AS amount")
    e = Engine(build(raw), con=c)
    r = e.run({"measures": ["revenue"], "as_of": AS_OF})
    assert r.rows == ((198,),) and [n.code for n in r.notes] == ["KEY_REPEATED"] and "of orders themselves" in str(r.notes[0])
    r = e.run({"measures": ["refunded"], "by": ["order_campaign"], "as_of": AS_OF})
    assert r.rows == ((1, 10),) and [n.code for n in r.notes if n.code.startswith("KEY")] == ["KEY_READ_ONCE"]


def test_over_clean_data_the_statement_is_the_plain_one():
    """A key the profile found unique, or nobody checked, is joined as it stands: the statement does not change by a letter."""
    c = shop(**CLEAN)
    checked, unchecked = Engine(build(RAW), con=c), Engine(build(RAW), con=c, check_keys=False)
    for q in ({"measures": ["revenue"], "by": ["channel", "manager"]}, {"measures": ["arpu", "revenue@D7"], "by": ["country", "acq_channel"], "totals": True}):
        a, b = (e.compile({**q, "as_of": AS_OF}) for e in (checked, unchecked))
        assert a.sql == b.sql and "GROUP BY __r." not in a.sql
    assert checked.model.repeats == {} and _ask(c, ["channel"], ["revenue"]) == ({"paid": (130,), "organic": (50,), None: (7,)}, [])


@pytest.mark.parametrize("dialect", ["postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_every_database_can_be_asked(dialect):
    """A column of true and false is compared as 0 and 1, which PostgreSQL and SQL Server take a maximum of; a table with a column of a type the
    catalog did not say, or that has no maximum, is joined as it stands."""
    raw = copy.deepcopy(RAW)
    raw["dimensions"]["active"] = {"table": "campaigns", "expr": "CASE WHEN active THEN 'yes' ELSE 'no' END"}
    types = [("campaigns", c, x) for c, x in (("id", "integer"), ("channel", "varchar(20)"), ("agency", "varchar(20)"), ("active", "boolean"))]
    m = with_repeats(build(raw), {"campaigns": 1}, types, dialect)
    sql = Engine(m, dialect=dialect).compile({"measures": ["revenue"], "by": ["active", "channel"], "as_of": AS_OF}).sql
    assert m.repeats["campaigns"].booleans == {"active"} and "group by" in sql.lower() and re.search(r"count(_big)?\(__r\.", sql.lower().replace('"', "").replace("[", "").replace("]", ""))
    for odd in (types[:-1], [*types[:-1], ("campaigns", "active", "json")]):
        assert with_repeats(build(raw), {"campaigns": 1}, odd, dialect).repeats == {}


def _lost(con, raw=RAW, **asked):
    r = Engine(build(raw), con=con).run({"as_of": AS_OF, **asked})
    said = [str(n) for n in r.notes if n.code == "KEY_ROWS_DIFFER"]
    assert not said or r.notes[0].code == "KEY_ROWS_DIFFER"                      # before all others
    return r.rows, said


def test_a_condition_that_leaves_out_the_rows_of_a_key_says_so(broken):
    """Order o3 (30) is of campaign 3, paid in one row and social in the other: a filter on either has 0 of it, though it is one of the two."""
    rows, said = _lost(broken, measures=["revenue"], filters={"channel": ["social"]})
    assert rows == ((0,),) and len(said) == 1
    assert said[0].startswith("channel reads campaigns.channel, which has more than one value for 1 key (id) of campaigns") and "a condition on channel leaves out the rows of that key" in said[0]
    raw = copy.deepcopy(RAW)
    raw["measures"]["social"] = {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{channel} = 'social'"}
    assert _lost(broken, raw, measures=["social"]) == (((0,),), said)              # a measure's own condition


def test_a_breakdown_with_the_rows_of_a_key_in_the_empty_group_says_so(broken):
    rows, said = _lost(broken, measures=["revenue"], by=["channel"])
    assert (None, 37) in rows and len(said) == 1 and "are in the empty group of channel, in none of its own" in said[0] and "condition" not in said[0]
    # two tables away: campaign 3 is of the south in both its rows, the south has two managers
    said = _lost(broken, measures=["revenue"], by=["manager"])[1]
    assert len(said) == 1 and said[0].startswith("manager reads agencies.manager, which has more than one value for 1 key (code) of agencies")
    # on the way: campaign 3 of the south in one row and of the north in the other has no agency, so no manager
    c = shop(**{**CLEAN, "campaigns": "(1, 'paid', 'north', true), (2, 'organic', 'north', true), (3, 'paid', 'south', true), (3, 'paid', 'north', true)"})
    rows, said = _lost(c, measures=["revenue"], by=["manager"])
    assert dict(rows) == {"Ann": 150, None: 37} and len(said) == 1 and said[0].startswith("manager reads campaigns.agency, which has more than one value for 1 key (id) of campaigns")
    # both, and the entity's own: customer 2 is of FR or of IT
    said = _lost(broken, measures=["revenue"], by=["country"], filters={"country": ["DE", "FR"]})[1]
    assert len(said) == 1 and "empty group of country" in said[0] and "a condition on country" in said[0]


def test_the_note_counts_the_rows_an_answer_is_short_of(broken):
    """The rows joined to such a key, not the keys alone. Campaign 3 has order 3; the south, two tables away, the same one, once, though campaign 3 is written twice;
    customer 2, of FR or of IT, has orders 3 and 4."""
    assert "leaves out the rows of that key (1 of orders over all the history, by the data profile; but for one that keeps" in _lost(broken, measures=["revenue"], filters={"channel": ["social"]})[1][0]
    assert "the rows of that key (1 of orders over" in _lost(broken, measures=["revenue"], by=["manager"])[1][0]
    assert "the rows of that key (2 of orders over" in _lost(broken, measures=["revenue"], by=["country"])[1][0]
    # campaign 9, paid and social, brought nobody: nothing is lost, and nothing said of it but that the key repeats
    c = shop(**{**CLEAN, "campaigns": CLEAN["campaigns"] + ", (9, 'paid', 'north', true), (9, 'social', 'north', true)"})
    assert _lost(c, measures=["revenue"], filters={"channel": ["paid"]}) == (((130,),), [])
    # nobody had the time to count: the keys alone, as after a load
    late = Engine(build(RAW), con=c, profile_seconds=1e-9)
    said = [str(n) for n in late.run({"measures": ["revenue"], "filters": {"channel": ["paid"]}, "as_of": AS_OF}).notes if n.code == "KEY_ROWS_DIFFER"]
    assert late.profile.differing_rows == () and len(said) == 1 and "leaves out the rows of that key (but for" in said[0]


def test_the_orphans_beyond_a_repeated_key_are_counted_once():
    """Campaign 1, written twice, is of the agency east, which is no agency: order 1 is one row without an agency, not two."""
    c = shop(**{**CLEAN, "campaigns": "(1, 'paid', 'east', true), (1, 'paid', 'east', true), (2, 'organic', 'north', true), (3, 'paid', 'south', true)"})
    e = Engine(build(RAW), con=c)
    r = e.run({"measures": ["revenue"], "by": ["manager"], "as_of": AS_OF, "totals": True})
    said = [str(n) for n in r.notes if n.code == "ORPHANS_IN_DATA"]
    assert e.profile.orphaned("orders", "agencies", "agency") == 1 and len(said) == 1 and said[0].startswith("orders: 1 row of all its history") and r.rows[-1][1] == 187


def test_where_the_rows_of_a_key_agree_nothing_is_lost_and_nothing_said(broken):
    """The agency of a campaign is the same in both its rows, and a customer brought by campaign 1: read, and no such note; nor where the column is not read."""
    raw = copy.deepcopy(RAW)
    raw["dimensions"]["agency"] = {"table": "campaigns"}
    rows, said = _lost(broken, raw, measures=["revenue"], by=["agency"], filters={"agency": ["north", "south"]})
    assert dict(rows) == {"north": 150, "south": 30} and said == []
    assert _lost(broken, measures=["revenue"], by=["month"])[1] == [] == _lost(broken, measures=["revenue@D7"], by=["cohort_day"])[1]           # each customer has one first day
    alike = Engine(build(RAW), con=shop(campaigns="(1, 'paid', 'north', true), (1, 'paid', 'north', false)")).run({"measures": ["revenue"], "by": ["channel"], "as_of": AS_OF})
    assert "the rows of a key are the same in every column the model reads" in str(next(n for n in alike.notes if n.code == "KEY_READ_ONCE"))


def test_a_customer_with_two_first_days_is_in_no_cohort():
    c = shop(**{**CLEAN, "customers": "(1, DATE '2026-03-01', 'DE', 1), (2, DATE '2026-03-02', 'FR', 3), (2, DATE '2026-02-02', 'FR', 3)"})
    rows, said = _lost(c, measures=["revenue@D7"], by=["cohort_month"])
    assert [r[1] for r in rows if r[0] is not None] == [150] and len(said) == 1 and said[0].startswith("customers.first_day has more than one value for 1 key (id)") and "in no cohort" in said[0]
    e = Engine(build(RAW), con=c)
    for r in (e.features({"measures": ["revenue@D7"]}, dates=[AS_OF]), e.series({"measures": ["revenue@D7"], "by": ["month"], "as_of": AS_OF})):
        assert "KEY_ROWS_DIFFER" in [n.code for n in r.notes]


@pytest.mark.parametrize("clean", [False, True])
def test_no_number_hangs_on_how_long_the_check_was_allowed_to_take(clean, monkeypatch):
    """The budget spent, none at all, a table too large to be counted whatever the budget: the answer is the one after a full check. The key a statement joins by is
    counted past the budget, up to so many rows."""
    from maratus import data_profile as dp
    c = shop(**CLEAN) if clean else shop()
    asked = [{"measures": ["revenue", "orders"], "by": ["channel"], "totals": True}, {"measures": ["customers", "revenue@D7"], "by": ["country"]}, {"measures": ["revenue"], "by": ["manager", "acq_channel"]}]

    def answers(**given):
        e = Engine(build(RAW), con=c, **given)
        return [e.run({**q, "as_of": AS_OF}).rows for q in asked], {u.subject for u in e.profile.unchecked if u.kind == "keys"}
    full, none = answers(profile_seconds=60)
    assert none == set() and answers(profile_seconds=1e-9) == (full, set())
    monkeypatch.setitem(dp.SURE_ROWS, "duckdb", 0)
    for seconds in (1e-9, 0):
        got, left = answers(profile_seconds=seconds)
        assert got == full and left == {"campaigns", "acq", "agencies", "customers"}


def test_a_statement_taken_elsewhere_says_what_it_relies_on():
    """Compiled without a connection a statement joins the keys as they stand: `sql` says so in a comment, `compile` in a field, and no note is added to a compiled request."""
    asked = {"measures": ["revenue"], "by": ["manager"], "as_of": AS_OF, "totals": True}
    bare = Engine(build(RAW))
    c = bare.compile(asked)
    assert c.assumes == ("campaigns.id", "agencies.code") and c.notes == () and not c.sql.startswith("/*")
    assert bare.sql(asked) == f"/* relies on unique keys nobody checked: campaigns.id, agencies.code. {bare.sql(asked).split('checked: ', 1)[1].split('. ', 1)[1].split('*/')[0]}*/\n{c.sql}"
    data = shop()
    assert data.execute(bare.sql(asked)).fetchall()[-1][1] > 187                        # what it warns of
    checked = Engine(build(RAW), con=shop(**CLEAN))
    assert checked.sql(asked) == c.sql and checked.compile(asked).assumes == c.assumes      # checked today, relied on wherever it is kept
    assert Engine(build(RAW), con=data).compile(asked).assumes == () == bare.compile({"measures": ["revenue"], "as_of": AS_OF}).assumes
    data.execute("CREATE TABLE owned (code VARCHAR PRIMARY KEY, manager VARCHAR); INSERT INTO owned VALUES ('north', 'Ann')")
    assert Engine(build(RAW), {"agencies": "owned"}, con=data).compile(asked).assumes == ()              # campaigns is read one row per key, the database keeps the other


UNIQUE = ["SELECT id, sum(x) AS s FROM {t} GROUP BY id", "SELECT o.id, sum(r.x) AS s FROM {t} o JOIN {r} r ON r.id = o.id GROUP BY 1", "SELECT id, max(x) AS m FROM {t} GROUP BY ALL",
          "SELECT DISTINCT id FROM {t}", "SELECT DISTINCT ON (id) id, b FROM {t} ORDER BY id, b", "SELECT id FROM {t} UNION SELECT id FROM {r}", "SELECT count(*) AS id FROM {t}",
          "SELECT * EXCLUDE (n) FROM (SELECT *, row_number() OVER (PARTITION BY id ORDER BY d DESC) AS n FROM {t}) WHERE n = 1 AND b > 2",
          "SELECT * FROM {t} QUALIFY row_number() OVER (PARTITION BY id ORDER BY d) = 1", "WITH a AS (SELECT k AS id, count(*) AS n FROM {t} GROUP BY k) SELECT id, n + 1 AS m FROM a"]
UNKNOWN = ["SELECT id, b FROM {t}", "SELECT id, b, sum(x) AS s FROM {t} GROUP BY id, b", "SELECT DISTINCT id, b FROM {t}", "SELECT id FROM {t} GROUP BY ROLLUP (id)",
           "SELECT id, unnest(list(b)) AS b FROM {t} GROUP BY id", "SELECT r.id, sum(o.x) AS s FROM {t} o JOIN {r} r ON r.id = o.a GROUP BY o.id",
           "SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY id, b ORDER BY d) AS n FROM {t}) WHERE n = 1", "SELECT id FROM {t} UNION ALL SELECT id FROM {r}",
           "SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY id ORDER BY d) AS n FROM {t}) WHERE n = 1 OR b = 2", "SELECT id + 1 AS id FROM {t} GROUP BY id",
           "SELECT * FROM (SELECT *, rank() OVER (PARTITION BY id ORDER BY d) AS n FROM {t}) WHERE n = 1", "SELECT x.id FROM (SELECT id FROM {t} GROUP BY id) x, {r} r"]


def test_a_query_that_makes_its_key_unique():
    assert [q for q in UNIQUE if not unique_by_query(q, "id")] == [] and [q for q in UNKNOWN if unique_by_query(q, "id")] == []


def test_a_key_unique_by_its_query_is_not_counted_in_the_data():
    """No profile is needed to trust it; another relation given in the table's place is not the query's, so it is not trusted."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["firsts"] = {"key": "customer", "sql": "SELECT customer, min(day) AS day FROM {orders} GROUP BY customer"}
    raw["facts"]["orders"]["joins"]["firsts"] = "customer"
    raw["dimensions"]["first_buy"] = {"table": "firsts", "expr": "day"}
    c = shop(**CLEAN)
    q = {"measures": ["revenue"], "by": ["first_buy"], "as_of": AS_OF}

    def codes(**given):
        return [n.code for n in Engine(build(raw), con=c, **given).run(q).notes if n.code.startswith("KEY") and n.code != "KEY_ROWS_DIFFER"]
    assert codes(check_keys=False) == [] and codes(profile_seconds=0) == []
    c.execute("CREATE TABLE made AS SELECT customer, day FROM orders")
    assert codes(check_keys=False, tables={"firsts": "made"}) == ["KEYS_NOT_CHECKED"] and codes(tables={"firsts": "made"}) == ["KEY_READ_ONCE"]
