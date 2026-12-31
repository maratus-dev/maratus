"""A parameter as a key of `by`: a row per value it lists (SEMANTICS section 2), and a parameter as a number of the model, the length of a
window or what a trim leaves out (section 10). The numbers of the first tests are counted by hand from six rows."""
from __future__ import annotations

import copy
import datetime as dt
from decimal import Decimal

import duckdb
import pytest
import test_differential as differential
import yaml
from drawn_parts import EXAMPLES, run_part
from hypothesis import strategies as st
from reference import Data, Evaluator, with_roles
from reference.parameters import answer_per_value, written

from maratus import Engine, ModelError, QueryError, build
from maratus.dialect import DIALECTS

# Ann and Bob join on 1 January, Cat on 20 February. Ann sees an ad on her day 0 (10) and buys on day 4 (20); Bob sees one on day 9 (40) and
# buys on day 30 (80); Cat buys on her day 0 (160).
ROWS = """
CREATE TABLE people (id INTEGER, joined DATE, country TEXT);
INSERT INTO people VALUES (1, '2026-01-01', 'DE'), (2, '2026-01-01', 'FR'), (3, '2026-02-20', 'DE');
CREATE TABLE touches (person INTEGER, day DATE, seen TIMESTAMP, amount INTEGER, kind TEXT);
INSERT INTO touches VALUES (1, '2026-01-01', '2026-01-01 10:00', 10, 'view'), (1, '2026-01-05', '2026-01-05 10:00', 20, 'buy'),
                           (2, '2026-01-10', '2026-01-10 10:00', 40, 'view'), (2, '2026-01-31', '2026-01-31 12:00', 80, 'buy'),
                           (3, '2026-02-20', '2026-02-20 10:00', 160, 'buy');
"""
RAW = yaml.safe_load("""
name: windows
tables: {people: {key: id}}
entity: {table: people, key: id, anchor: joined}
facts: {touches: {table: touches, date: day, time: seen, entity: person}}
dimensions: {country: {table: people, expr: country}, kind: {table: touches, expr: kind}}
parameters:
  window: {default: 30, values: [1, 7, 14, 30], description: days from joining}
  floor: {default: 0, values: [0, 50]}
  dropped: {default: 1, values: [1, 2]}
  step: {default: 1, values: [1, -5]}
  loose: {default: 5}
measures:
  amount: {fact: touches, agg: sum, expr: amount}
  early: {expr: "amount@D{window}"}
  best: {agg: max, of: "amount@D{window}", per: entity}
  large: {fact: touches, agg: count, where: "amount >= {floor}"}
  less: {fact: touches, agg: sum, expr: "amount -{step}"}
  less_once: {expr: "amount -{step}"}
funnels:
  path: {fact: touches, within: "{window} days", steps: {seen: "kind = 'view'", bought: "kind = 'buy'"}}
modifiers:
  steady: {trim: {measure: amount, drop_largest: "{dropped}"}}
""")
MODELED = build(RAW)
AS_OF = "2026-03-01"


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    con.execute(ROWS)
    yield Engine(MODELED, con=con)
    con.close()


def _codes(result) -> list[str]:
    return [n.code for n in result.notes]


def test_a_row_per_window_counted_by_hand(engine):
    """As of 1 March Cat has lived 10 days: her 160 is in the windows of 1 and 7 days, whose cohorts have lived them, and in no longer one. Day 1:
    10 + 160; the first 7 days: 10 + 20 + 160; 14: 10 + 20 + 40; 30: the same, Bob's 80 is on day 30, the 31st. The default in every row would say
    70 four times. The funnel: Ann bought 4 days after her ad, Bob 21 days and 2 hours, so within 30 days only."""
    got = engine.run({"measures": ["early", "best", "path.bought", "amount"], "by": ["window"], "as_of": AS_OF})
    assert got.columns == ("window", "early", "best", "path.bought", "amount")
    assert got.rows == ((1, 170, 160, 0, 310), (7, 190, 160, 1, 310), (14, 70, 40, 1, 310), (30, 70, 40, 2, 310))
    assert _codes(got).count("PER_VALUE") == 1
    mixed = [str(n) for n in got.notes if n.code == "LIFE_MIXED"]
    assert mixed and "`cohort` up to 2026-01-31 keeps the same cohorts in every row" in mixed[0]
    same = engine.run({"measures": ["early"], "by": ["window"], "as_of": AS_OF, "cohort": ["2026-01-01", "2026-01-31"]})
    assert same.rows == ((1, 10), (7, 30), (14, 70), (30, 70)) and "LIFE_MIXED" not in _codes(same)


