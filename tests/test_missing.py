"""Codes of missing answers (`missing` of a table; SEMANTICS section 1, docs/design/missing-codes.md), on seven answers of a survey counted by hand."""
from __future__ import annotations

import copy
import datetime as dt
from typing import Any

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, build
from maratus.errors import QueryError

D = dt.date
AS_OF = "2026-01-31"
MODEL: dict[str, Any] = {
    "name": "survey",
    "tables": {"answers": {"missing": {"spend": [-88, -99], "vaccinated": -99, "note": ["N/A", "it's nothing"]}}},
    "facts": {"answers": {"table": "answers", "date": "day"}},
    "dimensions": {"city": {"table": "answers", "expr": "city"}, "vaccinated": {"table": "answers", "expr": "vaccinated"}, "note": {"table": "answers", "expr": "note"},
                   "spends": {"table": "answers", "expr": "CASE WHEN spend >= 100 THEN 'much' WHEN spend < 100 THEN 'little' ELSE 'unknown' END"}},
    "measures": {"people": {"fact": "answers", "agg": "count"}, "mean_spend": {"fact": "answers", "agg": "avg", "expr": "spend"},
                 "usual_spend": {"fact": "answers", "agg": "median", "expr": "spend"}, "least": {"fact": "answers", "agg": "min", "expr": "answers.spend"},
                 "spenders": {"fact": "answers", "agg": "count", "expr": "spend"}, "frugal": {"fact": "answers", "agg": "count", "where": "spend < 100"},
                 "money": {"fact": "answers", "agg": "sum", "expr": "weight * spend"}, "weight_of_spenders": {"fact": "answers", "agg": "sum", "expr": "weight", "where": "spend IS NOT NULL"},
                 "weighted_spend": {"expr": "money / nullif(weight_of_spenders, 0)"},
                 "dosed_weight": {"fact": "answers", "agg": "sum", "expr": "weight", "where": "{vaccinated} = 1"}},
}
# -88: the question was not reached, -99: seen and left out. Row 7 has a plain empty spend
ROWS = [(1, "Oslo", 100, 1, 2, "ok"), (2, "Oslo", 300, 2, 1, "N/A"), (3, "Oslo", -99, 1, 1, "ok"), (4, "Oslo", -88, -99, 1, "it's nothing"),
        (5, "Rome", 50, 2, 3, None), (6, "Rome", -88, 1, 1, "ok"), (7, "Rome", None, 1, 1, "N/A")]


def engine(model: dict[str, Any] = MODEL) -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE answers (id INTEGER, city VARCHAR, spend INTEGER, vaccinated INTEGER, weight INTEGER, note VARCHAR, day DATE)")
    con.executemany("INSERT INTO answers VALUES (?, ?, ?, ?, ?, ?, ?)", [(*r, D(2026, 1, r[0])) for r in ROWS])
    return Engine(build(copy.deepcopy(model)), con=con)


def rows(request: dict[str, Any], model: dict[str, Any] = MODEL) -> tuple[Any, ...]:
    return engine(model).run({"as_of": AS_OF, **request}).rows


def test_a_code_is_no_value_of_a_measure():
    """Three people said what they spend: 100, 300 and 50, so 150 on average; with the codes as money it is 175 / 6 = 29.2. Weighted
    (2 * 100 + 300 + 3 * 50) / 6 = 108.3. The least is 50, not -99; one spends below 100, not four."""
    asked = ["mean_spend", "usual_spend", "least", "spenders", "frugal", "money", "weighted_spend"]
    assert rows({"measures": asked}) == ((150.0, 100.0, 50, 3, 1, 650, 650 / 6),)
    assert rows({"measures": ["mean_spend", "spenders", "people"], "by": ["city"]}) == (("Oslo", 200.0, 2, 4), ("Rome", 50.0, 1, 3))
    raw = {**MODEL, "tables": {}}
    assert rows({"measures": ["mean_spend", "least", "frugal"]}, raw) == ((175 / 6, -99, 4),)       # the plausible wrong answer


