"""The nearest row that fits a condition, and the number of a row among those that fit (SEMANTICS section 1, docs/design/nearest-row.md). The
visits below are counted by hand; the plausible wrong ways give other numbers: the row beside whatever it is, a CASE that skips the
nearest row whose value is empty, the rows of the period alone."""
from __future__ import annotations

import copy

import pytest
from reference import Data, Evaluator

from maratus import Engine, ModelError, build

# visit, patient, arrived, left, ward, payer. Ward E is emergency, A beds; the kind of X is not known, and visit 7 has no ward.
# Patient 1 in order: 1 (E), 2 (X), 3 (E, no payer), 4 (A), 5 (E); patient 2: 6 (E), 7; visit 8 has no patient; visit 9 no date
VISITS = [(4, 1, "03-05 07:00", "03-05 08:00", "A", "c"), (1, 1, "03-01 08:00", "03-01 10:00", "E", "a"), (5, 1, "03-08 09:00", "03-08 10:00", "E", "d"),
          (2, 1, "03-01 20:00", "03-01 21:00", "X", "b"), (3, 1, "03-04 07:00", "03-05 07:00", "E", None), (7, 2, "03-03 08:00", "03-03 10:00", None, "f"),
          (6, 2, "03-02 08:00", "03-02 10:00", "E", "e"), (8, None, "03-02 08:00", "03-02 10:00", "E", "g"), (9, 1, None, None, "E", "h")]
EMERGENCY = {"where": "{kind} = 'emergency'"}
RAW: dict = {
    "name": "clinic", "tables": {"nr_visits": {"key": "visit"}, "nr_wards": {"key": "ward"}, "nr_patients": {"key": "id"}},
    "entity": {"table": "nr_patients", "key": "id", "anchor": "born"},
    "facts": {"visits": {"table": "nr_visits", "date": "arrived", "entity": "patient", "joins": {"nr_wards": "ward"},
                         "previous": {"before": {"expr": "visit", **EMERGENCY}, "payer_before": {"expr": "payer", "where": "ward = 'E'"},
                                      "payer_known": {"expr": "payer", "where": "ward = 'E'", "skip_empty": True}, "number_before": {"expr": "nth", **EMERGENCY}},
                         "next": {"next_emergency": {"expr": "arrived", **EMERGENCY}, "next_any": "arrived"},
                         "row_number": {"nth": {"per": "patient", **EMERGENCY}, "nth_any": "patient"}}},
    "dimensions": {"kind": {"table": "nr_wards"}, **{n: {"table": "nr_visits"} for n in ("visit", "before", "payer_before", "payer_known", "number_before", "nth")}},
    "measures": {"visits": {"fact": "visits", "agg": "count"}, "emergencies": {"fact": "visits", "agg": "count", "where": "{kind} = 'emergency'"},
                 "back_in_72h": {"fact": "visits", "agg": "count", "where": "{kind} = 'emergency' AND next_emergency < left_at + INTERVAL 72 HOUR"},
                 "any_in_72h": {"fact": "visits", "agg": "count", "where": "{kind} = 'emergency' AND next_any < left_at + INTERVAL 72 HOUR"},
                 "hours_back": {"fact": "visits", "agg": "avg", "expr": "(epoch(next_emergency) - epoch(left_at)) / 3600.0", "where": "{kind} = 'emergency'"},
                 "second": {"fact": "visits", "agg": "count", "where": "nth = 2"}},
}
AS_OF = {"as_of": "2026-03-31"}
ALL = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")


@pytest.fixture(scope="module")
def visits(con, backend):
    """(the rows of a request on the backend, the reference's); `raw` another model of the same tables."""
    def text(v: object) -> str:
        return "NULL" if v is None else str(v) if isinstance(v, int) else f"'{v}'"
    con.execute("CREATE OR REPLACE TABLE nr_visits AS SELECT * FROM (VALUES " + ", ".join(
        f"({n}, CAST({text(p)} AS INTEGER), {', '.join('CAST(NULL AS TIMESTAMP)' if x is None else f'TIMESTAMP {chr(39)}2026-{x}:00{chr(39)}' for x in (a, b))}, {text(w)}, {text(y)})"
        for n, p, a, b, w, y in VISITS) + ") v(visit, patient, arrived, left_at, ward, payer)")
    con.execute("CREATE OR REPLACE TABLE nr_wards AS SELECT * FROM (VALUES ('E', 'emergency'), ('A', 'beds'), ('X', NULL)) w(ward, kind)")
    con.execute("CREATE OR REPLACE TABLE nr_patients AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01')) p(id, born)")
    tables = backend.load(["nr_visits", "nr_wards", "nr_patients"])

    def both(q: dict, raw: dict | None = None) -> tuple[list[tuple], list[tuple]]:
        model = build(raw or RAW)
        got = backend.query(Engine(model, tables, dialect=backend.name).compile({**AS_OF, **q}).sql)
        return [tuple(r) for r in got], [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({**AS_OF, **q})]
    return both


