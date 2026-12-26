"""Why a number changed: the split of a change into mix and rate by the groups of a dimension, and the search for the
dimensions that explain it (docs/design/change.md). Each period's numbers against SQL written by hand or the reference
evaluator, on every database; the parts against Kitagawa's and Das Gupta's formulas written out here, not the engine's
Shapley sums."""
from __future__ import annotations

from fractions import Fraction

import jsonschema
import pytest
import yaml
from conftest import MODEL, said, shop_engine
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, QueryError, answer_schema, build
from maratus.change import compile_split, split_rows
from maratus.drivers import search
from maratus.model import load

AS_OF = "2026-04-01"
MARCH = ["2026-03-01", "2026-03-31"]

# Simpson's paradox by hand: in February ten German orders of 10 and ten French of 100, five British of 50; in March
# ninety German orders of 11, ten French of 110 and ten American of 30. Germany's and France's average orders both rise
# by 10 %, the whole's falls from 54 to 21.7: the orders moved to the country that pays less. Every order completed or
# refunded half and half at the same amounts (status explains nothing), every one from campaign 1 (one channel).
SIMPSON = [("DE", 1, "2026-02", 10, 10.0), ("FR", 2, "2026-02", 10, 100.0), ("GB", 4, "2026-02", 5, 50.0),
           ("DE", 1, "2026-03", 90, 11.0), ("FR", 2, "2026-03", 10, 110.0), ("US", 3, "2026-03", 10, 30.0)]


def with_measures(**entries):
    """The shop's model with these measures' entries changed (each a mapping merged into the entry, or a new entry)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for name, entry in entries.items():
        raw["measures"][name] = {**raw["measures"].get(name, {}), **entry}
    return build(raw)


def simpson_engine(con, backend, model=None) -> Engine:
    """The shop's model (or `model`) over the orders and customers of SIMPSON (tables chg_*), copied to the backend."""
    con.execute("CREATE OR REPLACE TABLE chg_customers AS SELECT * FROM customers WHERE false")
    con.execute("""INSERT INTO chg_customers (customer_id, first_order_date, acq_campaign_id, country, signup_date) VALUES
                   (1, DATE '2026-02-01', 1, 'DE', DATE '2026-01-20'), (2, DATE '2026-02-01', 1, 'FR', DATE '2026-01-20'),
                   (3, DATE '2026-03-01', 1, 'US', DATE '2026-02-20'), (4, DATE '2026-01-15', 1, 'GB', DATE '2026-01-10')""")
    con.execute("CREATE OR REPLACE TABLE chg_orders AS SELECT * FROM orders WHERE false")
    n = 0
    for _, customer, month, count, amount in SIMPSON:
        rows = []
        for j in range(count):
            n += 1
            rows.append(f"({n}, {customer}, 1, DATE '{month}-{1 + j % 28:02d}', {amount}, '{'completed' if j % 2 else 'refunded'}')")
        con.execute(f"INSERT INTO chg_orders (order_id, customer_id, campaign_id, order_date, amount, status) VALUES {', '.join(rows)}")
    tables = backend.load(["orders", "customers"], prefix="chg_") or {"orders": "chg_orders", "customers": "chg_customers"}
    return Engine(model or load(MODEL), tables, dialect=backend.name)


def run(backend, engine: Engine, request: dict, dimension: str, **kw):
    s = compile_split(engine.model, request, dimension, kw.get("shift"), kw.get("volume"), engine.tables, engine.dialect)
    return s, split_rows(s, backend.query(s.sql))


def kitagawa(groups: dict, start, end) -> dict:
    """mix and rate of each group, written out: share s and rate r in both periods (a group in one period only takes
    the rate it has); mix = (s1 - s0) * ((r0 + r1) / 2 - (R0 + R1) / 2), rate = (r1 - r0) * (s0 + s1) / 2. None for a
    group with a numerator and no denominator in a period."""
    a = {p: sum(g[p][0] for g in groups.values()) for p in (start, end)}
    b = {p: sum(g[p][1] for g in groups.values()) for p in (start, end)}
    whole = {p: a[p] / b[p] for p in (start, end)}
    out = {}
    for key, g in groups.items():
        if any(g[p][0] and not g[p][1] for p in (start, end)):
            out[key] = None
            continue
        s0, s1 = g[start][1] / b[start], g[end][1] / b[end]
        r0 = g[start][0] / g[start][1] if g[start][1] else None
        r1 = g[end][0] / g[end][1] if g[end][1] else None
        r0, r1 = (r0 if r0 is not None else r1 or 0), (r1 if r1 is not None else r0 or 0)
        out[key] = ((s1 - s0) * ((r0 + r1) / 2 - (whole[start] + whole[end]) / 2), (r1 - r0) * (s0 + s1) / 2)
    return out


