"""The noise of a trim's or a cap's threshold in `intervals` (docs/design/noise.md, step 15; 20 Dec 2026).

Each interval is held to the formulas computed in Python (thresholds_ref.py) from each customer's totals read by hand:
every customer scored in the row pulls the threshold by (p - 1{s <= Q}), times the slope of the measure along it (a
trim: the measure's mean at the threshold; a cap: the capped customers' share times the spacing of the scores at Q).
Before, the threshold was taken as given: the kept customers' totals alone (a trim), the capped totals alone (a cap)."""
from __future__ import annotations

import math

import pytest
from conftest import shop_engine
from test_noise import order_statistics, weights
from thresholds_ref import Threshold, quantile

from maratus import Engine

Z = 1.959963984540054


def _by_country(con) -> dict:
    """Each country's customers' revenue and orders, and its guests' orders (no customer: a unit each)."""
    rows = con.execute("SELECT c.country, o.customer_id, sum(o.amount), count(*) FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id "
                       "GROUP BY 1, 2").fetchall()
    guests = con.execute("SELECT amount FROM orders WHERE customer_id IS NULL").fetchall()
    out: dict = {}
    for country, cid, a, n in rows:
        if cid is not None:
            out.setdefault(country, {})[cid] = (a, n)
    return {"customers": out, "guests": [a for (a,) in guests]}


def _rows(backend, request: dict) -> dict:
    got = backend.query(shop_engine(backend.name).compile(request).sql)
    return {r[0]: r[1:] for r in got}


@pytest.mark.parametrize("measure, mod", [("revenue@no_whales", "no_whales"), ("revenue@core", "core"), ("revenue@no_top1", "no_top1"),
                                          ("buyers@no_whales", "no_whales"), ("orders@core", "core")])
def test_a_trimmed_total_counts_its_thresholds_pull(con, backend, measure, mod):
    """revenue@no_whales (above 0.99), @core (above 0.95 and below 0.05), @no_top1 (the largest 1), and two measures that are
    not the ranking one (buyers, orders), by country: each customer's component is its total where kept (0 where
    trimmed) plus c (p - 1{s <= Q}) at each threshold, c the measure's mean at the threshold. The variance is the sum of
    the squared components (and the guests' squared orders), not the kept customers' alone (for a total it can be
    narrower: the kept customers' pull goes against their own totals)."""
    spec = {"no_whales": {"top": 0.99}, "core": {"top": 0.95, "bottom": 0.05}, "no_top1": {"drop_largest": 1}}[mod]
    got = _rows(backend, {"measures": [measure], "by": ["country"], "intervals": True})
    data = _by_country(con)
    moved = 0
    for country, totals in data["customers"].items():
        value, lo, hi = got[country]
        th = Threshold([(c, round(a, 6), True) for c, (a, _) in totals.items()], "trim", **spec)
        x = {c: (a if measure.startswith("revenue") else 1.0 if measure.startswith("buyers") else float(n)) for c, (a, n) in totals.items() if th.kept(c)}
        corr = th.corrections(x)
        comps = [x.get(c, 0.0) + corr[c] for c in totals]
        units = [] if country is not None else [a if measure.startswith("revenue") else 0.0 if measure.startswith("buyers") else 1.0 for a in data["guests"]]
        v = sum(u * u for u in [*comps, *units])
        assert value == pytest.approx(sum(x.values()) + sum(units), rel=1e-9), country
        assert [lo, hi] == pytest.approx([value - Z * math.sqrt(v), value + Z * math.sqrt(v)], rel=1e-9), country
        moved += abs(v - sum(u * u for u in [*x.values(), *units])) > 1e-6 * v
    assert moved >= 2


