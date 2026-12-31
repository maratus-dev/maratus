"""The data profile read when an engine is made (data_profile.py) and the notes answers take from it (profile_notes.py),
each number against a query written by hand over the raw tables: the shop's data with the differential test's dirt
(orders without a date, without a customer, of a customer the table does not hold, of a campaign it does not hold)."""
from __future__ import annotations

from dataclasses import replace

import duckdb
import pytest
from conftest import DATA, MODEL

from maratus import Engine, build
from maratus import data_profile as dp
from maratus.dialect import DIALECTS
from maratus.model import load
from maratus.profile_checks import early_checks
from maratus.profile_file import load_profile, save_profile


@pytest.fixture(scope="module")
def dirty():
    from test_differential import DIRT
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(DIRT)
    yield c
    c.close()


def _one(con, sql):
    return con.execute(sql).fetchone()[0]


def test_the_profile_holds_what_the_data_says(dirty):
    """Keys, each fact's rows, rows without a date or an entity, rows of an entity the customers do not hold, its last
    day with rows, the values of small dimensions, the tables' sizes: each as a hand-written query counts it."""
    p = Engine.from_file(MODEL, con=dirty).profile
    assert p is not None and not p.unchecked, p.unchecked
    keys = dict(p.keys or ())
    assert keys["agencies"] == _one(dirty, "SELECT count(agency_id) - count(DISTINCT agency_id) FROM agencies") == 1
    assert keys["campaigns"] == 0 and keys["acq_agencies"] == 1
    orders = p.fact("orders")
    assert orders is not None
    assert (orders.rows, orders.undated, orders.unowned, orders.last_day) == dirty.execute(
        "SELECT count(*), count(*) - count(order_date), count(*) - count(customer_id), max(order_date) FROM orders").fetchone()
    assert orders.undated == 2 and orders.unowned == 1
    assert orders.unknown == _one(dirty, "SELECT count(*) FROM orders o WHERE o.customer_id IS NOT NULL "
                                         "AND o.customer_id NOT IN (SELECT customer_id FROM customers)") == 2
    events = p.fact("events")
    assert events is not None and events.unowned == _one(dirty, "SELECT count(*) - count(customer_id) FROM events")
    assert p.known()["country"] == tuple(r[0] for r in dirty.execute("SELECT DISTINCT country FROM customers WHERE country IS NOT NULL ORDER BY 1").fetchall())
    assert p.known()["status"] == ("completed", "refunded")
    assert "customer" not in p.known()       # a dimension of every customer id: more than its limit of values
    assert dict(p.sizes)["orders"] == _one(dirty, "SELECT count(*) FROM orders")
    assert ("orders", "amount", "DECIMAL(18,2)") in p.types or any(t == "orders" and c == "amount" for t, c, _ in p.types)


def test_a_budget_of_0_reads_the_catalog_only(dirty, monkeypatch):
    """profile_seconds=0: no statement over the rows, the catalog still read; the answers say what was not checked."""
    sent: list[str] = []
    rows = Engine._rows
    monkeypatch.setattr(Engine, "_rows", lambda self, sql, c=None, quiet=False: (sent.append(sql), rows(self, sql, c, quiet))[1])
    engine = Engine.from_file(MODEL, con=dirty, profile_seconds=0)
    p = engine.profile
    assert p is not None and p.keys == () and not p.facts and not p.values and p.budget == 0
    assert dict(p.sizes)["orders"] == _one(dirty, "SELECT count(*) FROM orders")
    assert all("duckdb_" in sql or "current_database()" in sql or "current_setting(" in sql or sql.startswith("DESCRIBE ") for sql in sent), sent            # the catalog, and types: no row read
    assert {u.kind for u in p.unchecked} == {"keys", "rows", "entities", "early", "values", "signs", "snapshots", "orphans", "intervals", "overlaps", "days", "dates", "totals", "sums", "order"}
    got = engine.run({"measures": ["revenue"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]})
    codes = [n.code for n in got.notes]
    assert "KEYS_NOT_CHECKED" in codes and "profile_seconds=0" in next(n for n in got.notes if n.code == "KEYS_NOT_CHECKED")
    assert codes[-1] == "PROFILE_NOT_CHECKED" and "ROWS_WITHOUT_DATE" not in codes           # after what is known of the numbers
    assert not [n for n in engine.run({"measures": ["revenue"]}).notes if n.code in ("KEYS_NOT_CHECKED", "PROFILE_NOT_CHECKED")]