def test_one_value_chosen_is_the_row_of_that_value(engine):
    for window, early, bought in ((1, 170, 0), (7, 190, 1), (30, 70, 2)):
        assert engine.run({"measures": ["early", "path.bought"], "filters": {"window": window}, "as_of": AS_OF}).rows == ((early, bought),)
    assert engine.run({"measures": ["early"], "as_of": AS_OF}).rows == ((70,),)          # the default


def test_the_key_stands_where_by_puts_it_and_the_whole_answer_is_sorted_and_cut(engine):
    request = {"measures": ["early"], "by": ["country", "window"], "filters": {"window": [7, 30]}, "as_of": AS_OF}
    assert engine.run(request).rows == (("DE", 7, 190), ("DE", 30, 30), ("FR", 30, 40))      # Bob has no row in his first 7 days
    assert engine.run(request | {"sort": ["early", "desc"], "limit": 2}).rows == (("DE", 7, 190), ("FR", 30, 40))
    assert engine.run(request | {"sort": ["window", "desc"]}).rows == (("DE", 30, 30), ("FR", 30, 40), ("DE", 7, 190))


def test_ranks_and_shares_are_of_the_rows_of_one_value(engine):
    got = engine.run({"measures": ["early", "place", "part"], "by": ["window", "country"], "filters": {"window": [14, 30]}, "as_of": AS_OF,
                      "formulas": {"place": "rank(early)", "part": "early / early@total"}})
    assert [r[:4] for r in got.rows] == [(14, "DE", 30, 2), (14, "FR", 40, 1), (30, "DE", 30, 2), (30, "FR", 40, 1)]
    assert [r[4] for r in got.rows] == pytest.approx([3 / 7, 4 / 7, 3 / 7, 4 / 7])


def test_a_trim_and_a_condition_take_the_value(engine):
    """Without the one with the most (Cat, 160) 150 is left, without two (Bob, 120) 30; touches of 50 or more: 80 and 160."""
    got = engine.run({"measures": ["amount@steady", "large"], "by": ["dropped", "floor"], "as_of": AS_OF})
    assert got.rows == ((1, 0, 150, 5), (1, 50, 150, 2), (2, 0, 30, 5), (2, 50, 30, 2))


def test_a_negative_value_after_a_minus_is_a_number(engine):
    """`amount -{step}` with -5 was written `amount --5`, a comment."""
    got = engine.run({"measures": ["less", "less_once"], "by": ["step"], "as_of": AS_OF})
    assert [tuple(map(float, r)) for r in got.rows] == [(-5, 335, 315), (1, 305, 309)]


def test_the_other_ways_of_asking(engine):
    assert engine.run({"measures": ["amount"], "by": ["floor"], "as_of": "data"}).rows == ((0, 310), (50, 310))
    assert engine.nearest({"measures": ["early"], "by": ["window"], "as_of": AS_OF}).refused == ()
    typo = engine.run({"measures": ["early"], "by": ["window"], "filters": {"country": ["DE", "fr"]}, "as_of": AS_OF})
    assert [str(n)[:36] for n in typo.notes if n.code == "FILTER_MATCHED_NOTHING"] == ["country: the filter value 'fr' is in"]
    ranged = engine.run({"measures": ["early"], "by": ["window"], "intervals": True, "as_of": AS_OF})
    assert ranged.columns == ("window", "early", "early__low", "early__high") and len(ranged.rows) == 4
    with pytest.raises(QueryError, match="window is a parameter of the model.*not of this way of asking"):
        engine.rows({"measures": ["early"], "by": ["window"], "as_of": AS_OF}, {"window": 7})


@pytest.mark.parametrize("request_, message", [
    ({"by": ["window"], "totals": True}, "totals, by: window is a parameter.*no total adds them up"),
    ({"by": ["window", "country"], "subtotals": True}, "subtotals, by: window is a parameter"),
    ({"by": ["window", "month"], "chart": {"width": 100}}, "chart, by: window is a parameter"),
    ({"by": ["loose"]}, r"by: loose is a parameter.*needs the parameter's `values`"),
    ({"by": ["window"], "filters": {"window": [7, 8]}}, "filters.window: 8 is not a value of the parameter window: one of 1, 7, 14, 30"),
    ({"by": ["window"], "filters": {"window": {"not": [7]}}}, "names the values to show"),
    ({"by": ["country"], "filters": {"window": [7, 14]}}, "takes one value"),
])
def test_what_a_row_per_value_does_not_take(engine, request_, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["early"], "as_of": AS_OF, **request_})


