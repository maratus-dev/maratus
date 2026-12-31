"""The order of events (SEMANTICS section 1, docs/design/order-of-events.md): the rows of one moment ordered by a fact's
`ties`, and what a row reads of the rows beside it. The log below is counted by hand; its rows are written in an order that
is not theirs, and each reader's plausible wrong answer (the rows as written, a tie by value) gives other numbers."""
from __future__ import annotations

import copy
import re

import pytest
from reference import Data, Evaluator

from maratus import Engine, ModelError, build

# event, ticket, minute, version, group, cost. Ticket 1 in order: a, then b and c of one moment by their version, d (no group), e.
# Ticket 2, all at one moment: h and f have one version, the greater cost first; g has none, so it comes after both
LOG = [("c", 1, "10:00", 3, "desk", 4), ("e", 1, "12:00", 5, "db", 16), ("b", 1, "10:00", 2, "net", 2), ("g", 2, "09:00", None, "app", 64),
       ("a", 1, "09:00", 1, "desk", 1), ("f", 2, "09:00", 7, "net", 32), ("d", 1, "11:00", 4, None, 8), ("h", 2, "09:00", 7, "db", 128)]
TIES = ["version", "cost desc"]
RAW: dict = {
    "name": "tickets", "tables": {"oe_tickets": {"key": "id"}, "oe_log": {"key": "event"},
                                  "ends": {"groups": {"of": "log", "per": "ticket", "columns": {"came": {"agg": "first", "expr": "event"}, "went": {"agg": "last", "expr": "event"}}}}},
    "entity": {"table": "oe_tickets", "key": "id", "anchor": "opened"},
    "facts": {"log": {"table": "oe_log", "date": "moment", "entity": "ticket", "ties": TIES, "previous": {"cost_before": "cost", "grp_before": "grp"},
                      "next": {"cost_after": "cost"}, "row_number": {"nth": "ticket", "nth_in_group": ["ticket", "grp"]}},
              "holds": {"table": "oe_log", "from": "moment", "until_next": "ticket", "entity": "ticket", "ties": TIES},
              "groups": {"changes": {"of": "log", "key": "ticket", "value": "grp"}},
              "ended": {"table": "ends"}, "tickets": {"table": "oe_tickets", "date": "opened", "entity": "id"}},
    "dimensions": {"event": {"table": "oe_log"}, "came": {"table": "ends"}, "went": {"table": "ends"}, "ticket": {"table": "oe_tickets", "expr": "id"}, "group_now": {"table": "groups", "expr": "grp"},
                   "from_group": {"table": "oe_log", "expr": "grp_before"}, "to_group": {"table": "oe_log", "expr": "grp"}, "nth": {"table": "oe_log"},
                   "nth_in_group": {"facts": {"log": "nth_in_group"}}, "third_group": {"fact": "log", "expr": "grp", "take": "first", "where": "nth = 3"},
                   "first_group": {"fact": "log", "expr": "grp", "take": "first"}, "last_group": {"fact": "log", "expr": "grp", "take": "last"}},
    "measures": {"moved": {"fact": "log", "agg": "count", "where": "grp_before <> grp"}, "third": {"fact": "log", "agg": "sum", "expr": "cost", "where": "nth = 3"},
                 "before": {"fact": "log", "agg": "sum", "expr": "cost_before"}, "after": {"fact": "log", "agg": "sum", "expr": "cost_after"},
                 "events": {"fact": "log", "agg": "count"}, "tickets": {"fact": "tickets", "agg": "count"}, "ended": {"fact": "ended", "agg": "count"},
                 "held": {"fact": "holds", "agg": "sum", "expr": "cost", "read": "closing"}, "entered": {"fact": "groups", "agg": "count", "read": "started"}},
}
AS_OF = {"as_of": "2026-03-31"}


