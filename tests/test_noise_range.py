"""An interval by the delta method kept within the measure's range (docs/design/noise.md, step 16; 20 Dec 2026).

The normal interval of a total of a few large values passes below 0, and that of a relative change below -1. A measure
that cannot be negative (a count, a sum the model marks `never_negative` or the data profile finds no value below 0 of)
has its low bound clipped at 0, `@relative_change` of one at -1, with the note INTERVAL_CLIPPED in the rows where it was.
Each bound is computed here by hand from each customer's totals."""
from __future__ import annotations

import math

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, build

Z = 1.959963984540054

MODEL = """
name: clip
tables:
  customers: {key: customer_id}
entity: {table: customers, key: customer_id, anchor: first_order}
facts:
  orders: {table: orders, date: order_date, entity: customer_id}
  customers: {table: customers, date: first_order_date, entity: customer_id}
measures:
  revenue: {fact: orders, agg: sum, expr: amount, never_negative: true}
  raw: {fact: orders, agg: sum, expr: amount}
  net: {fact: orders, agg: sum, expr: "amount - 60"}
  orders: {fact: orders, agg: count}
"""

ORDERS = [(1, 1.0, "2026-01-05"), (2, 100.0, "2026-01-06"), (3, 50.0, "2026-02-03"), (1, 2.0, "2026-02-04"), (1, 1.0, "2026-02-05"), (1, 1.0, "2026-02-06")]


@pytest.fixture()
def data():
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INTEGER, first_order_date DATE)")
    con.execute("CREATE TABLE orders (customer_id INTEGER, amount DOUBLE, order_date DATE)")
    con.execute("INSERT INTO customers VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01'), (3, DATE '2026-01-01')")
    con.executemany("INSERT INTO orders VALUES (?, ?, CAST(? AS DATE))", ORDERS)
    return con


def _totals(month: int) -> dict[int, tuple[float, int]]:
    out: dict[int, tuple[float, int]] = {}
    for c, a, d in ORDERS:
        if int(d[5:7]) == month:
            s, n = out.get(c, (0.0, 0))
            out[c] = (s + a, n + 1)
    return out


def _run(engine: Engine, measures: list[str]) -> tuple[dict, list]:
    r = engine.run({"measures": measures, "by": ["month"], "intervals": True, "min_group": False})
    return {row[0].month: dict(zip(r.columns[1:], row[1:])) for row in r.rows}, list(r.notes)


def test_a_total_that_cannot_be_negative_keeps_its_low_bound_at_0(data):
    """January: two customers, 1 and 100: revenue 101 ± 1.96 sqrt(1 + 100^2) passes below 0. revenue (marked) and
    orders (a count) are clipped at 0, their high bounds as they were; raw (the same sum, unmarked, no profile) is not."""
    got, notes = _run(Engine(build(yaml.safe_load(MODEL)), con=data, check_keys=False), ["revenue", "raw", "orders"])
    for month in (1, 2):
        t = _totals(month)
        rev, n = sum(s for s, _ in t.values()), sum(k for _, k in t.values())
        hr, hn = Z * math.sqrt(sum(s * s for s, _ in t.values())), Z * math.sqrt(sum(k * k for _, k in t.values()))
        row = got[month]
        assert [row["revenue__low"], row["revenue__high"]] == pytest.approx([max(0.0, rev - hr), rev + hr])
        assert [row["raw__low"], row["raw__high"]] == pytest.approx([rev - hr, rev + hr])
        assert [row["orders__low"], row["orders__high"]] == pytest.approx([max(0.0, n - hn), n + hn])
    assert got[1]["raw__low"] < 0 and got[1]["revenue__low"] == 0
    clipped = [n for n in notes if n.code == "INTERVAL_CLIPPED"]
    assert [n.split(":")[0] for n in clipped] == ["revenue", "orders"]
    assert "in 2 of 2 rows" in clipped[0]
    noise = next(n for n in notes if n.code == "NOISE")
    assert "revenue, orders: never negative, the low bound kept at 0" in noise


