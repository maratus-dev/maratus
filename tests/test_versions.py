"""A fact that holds several versions of a record (`versions`, SEMANTICS section 1, "Versions of a record"): budget lines published again
and again. The first tests are counted by hand on eight rows; the drawn ones against the reference evaluator on rows that repeat a
record in one version, have no version, one `values` does not name, a label that changed from version to version."""
from __future__ import annotations

import copy
import datetime as dt
import random
from types import SimpleNamespace

import duckdb
import pytest
import yaml
from conftest import MODEL
from drawn_parts import EXAMPLES, run_part
from hypothesis import event
from hypothesis import strategies as st
from reference import Data, Evaluator
from test_differential import compare

from maratus import Engine, ModelError, build
from maratus.errors import Conflict
from maratus.osi import to_osi

AS_OF = "2026-04-30"
HAND = {
    "name": "city",
    "tables": {"lines": {"table": "lines", "key": "line"}},
    "facts": {"budget": {"table": "budget", "date": "month", "joins": {"lines": "line"}, "versions": {"version": "published", "per": ["month", "line"]}}},
    "dimensions": {"line": {"facts": {"budget": "line"}}, "published": {"facts": {"budget": "published"}, "type": "date"},
                   "area": {"table": "lines", "expr": "area"}, "months_ahead": {"table": "budget", "expr": "date_diff('month', published, month)"}},
    "measures": {"amount": {"fact": "budget", "agg": "sum", "expr": "amount"}, "miss": {"expr": "abs(amount - amount@total(published, months_ahead))"},
                 "average_miss": {"agg": "avg", "of": "miss", "per": ["month", "published", "line"]},
                 "by_march": {"fact": "budget", "agg": "sum", "expr": "amount", "where": "amount > 0 AND published <= DATE '2026-03-31'"}},
    "modifiers": {"february": {"filters": {"published": ["2026-02-10"]}}},
}
# January: tax 100, then 110, then 90; aid 40 once; pay 70, then 75. February: tax 206, then 220.
#   every row: 485 + 426 = 911                 (what a sum without `versions` says)
#   the last publication alone (10 April): 90 + 220 = 310   (aid and pay, not published again, are lost)
#   the last of each record: 90 + 40 + 75 = 205, 220: 425   the first: 100 + 40 + 70 = 210, 206: 416   the one before the last: 110 + 70 = 180, 206: 386
ROWS = """(DATE '2026-01-01', 'tax', DATE '2026-02-10', 100), (DATE '2026-01-01', 'tax', DATE '2026-03-10', 110),
          (DATE '2026-01-01', 'tax', DATE '2026-04-10', 90), (DATE '2026-01-01', 'aid', DATE '2026-02-10', 40),
          (DATE '2026-01-01', 'pay', DATE '2026-02-10', 70), (DATE '2026-01-01', 'pay', DATE '2026-03-10', 75),
          (DATE '2026-02-01', 'tax', DATE '2026-03-10', 206), (DATE '2026-02-01', 'tax', DATE '2026-04-10', 220)"""
JAN, FEB, MAR10 = dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 10)


@pytest.fixture(scope="module")
def city():
    con = duckdb.connect()
    con.execute("CREATE TABLE lines AS SELECT * FROM (VALUES ('tax', 'in'), ('aid', 'in'), ('pay', 'out')) t(line, area)")
    con.execute(f"CREATE TABLE budget AS SELECT * FROM (VALUES {ROWS}) t(month, line, published, amount)")
    engine = Engine(build(copy.deepcopy(HAND)), con=con)
    return lambda q: engine.run({"as_of": AS_OF, **q})


def _said(answer) -> str:
    (note,) = [n for n in answer.notes if n.code == "VERSIONS"]
    return str(note)


def test_the_last_version_of_each_record_unless_another_is_asked(city):
    got = city({"measures": ["amount", "amount@version(first)", "amount@version(previous)", "amount@version(last)"], "by": ["month"], "totals": True})
    assert list(got.rows) == [(JAN, 205, 210, 180, 205, False), (FEB, 220, 206, 206, 220, False), (None, 425, 416, 386, 425, True)]
    said = _said(got)
    assert "never added up" in said and "amount reads the last version of each record;" in said
    assert "amount@version(previous) reads the version before the last of each record (a record with one version has none before it" in said


