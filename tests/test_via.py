"""A measure that reads a table of dimensions by another relationship of its fact (`via`; docs/design/relationships.md):
the balance of arrivals against departures by one key. The trips below are counted by hand; the shop's orders by the channel
that brought the customer are compared with SQL written by hand and with the same question asked through the role."""
from __future__ import annotations

from dataclasses import replace

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, known
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, build, compile_query, rollup_sql
from maratus.define import measure_entry
from maratus.dialect import DIALECTS

AS_OF = "2026-01-31"


def _city() -> dict:
    return yaml.safe_load("""
tables:
  boroughs: {key: borough_id}
  zones: {key: zone_id, joins: {boroughs: borough_id}}
  pickup_zone: {table: zones, key: zone_id}
  dropoff_zone: {table: zones, key: zone_id}
facts:
  trips: {date: day, dates: {paid: paid_on}, joins: {pickup_zone: pickup_id, dropoff_zone: dropoff_id}}
dimensions:
  zone: {table: zones, expr: name}
  borough: {table: boroughs, expr: name}
  side: {facts: {trips: "'taxi'"}}
measures:
  trips: {fact: trips, agg: count}
  departures: {fact: trips, agg: count, via: {zones: pickup_zone}}
  arrivals: {fact: trips, agg: count, via: {zones: dropoff_zone}}
  arrivals_a: {fact: trips, agg: count, via: {zones: dropoff_zone}, where: "{zone} = 'A'"}
  fares_in: {fact: trips, date: paid, agg: sum, expr: fare, via: {zones: dropoff_zone}}
  net: {expr: arrivals - departures}
""")


@pytest.fixture(scope="module")
def city():
    """Seven trips between three zones of two boroughs; trip 5 ends in a zone the table does not hold; the last is paid a month later."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE boroughs AS SELECT * FROM (VALUES (1, 'North'), (2, 'South')) t(borough_id, name);
        CREATE TABLE zones AS SELECT * FROM (VALUES (1, 'A', 1), (2, 'B', 1), (3, 'C', 2)) t(zone_id, name, borough_id);
        CREATE TABLE trips AS SELECT id, day, day + CASE WHEN id = 7 THEN 28 ELSE 0 END AS paid_on, p AS pickup_id, q AS dropoff_id, fare FROM (VALUES
          (1, DATE '2026-01-05', 1, 2, 10.0), (2, DATE '2026-01-05', 1, 2, 20.0), (3, DATE '2026-01-06', 1, 3, 30.0), (4, DATE '2026-01-06', 2, 1, 40.0),
          (5, DATE '2026-01-07', 3, 9, 50.0), (6, DATE '2026-01-08', 2, 3, 60.0), (7, DATE '2026-01-09', 3, 1, 70.0)) t(id, day, p, q, fare)""")
    engine = Engine(build(_city()), con=con)
    return lambda q: replace(got := engine.run({"as_of": AS_OF, **q}), rows=[tuple(r) for r in got.rows])


def test_arrivals_minus_departures_by_zone(city):
    """A is left 3 times and reached twice; the trip to the unknown zone arrives in the empty group, so the balance of all the
    groups is 0 only with it. One relationship for both (the plausible wrong answer) would give 0 everywhere."""
    rows = [("A", 3, 2, -1), ("B", 2, 2, 0), ("C", 2, 2, 0), (None, 0, 1, 1)]
    got = city({"measures": ["departures", "arrivals", "net"], "by": ["zone"]})
    assert got.rows == rows and [n for n in got.notes if n.code == "ORPHAN_ROWS" and "1 row the answer reads has a dropoff_id that finds no row of zones" in n]
    got = city({"measures": ["departures", "arrivals", "net"], "by": ["zone"], "totals": True})
    assert [r[:4] for r in got.rows] == [*rows, (None, 7, 7, 0)]
    assert [n for n in got.notes if n.code == "ORPHANS_IN_DATA" and "a dropoff_id that finds no row of zones" in n]


def test_a_filter_follows_each_measures_own_way(city):
    """Zones A and B: the arrivals there from anywhere (trip 7 comes from C), not the arrivals of the trips that start there (1 in A)."""
    assert city({"measures": ["departures", "arrivals"], "by": ["zone"], "filters": {"zone": ["A", "B"]}}).rows == [("A", 3, 2), ("B", 2, 2)]
    assert city({"measures": ["departures", "arrivals", "net"], "filters": {"borough": "North"}}).rows == [(5, 4, -1)]
    assert city({"measures": ["departures", "arrivals"], "filters": {"or": [{"zone": "C"}, {"zone": "A"}]}}).rows == [(5, 4)]