def test_the_budget_stops_the_checks(dirty, monkeypatch):
    """Each check costs time: once the budget is spent the rest are not run, and say why; but the keys a statement joins by are counted all the same."""
    clock = iter(range(10_000))
    monkeypatch.setattr(dp.time, "perf_counter", lambda: float(next(clock)) * 0.05)
    p = Engine.from_file(MODEL, con=dirty, profile_seconds=1).profile
    assert p is not None and p.unchecked and p.keys
    assert all("budget of 1 s" in u.why for u in p.unchecked), p.unchecked
    left = {(u.kind, u.subject) for u in p.unchecked}
    assert not left & {*(("keys", t) for t in dict(p.keys)), *(("rows", f.fact) for f in p.facts), *(("values", d) for d in dict(p.values))}
    assert {"customers", "campaigns", "acq_campaigns", "agencies"} <= dict(p.keys).keys()


def test_a_declared_key_stands_for_the_check(dirty, monkeypatch):
    """A PRIMARY KEY that DuckDB enforces says the key is unique: the profile reads no row of that table for it."""
    dirty.execute("CREATE OR REPLACE TABLE pk_campaigns (campaign_id INTEGER PRIMARY KEY, channel VARCHAR, agency_id INTEGER)")
    dirty.execute("INSERT INTO pk_campaigns SELECT * FROM campaigns")
    sent: list[str] = []
    rows = Engine._rows
    monkeypatch.setattr(Engine, "_rows", lambda self, sql, c=None, quiet=False: (sent.append(sql), rows(self, sql, c, quiet))[1])
    p = Engine.from_file(MODEL, {"campaigns": "pk_campaigns"}, con=dirty).profile
    assert p is not None and {"campaigns", "acq_campaigns"} <= set(p.enforced)
    assert dict(p.keys or ())["campaigns"] == 0
    assert not [sql for sql in sent if "count(DISTINCT campaign_id)" in sql and "WHERE 1 = 0" not in sql], sent          # what binds.py asks reads no row
    assert [sql for sql in sent if "count(DISTINCT agency_id)" in sql]       # agencies has no constraint: read


def test_freshness_when_the_period_runs_past_the_data(dirty):
    """orders ends on its last day with rows; a period (as_of) after it says the measures there are 0 for want of
    data, not of orders; a period that ends before it says nothing; a fact with a watermark says nothing either."""
    last = _one(dirty, "SELECT max(order_date) FROM orders")
    engine = Engine.from_file(MODEL, con=dirty)
    got = engine.run({"measures": ["revenue"], "by": ["month"], "period": ["2026-04-01", "2026-07-31"], "as_of": "2026-08-01"})
    ends = [n for n in got.notes if n.code == "DATA_ENDS"]
    assert len(ends) == 1 and f"orders: its data ends on {last}" in ends[0] and "2026-07-31" in ends[0], got.notes
    assert not [n for n in engine.run({"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"]}).notes if n.code == "DATA_ENDS"]