def test_by_the_version_each_row_is_one_and_the_total_reads_the_last_again(city):
    got = city({"measures": ["amount", "amount@total(published)"], "by": ["published"], "totals": True})
    assert list(got.rows) == [(dt.date(2026, 2, 10), 210, 425, False), (MAR10, 110 + 75 + 206, 425, False),
                              (dt.date(2026, 4, 10), 310, 425, False), (None, 425, 425, True)]
    assert "within each value of published (these rows do not add up" in _said(got)
    with pytest.raises(Conflict, match=r"amount@version\(first\): by published each row is of versions of its own.*@total\(published\)"):
        city({"measures": ["amount@version(first)"], "by": ["published"]})


def test_a_condition_on_the_version_picks_among_the_versions_it_keeps(city):
    """As published by March: tax 110, aid 40, pay 75, February's tax 206; one publication by name, in the request, a modifier, a definition."""
    until = {"filters": {"published": {"between": [None, "2026-03-31"]}}}
    assert list(city({"measures": ["amount", "by_march", "amount@ignore(published)"], **until}).rows) == [(431, 431, 425)]
    assert "among those the conditions on published keep" in _said(city({"measures": ["by_march"]}))
    named = city({"measures": ["amount", "amount@february", "x"], "by": ["month"], "define": {"x": {"of": "amount", "filters": {"published": ["2026-03-10"]}}}})
    assert list(named.rows) == [(JAN, 205, 210, 185), (FEB, 220, 0, 206)]


def test_any_other_condition_reads_the_versions_chosen(city):
    assert list(city({"measures": ["amount"], "by": ["area"]}).rows) == [("in", 350), ("out", 75)]
    february = {"period": ["2026-02-01", "2026-02-28"], "filters": {"line": ["tax"]}}
    assert list(city({"measures": ["amount", "amount@shift(-1, month)"], **february}).rows) == [(220, 90)]


def test_a_forecast_against_the_later_value_of_the_same_month(city):
    """January's figures published in April (3 months after): off by 0; in March tax by 20, pay by 0; February's in April by 0 ..."""
    got = city({"measures": ["average_miss"], "by": ["months_ahead"]})
    assert [(k, round(v, 9)) for k, v in got.rows] == [(-3, 0), (-2, round((20 + 0 + 0) / 3, 9)), (-1, (10 + 0 + 5 + 14) / 4)]


def test_named_versions_in_their_order_and_what_goes_by_the_sum():
    """adopted < modified, which the alphabet has right, and < draft, which it has not; `draft2` is in no order: read only where nothing else is."""
    raw = copy.deepcopy(HAND)
    raw["facts"]["budget"]["versions"] = {"version": "stage", "per": "line", "values": ["draft", "adopted", "Modified"]}
    raw["dimensions"] = {"stage": {"table": "budget", "expr": "stage"}}
    raw["measures"], raw["modifiers"] = {"amount": raw["measures"]["amount"]}, {}
    con = duckdb.connect()
    con.execute("""CREATE TABLE budget AS SELECT DATE '2026-01-01' AS month, * FROM (VALUES ('a', 'draft', 1), ('a', 'adopted', 10),
                   ('a', 'adopted', 5), ('a', 'Modified', 100),
                   ('b', 'draft', 2), ('b', 'draft2', 1000), ('c', NULL, 7), ('c', 'zero', 3), ('d', NULL, 4)) t(line, stage, amount)""")
    engine = Engine(build(raw), con=con)
    got = engine.run({"measures": ["amount", "amount@version(first)", "amount@version(previous)"], "as_of": AS_OF})
    assert list(got.rows) == [(100 + 2 + 3 + 4, 1 + 2 + 3 + 4, 15 + 1000 + 7)]
    raw["facts"]["budget"]["versions"]["default"] = "first"
    first = Engine(build(raw), con=con)
    assert list(first.run({"measures": ["amount", "amount@version(last)"], "as_of": AS_OF}).rows) == [(10, 109)]
    assert "draft < adopted < Modified" in _said(first.run({"measures": ["amount"], "as_of": AS_OF})) and "`version(first)`" in first.describe()
    exported = to_osi(raw)
    assert any("holds several versions of a record" in n for n in exported.notes)