def test_tables_beyond_its_condition_and_its_date(city):
    """The borough is reached through the zone the measure reads; `{zone}` in its condition is that zone; `date` goes with it."""
    assert city({"measures": ["departures", "arrivals"], "by": ["borough"]}).rows == [("North", 5, 4), ("South", 2, 2), (None, 0, 1)]
    assert city({"measures": ["arrivals_a"]}).rows == [(2,)]
    assert city({"measures": ["fares_in"], "by": ["zone"], "period": ["2026-01-01", "2026-01-31"]}).rows == [("A", 40.0), ("B", 30.0), ("C", 90.0), (None, 50.0)]
    assert city({"measures": ["arrivals"], "by": ["zone", "pickup_zone__zone"], "filters": {"zone": "A"}}).rows == [("A", "B", 1), ("A", "C", 1)]
    assert city({"measures": ["trips", "arrivals"], "by": ["side"]}).rows == [("taxi", 7, 7)]


def test_without_a_choice_no_link(city):
    """`trips` says neither way to a zone: empty by it, with the note, as before; never one of the two."""
    got = city({"measures": ["trips"], "by": ["zone"]})
    assert "NO_LINK" in [n.code for n in got.notes] and all(r[1] is None for r in got.rows)


def _shop() -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    via = {"campaigns": "acq_campaigns"}
    raw["measures"] |= {"brought": {"fact": "orders", "agg": "count", "via": via}, "brought_buyers": {"fact": "orders", "agg": "count_distinct", "expr": "customer_id", "via": via},
                        "brought_revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "via": via},
                        "brought_wallet": {"fact": "wallet", "agg": "sum", "expr": "balance", "read": "closing", "via": via}}
    raw["modifiers"]["no_brought_whales"] = {"trim": {"measure": "brought_revenue", "drop_above": 0.99}}
    return raw


def test_the_customers_own_campaign(con):
    """Orders by the channel of the order and, in the same row, by the channel that brought its customer; with a life window and
    a trim (ranked by a measure of the same relationship) the measure is the one read through the role."""
    engine = Engine(build(_shop()), con=con)
    day = "2026-03-31"
    want = known(con, day).execute("""WITH a AS (SELECT c.channel k, count(*) n FROM orders o LEFT JOIN campaigns c USING (campaign_id) GROUP BY 1),
        b AS (SELECT c.channel k, count(*) n FROM orders o JOIN customers u USING (customer_id) LEFT JOIN campaigns c ON c.campaign_id = u.acq_campaign_id GROUP BY 1)
        SELECT coalesce(a.k, b.k), coalesce(a.n, 0), coalesce(b.n, 0) FROM a FULL JOIN b ON a.k IS NOT DISTINCT FROM b.k ORDER BY 1 NULLS LAST""").fetchall()
    got = engine.run({"measures": ["orders", "brought"], "by": ["channel"], "as_of": day}).rows
    assert [tuple(r) for r in got] == want and any(a != b for _, a, b in want)
    for plain, via in (("orders@D7", "brought@D7"), ("buyers@no_whales", "brought_buyers@no_brought_whales"), ("orders@share(D7)", "brought@share(D7)")):
        for more in ({}, {"totals": True}):
            role = engine.run({"measures": [plain], "by": ["acq_channel"], "as_of": day, **more}).rows
            assert engine.run({"measures": [via], "by": ["channel"], "as_of": day, **more}).rows == role
        kept = engine.run({"measures": [plain], "filters": {"acq_channel": ["paid"]}, "as_of": day}).rows
        assert engine.run({"measures": [via], "filters": {"channel": ["paid"]}, "as_of": day}).rows == kept


def test_a_state(con):
    """A fact of intervals is read so too: the balances held at the end of each month by the channel that brought the customer."""
    raw = _shop()
    raw["measures"]["held"] = {"fact": "wallet", "agg": "sum", "expr": "balance", "read": "closing"}
    engine = Engine(build(raw), con=con)
    q = {"as_of": "2026-03-31", "period": ["2026-01-01", "2026-03-31"]}
    role = engine.run({"measures": ["held"], "by": ["month", "acq_channel"], **q}).rows
    assert role and engine.run({"measures": ["brought_wallet"], "by": ["month", "channel"], **q}).rows == role