def three(x0, x1, y0, y1, z0, z1):
    """The part of the first factor of x * y * z (Das Gupta, 1993)."""
    return (x1 - x0) * ((y0 * z0 + y1 * z1) / 3 + (y0 * z1 + y1 * z0) / 6)


def das_gupta(groups: dict, start, end) -> dict:
    """volume, mix and rate of each group of a sum a against its volume b, written out (Das Gupta's three factors: the
    whole's b, the group's share of it, its rate), the mix counted against the whole's rate; None as in kitagawa."""
    v = {p: sum(g[p][1] for g in groups.values()) for p in (start, end)}
    whole = {p: sum(g[p][0] for g in groups.values()) / v[p] for p in (start, end)}
    out = {}
    for key, g in groups.items():
        if any(g[p][0] and not g[p][1] for p in (start, end)):
            out[key] = None
            continue
        s0, s1 = g[start][1] / v[start], g[end][1] / v[end]
        r0 = g[start][0] / g[start][1] if g[start][1] else None
        r1 = g[end][0] / g[end][1] if g[end][1] else None
        r0, r1 = (r0 if r0 is not None else r1 or 0), (r1 if r1 is not None else r0 or 0)
        out[key] = (three(v[start], v[end], s0, s1, r0, r1),
                    three(s0, s1, v[start], v[end], r0, r1) - three(s0, s1, v[start], v[end], whole[start], whole[end]),
                    three(r0, r1, v[start], v[end], s0, s1))
    return out


def by_hand(con, sql: str) -> dict:
    """{key: {period: (a, b)}} from SQL returning key, period, a, b (a period without the key: 0, 0)."""
    out: dict = {}
    rows = con.execute(sql).fetchall()
    periods = {r[1] for r in rows}
    for key, period, a, b in rows:
        out.setdefault(key, {p: (Fraction(0), Fraction(0)) for p in periods})[period] = (Fraction(float(a)), Fraction(float(b)))
    return out


def test_simpson_s_paradox_is_shown_not_fallen_into(con, backend):
    """Both countries' average order rises by 10 %, the whole's falls by 60 %: the split puts the fall in the mix (the
    orders moved to Germany, below the average) and a rise in the rate. A new country (US) and one gone (GB) are all mix.
    The parts add up to the change; a note names the paradox."""
    engine = simpson_engine(con, backend)
    s, o = run(backend, engine, {"measures": ["aov"], "period": MARCH, "as_of": AS_OF}, "country")
    assert o.columns == ("country", "start", "end", "share_start", "share_end", "mix", "rate", "part", "is_total")
    groups = by_hand(con, """SELECT c.country, strftime(o.order_date, '%Y-%m'), sum(o.amount), count(*) FROM chg_orders o
                             JOIN chg_customers c USING (customer_id) GROUP BY ALL""")
    want = kitagawa(groups, "2026-02", "2026-03")
    rows = {r[0]: r for r in o.rows if not r[-1]}
    assert list(rows) == ["DE", "FR", "GB", "US"]
    for country, (mix, rate) in want.items():
        r = rows[country]
        assert (r[5], r[6]) == pytest.approx((float(mix), float(rate)), rel=1e-9, abs=1e-12), country
        assert r[7] == pytest.approx(float(mix + rate), rel=1e-9, abs=1e-12)
    assert rows["DE"][2] > rows["DE"][1] and rows["FR"][2] > rows["FR"][1]          # each country's own aov rose
    total = o.rows[-1]
    assert total[-1] is True and (total[1], total[2]) == pytest.approx((54.0, 2390 / 110))
    assert total[7] == pytest.approx(2390 / 110 - 54.0, rel=1e-12)
    assert total[5] + total[6] == pytest.approx(total[7], rel=1e-12)
    assert total[5] < total[7] < 0 < total[6]                                         # the mix more than the fall, the rate up
    assert rows["US"][6] == 0 and rows["GB"][6] == 0                                  # one period only: all mix
    codes = [n.code for n in said(o.notes, backend)]
    assert codes == ["SPLIT_COMPARED", "SPLIT_ONE_PERIOD", "SPLIT_SIMPSON"]
    told = said(o.notes, backend)
    assert "GB, US" in told[1] and "every group's aov rose (2 groups), yet the whole's fell" in told[2]
    assert [[d.isoformat() for d in p] for p in s.periods] == [["2026-02-01", "2026-02-28"], MARCH]