def test_a_code_is_the_empty_group_of_a_dimension():
    """Vaccinated 1: four, 2: two, no answer: one. Of the six who answered 4 / 6 are vaccinated, of all seven 4 / 7."""
    assert rows({"measures": ["people"], "by": ["vaccinated"]}) == ((1, 4), (2, 2), (None, 1))
    assert rows({"measures": ["people"], "by": ["note"]}) == (("ok", 3), (None, 4))
    assert rows({"measures": ["people"], "by": ["spends"]}) == (("little", 1), ("much", 2), ("unknown", 4))
    answered = {"define": {"answered": {"of": "people", "filters": {"vaccinated": {"empty": False}}}, "dosed": {"of": "people", "filters": {"vaccinated": [1]}},
                           "answers": {"agg": "count", "of": "vaccinated", "fact": "answers"}}}
    assert rows({"measures": ["dosed", "answered", "answers", "dosed_weight", "share"], "formulas": {"share": "dosed / answered"}, **answered})[0] == (4, 6, 6, 5, 4 / 6)


def test_a_code_in_a_filter_or_a_condition_is_refused():
    """The rows with a code are those without an answer: `empty: true` gives them, `not: [2]` keeps them as any empty value."""
    assert rows({"measures": ["people"], "filters": {"vaccinated": {"empty": True}}}) == ((1,),)
    assert rows({"measures": ["people"], "filters": {"vaccinated": {"not": [2]}}}) == ((5,),)
    for part in ({"filters": {"vaccinated": [-99]}}, {"filters": {"vaccinated": {"not": [-99]}}}, {"filters": {"and": [{"vaccinated": [1, -99]}]}}):
        with pytest.raises(QueryError, match="-99 is a code of a missing answer"):
            rows({"measures": ["people"], **part})
    assert rows({"measures": ["people"], "filters": {"vaccinated": [-88]}}) == ((0,),)              # no code of this column


def changed(**sections: dict[str, Any]) -> dict[str, Any]:
    return {**MODEL, **{k: {**MODEL.get(k, {}), **v} for k, v in sections.items()}}


@pytest.mark.parametrize("model, said", [
    (changed(measures={"x": {"fact": "answers", "agg": "count", "where": "spend = -88"}}), "compares with -88, a code of a missing answer"),
    (changed(measures={"x": {"fact": "answers", "agg": "count", "where": "{vaccinated} IN (1, -99)"}}), "compares with -99"),
    (changed(dimensions={"x": {"table": "answers", "expr": "CASE WHEN -99 IN (vaccinated, spend) THEN 'no' ELSE 'yes' END"}}), "compares with -99"),
    (changed(dimensions={"x": {"expr": "CASE WHEN {note} <> 'N/A' THEN 1 END"}}), "compares with 'N/A'"),
    (changed(modifiers={"x": {"where": "{vaccinated} = -99"}}), "compares with -99"),
    (changed(modifiers={"x": {"filters": {"vaccinated": [-99]}}}), "modifier x: filters.vaccinated: -99 is a code"),
    (changed(dimensions={"x": {"table": "answers", "expr": "vaccinated", "values": [1, 2, -99]}}), "dimension x: values: -99 is a code"),
    (changed(tables={"answers": {"missing": {"day": [D(1900, 1, 1)]}}}), "missing.day: day is a date of the fact answers"),
    (changed(tables={"answers": {"missing": {"spend": []}}}), "missing.spend: the values that mean there is no answer"),
    (changed(tables={"answers": {"missing": {"spend": [True]}}}), "missing.spend: the values that mean there is no answer"),
    (changed(tables={"answers": {"key": "id"}, "others": {"table": "answers", "key": "id", "missing": {"spend": -99}}}), "others is a role of answers"),
])
def test_what_the_model_may_not_say(model: dict[str, Any], said: str):
    with pytest.raises(ModelError, match=said):
        build(model)


