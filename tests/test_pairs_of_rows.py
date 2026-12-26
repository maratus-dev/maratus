"""What a row has of the rows it makes pairs with (SEMANTICS section 1, docs/design/pairs-of-rows.md): the visits below are counted by hand. A stay that holds others,
two visits of one moment, a visit to another doctor and a visit without a patient tell the right answer from the plausible wrong ones: the next row, whenever
it starts; the row itself among those open; any doctor."""
from __future__ import annotations

import copy
import datetime as dt

import pytest
from reference import Data, Evaluator

from maratus import Engine, ModelError, build
from maratus.compiler import values_sql

# visit, patient, doctor, came, left, cost. Visit 2 lies inside 1; 4 and 5 come at one moment; 7 has no date, 8 no patient
VISITS = [(4, 1, "d1", "05 10:00", "05 11:00", 8), (1, 1, "d1", "01 08:00", "03 10:00", 1), (3, 1, "d2", "03 12:00", "03 13:00", 4), (2, 1, "d1", "02 09:00", "02 12:00", 2),
          (6, 2, "d1", "03 11:00", "03 12:00", 32), (5, 1, "d2", "05 10:00", "05 12:00", 16), (7, 2, "d3", None, None, 64), (8, None, "d1", "03 12:00", "03 14:00", 128)]
SAME = "patient = this.patient"
SOON = f"{SAME} AND came >= this.left_at AND came < this.left_at + INTERVAL 72 HOUR"
RAW: dict = {
    "name": "practice", "tables": {"pr_visits": {"key": "visit"}, "pr_patients": {"key": "id"}}, "entity": {"table": "pr_patients", "key": "id", "anchor": "born"},
    "facts": {"visits": {"table": "pr_visits", "date": "came", "entity": "patient", "ties": "visit", "next": {"next_came": "came"}, "pairs": {
        "back": {"agg": "min", "expr": "came", "where": f"{SAME} AND came >= this.left_at"}, "soon": {"agg": "count", "where": SOON}, "soon_cost": {"agg": "sum", "expr": "cost", "where": SOON},
        "to_another": {"agg": "first", "expr": "visit", "where": f"{SAME} AND doctor <> this.doctor AND came > this.came"},
        "from_another": {"agg": "last", "expr": "visit", "where": f"{SAME} AND doctor <> this.doctor AND came < this.came"},
        "open_then": {"agg": "count", "where": f"{SAME} AND came <= this.came AND left_at > this.came"}}}},
    "dimensions": {n: {"table": "pr_visits"} for n in ("visit", "back", "soon", "to_another", "from_another", "open_then")},
    "measures": {"visits": {"fact": "visits", "agg": "count"}, "cost_soon": {"fact": "visits", "agg": "sum", "expr": "soon_cost"}, "pairs_soon": {"fact": "visits", "agg": "sum", "expr": "soon"},
                 "back_in_72h": {"fact": "visits", "agg": "count", "where": "back < left_at + INTERVAL 72 HOUR"},
                 "next_in_72h": {"fact": "visits", "agg": "count", "where": "next_came >= left_at AND next_came < left_at + INTERVAL 72 HOUR"}},
}
AS_OF = {"as_of": "2026-03-31"}
KEYS = ("back", "soon", "to_another", "from_another", "open_then")


def at(day: int, hour: int) -> dt.datetime:
    return dt.datetime(2026, 3, day, hour)


# visit: back, soon, to_another, from_another, open_then
HAND = {1: (at(3, 12), 3, 3, None, 0), 2: (at(3, 12), 3, 3, None, 1), 3: (at(5, 10), 2, 4, 2, 0), 4: (None, 0, None, 3, 1), 5: (None, 0, None, 2, 1),
        6: (None, 0, None, None, 0), 7: (None, 0, None, None, 0), 8: (None, 0, None, None, 0)}