def test_a_change_of_such_a_measure_keeps_its_low_bound_at_minus_1(data):
    """February against January: revenue 54 against 101. Each customer's pull on (N - T) / T is n_e / T - N t_e / T^2
    (the delta method); the normal interval passes below -1, a fall of more than 100 %: clipped at -1. A difference
    (`@delta`) is not clipped: it can be negative."""
    engine = Engine(build(yaml.safe_load(MODEL)), con=data, check_keys=False)
    got, notes = _run(engine, ["revenue@relative_change(-1, month)", "revenue@delta(-1, month)", "raw@relative_change(-1, month)"])
    now, then = _totals(2), _totals(1)
    n, t = sum(s for s, _ in now.values()), sum(s for s, _ in then.values())
    v = sum((now.get(c, (0.0, 0))[0] / t - n * then.get(c, (0.0, 0))[0] / t ** 2) ** 2 for c in {*now, *then})
    value = n / t - 1
    row = got[2]
    assert row["revenue@relative_change(-1, month)"] == pytest.approx(value)
    assert value - Z * math.sqrt(v) < -1
    assert [row["revenue@relative_change(-1, month)__low"], row["revenue@relative_change(-1, month)__high"]] == pytest.approx([-1.0, value + Z * math.sqrt(v)])
    assert row["raw@relative_change(-1, month)__low"] == pytest.approx(value - Z * math.sqrt(v))
    d = sum((now.get(c, (0.0, 0))[0] - then.get(c, (0.0, 0))[0]) ** 2 for c in {*now, *then})
    assert row["revenue@delta(-1, month)__low"] == pytest.approx(n - t - Z * math.sqrt(d))
    assert [x.split(":")[0] for x in notes if x.code == "INTERVAL_CLIPPED"] == ["revenue@relative_change(-1, month)"]


def test_the_data_profile_marks_a_sum_without_negative_values(data):
    """An engine made with a connection reads the least value of each plain sum: raw has none below 0 (marked, its
    interval clipped), net (amount - 60) has (not marked); revenue is marked by the model already (not read)."""
    engine = Engine(build(yaml.safe_load(MODEL)), con=data)
    assert engine.profile is not None and engine.profile.never_negative == ("raw",)
    got, notes = _run(engine, ["raw", "net"])
    t = _totals(1)
    raw, net = sum(s for s, _ in t.values()), sum(s - 60 * k for s, k in t.values())
    assert got[1]["raw__low"] == 0
    assert got[1]["net__low"] == pytest.approx(net - Z * math.sqrt(sum((s - 60 * k) ** 2 for s, k in t.values())))
    assert raw > 0 and [x.split(":")[0] for x in notes if x.code == "INTERVAL_CLIPPED"] == ["raw"]


def test_the_bootstrap_is_not_clipped(data):
    """The bootstrap's interval stays in the range by itself (each replicate's value is the measure's): no clip, no note."""
    r = Engine(build(yaml.safe_load(MODEL)), con=data, check_keys=False).run(
        {"measures": ["revenue"], "by": ["month"], "intervals": {"bootstrap": 50}, "min_group": False})
    assert all(row[2] is None or row[2] >= 0 for row in r.rows)
    assert not [n for n in r.notes if n.code == "INTERVAL_CLIPPED"]


@pytest.mark.parametrize("measure, error", [
    ("{fact: orders, agg: count, never_negative: true}", "a count is never negative already"),
    ("{fact: orders, agg: count_distinct, expr: customer_id, never_negative: true}", "a count_distinct is never negative already"),
    ("{expr: revenue / orders, never_negative: true}", "unknown key .never_negative."),
    ("{fact: orders, agg: sum, expr: amount, never_negative: 1}", "never_negative is true or false"),
])
def test_never_negative_is_refused_where_it_says_nothing(measure, error):
    model = yaml.safe_load(MODEL)
    model["measures"]["x"] = yaml.safe_load(measure)
    with pytest.raises(ModelError, match=error):
        build(model)