def test_a_model_built_on_another_renames_the_columns_of_a_version(tmp_path):
    (tmp_path / "base.yaml").write_text(yaml.safe_dump({k: v for k, v in HAND.items() if k in ("name", "tables", "facts")}), encoding="utf-8")
    model = build({"extends": str(tmp_path / "base.yaml"), "map": {"budget.published": "sent_on", "budget.line": "account"}, "name": "ours"})
    v = model.facts["budget"].versions
    assert v is not None and (v.version, v.per) == (("sent_on",), ("month", "account"))


# FY26 as three statements: one of November (107), two uploaded on one day in March, of January (120) and of February (125 = 100 + 25, line b gone).
# By the upload day alone the two of March are one version: 120 + 125 = 245, silently until 23 Dec 2026. The last is February's: 125.
UPLOADS = """(2026, DATE '2025-11-14', '2025-11', 'a', 90), (2026, DATE '2025-11-14', '2025-11', 'b', 17), (2026, DATE '2026-03-16', '2026-01', 'a', 95),
             (2026, DATE '2026-03-16', '2026-01', 'b', 25), (2026, DATE '2026-03-16', '2026-02', 'a', 100), (2026, DATE '2026-03-16', '2026-02', 'c', 25),
             (2027, DATE '2026-03-16', '2026-02', 'a', 130)"""


def _uploads(versions: dict, **engine) -> Engine:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE plan AS SELECT *, make_date(year - 1, 7, 1) AS starts FROM (VALUES {UPLOADS}) t(year, uploaded, statement, line, amount)")
    return Engine(build({"name": "plans", "facts": {"plan": {"date": "starts", "ahead": True, "versions": versions}},
                         "dimensions": {"line": {"table": "plan", "expr": "line"}},
                         "measures": {"amount": {"fact": "plan", "agg": "sum", "expr": "amount"}}}), con=con, **engine)


def test_versions_told_apart_by_two_columns_and_the_rows_that_are_not():
    def codes(answer) -> list[str]:
        return [n.code for n in answer.notes if n.code in ("VERSION_ROWS", "KEYS_NOT_CHECKED")]
    q = {"measures": ["amount"], "by": ["year"], "as_of": AS_OF}
    whole = {"version": ["uploaded", "statement"], "per": "year", "lines": "line"}
    right = _uploads(whole)
    got = right.run(q)
    assert [v for _, v in got.rows] == [125, 130] and codes(got) == [] and right.check().problems == ()
    others = right.run({"measures": ["amount@version(first)", "amount@version(previous)"], "by": ["year"], "as_of": AS_OF})
    assert next(iter(others.rows))[1:] == (107, 120)
    one_day = _uploads({**whole, "version": "uploaded"})                     # two publications with one `version`: said, by an answer, its totals, `check`
    for ask in (q, {**q, "totals": True}, {"measures": ["amount"], "as_of": AS_OF}):
        answer = one_day.run(ask)
        assert codes(answer) == ["VERSION_ROWS"]
    said = next(str(n) for n in answer.notes if n.code == "VERSION_ROWS")
    assert "1 record has several rows with the same line in one version" in said and "add the column that tells them apart to `version`" in said
    assert any("1 record has several rows" in p for p in one_day.check().problems)
    unnamed = _uploads({"version": ["uploaded", "statement"], "per": "year"}).run(q)               # lines the model does not name
    assert [v for _, v in unnamed.rows] == [125, 130] and "name what tells them apart in `lines`" in " ".join(map(str, unnamed.notes))
    by_line = _uploads({"version": ["uploaded", "statement"], "per": ["year", "line"]}).run(q)    # ... each published on its own: line b keeps its 25
    assert [v for _, v in by_line.rows] == [150, 130] and codes(by_line) == []
    assert codes(_uploads(whole, check_keys=False).run(q)) == ["KEYS_NOT_CHECKED"]


def test_how_many_records_have_no_version_before_the_last(city):
    """aid has one version: of the records of January one of three; of tax alone none; with its last version kept out by a filter nobody counts it."""
    def alone(q: dict) -> list[str]:
        return [str(n) for n in city({"measures": ["amount", "amount@version(previous)"], **q}).notes if n.code == "VERSION_ALONE"]
    (note,) = alone({"by": ["month"]})
    assert "1 of the 4 records read has one version only" in note and "amount - amount@version(previous) takes the whole of it" in note
    assert "1 of the 2 records" in alone({"filters": {"line": ["aid", "pay"]}})[0]
    assert alone({"filters": {"line": ["tax"]}}) == [] and alone({"by": ["month"], "totals": True}) == [note]
    assert "3 of the 3 records read have" in alone({"filters": {"published": ["2026-02-10"]}})[0]       # among the versions the filter keeps


