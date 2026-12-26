"""Rows of totals inside a fact's table (`stored_totals`, `needs_one`; SEMANTICS section 1, "Rows of several kinds"). The first tests are
counted by hand on nine rows; the drawn ones against the reference evaluator."""
from __future__ import annotations

import copy
import datetime as dt
import random
from types import SimpleNamespace

import duckdb
import pytest
import yaml
from drawn_parts import EXAMPLES, run_part
from hypothesis import event
from hypothesis import strategies as st
from reference import Data
from test_differential import compare

from maratus import Engine, ModelError, build
from maratus.errors import Conflict
from maratus.osi import to_osi
from maratus.profile_file import load_profile, save_profile

AS_OF = "2023-12-31"
HAND = {
    "name": "schools",
    "facts": {"scores": {"table": "scores", "date": "day", "stored_totals": {"grade": "All Grades", "pupils": "All Pupils"}}},
    "dimensions": {"grade": {"table": "scores"}, "pupils": {"table": "scores"},
                   "stage": {"table": "scores", "expr": "CASE WHEN grade IN ('3', '4') THEN 'primary' ELSE 'middle' END"}},
    "measures": {"tested": {"fact": "scores", "agg": "sum", "expr": "tested"}, "best": {"fact": "scores", "agg": "max", "expr": "score"},
                 "mean_score": {"fact": "scores", "agg": "avg", "expr": "score"},
                 "grades": {"fact": "scores", "agg": "count_distinct", "expr": "grade"},
                 "grade_3": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "grade = '3'"},
                 "all_named": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "grade = 'All Grades' AND pupils IN ('All Pupils')"},
                 "parts_named": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "grade <> 'All Grades'"}},
    "modifiers": {"girls": {"filters": {"pupils": ["girls"]}}, "whole": {"filters": {"grade": ["All Grades"]}}},
}
# One school and year. Eighth grade has too few pupils: its rows are withheld, its pupils are in the totals only.
#              grade 3   grade 4   All Grades
#   girls         4         9         15
#   boys          6        11         20
#   All Pupils   10        20         35
# The pupils tested: 35. Every row added up: 130 (65 with one of the two columns fixed). The rows that are no totals: 30, which loses the eighth grade.
ROWS = """('3', 'girls', 4, 60.0), ('4', 'girls', 9, 70.0), ('All Grades', 'girls', 15, 64.0), ('3', 'boys', 6, 50.0), ('4', 'boys', 11, 40.0),
          ('All Grades', 'boys', 20, 48.0), ('3', 'All Pupils', 10, 54.0), ('4', 'All Pupils', 20, 53.5), ('All Grades', 'All Pupils', 35, 55.0)"""


def _con(rows: str = ROWS) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE scores AS SELECT DATE '2023-04-01' AS day, * FROM (VALUES {rows}) t(grade, pupils, tested, score)")
    return con


@pytest.fixture(scope="module")
def ask():
    engine = Engine(build(copy.deepcopy(HAND)), con=_con())
    return lambda q: engine.run({"as_of": AS_OF, **q})


def _said(answer, code: str = "STORED_TOTALS") -> str:
    (note,) = [n for n in answer.notes if n.code == code]
    return str(note)


def test_a_measure_that_names_no_column_reads_the_total_of_each(ask):
    got = ask({"measures": ["tested", "mean_score", "best", "grades", "grade_3", "all_named", "parts_named"]})
    assert list(got.rows) == [(35, 55.0, 55.0, 2, 10, 35, 30)]
    assert "tested, mean_score, best, all_named read 'All Grades' of grade; 'All Pupils' of pupils" in _said(got)


def test_by_a_column_its_parts_and_the_total_row_reads_the_total(ask):
    got = ask({"measures": ["tested", "tested@share(grade)"], "by": ["grade"], "totals": True})
    assert [(*r[:2], round(r[2], 6), r[3]) for r in got.rows] == [("3", 10, round(10 / 35, 6), False), ("4", 20, round(20 / 35, 6), False), (None, 35, 1, True)]
    assert "a total row reads 'All Grades' itself" in _said(got)
    both = ask({"measures": ["tested"], "by": ["grade", "pupils"], "subtotals": True, "totals": True, "sort": [["tested", "asc"]]})
    assert {r[:3] for r in both.rows} == {("3", "girls", 4), ("3", "boys", 6), ("3", None, 10), ("4", "girls", 9), ("4", "boys", 11), ("4", None, 20), (None, None, 35)}
    assert list(ask({"measures": ["tested", "tested@total(stage)"], "by": ["stage"]}).rows) == [("primary", 30, 35)]


