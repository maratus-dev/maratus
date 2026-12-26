"""A refusal, or an answer without rows, says what to write instead; what it says is asked here and answers. Counted by hand."""
from __future__ import annotations

import json
import re
from typing import Any

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, QueryError
from maratus.model import build

# Orders 1 and 2 of January, 3 of February. Lines: order 1 has two of toys and one of books, order 2 one of books (its freight above its price); order 3 has none.
TABLES = {"orders": "(1, 7, DATE '2026-01-05', 30.0), (2, 8, DATE '2026-01-20', 5.0), (3, 7, DATE '2026-02-10', 60.0)) t(id, buyer, day, amount)",
          "lines": "(1, 'toys', DATE '2026-01-05', 10.0, 1.0), (1, 'toys', DATE '2026-01-05', 10.0, 1.0), (1, 'books', DATE '2026-01-05', 10.0, 1.0), (2, 'books', DATE '2026-01-20', 2.0, 3.0)"
                   ") t(order_id, category, day, price, freight)",
          "buyers": "(7, DATE '2026-01-05'), (8, DATE '2026-01-20')) t(buyer, since)"}
MODEL: dict[str, Any] = {
    "tables": {"orders": {"key": "id"}, "lines": {}, "buyers": {"key": "buyer"}}, "entity": {"table": "buyers", "key": "buyer", "anchor": "since"},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "buyer"}, "lines": {"table": "lines", "date": "day", "joins": {"orders": "order_id"}}},
    "dimensions": {"category": {"table": "lines", "expr": "category"}},
    "measures": {"orders": {"fact": "orders", "agg": "count"}, "paid": {"fact": "orders", "agg": "sum", "expr": "amount"}, "items": {"fact": "lines", "agg": "count"}},
    "modifiers": {"big": {"trim": {"measure": "paid", "drop_below": 0.5}}}}
AS_OF = "2026-05-31"


def engine(**more: Any) -> Engine:
    con = duckdb.connect()
    for name, rows in TABLES.items():
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM (VALUES {rows}")
    return Engine(build({k: {**v, **more.get(k, {})} for k, v in MODEL.items()}), con=con, profile_seconds=60)


def notes(e: Engine, code: str, **request: Any) -> tuple[list[tuple[Any, ...]], list[str]]:
    r = e.run({"as_of": AS_OF, **request})
    return [tuple(x) for x in r.rows], [str(n) for n in r.notes if n.code == code]


def refused(**request: Any) -> str:
    with pytest.raises(QueryError) as e:
        engine().compile({"as_of": AS_OF, **request})
    return str(e.value)


def test_a_count_by_a_dimension_of_its_lines_names_the_measure_that_counts_it():
    rows, (said,) = notes(engine(), "NO_ROWS", measures=["orders"], by=["category"])
    assert rows == [] and said.startswith("no rows: no measure asked for has a link to category; items has. ")
    written = yaml.safe_load(re.findall(r"`([^`]+)`", said)[-1])
    rows, none = notes(engine(measures={"orders_with": written}), "NO_ROWS", measures=["orders_with", "items"], by=["category"])
    assert rows == [("books", 2, 2), ("toys", 1, 2)] and none == []          # order 1 is once in toys, whose two lines it has


def test_a_measure_beside_it_with_a_link_leaves_only_the_note_of_the_empty_one():
    rows, none = notes(engine(), "NO_ROWS", measures=["orders", "items"], by=["category"])
    assert rows == [("books", None, 2), ("toys", None, 2)] and none == []


def test_steps_of_life_without_cohorts_show_a_request_that_has_them():
    rows, (said,) = notes(engine(), "LIFE_UNBOUNDED", measures=["paid"], by=["life_month"])
    assert rows == []
    cohort = json.loads(re.search(r'\[[^]]+\]', said)[0])        # type: ignore[index]
    assert cohort == ["2025-03-03", "2026-03-02"]                  # 90 days before 31 May, and the year up to it
    rows, _ = notes(engine(), "LIFE_UNBOUNDED", measures=["paid"], by=["life_month"], cohort=cohort)
    assert rows[:2] == [(0, 35), (1, 60)]                          # buyer 7 on 10 February is on day 36


def test_a_time_zone_that_moves_nothing_says_so():
    assert notes(engine(), "TIMEZONE_UNUSED", measures=["orders"], timezone="Asia/Tokyo")[1] == [
        ("timezone: Asia/Tokyo moves no row of the answer: orders.day is read as written, a day or a time without a zone; the zone says only which day is today. "
        "A column that holds instants (a time with a zone) is declared on its table: `orders: {zoned: [day]}`")]
    zoned = engine(tables={"orders": {"key": "id", "zoned": ["day"]}})
    zoned.con.execute("ALTER TABLE orders ALTER day TYPE TIMESTAMPTZ")
    assert notes(zoned, "TIMEZONE_UNUSED", measures=["orders"], timezone="Asia/Tokyo")[1] == []
    assert notes(engine(), "TIMEZONE_UNUSED", measures=["orders"])[1] == []


def test_a_condition_in_sql_is_a_dimension_and_the_text_says_which():
    for said in (refused(measures=["items"], where="freight > price"), refused(measures=["x"], define={"x": {"fact": "lines", "agg": "count", "where": "freight > price"}})):
        assert "a request takes no SQL" in said and "is now" not in said and 'expr: "freight > price"' in said and '`"filters": {"chosen": [true]}`' in said
    own = engine(dimensions={"chosen": {"table": "lines", "expr": "freight > price"}})
    assert notes(own, "NO_ROWS", measures=["items"], filters={"chosen": [True]})[0] == [(1,)]
    assert "`where` is now `filters`" in refused(measures=["items"], where={"category": "toys"})
    assert 'expr: "price > 5"' in refused(measures=["items"], by=["price > 5"])


def test_having_with_or_is_a_formula():
    assert '"having": {"chosen": [true]}' in refused(measures=["paid"], by=["month"], having={"or": [{"paid": {"gt": 50}}, {"orders": {"gt": 1}}]})
    rows = notes(engine(), "NO_ROWS", measures=["paid"], by=["month"], formulas={"chosen": "paid > 50 OR orders > 1"}, having={"chosen": [True]})[0]
    assert [x[-1] for x in rows] == [35, 60]


@pytest.mark.parametrize(("written", "form"), [
    ("shift(1)", "shift(1, month)"), ("shft(-1, month)", "shift(-1, month)"), ("lag(1)", "shift(-1, month)"), ("last(7)", "last(7, day)"), ("rolling(3, months)", "last(3, month)"),
    ("relative_change(month)", "relative_change(-1, month)"), ("yoy", "relative_change(-1, year)"), ("ytd", "to_date(year)"), ("to_date(day)", "to_date(month)"), ("D90x", "D90"), ("life(7)", "D7")])
def test_a_modifier_near_a_built_in_one_gets_its_form(written: str, form: str):
    said = refused(measures=[f"paid@{written}"])
    assert "unknown modifier" in said and f"@{form}" in said
    engine().compile({"measures": [f"paid@{form}"], "by": ["month"], "as_of": AS_OF})            # the form is one the engine reads
    with pytest.raises(ModelError, match=re.escape(form)):
        engine(measures={"x": {"expr": f"paid@{written} / orders"}})


def test_a_word_near_nothing_gets_no_form_and_a_modifier_of_the_model_its_name():
    assert refused(measures=["paid@nope"]).endswith("unknown modifier 'nope'") and refused(measures=["paid@bigg"]).endswith("did you mean big?")