def test_a_sum_splits_into_volume_mix_and_rate(con, backend):
    """Revenue per order (the volume): three factors, Das Gupta's formulas written out (the Shapley value of volume,
    share and rate): volume = dV * ((s0 r0 + s1 r1) / 3 + (s0 r1 + s1 r0) / 6), and so on; the mix of each group
    counted against the whole's revenue per order."""
    engine = simpson_engine(con, backend)
    _, o = run(backend, engine, {"measures": ["revenue"], "period": MARCH, "as_of": AS_OF}, "country", volume="orders")
    assert o.columns[5:9] == ("volume", "mix", "rate", "part")
    groups = by_hand(con, """SELECT c.country, strftime(o.order_date, '%Y-%m'), sum(o.amount), count(*) FROM chg_orders o
                             JOIN chg_customers c USING (customer_id) GROUP BY ALL""")
    want = das_gupta(groups, "2026-02", "2026-03")
    rows = {r[0]: r for r in o.rows if not r[-1]}
    for country, g in groups.items():
        assert rows[country][5:8] == pytest.approx([float(x) for x in want[country]], rel=1e-9, abs=1e-9), country
        assert rows[country][1:3] == pytest.approx([float(g["2026-02"][0]), float(g["2026-03"][0])])
    total = o.rows[-1]
    assert total[8] == pytest.approx(2390 - 1350) and sum(total[5:8]) == pytest.approx(total[8], rel=1e-12)


def test_a_sum_splits_against_the_volume_the_model_names(con, backend):
    """revenue with `volume: orders` in the model splits with none in the call, as Das Gupta's formulas written out over the
    orders; the request's modifiers go down to the volume (revenue@refunded against the refunded orders, not all of
    them: in GB 3 of 5 orders are refunded, elsewhere half); a `volume` of the call replaces the model's volume."""
    engine = simpson_engine(con, backend, with_measures(revenue={"volume": "orders"}))
    for measure, where in (("revenue", ""), ("revenue@refunded", "WHERE o.status = 'refunded'")):
        _, o = run(backend, engine, {"measures": [measure], "period": MARCH, "as_of": AS_OF}, "country")
        assert o.columns[5:9] == ("volume", "mix", "rate", "part")
        groups = by_hand(con, f"""SELECT c.country, strftime(o.order_date, '%Y-%m'), sum(o.amount), count(*) FROM chg_orders o
                                  JOIN chg_customers c USING (customer_id) {where} GROUP BY ALL""")
        want = das_gupta(groups, "2026-02", "2026-03")
        rows = {r[0]: r for r in o.rows if not r[-1]}
        for country in groups:
            assert rows[country][5:8] == pytest.approx([float(x) for x in want[country]], rel=1e-9, abs=1e-9), (measure, country)
        total = o.rows[-1]
        assert sum(total[5:8]) == pytest.approx(total[8], rel=1e-12)
        assert f"volume: orders{measure[7:]} (the model's volume of {measure}) of all moved" in said(o.notes, backend)[0], o.notes
    _, o = run(backend, engine, {"measures": ["revenue"], "period": MARCH, "as_of": AS_OF}, "country", volume="buyers")
    groups = by_hand(con, """SELECT c.country, strftime(o.order_date, '%Y-%m'), sum(o.amount), count(DISTINCT o.customer_id) FROM chg_orders o
                             JOIN chg_customers c USING (customer_id) GROUP BY ALL""")
    want = das_gupta(groups, "2026-02", "2026-03")
    assert {r[0]: r[5:8] for r in o.rows if not r[-1]} == {k: pytest.approx([float(x) for x in v], rel=1e-9, abs=1e-9) for k, v in want.items()}
    assert "volume: buyers of all moved" in said(o.notes, backend)[0]