def test_a_condition_on_the_column_keeps_the_parts_or_the_one_total_it_names(ask):
    def one(filters: dict) -> int:
        ((n,),) = ask({"measures": ["tested"], "filters": filters}).rows
        return n
    assert [one(f) for f in ({"grade": ["3", "4"]}, {"grade": {"not": ["3"]}}, {"grade": ["All Grades"]}, {"pupils": ["boys"]}, {"grade": ["4"], "pupils": ["girls"]},
                             {"or": [{"grade": ["3"]}, {"pupils": ["girls"]}]})] == [30, 20, 35, 20, 9, 4 + 6 + 9]
    assert list(ask({"measures": ["tested@girls", "tested@girls@whole", "tested"]}).rows) == [(15, 15, 35)]
    each = ask({"measures": ["tested"], "by": ["grade"], "filters": {"grade": ["3", "All Grades"]}})
    assert list(each.rows) == [("3", 10), ("All Grades", 35)]
    with pytest.raises(Conflict, match=r"tested: the conditions on grade name 'All Grades'.*count them twice.*break down by grade"):
        one({"grade": ["3", "All Grades"]})
    with pytest.raises(Conflict, match="count them twice"):
        one({"or": [{"grade": ["All Grades"]}, {"pupils": ["girls"]}]})


def test_a_table_whose_totals_are_not_always_there_reads_the_parts():
    """default: parts, and several totals (a city above its districts) of which none is said to hold everything."""
    raw = copy.deepcopy(HAND)
    raw["facts"]["scores"]["stored_totals"] = {"grade": {"values": "All Grades", "default": "parts"}, "pupils": ["All Pupils", "boys"]}
    con = _con(ROWS + ", (NULL, 'girls', 1, 1.0)")          # a pupil of no known grade is a part
    engine = Engine(build(raw), con=con)
    got = engine.run({"measures": ["tested"], "as_of": AS_OF})
    assert list(got.rows) == [(4 + 9 + 1,)] and "the rows of grade other than 'All Grades'; the rows of pupils other than 'All Pupils', 'boys'" in _said(got)
    assert list(engine.run({"measures": ["tested"], "filters": {"grade": ["All Grades"], "pupils": ["boys"]}, "as_of": AS_OF}).rows) == [(20,)]


def test_a_column_of_kinds_is_never_added_over():
    raw = {"name": "statements", "facts": {"lines": {"table": "lines", "date": "day", "needs_one": "period_type"}},
           "dimensions": {"period_type": {"table": "lines"}, "short": {"table": "lines", "expr": "substr(period_type, 1, 1)"}},
           "measures": {"amount": {"fact": "lines", "agg": "sum", "expr": "amount"}, "ytd": {"fact": "lines", "agg": "sum", "expr": "amount", "where": "period_type = 'ytd'"},
                        "best_month": {"agg": "max", "of": "amount@monthly", "per": "month"}},
           "modifiers": {"monthly": {"filters": {"period_type": ["month"]}}}}
    con = duckdb.connect()
    con.execute("CREATE TABLE lines AS SELECT * FROM (VALUES (DATE '2023-07-01', 'month', 10), (DATE '2023-07-01', 'ytd', 10), (DATE '2023-08-01', 'month', 7), "
                "(DATE '2023-08-01', 'ytd', 17)) t(day, period_type, amount)")
    engine = Engine(build(raw), con=con)

    def ask(q: dict) -> list[tuple]:
        return list(engine.run({"period": ["2023-08-01", "2023-08-31"], "as_of": AS_OF, **q}).rows)
    assert ask({"measures": ["amount@monthly", "ytd"]}) == [(7, 17)]                       # both kinds added up: 24
    assert ask({"measures": ["amount"], "by": ["period_type"]}) == [("month", 7), ("ytd", 17)]
    assert ask({"measures": ["amount"], "filters": {"period_type": "ytd"}, "by": ["month"], "totals": True}) == [(dt.date(2023, 8, 1), 17, False), (None, 17, True)]
    assert ask({"measures": ["best_month"], "period": ["2023-07-01", "2023-08-31"]}) == [(10,)]
    for q in ({"measures": ["amount"]}, {"measures": ["amount"], "by": ["period_type"], "totals": True}, {"measures": ["amount"], "filters": {"period_type": ["month", "ytd"]}},
              {"measures": ["amount"], "by": ["short"]}, {"measures": ["amount@share(period_type)"], "by": ["period_type"]}):
        with pytest.raises(Conflict, match=r"amount.*of several kinds, told apart by period_type \(the model's needs_one\)"):
            ask(q)