def test_versions_told_apart_by_sql(city):
    """The publications labelled 2026_FEB, 2026_MAR, 2026_APR (as text APR comes first), the month of a record any day of it: by the dates the labels
    mean, 425 by the last versions and 416 by the first, as by a column of dates; by the text March would be last, 110 + 40 + 75 + 206 = 431."""
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE budget AS SELECT month + CAST(day(published) % 7 + row_number() OVER () AS INTEGER) AS stated, line, upper(strftime(published, '%Y_%b')) AS label, amount
                    FROM (VALUES {ROWS}) t(month, line, published, amount)""")
    raw = {"facts": {"budget": {"table": "budget", "date": "stated", "versions": {"version": "CAST(strptime(label, '%Y_%b') AS DATE)", "per": ["CAST(date_trunc('month', stated) AS DATE)", "line"]}}},
           "dimensions": {"label": {"table": "budget"}, "line": {"table": "budget"}}, "measures": {"amount": {"fact": "budget", "agg": "sum", "expr": "amount"}}}
    def ask(q: dict, raw: dict = raw):
        model = build(copy.deepcopy(raw))
        answer = Engine(model, con=con).run({"as_of": AS_OF, **q})
        rows = [tuple(r) for r in answer.rows]
        assert rows == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer({"by": [], "as_of": AS_OF, **q})]
        return rows, answer
    rows, answer = ask({"measures": ["amount", "amount@version(first)", "amount@version(previous)"]})
    assert rows == [(425, 416, 386)] and "CAST(strptime(label" in _said(answer)
    assert [str(n) for n in answer.notes if n.code == "VERSION_ALONE"] and not [n for n in answer.notes if n.code == "VERSION_ROWS"]
    assert rows == [tuple(city({"measures": ["amount", "amount@version(first)", "amount@version(previous)"]}).rows[0])]
    # a key (a filter) on the label tells the versions apart, as one on the column of dates does
    assert dict(ask({"measures": ["amount"], "by": ["label"]})[0]) == {"2026_FEB": 210, "2026_MAR": 391, "2026_APR": 310}
    assert ask({"measures": ["amount"], "filters": {"label": ["2026_FEB", "2026_MAR"]}})[0] == [(431,)]
    raw["facts"]["budget"]["versions"]["version"] = "label"
    assert ask({"measures": ["amount"]})[0] == [(431,)]
    con.execute("INSERT INTO budget SELECT * FROM budget WHERE line = 'aid'")                 # the same record twice in one version: counted, and said
    raw["facts"]["budget"]["versions"]["version"] = "CAST(strptime(label, '%Y_%b') AS DATE)"
    assert "1 record has several rows" in next(str(n) for n in ask({"measures": ["amount"]})[1].notes if n.code == "VERSION_ROWS")


def test_versions_told_apart_on_a_table_they_join():
    """The season of a publication, on the table of publications: those of February and March are winter's, April's is spring's. By season each record's last
    version of the season: 110 + 40 + 75 + 206 = 431 in winter (every row of it 601), 90 + 220 = 310 in spring; the season of winter kept, the last of winter's."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE budget AS SELECT * FROM (VALUES {ROWS}) t(month, line, published, amount)")
    con.execute("CREATE TABLE lines AS SELECT * FROM (VALUES ('tax', 'in'), ('aid', 'in'), ('pay', 'out')) t(line, area)")
    con.execute("CREATE TABLE issues AS SELECT * FROM (VALUES (DATE '2026-02-10', 'winter'), (DATE '2026-03-10', 'winter'), (DATE '2026-04-10', 'spring')) t(day, season)")
    raw = copy.deepcopy(HAND)
    raw["dimensions"] |= {"season": {"table": "issues"}, "cold": {"expr": "CASE WHEN {season} = 'winter' THEN {area} END"}}
    raw["tables"]["issues"], raw["facts"]["budget"]["joins"] = {"key": "day"}, {"lines": "line", "issues": "published"}
    raw["modifiers"]["winter"] = {"filters": {"season": ["winter"]}}
    model = build(raw)
    def ask(q: dict) -> list[tuple]:
        q = {"measures": ["amount"], "by": [], "as_of": AS_OF, **q}
        rows = [tuple(r) for r in Engine(model, con=con).run(q).rows]
        assert rows == [tuple(r) for r in Evaluator(model, con, Data(model, con)).answer(q)]
        return rows
    assert ask({"by": ["season"], "totals": True}) == [("spring", 310, False), ("winter", 431, False), (None, 425, True)]
    assert ask({"filters": {"season": ["winter"]}}) == [(431,)] and ask({"measures": ["amount@winter", "amount"]}) == [(431, 425)]
    assert ask({"filters": {"or": [{"season": ["winter"]}, {"area": ["out"]}]}}) == [(431,)]
    assert ask({"by": ["cold"]}) == [("in", 356), ("out", 75), (None, 310)]
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        assert Engine(model, dialect=dialect).compile({"measures": ["amount"], "by": ["season"], "as_of": AS_OF}).sql