@pytest.fixture(scope="module")
def visits(con, backend):
    """(the rows of a request on the backend, the reference's); `raw` another model of the same table."""
    def time(x: str | None) -> str:
        return "CAST(NULL AS TIMESTAMP)" if x is None else f"TIMESTAMP '2026-03-{x}:00'"
    con.execute("CREATE OR REPLACE TABLE pr_visits AS SELECT * FROM (VALUES " + ", ".join(
        f"({n}, CAST({'NULL' if p is None else p} AS INTEGER), '{d}', {time(a)}, {time(b)}, {c}, CAST({time(a)} AS DATE))" for n, p, d, a, b, c in VISITS)
        + ") v(visit, patient, doctor, came, left_at, cost, day)")
    con.execute("CREATE OR REPLACE TABLE pr_patients AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01')) p(id, born)")
    tables = backend.load(["pr_visits", "pr_patients"])

    def both(q: dict, raw: dict | None = None) -> tuple[list[tuple], list[tuple]]:
        model = build(raw or RAW)
        got = backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)
        return [tuple(r) for r in got], [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
    return both


def test_each_visit_has_what_its_pairs_say(visits):
    want = [(n, *v, 1) for n, v in HAND.items()]
    assert visits({"measures": ["visits"], "by": ["visit", *KEYS]}) == (want, want)


def test_a_return_after_a_stay_that_holds_others(visits):
    """Visits 1, 2 and 3 are followed within 72 hours of leaving; the next row of visit 1 is 2, which came before 1 ended: by `next` two are. The pairs are 8, their later visits cost
    4 + 8 + 16 twice and 8 + 16."""
    q = {"measures": ["back_in_72h", "next_in_72h", "pairs_soon", "cost_soon"]}
    assert visits(q) == ([(3, 2, 8, 80)],) * 2
    first = {**q, "period": ["2026-03-01", "2026-03-01"]}
    assert visits(first) == ([(1, 0, 3, 28)],) * 2                               # the others are outside the period, and count
    assert visits({**first, "as_of": "2026-03-04"}) == ([(1, 0, 1, 4)],) * 2     # 4 and 5 are not known yet
    assert visits({**q, "filters": {"visit": [3, 4]}}) == ([(1, 1, 2, 24)],) * 2


def test_the_day_of_both_rows_reads_the_days_of_the_request_alone(con, visits):
    """Another visit of the patient on the same day: only 4 and 5. The statement reads the days asked for on both sides; without the equality of the days the other side reads them all."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["visits"] = {"table": "pr_visits", "date": "day", "time": "came", "entity": "patient", "pairs": {"same_day": {"agg": "count", "where": f"day = this.day AND {SAME}"}}}
    raw["dimensions"] = {"visit": {"table": "pr_visits"}}
    raw["measures"] = {"twice": {"fact": "visits", "agg": "count", "where": "same_day > 0"}, "visits": {"fact": "visits", "agg": "count"}}
    q = {"measures": ["twice", "visits"], "period": ["2026-03-03", "2026-03-05"]}
    assert visits(q, raw) == ([(2, 5)],) * 2
    sql = Engine(build(raw), con=con).compile({**q, **AS_OF}).sql
    assert " OVER (" not in sql
    raw["facts"]["visits"]["pairs"]["same_day"]["where"] = SAME
    assert Engine(build(raw), con=con).compile({**q, **AS_OF}).sql.count("2026-03-03") == sql.count("2026-03-03") - 1
    assert "JOIN" not in Engine(build(raw), con=con).compile({"measures": ["visits"], **AS_OF}).sql       # nobody reads the pairs: none is made


def test_two_clocks_of_a_pair_are_read_as_moments(con):
    """Lands in New York at 01:50 in the night of 8 March 2026, when the clocks go from 02:00 to 03:00; departures there at 03:20 and 04:00 are 30 and 70 minutes later, by the clocks 90 and
    130: with 40 minutes to change planes only the second is a connection. The flight itself left Los Angeles at 17:30 the day before."""
    con.execute("CREATE OR REPLACE TABLE pr_airports AS SELECT * FROM (VALUES ('LAX', 'America/Los_Angeles'), ('JFK', 'America/New_York')) a(code, tz)")
    con.execute("CREATE OR REPLACE TABLE pr_flights AS SELECT * FROM (VALUES (1, 'LAX', 'JFK', TIMESTAMP '2026-03-07 17:30:00', TIMESTAMP '2026-03-08 01:50:00'), "
                "(2, 'JFK', 'LAX', TIMESTAMP '2026-03-08 03:20:00', TIMESTAMP '2026-03-08 06:20:00'), (3, 'JFK', 'LAX', TIMESTAMP '2026-03-08 04:00:00', TIMESTAMP '2026-03-08 07:00:00')) "
                "f(flight, origin, dest, dep_at, arr_at)")
    raw = {"name": "air", "tables": {"pr_flights": {"key": "flight", "zone": {"dep_at": "{origin_zone}", "arr_at": "{dest_zone}"}}, "pr_airports": {"key": "code"},
                                     "pr_dest": {"table": "pr_airports", "key": "code"}},
           "facts": {"flights": {"table": "pr_flights", "date": "dep_at", "joins": {"pr_airports": "origin", "pr_dest": "dest"}, "pairs": {
               "connections": {"agg": "count", "where": "origin = this.dest AND dep_at >= this.arr_at + INTERVAL 40 MINUTE"}}}},
           "dimensions": {"flight": {"table": "pr_flights"}, "origin_zone": {"table": "pr_airports", "expr": "tz"}, "dest_zone": {"table": "pr_dest", "expr": "tz"}},
           "measures": {"connections": {"fact": "flights", "agg": "sum", "expr": "connections"}}}
    q = {"measures": ["connections"], "by": ["flight"], **AS_OF}
    assert Engine(build(raw), con=con).run(q).rows == ((1, 1), (2, 0), (3, 0))
    del raw["tables"]["pr_flights"]["zone"]
    assert Engine(build(raw), con=con).run(q).rows == ((1, 2), (2, 0), (3, 0))


def test_what_reads_the_model_beside_a_request_knows_the_pairs(con, visits):
    """`check`, the values of such a dimension, a map to other column names, an OSI document read back untrusted."""
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    q = {"measures": ["visits", "cost_soon"], "by": ["visit", *KEYS], **AS_OF}
    engine = Engine(build(RAW), con=con)
    want = engine.run(q).rows
    assert engine.check().ok, str(engine.check())
    assert engine.values("open_then") == [(0, 5), (1, 3)], values_sql(engine.model, "open_then")
    assert values_sql(engine.model, "open_then").count(" JOIN ") == 2          # its own pairs alone
    con.execute("CREATE OR REPLACE TABLE pr_stays AS SELECT * RENAME (doctor AS who, left_at AS gone, patient AS person) FROM pr_visits")
    mapped, _ = apply_map(RAW, {"pr_visits": "pr_stays", "pr_visits.doctor": "who", "pr_visits.left_at": "gone", "pr_visits.patient": "person"})
    assert Engine(build(mapped), con=con).run(q).rows == want == Engine(build(from_osi(to_osi(RAW).document).model), con=con).run(q).rows
    raw = copy.deepcopy(RAW)
    raw["facts"]["visits"]["pairs"]["soon"]["where"] += " AND doctor = (SELECT max(content) FROM read_text('secret'))"
    assert "visits" not in from_osi(to_osi(raw).document).model["facts"]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_the_pairs_are_written_for_every_database(dialect):
    sql = Engine(build(RAW), dialect=dialect).compile({"measures": ["back_in_72h", "cost_soon"], "by": list(KEYS), **AS_OF}).sql.upper()
    assert "RANGE" not in sql and "DISTINCT" in sql


@pytest.mark.parametrize(("pair", "error"), [
    ({"agg": "count", "where": "came > this.came"}, "no equality of the two rows"), ({"agg": "count", "where": f"{SAME} OR came > this.came"}, "no equality of the two rows"),
    ({"agg": "avg", "where": SAME}, "agg is one of"), ({"agg": "count", "expr": "cost", "where": SAME}, "takes no `expr`"), ({"agg": "sum", "where": SAME}, "expr is the value of the other row"),
    ({"agg": "count", "where": "patient = pr_patients.id"}, "reads pr_patients"), ({"agg": "min", "expr": "this.came", "where": SAME}, "value of the other row alone"),
    ({"agg": "count", "where": f"{SAME} AND next_came > this.came"}, "reads next_came, which the engine makes"), ({"agg": "count", "where": f"{SAME} AND came < {{as_of}}"}, "reads {as_of}")])
def test_pairs_refused(pair, error):
    raw = copy.deepcopy(RAW)
    raw["facts"]["visits"]["pairs"]["bad"] = pair
    with pytest.raises(ModelError, match=error):
        build(raw)


def test_a_table_without_a_key_needs_a_condition_no_row_meets_with_itself():
    raw = copy.deepcopy(RAW)
    raw["tables"]["pr_visits"] = {}
    raw["facts"]["visits"]["pairs"] = {"open_then": raw["facts"]["visits"]["pairs"]["open_then"]}
    raw["dimensions"], raw["measures"] = {"visit": {"table": "pr_visits"}}, {"visits": raw["measures"]["visits"]}
    with pytest.raises(ModelError, match="may hold between a row and itself, and pr_visits has no `key`"):
        build(raw)
    for part in ("cost <> this.cost", "came < this.came", "doctor = this.doctor AND doctor <> this.doctor"):
        raw["facts"]["visits"]["pairs"]["open_then"]["where"] = f"{SAME} AND {part}"
        assert build(raw).facts["visits"].pairs[0].where == f"{SAME} AND {part}"