def test_every_reading_of_a_column_is_without_its_codes():
    """The value of the row before, the values that make a fact of changes, the latest value, a step of a funnel, a role's column: one
    customer's readings 5, -1, 5, 7 change once, at 7, and with the code as a value three times."""
    model = {
        "name": "meter", "tables": {"people": {"key": "id"}, "readings": {"missing": {"level": [-1]}, "joins": {"lows": "person"}},
                                    "lows": {"groups": {"of": "readings", "per": "person", "columns": {"lowest": {"agg": "min", "expr": "level"}}}}},
        "entity": {"table": "people", "key": "id", "anchor": "born"},
        "facts": {"readings": {"table": "readings", "date": "seen", "entity": "person", "previous": {"level_before": "level"}},
                  "levels": {"changes": {"of": "readings", "key": "person", "value": "level", "where": "level IS NOT NULL", "pick": "max"}}},
        "dimensions": {"last_level": {"fact": "readings", "take": "last", "expr": "coalesce(level, 0)"}, "lowest": {"table": "lows"}},
        "measures": {"after_none": {"fact": "readings", "agg": "count", "where": "level_before IS NULL"}, "changes": {"fact": "levels", "agg": "count", "read": "started"},
                     "readings": {"fact": "readings", "agg": "count"}},
        "funnels": {"filled": {"fact": "readings", "within": "9 days", "steps": {"low": "level < 5", "high": "level > 6"}}},
    }
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT 1 AS id, DATE '2026-01-01' AS born")
    con.execute("CREATE TABLE readings (person INTEGER, seen DATE, level INTEGER)")
    con.executemany("INSERT INTO readings VALUES (1, ?, ?)", [(D(2026, 1, 1), 5), (D(2026, 1, 2), -1), (D(2026, 1, 3), 5), (D(2026, 1, 4), 7), (D(2026, 1, 5), -1)])
    e = Engine(build(model), con=con)
    assert e.run({"measures": ["after_none", "changes"], "as_of": AS_OF, "period": ["2026-01-01", AS_OF]}).rows == ((2, 2),)     # the first reading and the third
    assert e.run({"measures": ["readings"], "by": ["last_level", "lowest"], "as_of": AS_OF}).rows == ((0, 5, 5),)
    assert e.run({"measures": ["filled.low"], "as_of": AS_OF}).rows == ((0,),)


def test_the_catalog_and_the_other_databases():
    e = engine()
    assert next(d for d in e.catalog()["dimensions"] if d["name"] == "vaccinated")["missing"] == [-99]
    dated = changed(tables={"answers": {"missing": {**MODEL["tables"]["answers"]["missing"], "seen": [D(1900, 1, 1)]}}}, dimensions={"seen": {"table": "answers", "expr": "seen", "type": "date"}})
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(build(dated), dialect=dialect).compile({"measures": ["mean_spend", "spenders", "people"], "by": ["note", "seen"], "as_of": AS_OF}).sql.lower()
        assert ("in (-88, -99)" in sql or ("= -88" in sql and "= -99" in sql)) and "it''s nothing" in sql and "1900-01-01" in sql, dialect       # pg_duckdb: a list is equalities


def test_a_map_renames_the_column_and_another_zone_or_parameter_keeps_the_codes(tmp_path):
    """The model built on this one, read in a request's zone and with another value of a parameter, is made again from the model as written."""
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(MODEL), encoding="utf-8")
    model = build({"extends": str(tmp_path / "base.yaml"), "map": {"answers.spend": "usd"}})
    assert model.missing["answers"]["usd"] == (-88, -99) and "spend" not in model.missing["answers"]
    varied = changed(tables={"answers": {"missing": {"spend": [-88, -99]}, "zoned": ["seen"]}}, parameters={"least_spend": {"default": 0}},
                     measures={"mean_over": {"fact": "answers", "agg": "avg", "expr": "spend", "where": "spend > {least_spend} - 1000"}})
    varied["timezone"] = "Europe/Berlin"
    e = Engine(build(varied), con=engine().con)
    for more in ({}, {"timezone": "America/New_York"}, {"filters": {"least_spend": 1}}, {"timezone": "America/New_York", "filters": {"least_spend": 1}}):
        assert e.run({"measures": ["mean_over"], "as_of": AS_OF, **more}).rows == ((150.0,),)


def notes(request: dict[str, Any], model: dict[str, Any] = MODEL) -> list[tuple[str, str]]:
    return [(n.code, str(n)) for n in engine(model).run({"as_of": AS_OF, **request}).notes if n.code in ("EMPTY_SKIPPED", "MISSING_CODES")]