def _with(**keys: object) -> dict:
    raw = copy.deepcopy(RAW)
    raw["facts"]["visits"].update(keys)
    return raw


def test_the_nearest_row_that_fits_is_read_whatever_stands_between(visits):
    """Before visit 4 the emergency visit is 3, whose payer is empty (the CASE with skip_empty says a, the payer of visit 1); before visit 3 it is 1, past
    visit 2, whose ward's kind is not known. Visits 2, 4 and 7 do not fit and have a visit before them all the same; 9, without a date, comes last."""
    q = {"measures": ["visits"], "by": ["visit", "before", "payer_before", "payer_known", "nth", "number_before"]}
    want = [(1, None, None, None, 1, None), (2, 1, "a", "a", None, 1), (3, 1, "a", "a", 2, 1), (4, 3, None, "a", None, 2), (5, 3, None, "a", 3, 2),
            (6, None, None, None, 1, None), (7, 6, "e", "e", None, 1), (8, None, None, None, None, None), (9, 5, "d", "d", None, 3)]
    rows = [(*r, 1) for r in want]
    assert visits(q) == (rows, rows)


def test_a_return_within_72_hours_is_the_next_emergency_visit(visits):
    """Left on the 1st at 10:00, back on the 4th at 07:00 (69 hours): visit 1, though visit 2 stands between; left on the 5th at 07:00, back on the 8th at 09:00 is
    74 hours: not visit 3. The next visit of any kind says three (1, 3, 6), the visits of the 1st alone none, as the 4th is outside the period."""
    q = {"measures": ["emergencies", "back_in_72h", "any_in_72h"]}
    assert visits(q)[0] == [(6, 1, 3)] == visits(q)[1]
    assert visits({"measures": ["hours_back"]}) == ([(71.5,)],) * 2                  # (69 + 74) / 2
    day = {**q, "period": ["2026-03-01", "2026-03-01"]}
    assert visits(day) == ([(1, 1, 1)],) * 2
    assert visits({**day, "as_of": "2026-03-03"}) == ([(1, 0, 1)],) * 2             # visit 3 is not known yet: no next row


def test_a_filter_and_a_period_take_rows_and_move_none(visits):
    q = {"measures": ["visits", "second"], "by": ["before"], "period": ["2026-03-04", "2026-03-05"]}
    assert visits(q) == ([(1, 1, 1), (3, 1, 0)],) * 2
    assert visits({**q, "filters": {"visit": [4]}})[0] == [(3, 1, 0)]


def test_the_row_before_a_row_without_a_date_is_the_last_one_known(visits):
    """Visit 9 of patient 1 has no date and stands last: as of 2 March the emergency before it is visit 1, as of 31 March visit 5. On the fact alone, by another
    date of it (the day the patient left), and up to the last day of data the model tells (3 March): the last row of the whole table (5) was read
    by the reference, and by the engine where the fact names no `next` and is read by another date or has a watermark."""
    alone = _with(dates={"left": "left_at"})
    del alone["facts"]["visits"]["next"]
    alone["measures"] = {"visits": alone["measures"]["visits"], "gone": {"fact": "visits", "agg": "count", "date": "left"}}
    marked = copy.deepcopy(alone)
    marked["facts"]["visits"]["watermark"] = "max(arrived) - INTERVAL 5 DAY"
    q = {"by": ["before"], "filters": {"visit": [9]}}
    for raw, measure, day, before in ((None, "visits", "2026-03-02", 1), (alone, "visits", "2026-03-02", 1), (alone, "gone", "2026-03-02", 1), (alone, "visits", "2026-03-31", 5),
                                      (marked, "visits", "2026-03-31", 1), (marked, "gone", "2026-03-31", 1)):
        got, want = visits({**q, "measures": [measure], "as_of": day}, raw)
        assert got == want == [(before, 1)], (measure, day, got, want)