@pytest.mark.parametrize("entries, said", [
    ({"aov": {"volume": "orders"}}, "aov is a ratio .*; a ratio's volume is its denominator"),
    ({"median_order": {"volume": "orders"}}, "median_order is a median; only a sum"),
    ({"revenue": {"volume": "aov"}}, "volume aov: aov is a ratio"),
    ({"revenue": {"volume": "median_order"}}, "volume median_order: median_order is a median"),
    ({"revenue": {"volume": "revenue"}}, "the measure itself"),
    ({"revenue": {"volume": "orders@no_whales"}}, "trimmed \\(@no_whales\\)"),
    ({"revenue": {"volume": "orders@share(paid)"}}, "a share or a comparison"),
    ({"revenue": {"volume": "orders@nosuch"}}, "unknown modifier nosuch"),
    ({"revenue": {"volume": "nosuch"}}, "not a reference to a measure"),
    ({"revenue": {"volume": 3}}, "volume must name the measure"),
    ({"net": {"expr": "revenue - aov", "volume": "orders"}}, "net is made of aov, a ratio"),
    ({"net": {"expr": "greatest(revenue, tips)", "volume": "orders"}}, "a formula that is not a sum"),
    ({"orders": {"volume": "net"}, "net": {"expr": "revenue / 2 - median_order"}}, "net is made of median_order, a median"),
])
def test_what_a_volume_in_the_model_refuses(entries, said):
    with pytest.raises(ModelError, match=said):
        with_measures(**entries)


def test_a_volume_the_model_allows():
    """A derived sum (times a number), a nested sum, a distinct count and a volume with a modifier load."""
    model = with_measures(net={"expr": "revenue - 0.5 * refunded_amount", "volume": "orders@completed"}, buyers={"volume": "new_customers"},
                          order_value={"agg": "sum", "of": "revenue", "per": "entity", "volume": "buyers"})
    assert (model.measures["net"].volume, model.measures["buyers"].volume, model.measures["order_value"].volume) == ("orders@completed", "new_customers", "buyers")


def test_a_group_with_a_numerator_and_no_denominator_has_no_parts(con, backend):
    """ARPU by country: revenue over the customers whose first order falls in the period. In February GB has revenue and
    no new customer, in March DE and FR: no share times rate, so their parts are empty and a note says how much of the
    change they hold; the totals row's parts and those groups' parts still add up to the change exactly."""
    engine = simpson_engine(con, backend)
    _, o = run(backend, engine, {"measures": ["arpu"], "period": MARCH, "as_of": AS_OF}, "country")
    rows = {r[0]: r for r in o.rows if not r[-1]}
    assert [k for k, r in rows.items() if r[5] is None] == ["DE", "FR", "GB"]
    total = o.rows[-1]
    assert total[7] == pytest.approx((990 + 1100 + 300) / 1 - (100 + 1000 + 250) / 2)
    assert total[5] + total[6] + sum(rows[k][7] for k in ("DE", "FR", "GB")) == pytest.approx(total[7], rel=1e-12)
    assert [n.code for n in said(o.notes, backend)][1:] == ["SPLIT_ONE_PERIOD", "SPLIT_NO_BASE"]