def test_a_capped_total_counts_its_thresholds_pull(con, backend):
    """revenue@capped (top 0.95) and arpu@capped (revenue capped over every new customer) by country: a capped
    customer counts Q; each customer's component gets G S (p - 1{s <= Q}), G the capped customers (each x / s = 1),
    S the spacing of the scores at Q (their range over the band of ranks around it, over the ranks it spans)."""
    got = _rows(backend, {"measures": ["revenue@capped", "arpu@capped"], "by": ["country"], "intervals": True})
    data = _by_country(con)
    for country, totals in data["customers"].items():
        value, ratio, lo, hi, rlo, rhi = got[country]
        th = Threshold([(c, round(a, 6), True) for c, (a, _) in totals.items()], "cap", top=0.95)
        q = th.qh
        assert q is not None and q == pytest.approx(quantile([round(a, 6) for a, _ in totals.values()], 0.95))
        x = {c: a * q / round(a, 6) if round(a, 6) > q else a for c, (a, _) in totals.items()}
        corr = th.corrections(x)
        comps = {c: x[c] + corr[c] for c in totals}
        units = data["guests"] if country is None else []      # a guest's order: not capped, a unit of its own
        v = sum(u * u for u in [*comps.values(), *units])
        value_x = sum(x.values()) + sum(units)
        assert value == pytest.approx(value_x, rel=1e-9), country
        assert [lo, hi] == pytest.approx([value - Z * math.sqrt(v), value + Z * math.sqrt(v)], rel=1e-9), country
        new = {c for (c,) in con.execute("SELECT customer_id FROM customers WHERE country IS NOT DISTINCT FROM ?", [country]).fetchall()}
        b = len(new)
        r = value / b
        vr = sum((comps.get(c, 0.0) - r) ** 2 for c in new) + sum(comps[c] ** 2 for c in comps if c not in new) + sum(u * u for u in units)
        vr /= b * b
        assert ratio == pytest.approx(r, rel=1e-9)
        assert [rlo, rhi] == pytest.approx([r - Z * math.sqrt(vr), r + Z * math.sqrt(vr)], rel=1e-9), country


YUEN_MODEL = """
name: yuen
tables:
  customers: {key: customer_id}
entity: {table: customers, key: customer_id, anchor: first_order}
facts:
  orders: {table: orders, date: order_date, entity: customer_id}
  customers: {table: customers, date: first_order_date, entity: customer_id}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
  buyers: {fact: orders, agg: count_distinct, expr: customer_id}
  arppu: {expr: "revenue / nullif(buyers, 0)"}
  avg_revenue: {agg: avg, of: revenue, per: entity}
  spread: {fact: orders, agg: stddev, expr: amount}
modifiers:
  t: {trim: {measure: revenue, drop_above: 0.8}}
  c: {cap: {measure: revenue, quantile: 0.8}}
  n: {trim: {measure: revenue, drop_largest: 1}}
"""


def _yuen_engine(tmp_path, amounts: list[float]):
    import duckdb
    p = tmp_path / "m.yaml"
    p.write_text(YUEN_MODEL, encoding="utf-8")
    con = duckdb.connect()
    con.execute("CREATE TABLE customers(customer_id INT, first_order_date DATE)")
    con.execute("CREATE TABLE orders(customer_id INT, amount DOUBLE, order_date DATE)")
    con.executemany("INSERT INTO customers VALUES (?, DATE '2026-01-10')", [(i,) for i in range(len(amounts))])
    con.executemany("INSERT INTO orders VALUES (?, ?, DATE '2026-01-10')", list(enumerate(amounts)))
    return Engine.from_file(p), con


AMOUNTS = [1.0, 2.0, 2.5, 3.0, 4.0, 4.5, 5.0, 6.0, 7.5, 9.0, 12.0, 15.0, 30.0, 80.0, 200.0]


def test_the_trimmed_mean_is_yuens(tmp_path):
    """arppu@t (the mean of the customers kept under the 0.8 quantile): the interval is Yuen's, the winsorized sample's
    variance over the kept share (Charette 2025, eq. 7; Yuen 1974): sum (w - mean w)^2 / h^2, w each amount capped at
    Q, h the kept customers. Yuen's own h (h - 1) in place of h^2 is the n / (n - 1) of the Poisson model (noise.md)."""
    eng, con = _yuen_engine(tmp_path, AMOUNTS)
    value, lo, hi = eng.run({"measures": ["arppu@t"], "intervals": True, "min_group": False}, con=con).rows[0]
    q = quantile(AMOUNTS, 0.8)
    kept = [a for a in AMOUNTS if a <= q]
    h, n = len(kept), len(AMOUNTS)
    w = [min(a, q) for a in AMOUNTS]
    mean_w = sum(w) / n
    v = sum((x - mean_w) ** 2 for x in w) / h ** 2
    assert value == pytest.approx(sum(kept) / h)
    assert [lo, hi] == pytest.approx([value - Z * math.sqrt(v), value + Z * math.sqrt(v)], rel=1e-9)
    old = sum((a - value) ** 2 for a in kept) / h ** 2           # the kept customers alone (the threshold taken as given)
    assert v > 1.5 * old