def test_the_rows_of_one_moment_stand_in_the_order_of_ties(visits):
    """Every row of patient 1 at one moment, by the visit's number from the last: 9 (emergency), 5 (emergency), 4, 3, 2, 1."""
    raw = _with(date="CAST(date_trunc('year', coalesce(arrived, TIMESTAMP '2026-01-01')) AS DATE)", ties=["visit desc"], next=None)
    raw["measures"] = {"visits": RAW["measures"]["visits"]}
    q = {"measures": ["visits"], "by": ["visit", "before", "nth"], "filters": {"visit": [1, 2, 3, 4, 5, 9]}}
    assert visits(q, raw) == ([(1, 3, 4, 1), (2, 3, None, 1), (3, 5, 3, 1), (4, 5, None, 1), (5, 9, 2, 1), (9, None, 1, 1)],) * 2


def test_a_row_is_never_its_own_nearest_row_whatever_order_a_moment_has(con, backend):
    """Sixty rows of two keys on five days, twelve to a day, every third fits, and nothing orders the rows of one day: which is the nearest is not defined, but it is another
    row. Each window ordering them for itself gave ten rows that were their own row before or after."""
    con.execute("CREATE OR REPLACE TABLE nr_tied AS SELECT CAST(i AS INTEGER) AS id, CAST(i % 2 AS INTEGER) AS who, DATE '2026-03-01' + CAST((i * 7919) % 5 AS INTEGER) AS day, "
                "CAST(i % 3 AS INTEGER) AS kind FROM range(60) t(i)")
    fits = {"expr": "id", "where": "kind = 0"}
    last = {"expr": "CASE WHEN kind = 0 THEN id END", "skip_empty": True}
    raw = {"name": "tied", "tables": {"nr_tied": {"key": "id"}},
           "facts": {"tied": {"table": "nr_tied", "date": "day", "previous_per": "who", "previous": {"before": fits, "last": last}, "next": {"after": fits}}},
           "measures": {"itself": {"fact": "tied", "agg": "count", "where": "before = id OR after = id OR last = id"}}}
    rows = backend.query(Engine(build(raw), backend.load(["nr_tied"]), dialect=backend.name).compile({"measures": ["itself"], **AS_OF}).sql)
    assert [tuple(r) for r in rows] == [(0,)]


def test_the_row_before_of_the_same_day_reads_the_days_of_the_request_alone(con, visits):
    """`previous_per: [patient, day]`: visit 2 comes after 1 on the 1st; no other visit has one before it that day. The statement reads no day but those asked for; with the
    patient alone it reads what came before them, and no day after."""
    raw = _with(previous={"before": {"expr": "visit", **EMERGENCY}}, row_number={"nth": {"per": ["patient", "day"], **EMERGENCY}}, previous_per=["patient", "day"], date="day", time="arrived", next=None)
    con.execute("ALTER TABLE nr_visits ADD COLUMN IF NOT EXISTS day DATE")
    con.execute("UPDATE nr_visits SET day = CAST(arrived AS DATE)")
    raw["measures"] = {"visits": RAW["measures"]["visits"]}
    raw["dimensions"] = {n: RAW["dimensions"][n] for n in ("kind", "visit", "before", "nth")}
    model = build(raw)
    q = {"measures": ["visits"], "by": ["visit", "before", "nth"], "period": ["2026-03-01", "2026-03-04"], **AS_OF}
    want = [(1, None, 1, 1), (2, 1, None, 1), (3, None, 1, 1), (6, None, 1, 1), (7, None, None, 1), (8, None, None, 1)]
    engine = Engine(model, con=con)
    assert [tuple(r) for r in engine.run(q).rows] == want == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer(q)]

    def inside(sql: str) -> str:
        return sql.split("AS __fits0", 1)[1].split("AS __p", 1)[0]
    assert "2026-03-01" in inside(engine.compile(q).sql) and "2026-03-05" in inside(engine.compile(q).sql)
    raw["facts"]["visits"]["previous_per"] = "patient"
    alone = Engine(build(raw), con=con)
    assert "2026-03-01" not in inside(alone.compile(q).sql) and "2026-03-05" in inside(alone.compile(q).sql)
    assert [r[1] for r in alone.run(q).rows] == [None, 1, 1, None, 6, None]
    assert " OVER (" not in alone.compile({"measures": ["visits"], "by": ["kind"], **AS_OF}).sql       # nobody reads them: no window