@pytest.mark.parametrize(("change", "said"), [
    ({"stored_totals": {"grade": []}}, "the value of grade in the rows that are totals"),
    ({"stored_totals": {"grade": {"values": ["a", "b"], "default": "total"}}}, "which of them holds everything is not said"),
    ({"stored_totals": {"grade": {"values": "a", "default": "sum"}}}, "default: total"),
    ({"stored_totals": {"day": "a"}}, "is the fact's `date`"),
    ({"needs_one": "grade", "stored_totals": {"grade": "a"}}, "keep one of them"),
    ({"needs_one": ["grade", "Grade"]}, "each once"),
    ({"needs_one": "grade", "previous": {"was": "tested"}, "previous_per": "pupils"}, "not built with `previous`"),
])
def test_what_the_keys_refuse(change, said):
    raw = copy.deepcopy(HAND)
    raw["facts"]["scores"] = {"table": "scores", "date": "day", **change}
    with pytest.raises(ModelError, match=said):
        build(raw)


def test_what_a_reader_of_the_model_is_told():
    raw = copy.deepcopy(HAND)
    raw["facts"]["scores"] |= {"needs_one": "kind"}
    raw["dimensions"]["kind"] = {"table": "scores"}
    model = build(raw)
    told = Engine(model).describe()
    assert "the rows where `grade` is All Grades are totals of the others; a measure that names no `grade` reads the total" in told
    assert "a measure reads one value of `kind`: filter by one" in told
    (note,) = [n for n in to_osi(raw).notes if "tested" in n]
    assert "holds rows of several kinds" in note


def test_a_model_built_on_another_renames_the_columns_of_kinds(tmp_path):
    base = {k: v for k, v in HAND.items() if k in ("name", "facts")} | {"facts": {"scores": {**HAND["facts"]["scores"], "needs_one": "kind"}}}
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(base), encoding="utf-8")
    f = build({"extends": str(tmp_path / "base.yaml"), "map": {"scores.grade": "klass", "scores.kind": "subject"}, "name": "ours"}).facts["scores"]
    assert ([x.column for x in f.stored_totals], f.needs_one) == (["klass", "pupils"], ("subject",))


def test_compiled_on_every_database():
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(build(copy.deepcopy(HAND)), dialect=dialect).compile({"measures": ["tested", "mean_score@girls", "grades"], "by": ["pupils"], "totals": True,
                                                                          "as_of": AS_OF}).sql
        assert sql.count("'All Grades'") >= 2 and sql.count("'All Pupils'") >= 2, dialect


# --- drawn requests against the reference evaluator

DRAWN = {
    "name": "drawn",
    "entity": {"table": "schools", "key": "school", "anchor": "opened"},
    "tables": {"grades": {"key": "grade"}},
    "facts": {"scores": {"table": "scores", "date": "day", "entity": "school", "joins": {"grades": "grade"}, "stored_totals": {"grade": "All", "pupils": "Everyone"}},
              "parts": {"table": "scores", "date": "day", "entity": "school", "joins": {"grades": "grade"},
                        "stored_totals": {"grade": {"values": "All", "default": "parts"}, "pupils": ["Everyone", "boys"]}},
              "kinds": {"table": "scores", "date": "day", "entity": "school", "needs_one": ["kind"], "stored_totals": {"grade": "All"}},
              "visits": {"table": "visits", "date": "day", "entity": "school"}},
    "dimensions": {"grade": {"table": "scores"}, "pupils": {"table": "scores"}, "kind": {"table": "scores"}, "borough": {"table": "schools"},
                   "stage": {"table": "grades"}, "young": {"table": "scores", "expr": "coalesce(grade, '9') < '4'"},
                   "both": {"expr": "CASE WHEN {pupils} = 'girls' THEN {borough} ELSE 'none' END"}, "size": {"measure": "tested", "bins": [300, 900]}},
    "measures": {"tested": {"fact": "scores", "agg": "sum", "expr": "tested"}, "rows_": {"fact": "scores", "agg": "count"},
                 "mean": {"fact": "scores", "agg": "avg", "expr": "tested"}, "grades_n": {"fact": "scores", "agg": "count_distinct", "expr": "grade"},
                 "third": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "grade = '3' AND tested > 20"},
                 "named": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "{grade} IN ('All')"},
                 "no_girls": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "pupils <> 'girls'"},
                 "either": {"fact": "scores", "agg": "sum", "expr": "tested", "where": "grade = 'All' OR tested > 50"},
                 "of_parts": {"fact": "parts", "agg": "sum", "expr": "tested"}, "of_kind": {"fact": "kinds", "agg": "sum", "expr": "tested"},
                 "seen": {"fact": "visits", "agg": "count"}, "per_visit": {"expr": "tested / seen"},
                 "per_school": {"agg": "avg", "of": "tested", "per": "entity"}, "per_grade": {"agg": "max", "of": "tested", "per": "grade"},
                 "per_month": {"agg": "avg", "of": "per_visit", "per": "month"}},
    "modifiers": {"girls": {"filters": {"pupils": ["girls"]}}, "everyone": {"filters": {"pupils": ["Everyone"]}}, "math": {"filters": {"kind": ["math"]}},
                  "big": {"where": "tested > 40 AND {stage} IS NOT NULL"}, "no_giants": {"trim": {"measure": "tested", "drop_above": 0.7}}},
}
MEASURES = ["tested", "tested", "tested", "rows_", "mean", "grades_n", "third", "named", "no_girls", "either", "of_parts", "of_parts", "of_kind", "of_kind@math", "per_visit",
            "per_school", "per_grade", "per_month"]