@pytest.mark.parametrize("section, name, value, message", [
    ("parameters", "window", {"default": 30, "values": [0, 30]}, r"with the parameter window = 0, one of its `values`"),
    ("parameters", "window", {"default": 30}, "parameter window: a formula.*lists its `values`"),
    ("modifiers", "steady", {"trim": {"measure": "amount", "drop_above": "{window}"}}, "steady: trim.drop_above"),
    ("measures", "early", {"expr": "amount", "guard": "amount > {window}"}, "window is a parameter, read in"),
])
def test_every_value_of_a_number_of_the_model_is_tried_at_load(section, name, value, message):
    raw = copy.deepcopy(RAW)
    raw[section][name] = value
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_two_values_that_do_not_go_together_are_refused(engine):
    """Each value of `first` and `last` is read with the other's default; days 9 to 4 are no window."""
    raw = copy.deepcopy(RAW)
    raw["parameters"] |= {"first": {"default": 0, "values": [0, 9]}, "last": {"default": 19, "values": [4, 19]}}
    raw["measures"]["middle"] = {"expr": "amount@life({first}, {last})"}
    two = Engine(build(raw), con=engine.con)
    assert two.run({"measures": ["middle"], "by": ["first"], "as_of": AS_OF}).rows == ((0, 70), (9, 40))
    with pytest.raises(QueryError, match="cannot be read with these values together.*first day of life comes after the last"):
        two.compile({"measures": ["middle"], "by": ["first", "last"], "as_of": AS_OF})


def test_a_model_of_two_entities_reads_the_value_for_the_one_picked(engine):
    """Countries as the second entity, alive from 1 January (DE) and 10 January (FR): on their first day Ann's 10 for Germany and Bob's 40 for France."""
    con = engine.con.cursor()
    con.execute("CREATE OR REPLACE TABLE lands (code TEXT, opened DATE)")
    con.execute("INSERT INTO lands VALUES ('DE', '2026-01-01'), ('FR', '2026-01-10')")
    con.execute("CREATE OR REPLACE TABLE landed AS SELECT t.*, p.country AS land FROM touches t JOIN people p ON p.id = t.person")
    raw = copy.deepcopy(RAW)
    raw["tables"]["lands"] = {"key": "code"}
    raw["facts"]["touches"] |= {"table": "landed", "entities": {"land": "land"}}
    raw["dimensions"]["kind"]["table"] = "landed"
    raw["entities"] = {"land": {"table": "lands", "key": "code", "anchor": "opened"}}
    two = Engine(build(raw), con=con)
    request = {"measures": ["early"], "by": ["window"], "filters": {"window": [1, 7]}, "as_of": AS_OF}
    assert two.run(request).rows == ((1, 170), (7, 190))
    assert two.run(request | {"entity": "land"}).rows == ((1, 50), (7, 70))


def test_the_schema_the_catalog_and_the_description_say_it():
    schema = Engine(MODELED).request_schema()["properties"]
    assert "window" in schema["by"]["items"]["anyOf"][0]["enum"] and "loose" not in schema["by"]["items"]["anyOf"][0]["enum"]
    assert schema["filters"]["properties"]["window"]["anyOf"][1]["items"] == {"enum": [1, 7, 14, 30]}
    assert "a row per value" in Engine(MODELED).describe()


@pytest.mark.parametrize("dialect", sorted(DIALECTS))
def test_every_database_gets_one_statement(dialect):
    c = Engine(MODELED, dialect=dialect).compile({"measures": ["early", "path.bought", "amount@steady"], "by": ["window", "country"], "as_of": AS_OF,
                                                  "sort": ["early", "desc"], "limit": 3})
    assert c.columns == ("window", "country", "early", "path.bought", "amount@steady")
    assert c.sql.upper().count("UNION ALL") >= 3 and "__maratus_parameter" not in c.sql and "{" not in c.sql


# --- the shop: the reference written from SEMANTICS, and drawn requests ---

SHOP = copy.deepcopy(differential.RAW)                 # the shop with the measures and dimensions the differential test draws
SHOP["parameters"] = {"days": {"default": 7, "values": [3, 7, 30]}, "least": {"default": 100, "values": [100, 40.5]},
                      "state": {"default": "completed", "values": ["completed", "refunded"]}}
SHOP["measures"] |= {"early_revenue": {"expr": "revenue@D{days} / nullif(new_customers@D{days}, 0)"}, "large_orders": {"fact": "orders", "agg": "count", "where": "amount >= {least}"},
                     "best_early": {"agg": "max", "of": "revenue@D{days}", "per": "entity"}}
