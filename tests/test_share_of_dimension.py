"""`revenue@share(country)`: the part of each row in the total over the countries of the answer, `revenue / revenue@total(country)`. Four sales
counted by hand; `@share(web)` of a modifier stays the measure with it over the measure without it."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

import duckdb
import jsonschema
import pytest

from maratus import Engine, ModelError, QueryError, build
from maratus.compiler import compile_query

MODEL: dict[str, Any] = {
    "name": "stand", "tables": {},
    "entity": {"table": "people", "key": "customer", "anchor": "since"},
    "facts": {"sales": {"table": "sales", "date": "day", "entity": "customer"}},
    "dimensions": {"country": {"table": "sales", "expr": "country"}, "channel": {"table": "sales", "expr": "channel"}},
    "modifiers": {"web": {"filters": {"channel": ["web"]}}},
    "measures": {"revenue": {"fact": "sales", "agg": "sum", "expr": "amount"}, "n": {"fact": "sales", "agg": "count"},
                 "buyers": {"fact": "sales", "agg": "count_distinct", "expr": "customer"}, "aov": {"expr": "revenue / nullif(n, 0)"},
                 "country_share": {"expr": "revenue@share(country)"}},
}
# DE 60 (30 + 30), FR 40 (10 + 30); web 40, shop 60; Bob buys in both countries
SALES = [("ann", "DE", "web", 30.0), ("bob", "DE", "shop", 30.0), ("bob", "FR", "web", 10.0), ("cid", "FR", "shop", 30.0)]


@pytest.fixture(scope="module")
def stand() -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE people (customer VARCHAR, since DATE)")
    con.execute("INSERT INTO people VALUES ('ann', '2026-01-01'), ('bob', '2026-01-01'), ('cid', '2026-01-01')")
    con.execute("CREATE TABLE sales (customer VARCHAR, country VARCHAR, channel VARCHAR, amount DOUBLE, day DATE)")
    con.executemany("INSERT INTO sales VALUES (?, ?, ?, ?, ?)", [(*r, dt.date(2026, 1, 5)) for r in SALES])
    return Engine(build(MODEL), con=con)


def rows(engine: Engine, **q: Any) -> list[tuple[Any, ...]]:
    return [tuple(round(v, 9) if isinstance(v, float) else v for v in r) for r in engine.run({"as_of": "2026-01-31", **q}).rows]


def test_the_part_of_each_country_and_1_in_the_total_row(stand):
    """DE 60 of 100, FR 40 of 100; the total row is the formula at its own level, 100 / 100."""
    assert rows(stand, measures=["revenue@share(country)"], by=["country"], totals=True) == [("DE", 0.6, False), ("FR", 0.4, False), (None, 1.0, True)]


def test_a_measure_that_does_not_add_up_is_divided_by_its_own_total(stand):
    """The average sale: 30 and 20 over 25 of all four, 1.2 and 0.8. Buyers: 2 of 3 in each country, for Bob is in both: the shares add up to 4 / 3,
    not to 1, as a share of the rows added up (2 / 4) would. The total row is 1."""
    assert rows(stand, measures=["aov@share(country)", "buyers@share(country)"], by=["country"], totals=True) == [
        ("DE", 1.2, 0.666666667, False), ("FR", 0.8, 0.666666667, False), (None, 1.0, 1.0, True)]


def test_the_other_keys_stay_and_several_dimensions_are_one_total(stand):
    """By channel and country: within web DE is 30 of 40, within shop 30 of 60; over both dimensions 30 of 100."""
    assert rows(stand, measures=["revenue@share(country)", "revenue@share(channel, country)"], by=["channel", "country"]) == [
        ("shop", "DE", 0.5, 0.3), ("shop", "FR", 0.5, 0.3), ("web", "DE", 0.75, 0.3), ("web", "FR", 0.25, 0.1)]


def test_a_filter_and_the_modifiers_hold_on_both_sides(stand):
    """Web sales: DE 30 of 40, whether a filter or a modifier says web, on either side of the share."""
    web = [("DE", 0.75), ("FR", 0.25)]
    assert rows(stand, measures=["revenue@share(country)"], by=["country"], filters={"channel": ["web"]}) == web
    for ref in ("revenue@web@share(country)", "revenue@share(country)@web"):
        assert rows(stand, measures=[ref], by=["country"]) == web


def test_a_filter_on_the_country_itself_leaves_the_share_of_what_it_keeps(stand):
    """Only DE is left, so DE is 1 of the total, not 0.6; the note says so and names the share of all."""
    r = stand.run({"measures": ["revenue@share(country)", "of_all"], "formulas": {"of_all": "revenue / revenue@total(country)@ignore(country)"}, "by": ["country"],
                   "filters": {"country": ["DE"]}, "as_of": "2026-01-31"})
    assert [tuple(x) for x in r.rows] == [("DE", 1.0, pytest.approx(0.6))]
    (note,) = [str(n) for n in r.notes if n.code == "SHARE_OF_FILTERED"]
    assert note.startswith("revenue@share(country): ") and "revenue@total(country)@ignore(country)" in note


def test_a_share_by_no_country_is_1_and_said(stand):
    r = stand.run({"measures": ["country_share"], "by": ["channel"], "as_of": "2026-01-31"})
    assert [x[1] for x in r.rows] == [1.0, 1.0]
    assert [n.code for n in r.notes] == ["SHARE_ALWAYS_ONE"] and "not broken down by country" in str(r.notes[0])
    assert not stand.run({"measures": ["country_share"], "by": ["channel", "country"], "totals": True, "subtotals": True, "as_of": "2026-01-31"}).notes


def test_the_statement_is_the_formulas_on_every_dialect():
    q = {"by": ["country", "month"], "totals": True, "as_of": "2026-01-31"}
    texts = ("revenue@share(country)", "revenue / nullif(revenue@total(country), 0)")
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        a, b = (compile_query(build(MODEL), {"measures": ["x"], "formulas": {"x": x}, **q}, dialect=dialect).sql for x in texts)
        assert [re.sub(r"[\s()]", "", x) for x in (a, b)] == [re.sub(r"[\s()]", "", b)] * 2, dialect


@pytest.mark.parametrize(("ref", "said"), [
    ("revenue@share(nothing)", "nothing is no modifier and no dimension"),
    ("revenue@share(web, country)", "web is a modifier; it names one modifier, or dimensions only"),
    ("revenue@share(country)@share(channel)", "must appear once"),
    ("revenue@share(country)@delta(-1, month)", "one share or one comparison"),
    ("revenue@share()", "or dimensions"),
])
def test_what_a_share_does_not_name_is_refused(stand, ref, said):
    with pytest.raises(QueryError, match=said):
        stand.compile({"measures": [ref], "by": ["country"]})


@pytest.mark.parametrize("ref", ["revenue@share(total(country))", "revenue@web@share(total(country))", "revenue@total(country)@share(total(country))",
                                 "revenue@share(all(country))", "revenue@total(country)@share"])
def test_a_share_of_the_total_is_refused_for_the_part_of_the_row(stand, ref):
    """DE 60 of 100: share(total(country)) would be 100 / 60, 1.67, for whoever means 0.6."""
    said = r"would be the total over the row, 1 or more; the part of the row in the total is share\(country\)"
    with pytest.raises(QueryError, match=said):
        stand.compile({"measures": [ref], "by": ["country"]})
    with pytest.raises(ModelError, match=said):
        build({**MODEL, "measures": {**MODEL["measures"], "x": {"expr": f"{ref} + 1"}}})


@pytest.mark.parametrize("ref", ["revenue@share(by(channel))", "revenue@by(channel)@share"])
def test_a_share_of_a_total_by_the_other_keys_is_refused_too(stand, ref):
    """By channel and country, web is 40 and web in DE 30: share(by(channel)) would be 40 / 30, 1.33, for 0.75, the row in the total over the countries.
    `@by` beside a share stays a modifier of both sides: 1 by channel alone."""
    with pytest.raises(QueryError, match=r"the part of the row in the total is share\(country\), the total over the other keys of `by`"):
        stand.compile({"measures": [ref], "by": ["channel", "country"]})
    with pytest.raises(ModelError, match=r"the part of the row in the total is share\(...\) of the other keys"):
        build({**MODEL, "measures": {**MODEL["measures"], "x": {"expr": f"{ref} + 1"}}})
    assert rows(stand, measures=["revenue@share(country)"], by=["channel", "country"])[2] == ("web", "DE", 0.75)
    assert {r[2] for r in rows(stand, measures=["revenue@share(country)@by(channel)"], by=["channel", "country"])} == {1.0}


def test_a_modifier_with_the_name_of_a_dimension_is_refused():
    """share(country) would be read two ways: when the model is loaded; for a built-in word (`total`), where share(...) reads it."""
    with pytest.raises(ModelError, match="a dimension has the same name"):
        build({**MODEL, "modifiers": {"country": {"filters": {"country": ["DE"]}}}})
    with pytest.raises(ModelError, match="a dimension has the same name"):
        build({**MODEL, "modifiers": {"month": {"filters": {"country": ["DE"]}}}})
    named = Engine(build({**MODEL, "dimensions": {**MODEL["dimensions"], "total": {"table": "sales", "expr": "country"}}}))
    named.compile({"measures": ["revenue"], "by": ["total"]})
    with pytest.raises(QueryError, match="a modifier and a dimension"):
        named.compile({"measures": ["revenue@share(total)"], "by": ["total"]})


def test_the_schema_and_the_catalog_know_it(stand):
    valid = jsonschema.Draft202012Validator(stand.request_schema())
    assert all(valid.is_valid({"measures": [m]}) for m in ("revenue@share(country)", "revenue@share(country, month)", "revenue@share(web)"))
    assert not valid.is_valid({"measures": ["revenue@share(nothing)"]})
    assert "share(d, ...)" in stand.describe()