def test_each_period_is_the_reference_s_answer(con, backend):
    """On the shop: a ratio with modifiers, a formula of the request with a number, a ratio whose period as_of cuts
    (both periods cut to the same days), each period's groups the reference evaluator's answer to the request written
    out here, the parts Kitagawa's over them."""
    reference = lambda req: Evaluator(with_roles(load(MODEL)), con).answer(req)
    engine = shop_engine(backend.name)
    cases = [({"measures": ["aov@paid"], "period": MARCH, "as_of": AS_OF, "filters": {"status": "completed"}}, "country",
              ("revenue@paid", "orders@paid"), (["2026-02-01", "2026-02-28"], MARCH)),
             ({"measures": ["f"], "formulas": {"f": "100.0 * buyers / nullif(orders, 0)"}, "period": MARCH, "as_of": AS_OF}, "acq_channel",
              ("100.0 * buyers", "orders"), (["2026-02-01", "2026-02-28"], MARCH)),
             ({"measures": ["aov"], "period": "this month", "as_of": "2026-03-18"}, "channel",
              ("revenue", "orders"), (["2026-02-01", "2026-02-18"], ["2026-03-01", "2026-03-18"])),
             ({"measures": ["aov"], "period": ["2026-03-05", "2026-03-20"], "as_of": AS_OF}, "status",
              ("revenue", "orders"), (["2026-02-17", "2026-03-04"], ["2026-03-05", "2026-03-20"]))]
    for request, dimension, (a, b), periods in cases:
        s, o = run(backend, engine, request, dimension)
        assert [[d.isoformat() for d in p] for p in s.periods] == list(periods)
        groups: dict = {}
        for j, p in enumerate(periods):
            common = {k: v for k, v in request.items() if k not in ("measures", "formulas", "period")}
            req = {**common, "measures": ["__a", "__b"], "formulas": {"__a": a, "__b": b}, "period": p, "by": [dimension], "min_group": False}
            for key, va, vb in reference(req):
                groups.setdefault(key, [(Fraction(0), Fraction(0))] * 2)[j] = (Fraction(float(va or 0)), Fraction(float(vb or 0)))
        want = kitagawa({k: {0: v[0], 1: v[1]} for k, v in groups.items()}, 0, 1)
        rows = {r[0]: r for r in o.rows if not r[-1]}
        assert set(rows) == set(want), (request, set(rows), set(want))
        for key, parts in want.items():
            assert rows[key][5:7] == (pytest.approx([float(x) for x in parts], rel=1e-9, abs=1e-9) if parts else [None, None]), (request, key)
        total = o.rows[-1]
        assert total[5] + total[6] == pytest.approx(total[7], rel=1e-9, abs=1e-12)
        assert total[7] == pytest.approx((total[2] - total[1]), rel=1e-9, abs=1e-12)


def test_groups_that_do_not_add_up_are_not_split(engine, con):
    """Revenue per buyer by the channel of the orders: a buyer of both channels is in both groups, so the groups add up to more
    than the whole. The groups and their values are shown, every part empty, with a note naming both numbers. A
    dimension with no link to the measure's facts says so."""
    e = Engine.from_file(MODEL, con=con)
    r = e.mix_rate({"measures": ["arppu"], "period": MARCH, "as_of": AS_OF, "guards": False}, "channel")
    assert all(row[5:8] == (None, None, None) for row in r.rows) and r.rows[-1][1] is not None
    note = [n for n in r.notes if n.code == "SPLIT_NOT_ADDITIVE"]
    assert len(note) == 1 and "the groups of buyers add up to" in note[0], r.notes
    said = []
    for first, last, when in (("2026-02-01", "2026-02-28", "the period compared with"), ("2026-03-01", "2026-03-31", "`period`")):
        whole, groups = con.execute(f"""SELECT count(DISTINCT customer_id), (SELECT sum(n) FROM (SELECT count(DISTINCT o.customer_id) AS n FROM orders o
                                        JOIN campaigns c USING (campaign_id) WHERE o.order_date BETWEEN DATE '{first}' AND DATE '{last}' GROUP BY c.channel))
                                        FROM orders WHERE order_date BETWEEN DATE '{first}' AND DATE '{last}'""").fetchone()
        said.append(f"add up to {groups:,.6g} in {when}, the whole is {whole:,.6g}")
        assert groups > whole
    assert said[0] in note[0], (said, note)
    r = e.mix_rate({"measures": ["aov"], "period": MARCH, "as_of": AS_OF}, "category")
    assert [n.code for n in r.notes if n.code.startswith("SPLIT")] == ["SPLIT_NOT_ADDITIVE"] and "no link to category" in r.notes[-1]