def test_a_row_without_a_date_is_in_no_cohort_and_no_day_of_life():
    """Customer 1 came on 10 January and bought for 100 that day, for 40 on a day nobody wrote down; customer 2 came on the 20th and bought for 30: 170 in all,
    130 in the first month of life, in the cohorts of January and by cohort. Until 26 Dec 2026 the 40 were gone without a word."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-10'), (2, DATE '2026-01-20')) p(id, came);
                   CREATE TABLE sales AS SELECT * FROM (VALUES (1, DATE '2026-01-10', 100), (1, NULL, 40), (2, DATE '2026-01-20', 30)) s(who, day, worth)""")
    engine = Engine.from_dict({
        "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "came"},
        "facts": {"people": {"date": "came", "entity": "id"}, "sales": {"date": "day", "entity": "who"}, "bills": {"table": "sales", "date": "day"}},
        "measures": {"sold": {"fact": "sales", "agg": "sum", "expr": "worth"}, "billed": {"fact": "bills", "agg": "sum", "expr": "worth"},
                     "came": {"fact": "people", "agg": "count"}},
        "dimensions": {"sold_d30": {"measure": "sold@D30"}}}, con=con)

    def asked(measure, **more):
        r = engine.run({"measures": [measure], "as_of": "2026-04-30", **more})
        return sum(row[r.columns.index(measure)] for row in r.rows), [str(n) for n in r.notes if n.code == "ROWS_WITHOUT_DATE"]
    said = "1 row has no date (by the data profile, over the whole history): no cohort or day of life counts them"
    for more in ({"by": ["cohort_month"]}, {"cohort": ["2026-01-01", "2026-01-31"]}, {"by": ["cohort_month", "life_month"]}):
        assert asked("sold", **more) == (130, [f"sales: {said}"]), more
    assert asked("sold@D30") == (130, [f"sales: {said}"]) and asked("billed@D30") == (130, [f"bills: {said}"])
    assert asked("sold") == (170, []) == asked("billed", by=["cohort_month"])          # of rows without a customer the cohort is their own day: a row without one
    assert asked("came", by=["sold_d30"]) == (2, [f"sales: {said}"])                 # a value per customer over 30 days


def test_the_rows_before_a_customer_came_are_told_of_where_a_cohort_leaves_them_out():
    """Customer 1 signed up on 5 January, ordered first on the 10th; visits: 1 on 3 January, 2 on the 7th, 4 on the 10th, 8 on the 12th. Customer 2 (both days
    20 January) has the visit 16 on the 20th. From the first order on there are 28 of 31, two visits are before it; from the sign-up on 30, one is before it.
    Of his two stays that ended one ended before the first order, and he signed up before it."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-05', DATE '2026-01-10'), (2, DATE '2026-01-20', DATE '2026-01-20'),
                                                                (3, DATE '2026-02-01', NULL)) p(id, signed, ordered);
                   CREATE TABLE visits AS SELECT * FROM (VALUES (1, DATE '2026-01-03', 1), (1, DATE '2026-01-07', 2), (1, DATE '2026-01-10', 4), (1, DATE '2026-01-12', 8),
                                                                (2, DATE '2026-01-20', 16)) v(who, day, pages);
                   CREATE TABLE stays AS SELECT * FROM (VALUES (1, DATE '2026-01-01', NULL), (1, DATE '2026-01-02', DATE '2026-01-08'), (1, DATE '2026-01-02', DATE '2026-01-11')) s(who, since, until)""")
    engine = Engine.from_dict({
        "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "ordered", "anchors": {"signup": "signed"}},
        "facts": {"visits": {"date": "day", "entity": "who"}, "stays": {"from": "since", "to": "until", "entity": "who"}, "logs": {"table": "visits", "date": "day"},
                  "signups": {"table": "people", "date": "signed", "entity": "id"}},
        "measures": {"pages": {"fact": "visits", "agg": "sum", "expr": "pages"}, "visits": {"fact": "visits", "agg": "count"}, "staying": {"fact": "stays", "agg": "count", "read": "closing"},
                     "ended": {"fact": "stays", "agg": "count", "read": "ended"}, "signups": {"fact": "signups", "agg": "count"},
                     "logged": {"fact": "logs", "agg": "sum", "expr": "pages"}}}, con=con)

    def asked(*measures, **more):
        r = engine.run({"measures": list(measures), "as_of": "2026-04-30", **more})
        return sum(row[r.columns.index(measures[0])] for row in r.rows), [str(n) for n in r.notes if n.code == "DATED_BEFORE_ANCHOR"]
    of = "of their row of people, or it has none (by the data profile, over the whole history): no cohort or day of life from 0 on counts them"
    ordered, signed = f"visits: 2 rows are dated before the ordered {of}", f"visits: 1 row is dated before the signed {of[:-4]}it"
    for more in ({"by": ["cohort_month"]}, {"cohort": ["2026-01-01", "2026-01-31"]}, {"by": ["cohort_month", "life_week"]}):
        assert asked("pages", "visits", **more) == (28, [ordered]), more          # one note for the two measures of the fact
    assert asked("pages@D30") == (28, [ordered]) and asked("pages@D30", anchor="signup") == (30, [signed]) == asked("pages@anchor(signup)@D30")
    assert asked("pages") == (31, []) and asked("pages", by=["month"]) == (31, []) and asked("logged@D30") == (31, [])
    assert asked("pages@life(-7, -1)") == (3, [])                          # the days before are asked for
    assert not asked("staying", by=["cohort_month"], period=["2026-01-01", "2026-01-31"])[1]        # a row of intervals holds after the day it starts
    assert asked("ended", by=["cohort_month"]) == (1, [f"stays: 1 row ends before the ordered {of[:-4]}its end"])         # on 8 January, two days before the first order
    assert asked("signups", by=["cohort_month"]) == (1, [f"signups: 2 rows are dated before the ordered {of}"])          # his, and that of customer 3, who never ordered
    checks = {f.name: (anchors, sql) for f, anchors, _, sql in early_checks(engine.model, str)}
    assert {name: anchors for name, (anchors, _) in checks.items()} == dict.fromkeys(["visits", "stays"], ("ordered", "signed")) | {"signups": ("ordered",)}
    assert all("signed" in d().finish(sql) for d in DIALECTS.values() for _, sql in checks.values())
    assert not [n for n in Engine(engine.model, con=con, check_keys=False).run({"measures": ["pages@D30"], "as_of": "2026-04-30"}).notes if n.code == "DATED_BEFORE_ANCHOR"]