def test_a_rollup_of_it():
    """A rollup of the measure holds its own campaigns: by their key it answers what is joined to them, as the rows do."""
    raw = _shop()
    raw["dimensions"]["campaign_key"] = {"table": "campaigns", "expr": "campaign_id"}
    raw["rollups"] = {"brought_months": {"measures": ["brought", "brought_revenue"], "dimensions": ["campaign_key"], "grain": "month"}}
    model, own, day = build(raw), duckdb.connect(), "2026-04-30"
    own.execute(DATA)
    own.execute(f"CREATE TABLE brought_months AS {rollup_sql(model, 'brought_months', day)}")
    rolled, plain = Engine(model, con=own, rollups={"brought_months": day}), Engine(model, con=own, rollups={})
    for by in (["channel"], ["month", "agency"], []):
        q = {"measures": ["brought", "brought_revenue"], "by": by, "as_of": day}
        assert "brought_months" in rolled.compile(q).sql
        got, want = rolled.run(q).rows, plain.run(q).rows
        assert len(got) == len(want) > 0 and all(g[:-1] == w[:-1] and g[-1] == pytest.approx(w[-1], rel=1e-9) for g, w in zip(got, want))


def test_the_reference_reads_the_same(con):
    """The reference works the ways out by itself: the trips of the hand example, and the shop's agencies two joins away."""
    model = build(_shop())
    for q in ({"measures": ["orders", "brought"], "by": ["agency"], "filters": {"channel": "paid"}, "as_of": "2026-03-31"},
              {"measures": ["brought_revenue@no_brought_whales@last(7, day)"], "by": ["week", "channel"], "as_of": "2026-02-20", "period": ["2026-01-15", "2026-02-20"]}):
        got = Engine(model, con=con).run(q).rows
        want = Evaluator(with_roles(model), con).answer(q)
        assert len(got) == len(want) and got
        assert all(a == pytest.approx(b, rel=1e-9) if isinstance(a, float) else a == b for g, w in zip(got, want) for a, b in zip(g, w))


def test_compiles_on_every_dialect():
    model = build(_city())
    q = {"measures": ["departures", "arrivals", "net", "fares_in"], "by": ["zone", "month"], "filters": {"borough": "North"}, "totals": True, "as_of": AS_OF}
    for d in DIALECTS:
        sql = compile_query(model, q, dialect=d).sql
        assert "pickup_id" in sql and "dropoff_id" in sql, d


def test_words_and_entry():
    """The catalog, the entry `define` writes from the measure, and its definition name the relationship."""
    model = build(_city())
    assert measure_entry(model, model.measures["fares_in"]) == {"fact": "trips", "date": "paid", "via": {"zones": "dropoff_zone"}, "agg": "sum", "expr": "fare"}
    item = next(m for m in Engine(model).catalog()["measures"] if m["name"] == "arrivals")
    assert item["fact"] == "trips" and item["via"] == {"zones": "dropoff_zone"}


def test_a_measure_defined_from_it(city):
    """A request's measure over one of the model's keeps its relationship."""
    assert city({"define": {"cheap_in": {"of": "arrivals", "filters": {"zone": "A"}}}, "measures": ["cheap_in", "departures"]}).rows == [(2, 7)]


@pytest.mark.parametrize("via, said", [
    ({"zones": "dropof_zone"}, "unknown table dropof_zone, did you mean dropoff_zone"),
    ({"zones": "boroughs"}, "boroughs is another table, not a role of zones"),
    ({"zones": "zones"}, "zones is the table itself"),
    ({"zones": "return_zone"}, r"return_zone is not reached by trips; name a role of zones that trips joins \(pickup_zone, dropoff_zone\)"),
    ({}, "name a table and the role of it"),
])
def test_refused(via, said):
    raw = _city()
    raw["tables"]["return_zone"] = {"table": "zones", "key": "zone_id"}
    raw["measures"]["arrivals"]["via"] = via
    with pytest.raises(ModelError, match=f"measure arrivals: via.*{said}"):
        build(raw)


def test_refused_on_a_formula_and_on_the_entity():
    raw = _city()
    raw["measures"]["net"]["via"] = {"zones": "dropoff_zone"}
    with pytest.raises(ModelError, match="net.*via"):
        build(raw)
    raw = _city()
    raw["tables"] |= {"people": {"key": "id"}, "payee": {"table": "people", "key": "id"}}
    raw["entity"] = {"table": "people", "key": "id"}
    raw["facts"]["payments"] = {"date": "day", "entity": "payer", "joins": {"payee": "payee"}}
    raw["measures"]["received"] = {"fact": "payments", "agg": "count", "via": {"people": "payee"}}
    with pytest.raises(ModelError, match="people is the table of the entity"):
        build(raw)