def test_the_winsorized_mean_holds_the_density_at_the_cap(tmp_path):
    """arppu@c (each amount capped at the 0.8 quantile, over every customer): the winsorized mean's influence holds the
    capped share over the density at Q, (1 - p) / f(Q) (p - 1{y <= Q}); f(Q) by Siddiqui's spacing of the order
    statistics around Q's rank, Hall and Sheather's bandwidth."""
    eng, con = _yuen_engine(tmp_path, AMOUNTS)
    value, lo, hi = eng.run({"measures": ["arppu@c"], "intervals": True, "min_group": False}, con=con).rows[0]
    n = len(AMOUNTS)
    q = quantile(AMOUNTS, 0.8)
    c = 1 + 0.8 * (n - 1)
    from thresholds_ref import cube
    band = [a for r, a in enumerate(sorted(AMOUNTS), start=1) if abs(r - c) <= 1 or abs(r - c) ** 3 <= cube(0.8) * n * n]
    spacing = (max(band) - min(band)) / (len(band) - 1)
    p = sum(1 for a in AMOUNTS if a <= q) / n
    capped = sum(1 for a in AMOUNTS if a > q)
    w = [min(a, q) for a in AMOUNTS]
    mean_w = sum(w) / n
    infl = [x - mean_w + capped * spacing * (p - (a <= q)) for x, a in zip(w, AMOUNTS)]
    v = sum(i * i for i in infl) / n ** 2
    assert value == pytest.approx(mean_w)
    assert [lo, hi] == pytest.approx([value - Z * math.sqrt(v), value + Z * math.sqrt(v)], rel=1e-9)


FIVE = [1.0, 2.0, 3.0, 4.0, 10.0]
LEFT = ["revenue@n", "buyers@n", "arppu@n", "avg_revenue@n"]


def test_a_number_left_out_lets_the_next_one_in(tmp_path):
    """Five people pay 1, 2, 3, 4 and 10, the one who paid most is left out: 10 in all, of 4 people. Were the 10 not in the draw, the 4 would be the
    one left out: the 10 has a pull of 4 on the total and of 1 on the number. One of the others less moves nobody else. So the total's variance is
    1 + 4 + 9 + 16 + 4^2 = 46, the number's 4 + 1 = 5, and that of the 2.5 a head (1.5^2 + 0.5^2 + 0.5^2 + 1.5^2 + (4 - 2.5)^2) / 4^2 = 7.25 / 16. With the share kept,
    0.8, for the pull (what a quantile has), they were 0.2^2 + 1.2^2 + 2.2^2 + 3.2^2 + 3.2^2 = 26.8, 0.8 and the same 7.25 / 16 less 5 * 0.3^2 / 16."""
    eng, con = _yuen_engine(tmp_path, FIVE)
    row = eng.run({"measures": LEFT, "intervals": True, "min_group": False}, con=con).rows[0]
    assert row[:4] == pytest.approx((10, 4, 2.5, 2.5))
    for j, variance in enumerate((46, 5, 7.25 / 16, 7.25 / 16)):
        assert ((row[5 + 2 * j] - row[j]) / Z) ** 2 == pytest.approx(variance), LEFT[j]


def test_the_replicates_of_a_number_left_out_lie_around_the_value(tmp_path):
    """The same five by the bootstrap: the one left out, drawn w times, moves the total by 4 (w - 1) and the number by w - 1, nothing when drawn once.
    With 4 w and w every replicate lay 4 and 1 too high."""
    eng, con = _yuen_engine(tmp_path, FIVE)
    row = eng.run({"measures": LEFT, "intervals": {"bootstrap": 200}, "min_group": False}, con=con).rows[0]
    w = [weights(str(k), 200) for k in range(5)]
    total = [sum(w[k][r] * a for k, a in enumerate(FIVE[:4])) + 4 * (w[4][r] - 1) for r in range(200)]
    number = [sum(w[k][r] for k in range(4)) + w[4][r] - 1 for r in range(200)]
    apiece = [x / n if n else None for x, n in zip(total, number)]
    for j, values in enumerate((total, number, apiece, apiece)):
        assert row[4 + 2 * j:6 + 2 * j] == pytest.approx(order_statistics([x for x in values if x is not None], 0.95)), LEFT[j]


def test_a_spread_of_one_row_has_no_interval(tmp_path):
    """One order has no spread, and a replicate that draws its customer twice has two orders of one amount, a spread of 0: the ends were 0 and 0
    beside an empty value."""
    eng, con = _yuen_engine(tmp_path, [5.0])
    asked = {"measures": ["spread", "s"], "formulas": {"s": "coalesce(spread, 7)"}, "intervals": {"bootstrap": 50}, "min_group": False}
    assert eng.run(asked, con=con).rows[0] == (None, 7, None, None, 7, 7)
    con.execute("INSERT INTO orders VALUES (0, 7, DATE '2026-01-10')")
    value, _, lo, hi, *_ = eng.run(asked, con=con).rows[0]
    assert value == pytest.approx(math.sqrt(2)) and 0 < lo <= hi