def test_rows_without_a_date_or_an_entity(dirty):
    """A period holds no row without a date: the answer says how many it leaves out; a count per entity (a life window)
    leaves out the rows without a customer and those of a customer the table does not hold."""
    engine = Engine.from_file(MODEL, con=dirty)
    got = engine.run({"measures": ["revenue"], "period": ["2026-02-01", "2026-02-28"]})
    undated = _one(dirty, "SELECT count(*) FROM orders WHERE order_date IS NULL")
    assert [str(n) for n in got.notes if n.code == "ROWS_WITHOUT_DATE"] == [
        f"orders: {undated} rows have no date (by the data profile, over the whole history): no period holds them, so the answer leaves them out"]
    assert not [n for n in engine.run({"measures": ["revenue"]}).notes if n.code == "ROWS_WITHOUT_DATE"]
    got = engine.run({"measures": ["revenue@D7"], "by": ["cohort_month"], "as_of": "2026-05-31"})
    said = [str(n) for n in got.notes if n.code == "ROWS_WITHOUT_ENTITY"]
    assert said == [("orders: 1 row has no customer_id and 2 rows have a customer_id that customers does not hold (by the data profile, over the whole history): "
                    "no cohort, life window, trim or value per entity counts them")], got.notes
    assert not [n for n in engine.run({"measures": ["revenue"], "by": ["month"]}).notes if n.code == "ROWS_WITHOUT_ENTITY"]


def test_a_filter_value_is_looked_up_in_the_profile(con, monkeypatch):
    """country has few values: the profile holds them, so 'de' is noted from the list and the statement sent looks for
    nothing; the catalog and describe show them as known values."""
    sent: list[str] = []
    engine = Engine.from_file(MODEL, con=con)
    rows = engine._rows
    engine._rows = lambda sql, c=None, **kw: ("duckdb_tables()" in sql or sent.append(sql), rows(sql, c, **kw))[1]     # type: ignore[method-assign]
    got = engine.run({"measures": ["revenue"], "filters": {"country": "de"}})
    assert [n.code for n in got.notes] == ["FILTER_VALUE_NEAR", "FILTER_MATCHED_NOTHING"], got.notes
    assert "the table customers, by the data profile" in got.notes[1] and "the data writes it 'DE'" in got.notes[1]
    assert len(sent) == 1 and "lower(trim(" not in sent[0]
    countries = tuple(r[0] for r in con.execute("SELECT DISTINCT country FROM customers WHERE country IS NOT NULL ORDER BY 1").fetchall())
    assert next(d for d in engine.catalog()["dimensions"] if d["name"] == "country")["known"] == list(countries)
    assert f"Its values in the data: {', '.join(countries)}." in engine.describe()
    assert not engine.run({"measures": ["revenue"], "filters": {"country": "FR"}}).notes