def test_what_does_not_choose_a_version_is_refused():
    def refused(change, match: str) -> None:
        raw = copy.deepcopy(HAND)
        change(raw)
        with pytest.raises(ModelError, match=match):
            build(raw)
    v = HAND["facts"]["budget"]["versions"]
    refused(lambda r: r["facts"]["budget"].update(date="published"), "is the fact's `date` too")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "per": ["month", "published"]}), "no part of the record")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "version": "{published}"}), "reads the columns of budget only")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "per": ["month", "lines.area || line"]}), "reads lines.")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "version": "published ||"}), "versions: version: ")
    refused(lambda r: r["facts"]["budget"].update(versions={"version": "published"}), "`per` the columns of one record")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "default": "previous"}), "default: last")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "version": ["published", "stage"], "values": ["a", "b"]}), "compared column by column")
    refused(lambda r: r["facts"]["budget"].update(versions={**v, "lines": "line"}), "lines: line is in `per` already")
    refused(lambda r: r["facts"]["budget"].update(previous={"before": "amount"}, previous_per="line"), "not built with `previous`")
    refused(lambda r: r.update(rollups={"monthly": {"measures": ["amount"], "grain": "month"}}), "a rollup of them is not built")
    raw = copy.deepcopy(HAND)
    raw["min_group"] = "amount >= 100"
    with pytest.raises(Conflict, match="would add versions up"):
        Engine(build(raw)).compile({"measures": ["amount"], "by": ["published"], "as_of": AS_OF})
    shop = Engine(build(yaml.safe_load(MODEL.read_text(encoding="utf-8")))).compile({"measures": ["revenue@version(first)"], "as_of": AS_OF})
    assert [n.code for n in shop.notes] == ["VERSION_NOT_KEPT"]


def test_compiled_on_every_database():
    raw = copy.deepcopy(HAND)
    raw["dimensions"]["months_ahead"]["expr"] = "month(month) - month(published)"
    raw["facts"]["budget"]["versions"]["version"] = ["published", "edition"]
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(build(raw), dialect=dialect).compile({"measures": ["amount", "amount@version(previous)", "by_march"], "by": ["month"], "totals": True,
                                                           "as_of": AS_OF, "filters": {"published": {"between": ["2026-01-01", None]}}}).sql
        assert sql.upper().count("DENSE_RANK() OVER (PARTITION BY") >= 2 and "= 2" in sql, dialect
        by_sql = {**raw, "facts": {"budget": {**raw["facts"]["budget"], "versions": {"version": "CAST(published AS DATE)", "per": ["month", "coalesce(line, '-')"]}}}}
        assert Engine(build(by_sql), dialect=dialect).compile({"measures": ["amount", "amount@version(previous)"], "by": ["month"], "as_of": AS_OF}).sql
        Engine(build(raw), dialect=dialect).compile({"measures": ["average_miss"], "by": ["months_ahead"], "as_of": AS_OF})


# --- drawn requests against the reference evaluator