def test_a_ward_written_twice_numbers_no_visit_twice(con, visits):
    """The ward E twice in its table: patient 1 has three emergency visits with a date, not six, on the rows themselves, in a table of groups made of them and in the values."""
    con.execute("CREATE OR REPLACE TABLE nr_twice AS SELECT * FROM nr_wards UNION ALL SELECT * FROM nr_wards WHERE ward = 'E'")
    raw = _with(joins={"nr_twice": "ward"})
    raw["tables"] = {"nr_visits": {"key": "visit"}, "nr_twice": {"key": "ward"}, "nr_patients": {"key": "id"},
                     "per_patient": {"groups": {"of": "visits", "per": "patient", "columns": {"emergencies": {"agg": "max", "expr": "nth"}, "rows": {"agg": "count"}}}}}
    del raw["facts"]["visits"]["next"]
    raw["facts"]["grouped"] = {"table": "per_patient"}
    raw["dimensions"] = {"kind": {"table": "nr_twice"}, "nth": {"table": "nr_visits"}, "patient": {"table": "per_patient"}}
    raw["measures"] = {"last": {"fact": "visits", "agg": "max", "expr": "nth"}, "visits": {"fact": "visits", "agg": "count"},
                       "most": {"fact": "grouped", "agg": "sum", "expr": "emergencies"}, "all_rows": {"fact": "grouped", "agg": "sum", "expr": "rows"}}
    engine = Engine(build(raw), con=con)
    assert engine.run({"measures": ["last", "visits"], **AS_OF}).rows == ((3, 9),)
    assert engine.run({"measures": ["most", "all_rows"], "by": ["patient"], **AS_OF}).rows == ((1, 3, 6), (2, 1, 2))
    assert engine.values("nth") == [(1, 2), (2, 1), (3, 1)]


def test_what_reads_the_model_beside_a_request_knows_the_condition(con, visits):
    """`check`, the values of such a dimension, a map to other column names, an OSI document read back untrusted."""
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    raw = _with(previous={"payer_before": {"expr": "payer", "where": "ward = 'E'"}}, row_number={"nth": {"per": ["patient"], "where": "ward = 'E'"}}, previous_per=["patient"], next=None)
    raw["dimensions"] = {n: RAW["dimensions"][n] for n in ("visit", "payer_before", "nth")}
    raw["measures"] = {"visits": RAW["measures"]["visits"]}
    q = {"measures": ["visits"], "by": ["visit", "payer_before", "nth"], **AS_OF}
    engine = Engine(build(raw), con=con)
    want = engine.run(q).rows
    assert engine.check().ok, str(engine.check())
    assert engine.values("payer_before") == [("a", 2), ("d", 1), ("e", 1)]
    con.execute("CREATE OR REPLACE TABLE nr_stays AS SELECT * RENAME (ward AS unit, patient AS person, payer AS paid_by) FROM nr_visits")
    mapped, _ = apply_map(raw, {"nr_visits": "nr_stays", "nr_visits.ward": "unit", "nr_visits.patient": "person", "nr_visits.payer": "paid_by"})
    assert Engine(build(mapped), con=con).run(q).rows == want == Engine(build(from_osi(to_osi(raw).document).model), con=con).run(q).rows
    raw["facts"]["visits"]["row_number"]["nth"]["where"] = "ward = (SELECT max(content) FROM read_text('secret'))"
    assert "visits" not in from_osi(to_osi(raw).document).model["facts"]


@pytest.mark.parametrize("dialect", ALL)
def test_the_nearest_row_is_written_for_every_database(dialect):
    sql = Engine(build(RAW), dialect=dialect).compile({"measures": ["back_in_72h", "hours_back", "second"], "by": ["before", "payer_known", "number_before"], **AS_OF}).sql.upper()
    assert "IGNORE NULLS" not in sql and "__FITS0" in sql.replace('"', "")


@pytest.mark.parametrize(("keys", "error"), [
    ({"previous": {"x": {"expr": "visit", "where": ""}}}, "where is the condition of the rows"), ({"previous": {"x": {"expr": "visit", "where": "{kin} = 'a'"}}}, "unknown dimension kin"),
    ({"previous": {"x": {"expr": "visit", "where": "nr_wards.kind = 'a'"}}}, "reads nr_wards"), ({"previous": {"x": {"expr": "visit", "where": "arrived < {as_of}"}}}, "reads {as_of}"),
    ({"previous": {"x": {"expr": "visit", "where": "{before} = 1"}, "before": "visit"}}, "not a dimension of a table"), ({"previous": {"x": {"expr": "visit", "where": "nth_any = 1"}}}, "reads nth_any, which a row has only once"),
    ({"row_number": {"nth": {"per": "patient"}}}, "without a condition the columns alone"), ({"row_number": {"nth": {"where": "ward = 'E'"}}}, "`per` names the columns"),
    ({"previous_per": ["patient", "patient"]}, "a list of distinct columns")])
def test_conditions_refused(keys, error):
    with pytest.raises(ModelError, match=error):
        build(_with(**keys))