def test_the_rows_without_an_answer_are_counted_once_each():
    """Of seven answers four have no spend (three codes and an empty one), one no vaccination; in Oslo two of four have no spend."""
    (a, spend), (b, vaccinated) = notes({"measures": ["mean_spend", "people"], "by": ["vaccinated"]})
    assert (a, b) == ("EMPTY_SKIPPED", "MISSING_CODES")
    assert spend.startswith("mean_spend: 4 of the 7 rows of answers it reads (57 %) have no value (empty, or a code of a missing answer: -88, -99 of spend): the avg is over the 3")
    assert vaccinated.startswith("vaccinated: 1 of the 7 rows of answers mean_spend reads (14 %) have no value (empty, or a code of a missing answer: -99 of vaccinated)")
    assert ["2 of the 4 rows" in text for _, text in notes({"measures": ["money"], "filters": {"city": ["Oslo"]}})] == [True]
    assert notes({"measures": ["people", "frugal"], "by": ["city"]}) == [] == notes({"measures": ["people"], "by": ["vaccinated"], "filters": {"vaccinated": [1, 2]}})


def test_the_codes_are_said_where_the_rows_are_not_counted():
    for by, more in ((["vaccinated"], {}), (["vaccinated", "city"], {"subtotals": True})):
        said = sorted(text for _, text in notes({"measures": ["weighted_spend"], "by": by, "totals": True, **more}))      # the breakdown's, beside total rows too
        assert len(said) == 2 and said[0].startswith("money: 4 of the 7 rows of answers it reads (57 %) have no value") and said[1].startswith("vaccinated: 1 of the 7 rows of answers money reads (14 %) have no value")
    nested = changed(measures={"best_city": {"agg": "max", "of": "mean_spend", "per": "city"}})
    assert rows({"measures": ["best_city"]}, nested) == ((200.0,),)
    assert [text.split(" mean that")[0] for _, text in notes({"measures": ["best_city"]}, nested)] == ["mean_spend: -88, -99 of spend"]
    compiled = Engine(build(MODEL), dialect="clickhouse").compile({"measures": ["mean_spend"], "as_of": AS_OF})
    assert [n.code for n in compiled.notes if n.code == "MISSING_CODES"] == ["MISSING_CODES"]


def test_a_text_that_answers_for_those_who_did_not_is_said():
    """High spend (100 and more): two of the three who answered; the four without an answer are among the "no" as well, 5 of 7, and the answer says so. The lesser of
    spend and weight: DuckDB takes the weight where there is no spend. Said once each; not where the text asks for the empty value, nor of a count of those who meet a condition."""
    texts = {"high": "CASE WHEN spend >= 100 THEN 'yes' ELSE 'no' END", "lesser": "least(spend, weight)", "asked": "CASE WHEN spend IS NULL THEN NULL WHEN spend >= 100 THEN 'yes' ELSE 'no' END",
             "branch": "CASE WHEN spend >= 100 THEN 'yes' WHEN spend < 100 THEN 'no' END", "filled": "greatest(coalesce(spend, 0), weight)", "short": "if(vaccinated = 1, 'yes', 'no')"}
    model = changed(dimensions={n: {"table": "answers", "expr": x} for n, x in texts.items()},
                    measures={"high_share": {"fact": "answers", "agg": "avg", "expr": "CASE WHEN spend >= 100 THEN 1 ELSE 0 END"}, "high_people": {"fact": "answers", "agg": "sum", "expr": "CASE WHEN spend >= 100 THEN 1 ELSE 0 END"}})
    assert rows({"measures": ["people"], "by": ["high"]}, model) == (("no", 5), ("yes", 2)) and rows({"measures": ["people"], "by": ["asked"]}, model) == (("no", 1), ("yes", 2), (None, 4))

    def said(**request: Any) -> list[str]:
        return [text for code, text in notes(request, model) if "without an answer (" in text]
    (high,), (lesser,), (short,) = (said(measures=["people"], by=[n]) for n in ("high", "lesser", "short"))
    assert high.startswith("high: the rows without an answer (-88, -99 of spend) have the value of its ELSE 'no', as rows with an answer have; write `WHEN spend IS NULL")
    assert lesser.startswith("lesser: the rows without an answer (-88, -99 of spend) are passed over by least()") and "(-99 of vaccinated) have the value of its ELSE 'no'" in short
    assert said(measures=["people"], by=["asked", "branch", "filled"]) == [] == said(measures=["high_people", "mean_spend"])
    assert len(said(measures=["high_share"])) == 1 == len(said(measures=["people"], by=["high"], totals=True))