DRAWN = {
    "name": "drawn",
    "entity": {"table": "agencies", "key": "agency", "anchor": "since"},
    "tables": {"lines": {"key": "line"}, "issues": {"key": "day"}},
    "facts": {"plan": {"table": "plan", "date": "month", "entity": "agency", "joins": {"lines": "line", "issues": "published"},
                       "versions": {"version": "published", "per": ["month", "agency", "line"]}},
              "stages": {"table": "plan", "date": "month", "entity": "agency", "joins": {"lines": "line"},
                         "versions": {"version": "stage", "per": ["month", "agency"], "values": ["draft", "adopted"], "default": "first"}},
              "sheets": {"table": "plan", "date": "month", "entity": "agency", "joins": {"lines": "line"},
                         "versions": {"version": ["published", "stage"], "per": ["month", "agency"], "lines": "line"}},
              "letters": {"table": "plan", "date": "month", "entity": "agency", "joins": {"lines": "line"},          # told apart by a text, in the order of its dates
                          "versions": {"version": "CAST(strptime(sent, '%d/%m/%Y') AS DATE)", "per": ["month", "agency", "coalesce(line, '-')"]}},
              "spend": {"table": "spend", "date": "day", "entity": "agency"}},
    "dimensions": {"area": {"table": "lines", "expr": "area"}, "borough": {"table": "agencies", "expr": "borough"},
                   "status": {"table": "plan", "expr": "status"}, "published": {"table": "plan", "expr": "published", "type": "date"},
                   "stage": {"table": "plan", "expr": "stage"}, "sent": {"table": "plan", "expr": "sent"}, "season": {"table": "issues"}, "ahead": {"table": "plan", "expr": "date_diff('month', published, month)"},
                   "late": {"expr": "CASE WHEN {ahead} < 0 THEN 'after' ELSE 'before' END"}, "planned_before": {"measure": "planned"},
                   "planned_first": {"measure": "planned@version(first)", "bins": [1000, 5000]}},
    "measures": {"planned": {"fact": "plan", "agg": "sum", "expr": "amount"}, "plans": {"fact": "plan", "agg": "count"},
                 "largest": {"fact": "plan", "agg": "max", "expr": "amount"}, "agencies_n": {"fact": "plan", "agg": "count_distinct", "expr": "agency"},
                 "early": {"fact": "plan", "agg": "sum", "expr": "amount", "where": "published < DATE '2026-04-01' AND status <> 'void'"},
                 "sheet": {"fact": "sheets", "agg": "sum", "expr": "amount"}, "staged": {"fact": "stages", "agg": "sum", "expr": "amount"},
                 "lettered": {"fact": "letters", "agg": "sum", "expr": "amount"}, "paid": {"fact": "spend", "agg": "sum", "expr": "paid"},
                 "revised": {"expr": "planned - planned@version(previous)"}, "per_agency": {"agg": "avg", "of": "planned", "per": "entity"},
                 "typical": {"agg": "avg", "of": "revised", "per": ["month", "entity"]}},
    "modifiers": {"void": {"filters": {"status": ["void"]}}, "adopted": {"filters": {"stage": ["adopted"]}},
                  "old": {"where": "{published} <= DATE '2026-03-10' AND {area} IS NOT NULL"},
                  "no_giants": {"trim": {"measure": "planned", "drop_above": 0.8}}},
}
MEASURES = ["planned", "planned", "plans", "largest", "agencies_n", "early", "staged", "staged", "sheet", "sheet", "lettered", "lettered", "paid", "revised", "per_agency", "typical"]
MODS = ["version(first)", "version(previous)", "version(previous)", "version(last)", "void", "adopted", "old", "no_giants",
        "total(published)", "total(stage, status)", "total", "ignore(published)", "shift(-1, month)", "D90", "last(2, month)", "share(version(first))"]
KEYS = ["month", "area", "borough", "status", "published", "stage", "sent", "season", "ahead", "late", "planned_before", "planned_first", "cohort_month"]
KEPT = {"status": ["ok"], "stage": {"not": ["adopted"]}, "published": {"between": ["2026-02-10", "2026-04-10"]}, "area": ["in"], "season": ["winter"],
        "late": ["after"], "borough": ["north"]}