@pytest.mark.parametrize("request_, dimension, volume, said", [
    ({"measures": ["revenue"], "period": MARCH}, "country", None, "is a sum: its change splits into mix and rate against a volume .* or name it in the model"),
    ({"measures": ["median_order"], "period": MARCH}, "country", None, "is a median, not a ratio of sums"),
    ({"measures": ["subscription_age"], "period": MARCH}, "country", None, "write it as a ratio of a sum and a count"),
    ({"measures": ["aov@no_whales"], "period": MARCH}, "country", None, "trimmed"),
    ({"measures": ["revenue@share(paid)"], "period": MARCH}, "country", None, "a share or a comparison is not a ratio"),
    ({"measures": ["aov"], "period": MARCH}, "country", "orders", "the measure \\(aov\\) is not a sum"),
    ({"measures": ["revenue"], "period": MARCH}, "country", "aov", "volume \\(aov\\) is not a sum"),
    ({"measures": ["aov"], "period": MARCH, "by": ["country"]}, "country", None, "takes no by"),
    ({"measures": ["aov"]}, "country", None, "needs `period`"),
    ({"measures": ["aov", "arpu"], "period": MARCH}, "country", None, "names one measure"),
    ({"measures": ["f"], "formulas": {"f": "revenue - refunded_amount"}, "period": MARCH}, "country", None, "not a ratio"),
    ({"measures": ["f"], "formulas": {"f": "aov / nullif(orders, 0)"}, "period": MARCH}, "country", None, "its numerator aov is not a sum"),
    ({"measures": ["aov"], "period": MARCH}, "month", None, "a calendar key"),
    ({"measures": ["aov"], "period": MARCH}, "countryy", None, "unknown dimension"),
])
def test_what_a_split_refuses(engine, request_, dimension, volume, said):
    with pytest.raises(QueryError, match=said):
        compile_split(engine.model, request_, dimension, volume=volume)


def test_the_search_names_what_explains_and_what_does_not(con, backend):
    """On SIMPSON: the country explains the fall (its mix); the status (half and half at the same amounts) explains
    nothing; the channel has one group; a dimension with more groups than the bound and one with no link are left out,
    each with its reason; the bound on dimensions cuts with a note."""
    engine = simpson_engine(con, backend)
    req = {"measures": ["aov"], "period": MARCH, "as_of": AS_OF}
    rows = []

    def ask(sql):
        rows.append(sql)
        return backend.query(sql)
    from maratus.drivers import search
    found = search(engine.model, req, lambda d: compile_split(engine.model, req, d, None, None, engine.tables, engine.dialect, None, 5), ask,
                   dimensions=["status", "country", "channel", "visit", "category", "currency"], max_dimensions=5)
    assert found.columns == ("dimension", "groups", "mix", "rate", "top", "top_lift", "explained")
    assert [r[0] for r in found.rows] == ["country"]
    country = found.rows[0]
    _, split = run(backend, engine, req, "country")
    total = split.rows[-1]
    assert country[1:4] == (4, pytest.approx(total[5]), pytest.approx(total[6])) and country[6] == 1.0
    codes = {n.code: n for n in found.notes}
    assert "status (0.00)" in codes["DRIVERS_NOTHING"] and "channel (one group)" in codes["DRIVERS_NOTHING"]
    assert "visit (more than 5 groups)" in codes["DRIVERS_SKIPPED"] and "category (no link to category" in codes["DRIVERS_SKIPPED"]
    assert "left out: currency" in codes["DRIVERS_CUT"] and "aov 54 over 2026-02-01" in codes["DRIVERS_CHANGE"]
    assert "by country: mix_rate: every group's aov rose" in codes["SPLIT_SIMPSON"]
    assert len(rows) == 5                    # currency is past the bound: not compiled


def test_a_dimension_made_of_the_measure_is_named():
    """A dimension whose value counts a base measure the searched measure is made of (orders per visit against revenue
    over orders) explains the change by construction: the search names it, through derived measures and modifiers;
    a dimension of another base measure (carts) or an attribute is not named."""
    from maratus.change import split_request
    from maratus.drivers import _own
    model = load(MODEL)
    _, shape = split_request(model, {"measures": ["aov"], "period": MARCH}, None)
    named = _own(model, shape, ["visit_orders", "visit_refunds", "customer_aov", "orders_d7", "session_carts", "country"])
    assert named == ["visit_orders (orders)", "visit_refunds (orders)", "customer_aov (orders, revenue)", "orders_d7 (orders)"]
    _, shape = split_request(model, {"measures": ["revenue"], "period": MARCH}, "orders")
    assert _own(model, shape, ["visit_orders", "session_carts"]) == ["visit_orders (orders)"]