def test_orphans_are_counted_in_the_answers_statement(dirty):
    """An order of a campaign the table does not hold is in the empty group of channel; the statement the answer comes
    from counts such rows of its own (the period's) and says how many, as a hand-written query counts them."""
    engine = Engine.from_file(MODEL, con=dirty)
    req = {"measures": ["revenue"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"]}
    got = engine.run(req)
    want = dirty.execute("SELECT ca.channel, sum(o.amount) FROM orders o LEFT JOIN campaigns ca USING (campaign_id) "
                         "WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' GROUP BY 1 ORDER BY 1 NULLS LAST").fetchall()
    assert [r[0] for r in got.rows] == [w[0] for w in want] and [r[1] for r in got.rows] == pytest.approx([w[1] for w in want])
    n = _one(dirty, "SELECT count(*) FROM orders o WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND o.campaign_id IS NOT NULL "
                    "AND o.campaign_id NOT IN (SELECT campaign_id FROM campaigns)")
    assert n == 1
    assert [str(x) for x in got.notes if x.code == "ORPHAN_ROWS"] == [
        ("orders: 1 row the answer reads has a campaign_id that finds no row of campaigns: every value read through campaigns is empty "
        "for it, so it is in the empty group of channel")]
    compiled = engine.compile(req)
    assert compiled.probe is not None and "__orph0" in compiled.probe.sql
    assert "__probe" not in compiled.sql                # the answer alone, as materialize and the controls read it
    # March has no such order: no note
    assert not [x for x in engine.run({**req, "period": ["2026-03-01", "2026-03-31"]}).notes if x.code == "ORPHAN_ROWS"]


def test_orphans_further_on_the_way_and_an_accepted_table(dirty):
    """spend of an unknown campaign (77) by agency: the row has no campaign, so no agency; the note names the dimensions
    read through campaigns. A model that accepts campaigns' orphans counts none."""
    engine = Engine.from_file(MODEL, con=dirty)
    got = engine.run({"measures": ["spend"], "by": ["agency"]})
    n = _one(dirty, "SELECT count(*) FROM ad_spend s WHERE s.campaign_id IS NOT NULL AND s.campaign_id NOT IN (SELECT campaign_id FROM campaigns)")
    said = [str(x) for x in got.notes if x.code == "ORPHAN_ROWS"]
    assert len(said) == 1 and said[0].startswith(f"spend: {n} row the answer reads has a campaign_id that finds no row of campaigns") and "empty group of agency" in said[0]
    m = load(MODEL)
    accepted = Engine(replace(m, orphans={**m.orphans, "campaigns": "accept"}), con=dirty)
    assert not [x for x in accepted.run({"measures": ["spend"], "by": ["agency"]}).notes if x.code == "ORPHAN_ROWS"]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_the_orphan_count_compiles_on_every_dialect(dialect):
    """The flags and the parts' sums where a CTE read twice is computed once; none where each reference is planned
    again (ClickHouse, Trino, SQL Server: the count would scan the fact again)."""
    engine = Engine.from_file(MODEL, dialect=dialect)
    c = engine.compile({"measures": ["revenue", "spend"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"], "filters": {"country": "DE"}})
    counts = engine.dialect.counts_orphans
    assert ("__orph0" in c.sql) == counts and c.probe is not None
    assert ("__probe_o0" in c.probe.sql) == counts


# --- the key notes on every way of asking (the review of 20 Dec 2026, R1 findings 2, 3 and 4)

AS_OF = "2026-03-31"


def _codes(result):
    return {n.code for n in result.notes}


@pytest.fixture(scope="module")
def doubled():
    """The shop with customer 5 and campaign 2 written twice: every row joined to them is counted twice."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("INSERT INTO customers SELECT * FROM customers WHERE customer_id = 5")
    c.execute("INSERT INTO campaigns SELECT * FROM campaigns WHERE campaign_id = 2")
    yield c
    c.close()


def test_every_way_of_asking_that_gives_numbers_says_a_key_repeats(doubled):
    """features, series, difference and rows build their answers apart from run(): each reads the repeated customer
    once and says so (KEY_READ_ONCE); a hand-written join over the repeated rows counts his orders twice."""
    e = Engine.from_file(MODEL, con=doubled)
    joined = _one(doubled, f"SELECT sum(o.amount) FROM orders o JOIN customers c ON c.customer_id = o.customer_id WHERE o.customer_id = 5 AND o.order_date <= DATE '{AS_OF}'")
    alone = _one(doubled, f"SELECT sum(amount) FROM orders WHERE customer_id = 5 AND order_date <= DATE '{AS_OF}'")
    assert joined == pytest.approx(2 * alone)                    # the data tells a counted repeat from none
    f = e.features({"measures": ["revenue"]}, dates=[AS_OF])
    assert [r[2] for r in f.rows if r[1] == 5] == [pytest.approx(alone)] and "KEY_READ_ONCE" in _codes(f)
    spine = e.features({"measures": ["revenue"]}, spine=[[5, "2026-04-01"]])
    assert "KEY_READ_ONCE" in _codes(spine)
    assert "KEY_READ_ONCE" in _codes(e.series({"measures": ["revenue"], "by": ["month", "channel"], "as_of": AS_OF}))
    start = {"measures": ["revenue"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF}
    assert "KEY_READ_ONCE" in _codes(e.difference(start, dict(start, period=["2026-03-01", "2026-03-31"])))
    drilled = e.rows({"measures": ["revenue"], "by": ["channel"], "as_of": AS_OF}, {"channel": "paid"}, limit=10_000)
    assert "KEY_READ_ONCE" in _codes(drilled)


def test_a_table_read_in_an_inner_query_or_as_a_fact_is_noted(doubled):
    """The tables an answer reads come from where the builder writes them, not from its text: customers read by the
    lookup of a dimension from a measure (customer_aov), and as the fact of new_customers, repeat customer 5."""
    e = Engine.from_file(MODEL, con=doubled)
    total = _one(doubled, f"SELECT sum(amount) FROM orders WHERE order_date <= DATE '{AS_OF}'")
    by_aov = e.run({"measures": ["revenue"], "by": ["customer_aov"], "as_of": AS_OF})
    assert sum(r[1] or 0 for r in by_aov.rows) == pytest.approx(total) and "KEY_READ_ONCE" in _codes(by_aov)
    new = e.run({"measures": ["new_customers"], "by": [], "as_of": AS_OF})
    assert new.rows[0][0] == _one(doubled, f"SELECT count(DISTINCT customer_id) FROM customers WHERE first_order_date <= DATE '{AS_OF}'")
    assert "KEY_READ_ONCE" in _codes(new) and e.compile({"measures": ["new_customers"], "by": [], "as_of": AS_OF}).joins[0] == "customers"


def test_a_table_the_profile_could_not_read_is_not_checked():
    """A table missing when the profile was read (loaded later, its key repeated) is named as not checked."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("ALTER TABLE agencies RENAME TO agencies_later")
    e = Engine.from_file(MODEL, con=c)
    c.execute("CREATE TABLE agencies AS SELECT * FROM agencies_later UNION ALL SELECT * FROM agencies_later WHERE agency_id = 1")
    r = e.run({"measures": ["revenue"], "by": ["agency"], "as_of": AS_OF})
    # agency 1 is there twice, the same: read once all the same, as every key nobody checked
    want = dict(c.execute(f"SELECT a.agency, sum(o.amount) FROM orders o JOIN campaigns ca USING (campaign_id) JOIN (SELECT DISTINCT * FROM agencies) a USING (agency_id) "
                          f"WHERE o.order_date <= DATE '{AS_OF}' GROUP BY 1").fetchall())
    assert {k: v for k, v in r.rows if k is not None} == pytest.approx(want)
    unchecked = [n for n in r.notes if n.code == "KEYS_NOT_CHECKED"]
    assert unchecked and "agencies" in unchecked[0] and "it could not be read" in unchecked[0]


def test_a_profile_of_other_data_is_not_trusted(doubled):
    """A profile says what it read (relations, database); one given to an engine over other tables, or over tables whose
    size the catalog now gives otherwise, does not count for them: KEYS_NOT_CHECKED, never a silent pass."""
    c = duckdb.connect()
    c.execute(DATA)
    clean = Engine.from_file(MODEL, con=c).profile
    assert clean is not None and clean.dialect == "duckdb" and clean.database == "memory" and ("campaigns", "campaigns") in clean.relations
    e = Engine.from_file(MODEL, con=doubled, profile=clean)      # campaigns has one row more there
    r = e.run({"measures": ["orders"], "by": ["channel"], "as_of": AS_OF})
    want = dict(doubled.execute(f"SELECT ca.channel, count(*) FROM orders o JOIN (SELECT DISTINCT * FROM campaigns) ca USING (campaign_id) WHERE o.order_date <= DATE '{AS_OF}' GROUP BY 1").fetchall())
    assert {k: v for k, v in r.rows if k is not None} == want
    unchecked = [n for n in r.notes if n.code == "KEYS_NOT_CHECKED"]
    assert unchecked and "campaigns was written to since" in unchecked[0]
    c.execute("CREATE TABLE campaigns_copy AS SELECT * FROM campaigns")
    moved = Engine.from_file(MODEL, {"campaigns": "campaigns_copy"}, con=c, profile=clean)
    noted = [str(n) for n in moved.run({"measures": ["orders"], "by": ["channel"], "as_of": AS_OF}).notes if n.code == "KEYS_NOT_CHECKED"]
    assert noted and "read campaigns from campaigns, and the engine reads campaigns_copy" in noted[0]
    assert Engine.from_file(MODEL, con=c, profile=clean).profile == clean      # the same data: taken as it is


STAYS = "(1, TIMESTAMP '2026-01-05 09:00', TIMESTAMP '2026-01-10 12:00'), (2, TIMESTAMP '2026-01-20 09:00', TIMESTAMP '2026-02-03 00:00')"


@pytest.mark.parametrize("rows, end, beds, says, never", [
    (f"{STAYS}, (3, TIMESTAMP '2026-01-01 09:00', NULL)", "to", 1, "the latest row starts on 2026-01-20", "up to"),
    (f"{STAYS}, (3, TIMESTAMP '2026-01-01 09:00', TIMESTAMP '9999-01-01')", "to", 1, "counts the rows that still hold and none that start later", "up to"),
    (STAYS, "to", 0, "still hold, up to 2026-02-02, the last day one does, and after it none", "9999"),
    (STAYS, "last_day", 0, "still hold, up to 2026-02-03, the last day one does, and after it none", "9999"),
    ("(1, TIMESTAMP '2026-01-05 09:00', TIMESTAMP '2026-01-05 12:00')", "to", 0, "its data ends on 2026-01-05", "still hold"),
])
def test_after_the_latest_start_the_rows_that_still_hold_are_counted(tmp_path, rows, end, beds, says, never):
    """Two stays, the later from 20 January to midnight of 3 February: the note called 20 January the end of the data, and said that nothing was counted
    after it, beside the bed that an open stay of 1 January takes on 31 March. By hand: that one bed; without it none after 2 February (or after
    3 February, were that the last day); a stay of one day ends the data on it, as a row of events does."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE stays AS SELECT * FROM (VALUES {rows}) t(id, came, gone)")
    model = build({"facts": {"stays": {"table": "stays", "from": "came", end: "gone", "open": "9999-01-01"}}, "measures": {"beds": {"fact": "stays", "agg": "count"}}})
    q = {"measures": ["beds"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-03-31"}
    engine = Engine(model, con=con)
    got = engine.run(q)
    assert got.rows == ((beds,),)
    (said,) = [str(n) for n in got.notes if n.code == "DATA_ENDS"]
    assert says in said and never not in said and "2026-03-31" in said
    save_profile(engine.profile, tmp_path / "p.json")
    assert [str(n) for n in Engine(model, con=con, profile=load_profile(tmp_path / "p.json")).run(q).notes if n.code == "DATA_ENDS"] == [said]
    assert not [n for n in engine.run({**q, "period": ["2026-01-01", "2026-01-05"]}).notes if n.code == "DATA_ENDS"]