@st.composite
def requests(draw) -> dict:
    measures = ["@".join([draw(st.sampled_from(MEASURES)), *draw(st.lists(st.sampled_from(MODS), max_size=2, unique=True))])
                for _ in range(draw(st.integers(1, 3)))]
    req = {"measures": list(dict.fromkeys(measures)), "by": draw(st.lists(st.sampled_from(KEYS), max_size=2, unique=True)),
           "as_of": draw(st.sampled_from([AS_OF, "2026-04-30", "2026-03-15"]))}
    if kept := draw(st.lists(st.sampled_from(sorted(KEPT)), max_size=2, unique=True)):
        req["filters"] = {d: KEPT[d] for d in kept}
    if draw(st.integers(0, 3)) == 0:
        req["filters"] = {**req.get("filters", {}), "or": [{"published": ["2026-02-10"]}, {"status": ["ok"]}]}
    if draw(st.integers(0, 2)) == 0:
        req["period"] = ["2026-02-01", "2026-04-30"]
    if req["by"] and draw(st.booleans()):
        req["totals"] = True
        if len(req["by"]) == 2 and draw(st.booleans()):
            req["subtotals"] = [req["by"][0]]
    return req


@pytest.fixture(scope="module")
def drawn():
    """Forty records of four months, a third of them published once; some rows twice in one version, some without a version or a line."""
    con, r = duckdb.connect(), random.Random(27)
    con.execute("CREATE TABLE agencies AS SELECT * FROM (VALUES (1, DATE '2025-12-15', 'north'), (2, DATE '2026-01-20', 'south'), "
                "(3, DATE '2026-02-05', NULL)) t(agency, since, borough)")
    con.execute("CREATE TABLE lines AS SELECT * FROM (VALUES ('tax', 'in'), ('aid', 'in'), ('pay', 'out')) t(line, area)")
    con.execute("CREATE TABLE plan (month DATE, agency INTEGER, line VARCHAR, published DATE, stage VARCHAR, status VARCHAR, amount INTEGER)")
    con.execute("CREATE TABLE spend AS SELECT DATE '2026-01-05' + CAST(i * 7 AS INTEGER) AS day, 1 + i % 3 AS agency, 10 * i AS paid FROM range(16) t(i)")
    days, stages = [None, dt.date(2026, 2, 10), dt.date(2026, 3, 10), dt.date(2026, 4, 10), dt.date(2026, 5, 10)], ["draft", "adopted", "other", None]
    for m in range(1, 5):
        for agency in (1, 2, 3, None):
            for line in r.sample(["tax", "aid", "pay", None], 3):
                for day in r.sample(days, r.choice([1, 2, 3])):
                    for _ in range(r.choice([1, 1, 1, 2])):
                        con.execute("INSERT INTO plan VALUES (?, ?, ?, ?, ?, ?, ?)", [dt.date(2026, m, 1), agency, line, day, r.choice(stages),
                                                                                       r.choice(["ok", "ok", "void", None]),
                                                                                       r.randrange(1, 1000)])
    con.execute("CREATE TABLE issues AS SELECT * FROM (VALUES (DATE '2026-02-10', 'winter'), (DATE '2026-03-10', 'winter'), (DATE '2026-04-10', 'spring')) t(day, season)")
    con.execute("ALTER TABLE plan ADD COLUMN sent VARCHAR")
    con.execute("UPDATE plan SET sent = strftime(published + 5 * CAST(month(published) % 2 AS INTEGER), '%d/%m/%Y')")      # as text: March after April
    model = build(copy.deepcopy(DRAWN))
    return con, (SimpleNamespace(name="duckdb", query=lambda sql: con.execute(sql).fetchall()), {}), Data(model, con), (model, model)


@pytest.mark.parametrize("shard", range(5))
def test_versions_agree_with_the_reference(drawn, shard):
    def run(drawn, req):
        con, on, data, models = drawn
        event(compare(con, on, data, req, models))
    cases = [{"measures": ["planned", "revised", "staged"], "by": ["status"], "as_of": AS_OF, "totals": True},
             {"measures": ["planned@version(first)", "planned"], "by": ["month"], "as_of": AS_OF, "filters": {"published": {"between": ["2026-03-01", None]}}},
             {"measures": ["planned", "planned@total(ahead)"], "by": ["month", "ahead"], "as_of": AS_OF, "subtotals": ["month"], "totals": True},
             {"measures": ["typical", "per_agency"], "by": ["published"], "as_of": AS_OF},
             {"measures": ["early", "planned@old"], "by": ["late"], "as_of": AS_OF},
             {"measures": ["plans@version(last)@no_giants", "plans@no_giants"], "by": ["ahead"], "as_of": AS_OF, "totals": True}]
    run_part(run, "test_versions_agree_with_the_reference", requests(), cases, EXAMPLES, shard, 5, drawn)
