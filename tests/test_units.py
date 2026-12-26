"""The units of a formula: a formula adds,
subtracts and compares only equal units, a division divides them. Two declared units that differ are refused; a count
against a value where a side declares none is answered with the note UNITS_MIXED. The numbers of what is answered are
checked against SQL written here."""
from __future__ import annotations

import duckdb
import pytest
import yaml
from conftest import MODEL as SHOP

from maratus import Engine, ModelError, QueryError, build, load

MODEL = """
name: units
facts:
  orders: {table: orders, date: order_date}
measures:
  revenue: {fact: orders, agg: sum, expr: amount, unit: EUR}
  items: {fact: orders, agg: sum, expr: quantity, unit: items}
  revenue_usd: {fact: orders, agg: sum, expr: amount * 1.1, unit: USD}
  tips: {fact: orders, agg: sum, expr: tip}
  orders: {fact: orders, agg: count}
  buyers: {fact: orders, agg: count_distinct, expr: customer_id}
  price: {expr: "revenue / nullif(items, 0)"}
"""


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (customer_id INTEGER, order_date DATE, amount DOUBLE, quantity INTEGER, tip DOUBLE)")
    con.execute("""INSERT INTO orders VALUES (1, '2026-01-05', 30, 3, 1), (2, '2026-01-07', 50, 1, 0), (1, '2026-02-03', 12, 4, 2),
                   (3, '2026-02-10', 9, 9, NULL)""")
    yield Engine(build(yaml.safe_load(MODEL)), con=con, check_keys=False), con
    con.close()


def _model(**measures: dict) -> dict:
    raw = yaml.safe_load(MODEL)
    raw["measures"].update(measures)
    return raw


@pytest.mark.parametrize("entry, says", [
    ({"expr": "revenue + items"}, "revenue (EUR) adds items (items)"),
    ({"expr": "revenue - revenue_usd"}, "revenue (EUR) subtracts revenue_usd (USD)"),
    ({"expr": "price - revenue"}, "price (EUR / items) subtracts revenue (EUR)"),
    ({"expr": "coalesce(revenue, items)"}, "revenue (EUR) is put beside items (items)"),
    ({"expr": "CASE WHEN revenue > 10 THEN revenue ELSE items END"}, "revenue (EUR) is a branch beside items (items)"),
    ({"expr": "revenue", "guard": "revenue > revenue_usd"}, "revenue (EUR) is compared with revenue_usd (USD)"),
    ({"fact": "orders", "agg": "sum", "expr": "amount", "unit": ["EUR"]}, "unit must be a word or a few"),
])
def test_two_declared_units_that_differ_are_refused_at_load(entry, says):
    with pytest.raises(ModelError) as e:
        build(_model(x=entry))
    assert says in str(e.value)
    assert "a formula adds, subtracts and compares only equal units" in str(e.value) or "unit" in entry


def test_what_loading_takes():
    """A division divides the units, a product multiplies them back; a number fits any unit; an undeclared value beside
    a declared one is not known to differ."""
    m = build(_model(a={"expr": "price * items - revenue"}, b={"expr": "revenue - tips + 2.5"}, c={"expr": "revenue / nullif(revenue_usd, 0) - 1"},
                     d={"expr": "greatest(revenue, 0)"}, e={"expr": "revenue@relative_change(-1, month) + buyers / nullif(orders, 0)"}))
    assert {"a", "b", "c", "d", "e"} <= set(m.measures)


def test_a_request_formula_of_two_declared_units_is_refused(engine):
    with pytest.raises(QueryError) as e:
        engine[0].run({"measures": ["f"], "formulas": {"f": "revenue + items"}, "by": ["month"]})
    assert e.value.code == "BAD_FORMULA" and "revenue (EUR) adds items (items)" in str(e.value)


def test_a_count_and_a_value_are_answered_with_a_note(engine):
    """revenue (EUR) plus orders (a count, no unit): answered, the sum is the hand-written one, and the note names the parts."""
    eng, con = engine
    r = eng.run({"measures": ["f", "g", "h"], "formulas": {"f": "revenue + orders", "g": "tips > buyers", "h": "revenue - tips"}, "by": ["month"]})
    want = con.execute("SELECT date_trunc('month', order_date)::DATE, sum(amount) + count(*), sum(tip) > count(DISTINCT customer_id), sum(amount) - sum(tip) "
                       "FROM orders GROUP BY 1 ORDER BY 1").fetchall()
    assert [tuple(row) for row in r.rows] == [tuple(w) for w in want]
    mixed = [n for n in r.notes if n.code == "UNITS_MIXED"]
    assert [n.split(":")[0] for n in mixed] == ["f", "g"]           # revenue - tips: a value and a value
    assert "revenue (EUR) adds orders (a count)" in mixed[0] and "tips (a value) is compared with buyers (a count)" in mixed[1]


def test_a_funnel_time_has_the_unit_of_the_funnel():
    """The shop's checkout times are in hours and in minutes: their difference is refused; a time over a count is answered."""
    eng = Engine(load(SHOP))
    with pytest.raises(QueryError) as e:
        eng.compile({"measures": ["f"], "formulas": {"f": "checkout.hours_to_buy - checkout.minutes_to_cart"}, "by": ["month"]})
    assert "checkout.hours_to_buy (hours) subtracts checkout.minutes_to_cart (minutes)" in str(e.value)
    eng.compile({"measures": ["f"], "formulas": {"f": "checkout.hours_to_buy * 60 / nullif(checkout.minutes_to_cart, 0)"}, "by": ["month"]})


def test_the_shop_model_mixes_no_units():
    """No measure of the shop model, nor of the packs, mixes a count with a value: nothing to note in what they define."""
    from maratus.model import units_note
    m = load(SHOP)
    assert [n for n in m.measures if units_note(m.measures, n)] == []