MODS = ["girls", "everyone", "math", "big", "no_giants", "total(grade)", "total(pupils, stage)", "total", "ignore(grade)", "ignore(pupils)", "shift(-1, month)", "D60",
        "last(2, month)", "share(grade)"]
KEYS = ["month", "grade", "grade", "pupils", "kind", "borough", "stage", "young", "both", "size", "cohort_month"]
KEPT = {"grade": [["3"], ["3", "4"], ["All"], ["3", "All"], {"not": ["3"]}, {"between": ["3", "4"]}, {"empty": True}], "pupils": [["girls"], ["Everyone"], {"not": ["Everyone"]}],
        "kind": [["math"], ["math", "ela"]], "stage": [["primary"]], "borough": [["north"]], "young": [[True]]}


@st.composite
def requests(draw) -> dict:
    measures = ["@".join([draw(st.sampled_from(MEASURES)), *draw(st.lists(st.sampled_from(MODS), max_size=2, unique=True))]) for _ in range(draw(st.integers(1, 3)))]
    req = {"measures": list(dict.fromkeys(measures)), "by": draw(st.lists(st.sampled_from(KEYS), max_size=2, unique=True)), "as_of": draw(st.sampled_from(["2026-04-30", "2026-03-15"]))}
    if kept := draw(st.lists(st.sampled_from(sorted(KEPT)), max_size=2, unique=True)):
        req["filters"] = {d: draw(st.sampled_from(KEPT[d])) for d in kept}
    if draw(st.integers(0, 4)) == 0:
        req["filters"] = {**req.get("filters", {}), "or": [{"grade": [draw(st.sampled_from(["3", "All"]))]}, {"borough": ["north"]}]}
    if draw(st.integers(0, 2)) == 0:
        req["period"] = ["2026-02-01", "2026-04-30"]
    if req["by"] and draw(st.booleans()):
        req["totals"] = True
        if len(req["by"]) == 2 and draw(st.booleans()):
            req["subtotals"] = [req["by"][0]]
    return req


@pytest.fixture(scope="module")
def drawn():
    """Four months of four schools: totals that are more than their parts, totals and parts that are not there, a grade nobody wrote down."""
    con, r = duckdb.connect(), random.Random(3)
    con.execute("CREATE TABLE schools AS SELECT * FROM (VALUES (1, DATE '2025-12-15', 'north'), (2, DATE '2026-01-20', 'south'), (3, DATE '2026-02-05', NULL)) t(school, opened, borough)")
    con.execute("CREATE TABLE grades AS SELECT * FROM (VALUES ('3', 'primary'), ('4', 'primary'), ('7', 'middle'), ('All', 'whole')) t(grade, stage)")
    con.execute("CREATE TABLE visits AS SELECT DATE '2026-01-05' + CAST(i * 5 AS INTEGER) AS day, 1 + i % 3 AS school FROM range(20) t(i)")
    con.execute("CREATE TABLE scores (day DATE, school INTEGER, kind VARCHAR, grade VARCHAR, pupils VARCHAR, tested INTEGER)")
    for month in range(1, 5):
        for school in (1, 2, 3, None):
            for kind in ("math", "ela"):
                for grade in ("3", "4", "7", None, "All"):
                    for pupils in ("girls", "boys", "Everyone"):
                        if r.random() < 0.75:
                            con.execute("INSERT INTO scores VALUES (?, ?, ?, ?, ?, ?)", [dt.date(2026, month, r.choice([1, 15])), school, kind, grade, pupils,
                                                                                         r.randrange(1, 60) * (4 if grade == "All" else 1) * (2 if pupils == "Everyone" else 1)])
    model = build(copy.deepcopy(DRAWN))
    return con, (SimpleNamespace(name="duckdb", query=lambda sql: con.execute(sql).fetchall()), {}), Data(model, con), (model, model)