SHOP["modifiers"] |= {"in_state": {"where": "{status} = {state}"}}
SHOPPED = build(SHOP)


@pytest.mark.parametrize("request_", [
    {"measures": ["early_revenue", "best_early", "orders"], "by": ["month", "days"]},
    {"measures": ["large_orders", "early_revenue"], "by": ["least", "country", "days"], "filters": {"days": [3, 30], "state": "refunded"}, "sort": ["days", "desc"]},
    {"measures": ["revenue@in_state", "large_orders@in_state"], "by": ["state", "acq_channel"], "filters": {"least": 40.5}, "sort": [["acq_channel", "desc"]], "limit": 5},
])
def test_the_shop_agrees_with_the_reference(dirty, request_):
    request_ = {**request_, "as_of": "2026-04-20"}

    def answer(raw: dict, req: dict) -> list[tuple]:
        model = with_roles(build(raw))
        return Evaluator(model, dirty, Data(model, dirty)).answer(req)
    want = answer_per_value(SHOP, request_, answer)
    got = Engine(SHOPPED, con=dirty).run(request_).rows
    assert len(got) == len(want) > 2
    for g, w in zip(got, want, strict=True):
        assert [x if not isinstance(x, (int, float)) else pytest.approx(x, rel=1e-9) for x in w] == list(g)


@st.composite
def drawn(draw) -> dict:
    """An ordinary drawn request with one or two parameters among its keys and a measure that reads them; no total rows."""
    req = {k: v for k, v in draw(differential.requests()).items() if k not in ("totals", "subtotals", "sort", "limit", "sort_groups", "having", "formulas")}
    own = draw(st.lists(st.sampled_from(["early_revenue", "large_orders", "best_early", "revenue@in_state", "aov@in_state", "early_revenue@paid"]), min_size=1, max_size=2, unique=True))
    req["measures"] = [*own, *[m for m in req["measures"] if m.split("@")[0] in SHOPPED.measures or "." in m][:1]]
    by = [*req.get("by", [])][:2]
    for p in draw(st.lists(st.sampled_from(sorted(SHOP["parameters"])), min_size=1, max_size=2, unique=True)):
        by.insert(draw(st.integers(0, len(by))), p)
        if draw(st.booleans()):
            req["filters"] = {**(req.get("filters") or {}), p: draw(st.lists(st.sampled_from(SHOP["parameters"][p]["values"]), min_size=1, max_size=2, unique=True))}
    return req | {"by": by}


PLAIN: dict[str, Engine] = {}
SHOP_ENGINE = Engine(SHOPPED)
dirty = differential.dirty              # its data, with rows without a customer, a date, a product


@pytest.mark.parametrize("shard", range(4))
def test_drawn_rows_are_those_of_the_model_written_with_each_value(dirty, shard):
    """Each value's rows against the engine on the model written with the literal: the ordinary requests are the differential test's to check."""
    def run(req: dict) -> None:
        def answer(raw: dict, plain: dict) -> list[tuple]:
            key = repr([raw["measures"][n] for n in ("early_revenue", "large_orders")] + [raw["modifiers"]["in_state"]])
            if key not in PLAIN:
                PLAIN[key] = Engine(build({k: v for k, v in raw.items() if k not in ("saved", "controls")}), con=dirty, check_keys=False)
            return list(PLAIN[key].run(plain).rows)
        try:
            want = answer_per_value(SHOP, req, answer)
        except QueryError:
            with pytest.raises(QueryError):
                SHOP_ENGINE.compile(req)
            return
        got = Engine(SHOPPED, con=dirty, check_keys=False).run(req).rows

        def shown(rows) -> list[str]:         # to 12 digits first: 102.62406249999998 and 102.62406250000004 are one number, and lie on both sides of a half of the ninth
            return sorted(repr([float(f"{float(f'{x:.12g}'):.9g}") if isinstance(x, (int, float, Decimal)) and abs(x) > 1e-9 else 0.0 if isinstance(x, (int, float, Decimal)) else str(x) if isinstance(x, dt.date) else x for x in r]) for r in rows)
        assert shown(got) == shown(want)
    run_part(run, "test_drawn_rows_per_value", drawn(), [], EXAMPLES, shard, 4)


def test_the_reference_writes_the_literal_everywhere():
    raw = written(RAW, {"window": 7, "dropped": 2})
    assert raw["measures"]["early"]["expr"] == "amount@D7" and raw["funnels"]["path"]["within"] == "7 days"
    assert raw["modifiers"]["steady"]["trim"]["drop_largest"] == 2 and raw["measures"]["large"]["where"] == "amount >= 0"