@pytest.fixture(scope="module")
def log(con, backend):
    """(the rows of a request on the backend, the reference's) over the log; `raw` another model of it."""
    con.execute("CREATE OR REPLACE TABLE oe_tickets AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-01')) t(id, opened)")
    con.execute("CREATE OR REPLACE TABLE oe_log AS SELECT * FROM (VALUES " + ", ".join(
        f"('{e}', {t}, TIMESTAMP '2026-03-05 {at}:00', {'NULL' if v is None else v}, {'NULL' if g is None else f'{chr(39)}{g}{chr(39)}'}, {c})"
        for e, t, at, v, g, c in LOG) + ") l(event, ticket, moment, version, grp, cost)")
    tables = backend.load(["oe_tickets", "oe_log"])

    def both(q: dict, raw: dict | None = None) -> tuple[list[tuple], list[tuple]]:
        model = build(raw or RAW)
        got = backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)
        return [tuple(r) for r in got], [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
    return both


def _with(**facts: dict) -> dict:
    raw = copy.deepcopy(RAW)
    for f, keys in facts.items():
        raw["facts"][f].update(keys)
        raw["facts"][f] = {k: v for k, v in raw["facts"][f].items() if v is not None}
    return raw


# --- ties: the order of the rows of one moment -------------------------------------------------------------------------

def test_the_rows_of_one_moment_stand_in_the_order_the_fact_states(log):
    """The costs before and after each event along a b c d e and h f g, whatever a request's filters leave."""
    want = [("a", None, 2), ("b", 1, 4), ("c", 2, 8), ("d", 4, 16), ("e", 8, None), ("f", 128, 64), ("g", 32, None), ("h", None, 32)]
    q = {"measures": ["before", "after"], "by": ["event"]}
    assert log(q) == (want, want)
    assert log({**q, "filters": {"event": ["c", "g"]}}) == ([want[2], want[6]],) * 2


def test_the_first_and_the_last_value_read_the_same_order(log):
    """Ticket 2's three groups of one moment: h (db) is the first, g (app) the last; by the value it would be app and net. Its own `ties` win."""
    q = {"measures": ["tickets"], "by": ["ticket", "first_group", "last_group"]}
    assert log(q) == ([(1, "desk", "db", 1), (2, "db", "app", 1)],) * 2
    raw = copy.deepcopy(RAW)
    raw["dimensions"]["last_group"]["ties"] = "cost"         # as written: the smallest cost of the last moment, f
    assert log(q, raw) == ([(1, "desk", "db", 1), (2, "db", "net", 1)],) * 2


def test_a_table_of_groups_without_an_order_reads_the_same_order(log):
    """The first and the last event of each ticket: a and e, h and g."""
    assert log({"measures": ["ended"], "by": ["came", "went"]}) == ([("a", "e", 1), ("h", "g", 1)],) * 2


def test_a_fact_of_changes_takes_the_last_row_of_a_moment(log):
    """At 10:00 ticket 1 went to net and back to desk: desk holds after it, so no row starts; ticket 2 ends its moment in app. With
    `pick: max` the greatest name counts: net at 10:00 and for ticket 2."""
    q = {"measures": ["entered"], "by": ["ticket", "group_now"]}
    assert log(q) == ([(1, "db", 1), (1, "desk", 1), (1, None, 1), (2, "app", 1)],) * 2
    raw = _with(groups={"changes": {"of": "log", "key": "ticket", "value": "grp", "pick": "max"}})
    assert log(q, raw) == ([(1, "db", 1), (1, "desk", 1), (1, "net", 1), (1, None, 1), (2, "net", 1)],) * 2


def test_a_row_that_holds_until_the_next_one_reads_the_same_order(log):
    """At the end of the day e and g hold; without `ties` any of ticket 2's three rows could."""
    assert log({"measures": ["held"], "by": ["ticket"]}) == ([(1, 16), (2, 64)],) * 2


# --- values of the rows around a row, as dimensions; the number of a row within its key ----------------------------------

def test_a_row_without_a_key_ends_no_row_and_is_ended_by_none(con, backend):
    """Two rows without a value of `k`, of 5 and 7, and two of key 1, 10 until 5 January and 20 after it. On the 10th three rows hold 32; when a row of nobody ends another's,
    two hold 27. Customer 1 has both rows of nobody: on the 4th two are in force and the later one is read."""
    con.execute("CREATE OR REPLACE TABLE oe_people AS SELECT * FROM (VALUES (1), (2)) p(id)")
    con.execute("CREATE OR REPLACE TABLE oe_holds AS SELECT * FROM (VALUES (1, NULL, DATE '2026-01-01', 5), (1, NULL, DATE '2026-01-03', 7), "
                "(2, 1, DATE '2026-01-02', 10), (2, 1, DATE '2026-01-05', 20)) h(person, k, since, v)")
    con.execute("CREATE OR REPLACE TABLE oe_bought AS SELECT * FROM (VALUES (1, DATE '2026-01-02'), (1, DATE '2026-01-04'), (2, DATE '2026-01-04')) b(person, day)")
    raw = {"name": "nobody", "entity": {"table": "oe_people", "key": "id"},
           "facts": {"holds": {"table": "oe_holds", "from": "since", "until_next": "k", "entity": "person"}, "bought": {"table": "oe_bought", "date": "day", "entity": "person"}},
           "dimensions": {"value_now": {"fact": "holds", "expr": "v"}, "at_once": {"fact": "holds", "agg": "count"}},
           "measures": {"rows_held": {"fact": "holds", "agg": "count"}, "held": {"fact": "holds", "agg": "sum", "expr": "v"}, "ended": {"fact": "holds", "agg": "count", "read": "ended"},
                        "days_held": {"fact": "holds", "agg": "sum", "read": "duration", "unit": "days"}, "bought": {"fact": "bought", "agg": "count"}}}
    model, tables = build(raw), backend.load(["oe_people", "oe_holds", "oe_bought"])
    engine = Engine(model, tables, dialect=backend.name)

    def both(q: dict) -> list[tuple]:
        q = {"period": ["2026-01-01", "2026-01-10"], "as_of": "2026-01-31", **q}
        got = [tuple(r) for r in backend.query(engine.compile(q).sql)]
        assert sorted(got, key=str) == sorted((tuple(r) for r in Evaluator(model, con, Data(model, con)).answer(q)), key=str)
        return got
    assert both({"measures": ["rows_held", "held", "ended", "days_held"]}) == [(3, 32, 1, 10 + 8 + 3 + 6)]
    assert sorted(both({"measures": ["bought"], "by": ["value_now", "at_once"]})) == [(5, 1, 1), (7, 2, 1), (10, 1, 1)]
    con.execute("INSERT INTO oe_holds VALUES (2, NULL, DATE '2026-01-03', 1)")                  # two of nobody start at one moment, and neither ends the other
    assert not [n for n in Engine(model, con=con).check().notes if "same moment" in n]


def test_the_steps_from_group_to_group(log):
    """Along a b c d e: desk to net, net to desk, desk to none, none to db; along h f g: db to net, net to app. A filter takes steps, it
    makes none: from net alone are two, whatever the filter leaves of the rows before."""
    q = {"measures": ["events"], "by": ["from_group", "to_group"]}
    steps = [("db", "net", 1), ("desk", "net", 1), ("desk", None, 1), ("net", "app", 1), ("net", "desk", 1), (None, "db", 2), (None, "desk", 1)]
    assert log(q) == (steps, steps)            # none to db twice: h is ticket 2's first event, e comes after an event without a group
    assert log({**q, "filters": {"from_group": ["net"]}}) == (steps[3:5],) * 2
    assert log({"measures": ["moved"], "filters": {"to_group": ["desk"]}}) == ([(1,)],) * 2


def test_the_number_of_an_event_among_those_of_its_ticket(log):
    """Before any filter: the third event of ticket 1 is c, of ticket 2 g; with d and e cut off by as_of nothing before them moves."""
    q = {"measures": ["events", "third"], "by": ["event", "nth", "nth_in_group"]}
    want = [("a", 1, 1, 1, 0), ("b", 2, 1, 1, 0), ("c", 3, 2, 1, 4), ("d", 4, None, 1, 0), ("e", 5, 1, 1, 0), ("f", 2, 1, 1, 0), ("g", 3, 1, 1, 64), ("h", 1, 1, 1, 0)]
    got = log(q)
    assert [(*r[:4], r[4] or 0) for r in got[0]] == want and got[0] == got[1]
    assert log({"measures": ["events"], "by": ["nth"], "filters": {"event": ["c", "g", "f"]}}) == ([(2, 1), (3, 2)],) * 2
    assert log({"measures": ["tickets"], "by": ["third_group"]}) == ([("app", 1), ("desk", 1)],) * 2       # a value on the n-th row


def test_a_number_in_bins_and_on_another_date_of_the_fact(log):
    """The first event, then the second to the third, then the rest; a measure that follows another date of the log reads the same numbers."""
    raw = _with(log={"dates": {"booked": "moment + INTERVAL 1 DAY"}})
    raw["dimensions"]["nth_bin"] = {"table": "oe_log", "expr": "nth", "bins": [1, 2, 4]}
    raw["measures"]["booked"] = {"fact": "log", "date": "booked", "agg": "count"}
    assert log({"measures": ["events", "booked"], "by": ["nth_bin"]}, raw) == ([(1, 2, 2), (2, 4, 4), (4, 2, 2)],) * 2


# day, weight of one patient: empty at first, between two values and at the end; the value of a day is not its own last known one
WEIGHTS = [(5, 82), (1, None), (4, None), (2, 80), (6, None), (3, None), (7, 81)]


def test_the_last_known_value_skips_the_empty_ones(con, backend):
    """Before each day: none, none, 80, 80, 80, 82, 82; after it 80, 82, 82, 82, 81, 81, none. The row beside gives 80 only on the 3rd. As of
    the 5th the 81 of the 7th is not known; a filter on days takes none of the days before."""
    con.execute("CREATE OR REPLACE TABLE oe_weights AS SELECT * FROM (VALUES " + ", ".join(
        f"({n}, DATE '2026-03-0{n}', 7, CAST({'NULL' if w is None else w} AS INTEGER))" for n, w in WEIGHTS) + ") w(n, day, who, weight)")
    value = {"expr": "weight", "skip_empty": True}
    raw = {"name": "weights", "tables": {"oe_weights": {"key": "n"}},
           "facts": {"weighed": {"table": "oe_weights", "date": "day", "previous_per": "who", "previous": {"known": value, "beside": "weight"}, "next": {"next_known": value}}},
           "dimensions": {"n": {"table": "oe_weights"}, "known": {"table": "oe_weights"}},
           "measures": {n: {"fact": "weighed", "agg": "sum", "expr": e} for n, e in (("before", "known"), ("beside", "beside"), ("after", "next_known"), ("gain", "weight - known"))}}
    model, tables = build(raw), backend.load(["oe_weights"])

    def rows(q: dict, dialect: str = backend.name) -> list[tuple]:
        return [tuple(r) for r in backend.query(Engine(model, tables, dialect=dialect).compile(q).sql)]
    q = {"measures": ["before", "beside", "after", "gain"], "by": ["n"]}
    want = [(1, None, None, 80, None), (2, None, None, 82, None), (3, 80, 80, 82, None), (4, 80, None, 82, None), (5, 80, None, 81, 2), (6, 82, 82, 81, None), (7, 82, None, None, -1)]
    assert rows({**q, **AS_OF}) == want == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**q, **AS_OF})]
    assert rows({**q, **AS_OF, "filters": {"n": [4, 7]}}) == [want[3], want[6]]
    assert [r[3] for r in rows({**q, "as_of": "2026-03-05"})] == [80, 82, 82, 82, None]
    assert rows({"measures": ["beside"], "by": ["known"], **AS_OF}) == [(80, 80), (82, 82), (None, None)]
    for dialect in ("postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        assert "IGNORE" not in Engine(model, dialect=dialect).compile({**q, **AS_OF}).sql.upper()
    with pytest.raises(ModelError, match="skip_empty is true"):
        build({**raw, "facts": {"weighed": {**raw["facts"]["weighed"], "previous": {"known": {"expr": "weight", "skip_empty": "yes"}}}}})


def test_a_value_beside_reads_the_number_of_that_row(log):
    """The events at the desk before each one: none before a, 1 before b and c, 2 before d and e (c is the desk's second); ticket 2 never had one. The place of the
    row before: 1 to 4 after a, 1 and 2 after h. The number is that row's own: read on the row itself the desk's count before c would be 2."""
    raw = _with(log={"previous": {"desk_before": {"expr": "CASE WHEN grp = 'desk' THEN nth_in_group END", "skip_empty": True}, "nth_before": "nth"},
                     "next": {"cost_after": "cost", "nth_after": {"expr": "nth"}}})
    raw["measures"] = {n: {"fact": "log", "agg": "sum", "expr": n} for n in ("desk_before", "nth_before", "nth_after")}
    raw["dimensions"] = {"event": {"table": "oe_log"}}
    del raw["facts"]["groups"]
    q = {"measures": ["desk_before", "nth_before", "nth_after"], "by": ["event"]}
    want = [("a", None, None, 2), ("b", 1, 1, 3), ("c", 1, 2, 4), ("d", 2, 3, 5), ("e", 2, 4, None), ("f", None, 1, 3), ("g", None, 2, None), ("h", None, None, 2)]
    assert log(q, raw) == (want, want)
    halves = copy.deepcopy(raw)          # the same log as a union of two tables: the number is no column to add to it
    columns = {"columns": {"at_group": "grp"}}
    halves["tables"]["halved"] = {"union": {"columns": ["event", "ticket", "moment", "version", "at_group", "cost"],
                                          "parts": {"one": {"table": "oe_log", "where": "event < 'd'", **columns}, "two": {"table": "oe_log", "where": "event >= 'd'", **columns}}}}
    fact = halves["facts"].pop("log")
    fact["previous"]["desk_before"]["expr"] = "CASE WHEN at_group = 'desk' THEN nth_in_group END"
    halves["facts"] = {"log": {**fact, "table": "halved", "row_number": {"nth": "ticket", "nth_in_group": ["ticket", "at_group"]}}}
    halves["tables"] = {t: halves["tables"][t] for t in ("oe_tickets", "oe_log", "halved")}
    halves["dimensions"] = {"event": {"table": "halved"}}
    assert log(q, halves) == (want, want)
    for dialect in ("postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        assert "NTH_IN_GROUP" in Engine(build(raw), dialect=dialect).compile({**q, **AS_OF}).sql.upper()


def test_rows_without_a_date_or_a_key_have_no_number_and_move_none(con, backend):
    con.execute("CREATE OR REPLACE TABLE oe_visits AS SELECT * FROM (VALUES (1, 7, NULL), (2, 7, DATE '2026-03-02'), (3, 7, DATE '2026-03-01'), "
                "(4, NULL, DATE '2026-03-01')) v(id, who, day)")
    raw = {"name": "visits", "tables": {"oe_visits": {"key": "id"}}, "facts": {"visits": {"table": "oe_visits", "date": "day", "row_number": {"nth": "who"}}},
           "dimensions": {"id": {"table": "oe_visits"}, "nth": {"table": "oe_visits"}}, "measures": {"visits": {"fact": "visits", "agg": "count"}}}
    model = build(raw)
    q = {"measures": ["visits"], "by": ["id", "nth"], **AS_OF}
    got = [tuple(r) for r in backend.query(Engine(model, backend.load(["oe_visits"]), dialect=backend.name).compile(q).sql)]
    assert got == [(1, None, 1), (2, 2, 1), (3, 1, 1), (4, None, 1)] == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer(q)]


def test_a_map_and_an_untrusted_document_carry_the_keys(con, log):
    """The same log with other column names gives the same steps; read back from an OSI document untrusted too, and SQL that reads a file is left out."""
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    raw = copy.deepcopy(RAW)
    raw["facts"]["log"]["previous"]["last_group"] = {"expr": "grp", "skip_empty": True}
    raw["dimensions"]["last_known"] = {"table": "oe_log", "expr": "last_group"}
    q = {"measures": ["events", "third"], "by": ["last_known", "to_group", "nth"], **AS_OF}
    want = Engine(build(raw), con=con).run(q).rows
    con.execute("CREATE OR REPLACE TABLE oe_history AS SELECT * RENAME (grp AS team, version AS revision, ticket AS number) FROM oe_log")
    mapped, _ = apply_map(raw, {"oe_log": "oe_history", "oe_log.grp": "team", "oe_log.version": "revision", "oe_log.ticket": "number"})
    assert Engine(build(mapped), con=con).run(q).rows == want == Engine(build(from_osi(to_osi(raw).document).model), con=con).run(q).rows
    raw["facts"]["log"]["ties"] = "(SELECT max(content) FROM read_text('secret'))"
    assert "log" not in from_osi(to_osi(raw).document).model["facts"]


def test_what_reads_the_model_beside_a_request_knows_the_values(con, log):
    """The values of such a dimension, a filter value no row has (a note) and `check`."""
    engine = Engine(build(RAW), con=con)
    assert engine.values("from_group") == [("desk", 2), ("net", 2), ("db", 1)]
    assert engine.check().ok, str(engine.check())
    notes = engine.run({"measures": ["events"], "filters": {"from_group": ["nett"]}, **AS_OF}).notes
    assert any("nett" in str(n) for n in notes), notes


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_the_order_of_a_moment_is_written_for_every_database(dialect):
    engine = Engine(build(RAW), dialect=dialect)
    for q in ({"measures": ["before", "after"], "by": ["event"]}, {"measures": ["tickets"], "by": ["first_group", "last_group"]}, {"measures": ["entered", "held"]}):
        sql = engine.compile({**AS_OF, **q}).sql
        assert "ROW_NUMBER()" in engine.compile({**AS_OF, "measures": ["moved", "third"], "by": ["from_group", "nth_in_group", "third_group"], "filters": {"nth": [3]}}).sql.upper()
        # whether the version is empty is a key of its own, so no database's place for NULLs decides; a NULLS LAST a translation adds after DESC changes nothing then
        assert re.search(r"version\)? IS NULL THEN 1 ELSE 0 END", sql), (dialect, q)


def test_check_says_which_rows_ties_leave_unordered(con, log):
    """Without `ties` b and c, f, g and h share their moments; by the version alone f and h do; by both keys none."""
    for ties, left in ((None, 5), ("version", 2), (TIES, 0)):
        notes = [n for n in Engine(build(_with(log={"ties": ties}, groups={"changes": {"of": "log", "key": "ticket", "value": "grp", "pick": "max"}})), con=con).check().notes
                 if n.startswith("fact log:") and "previous row" in n]
        assert [n.split()[2] for n in notes] == ([str(left)] if left else []), (ties, notes)


@pytest.mark.parametrize(("fact", "keys", "error"), [
    ("log", {"ties": "{ticket}"}, "ties reads {ticket}"), ("log", {"ties": [3]}, "ties is SQL on a row"), ("log", {"ties": "oe_tickets.id"}, "reads oe_tickets"),
    ("log", {"date": None, "previous": None, "next": None}, "has no day: `ties`"), ("groups", {"ties": "grp"}, "`ties` does not go with `changes`"),
    ("log", {"ties": None}, "`ties: event_id` on log"), ("log", {"row_number": {"nth": []}}, "the column whose rows are numbered"),
    ("log", {"row_number": {"cost_after": "ticket"}}, "give each a name of its own"), ("groups", {"row_number": {"n": "event"}}, "is no column of the derived table"),
    ("log", {"row_number": {"nth": "ticket"}, "date": None, "previous": None, "next": None, "ties": None}, "has no day: `row_number`")])
def test_ties_refused(fact, keys, error):
    with pytest.raises(ModelError, match=error):
        build(_with(**{fact: keys}))