@pytest.mark.parametrize("shard", range(5))
def test_stored_totals_agree_with_the_reference(drawn, shard):
    def run(drawn, req):
        con, on, data, models = drawn
        event(compare(con, on, data, req, models))
    at = {"as_of": "2026-04-30"}
    cases = [{"measures": ["tested", "mean", "rows_", "third", "named", "no_girls", "of_parts"], "by": [], **at},
             {"measures": ["tested", "tested@total(grade)", "of_parts"], "by": ["grade", "pupils"], "subtotals": ["grade"], "totals": True, **at},
             {"measures": ["tested", "tested@girls", "tested@everyone"], "by": ["stage"], "totals": True, **at},
             {"measures": ["of_kind", "of_kind@math"], "by": ["kind", "month"], **at},
             {"measures": ["per_school", "per_grade", "per_month"], "by": ["month"], "totals": True, **at},
             {"measures": ["either", "tested"], "by": ["grade"], "filters": {"grade": ["3", "All"]}, **at},
             {"measures": ["tested@D60", "tested@no_giants"], "by": ["size"], "totals": True, **at},
             {"measures": ["tested@ignore(grade)", "tested"], "by": ["pupils"], "filters": {"grade": ["All"]}, **at}]
    run_part(run, "test_stored_totals_agree_with_the_reference", requests(), cases, EXAMPLES, shard, 5, drawn)


def test_totals_nobody_declared_are_noticed(tmp_path):
    """The same table without `stored_totals`: 130 for 35, and the note says which column doubles it; not where the request keeps one value of it."""
    raw = copy.deepcopy(HAND)
    del raw["facts"]["scores"]["stored_totals"]
    raw["facts"]["orders"] = {"table": "orders", "date": "day"}
    raw["dimensions"] |= {"board": {"table": "orders"}}
    raw["measures"] = {"tested": raw["measures"]["tested"], "nights": {"fact": "orders", "agg": "sum", "expr": "nights"}, "bookings": {"fact": "orders", "agg": "count"}}
    con = _con()
    con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (DATE '2023-04-01', 'All Inclusive', 3), (DATE '2023-04-01', 'Breakfast', 9), (DATE '2023-04-02', 'Breakfast', 5), "
                "(DATE '2023-04-02', 'All Inclusive', 4)) t(day, board, nights)")
    engine = Engine(build(raw), con=con)

    def likely(q: dict) -> list[str]:
        return [str(n) for n in engine.run({"as_of": AS_OF, **q}).notes if n.code == "TOTALS_LIKELY"]
    assert list(engine.run({"measures": ["tested"], "as_of": AS_OF}).rows) == [(130,)]
    grade, pupils = likely({"measures": ["tested"]})
    assert "'All Grades' of grade is a total of the others (its tested is 70, no less than" in grade and "tested reads them together" in grade and "stored_totals: {grade: All Grades}" in grade
    assert "'All Pupils' of pupils is the total of the others: its tested, 65, is what theirs add up to" in pupils
    assert [len(likely(q)) for q in ({"measures": ["tested"], "by": ["grade"]}, {"measures": ["tested"], "by": ["grade"], "totals": True},
                                     {"measures": ["tested"], "by": ["stage"], "filters": {"pupils": ["girls"]}}, {"measures": ["tested@girls@whole"]},
                                     {"measures": ["nights", "bookings"]})] == [1, 2, 0, 0, 0]              # All Inclusive is a board like another: Breakfast has more nights
    said = [n for n in engine.check().notes if " total of the others" in n]
    assert [n.split(":")[0] for n in said] == ["fact scores", "fact scores"]
    declared = Engine(build(copy.deepcopy(HAND)), con=con)
    assert not [n for n in declared.run({"measures": ["tested"], "as_of": AS_OF}).notes if n.code == "TOTALS_LIKELY"]
    con.execute("INSERT INTO scores VALUES (DATE '2023-05-01', '3', 'girls', 5, 1.0)")
    assert any("1 day has rows and no row of 'All Grades'" in n for n in Engine(build(copy.deepcopy(HAND)), con=con).check().notes)
    save_profile(engine.profile, tmp_path / "p.json")
    assert load_profile(tmp_path / "p.json").totals == engine.profile.totals and len(engine.profile.totals) == 2