def test_the_lift_of_a_group_against_the_rest():
    """A change in one group alone: its lift is the whole rate part, it is the top group and the dimension explains all
    of the change; a change of every group by the same amount: every lift 0, nothing explained."""
    from maratus.change import Outcome, Side, decompose
    from maratus.drivers import _score

    def scored(sides):
        parts, change = decompose(sides, 2)
        return _score("d", Outcome((), (), (), ("x", "y", "z"), tuple(parts), change, (None, None), None), 2)
    f = Fraction
    one = scored([Side((None, None), (f(10), f(20)), (f(10), f(10))), Side((None, None), (f(30), f(30)), (f(30), f(30))),
                  Side((None, None), (f(60), f(60)), (f(60), f(60)))])
    assert one.top == "x" and one.lift == f(1, 10) and one.explained == 1 and one.parts == (0, f(1, 10))
    even = scored([Side((None, None), (f(10), f(20)), (f(10), f(10))), Side((None, None), (f(30), f(60)), (f(30), f(30))),
                   Side((None, None), (f(60), f(120)), (f(60), f(60)))])
    assert even.explained == 0 and even.lift == 0


def test_the_engine_mcp_and_command_line_answer(con, tmp_path, capsys):
    """engine.mix_rate and engine.drivers answer in the shape of every answer; the command line prints them."""
    from maratus.__main__ import main
    path = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in ("orders", "customers", "campaigns"):
        con.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    con.execute("DETACH f")
    req = '{"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-01"}'
    assert main(["mix-rate", str(MODEL), str(path), "--request", req, "--dimension", "country"]) == 0
    assert main(["drivers", str(MODEL), str(path), "--request", req, "--dimensions", "country,acq_channel,status"]) == 0
    out = capsys.readouterr().out
    assert "share_start" in out and "SPLIT" not in out and "top_lift" in out
    e = Engine.from_file(MODEL, con=con)
    for result in (e.mix_rate({"measures": ["aov"], "period": MARCH, "as_of": AS_OF}, "country"),
                   e.drivers({"measures": ["aov"], "period": MARCH, "as_of": AS_OF}, dimensions=["country", "status"])):
        jsonschema.Draft202012Validator(answer_schema()).validate(result.to_dict())


def test_a_part_of_a_date_is_a_candidate_of_a_search(con, backend):
    """By hand: in February Mondays and Tuesdays each have 4 visits and 2 buys; in March Mondays buy once in 4, Tuesdays
    as before. Conversion falls from 1/2 to 3/8. The shares of the two days do not move (mix 0), the rate part is
    Monday's (1/4 - 1/2) * 1/2 = -1/8, and Monday's lift is the whole of it. day_of_week is no dimension of the model."""
    con.execute("CREATE OR REPLACE TABLE dw_users AS SELECT 1 AS user_id, DATE '2026-01-01' AS first_date")
    con.execute("""CREATE OR REPLACE TABLE dw_visits AS SELECT 1 AS user_id, d, i < b AS bought FROM (VALUES (DATE '2026-02-02', 2), (DATE '2026-02-03', 2),
                   (DATE '2026-03-02', 1), (DATE '2026-03-03', 2)) AS days(d, b), range(4) AS r(i)""")
    model = build(yaml.safe_load("""
        name: dw
        tables: {users: {key: user_id}}
        entity: {table: users, key: user_id, anchor: first_date}
        facts: {visits: {table: visits, date: d, entity: user_id}}
        measures:
          visits: {fact: visits, agg: count}
          buys: {fact: visits, agg: count, where: bought}
          conversion: {expr: "buys / nullif(visits, 0)"}
    """))
    tables = backend.load(["users", "visits"], prefix="dw_") or {"users": "dw_users", "visits": "dw_visits"}
    engine = Engine(model, tables, dialect=backend.name)
    body = {"measures": ["conversion"], "period": MARCH, "as_of": AS_OF, "intervals": False}

    def compiled(d):
        return compile_split(model, body, d, None, None, engine.tables, engine.dialect)

    found = search(model, body, compiled, backend.query, dimensions=["day_of_week"])
    row = dict(zip(found.columns, found.rows[0]))
    assert (row["dimension"], row["groups"], row["top"]) == ("day_of_week", 2, "1")
    assert (row["mix"], row["rate"], row["top_lift"], row["explained"]) == (0.0, -0.125, -0.125, 1.0)
