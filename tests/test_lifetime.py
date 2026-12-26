"""Engine.lifetime (docs/design/fits.md, SEMANTICS section 17): BG/NBD and Gamma-Gamma over the histogram one request
counts. The formulas by hand on one history, the histogram of a few rows by hand, and the parameters recovered from
entities simulated with known ones (checked once against the CDNOW sample of the papers too: docs/design/fits.md)."""
from __future__ import annotations

import datetime as dt
import math
import random

import duckdb
import pytest

from maratus import Engine, build
from maratus.compiler import compile_query
from maratus.errors import QueryError
from maratus.lifetime import BgNbd, FitError, Money, Pattern, bgnbd_log_likelihood, fit_bgnbd, fit_money, hyp2f1
from maratus.lifetime_request import histories, request_of

# --- by hand: r = 1, alpha = 2, a = 2, b = 1; one repeat purchase (x = 1), at t_x = 1, observed to T = 2.
# P(alive) = 1 / (1 + a / (b + x - 1) * ((alpha + T) / (alpha + t_x))^(r + x)) = 1 / (1 + 2 * (4 / 3)^2) = 9 / 41.
# The next 4 units: z = 4 / (alpha + T + 4) = 1 / 2; 2F1(2, 2; 3; z) = sum 2 (n + 1) / (n + 2) z^n = 2 / (1 - z) + 2 (ln(1 - z) + z) / z^2;
# E = (a + b + x - 1) / (a - 1) * (1 - (1 / 2)^2 * F) * P(alive) = 3 * (1 - F / 4) * 9 / 41.
# The likelihood: r alpha^r = 2; B(a, b + x) / B(a, b) = 1 / 3; alive (alpha + T)^-2 = 1 / 16; left a / (b + x - 1) (alpha + t_x)^-2 = 2 / 9:
# L = 2 * 1 / 3 * (1 / 16 + 2 / 9) = 41 / 216.
HAND = BgNbd(r=1.0, alpha=2.0, a=2.0, b=1.0, log_likelihood=0.0)


def test_one_history_by_hand():
    f = 2 / (1 - 0.5) + 2 * (math.log(0.5) + 0.5) / 0.25
    assert hyp2f1(2, 2, 3, 0.5) == pytest.approx(f, rel=1e-12)
    assert HAND.alive(1, 1.0, 2.0) == pytest.approx(9 / 41, rel=1e-12)
    assert HAND.expected(4.0, 1, 1.0, 2.0) == pytest.approx(3 * (1 - f / 4) * 9 / 41, rel=1e-12)
    assert bgnbd_log_likelihood(1, 2, 2, 1, [Pattern(1, 1.0, 2.0, 3)]) == pytest.approx(3 * math.log(41 / 216), rel=1e-12)
    assert HAND.alive(0, 0.0, 2.0) == 1.0       # it leaves only after a repeat purchase
    # Gamma-Gamma: p = 2, q = 3, gamma = 10; two purchases of 5 on average: p (gamma + x m) / (p x + q - 1) = 2 * 20 / 6
    assert Money(2.0, 3.0, 10.0, 0.0).expected(2, 5.0) == pytest.approx(20 / 3, rel=1e-12)


# --- the histogram by hand: A buys on 1 January twice and on the 15th, B once on the 8th, C on 1, 8 and 22 January; an
# order that is not paid is not a purchase. As of 29 January: A (x 1, t_x 14, T 28, days after the first worth 30), B
# (0, 0, 21), C (2, 21, 28, worth 30 each: 20 and 40). Orders counted instead of days would give A x = 2.
FEW = """CREATE TABLE customers (customer_id INTEGER, country VARCHAR, signup DATE);
CREATE TABLE orders (customer_id INTEGER, order_date DATE, amount DOUBLE, status VARCHAR);
INSERT INTO customers VALUES (1, 'de', DATE '2025-12-01'), (2, 'de', DATE '2025-12-01'), (3, 'fr', DATE '2025-12-01');
INSERT INTO orders VALUES (1, '2026-01-01', 10, 'paid'), (1, '2026-01-01', 5, 'paid'), (1, '2026-01-15', 30, 'paid'), (2, '2026-01-08', 7, 'paid'),
    (3, '2026-01-01', 8, 'paid'), (3, '2026-01-08', 20, 'paid'), (3, '2026-01-22', 40, 'paid'), (3, '2026-01-25', 99, 'void')"""
PAID = "status = 'paid'"
MODEL = {"entity": {"table": "customers", "key": "customer_id", "anchor": "signup"},
         "facts": {"orders": {"table": "orders", "date": "order_date", "entity": "customer_id"}},
         "dimensions": {"country": {"table": "customers", "expr": "country"}},
         "measures": {"orders": {"fact": "orders", "agg": "count", "where": PAID},
                      "revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "where": PAID}}}


def test_the_request_counts_the_histories_by_hand():
    con = duckdb.connect()
    con.execute(FEW)
    engine = Engine(build(MODEL), con=con)
    model, body = request_of(engine.model, "orders", ["country"], None, "2026-01-29", "revenue")
    got = Engine(model, con=con, check_keys=False).run(body)
    found = histories(got.rows, 1, got.dates["as_of"], "day", True)
    assert sorted(((h.group, h.pattern, h.mean) for h in found), key=repr) == [
        (("de",), Pattern(0, 0.0, 21.0, 1), None), (("de",), Pattern(1, 14.0, 28.0, 1), 30.0), (("fr",), Pattern(2, 21.0, 28.0, 1), 30.0)]


# --- recovery: entities simulated from the model itself
R, ALPHA, A, B = 0.8, 4.0, 1.2, 3.0          # purchases a week gamma(0.8, 4); leaving after a purchase beta(1.2, 3)
P, Q, GAMMA = 6.0, 4.0, 60.0
END = dt.date(2026, 1, 1)
AHEAD = 70


def simulated(n: int = 3000) -> tuple[list[tuple[int, dt.date, float]], float]:
    """Orders up to END of `n` customers whose first one is some day before it, and how many days with a purchase they
    really have in the AHEAD days after."""
    rnd = random.Random(7)
    rows: list[tuple[int, dt.date, float]] = []
    later = 0
    for c in range(n):
        rate, leaves = rnd.gammavariate(R, 1 / ALPHA) / 7, rnd.betavariate(A, B)      # per day
        rate_of_value = rnd.gammavariate(Q, 1 / GAMMA)
        first = END - dt.timedelta(days=rnd.randint(100, 500))
        rows.append((c, first, rnd.gammavariate(P, 1 / rate_of_value)))
        t, days = 0.0, set()
        while True:
            t += rnd.expovariate(rate)
            if t > (END - first).days + AHEAD:
                break
            day = first + dt.timedelta(days=math.ceil(t))
            if day > END:
                days.add(day)
            else:
                rows.append((c, day, rnd.gammavariate(P, 1 / rate_of_value)))
            if rnd.random() < leaves:
                break
        later += len(days)
    return rows, float(later)


@pytest.fixture(scope="module")
def shop():
    rows, later = simulated()
    con = duckdb.connect()
    con.execute("CREATE TABLE customers (customer_id INTEGER, country VARCHAR, signup DATE)")
    con.execute("CREATE TABLE orders (customer_id INTEGER, order_date DATE, amount DOUBLE, status VARCHAR)")
    con.executemany("INSERT INTO customers VALUES (?, ?, DATE '2024-01-01')", [(c, "de" if c % 3 else "fr") for c in sorted({r[0] for r in rows})])
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, 'paid')", rows)
    return Engine(build(MODEL), con=con), later


def test_the_parameters_and_the_future_of_simulated_customers_are_recovered(shop):
    engine, later = shop
    got = engine.lifetime("orders", AHEAD, by=["country"], as_of=END.isoformat(), money="revenue")
    assert got.columns == ("country", "entities", "repeating", "expected_purchases", "probability_alive", "expected_value")
    assert [r[0] for r in got.rows] == ["de", "fr"] and sum(r[1] for r in got.rows) == 3000
    expected = sum(r[3] for r in got.rows)
    assert expected == pytest.approx(later, rel=0.1)
    # the same histories by hand-written SQL, and the fit of them: the engine's answer adds nothing of its own
    raw = engine.con.execute("""SELECT x, t_x, age, count(*) FROM (SELECT count(DISTINCT order_date) - 1 AS x, (max(order_date) - min(order_date)) / 7.0 AS t_x,
                                        (? - min(order_date)) / 7.0 AS age FROM orders GROUP BY customer_id) GROUP BY ALL""", [END]).fetchall()
    fit = fit_bgnbd([Pattern(int(x), float(t_x), float(age), n) for x, t_x, age, n in raw])
    assert (fit.r, fit.alpha, fit.a, fit.b) == (pytest.approx(R, rel=0.2), pytest.approx(ALPHA, rel=0.25), pytest.approx(A, rel=0.35), pytest.approx(B, rel=0.35))
    assert expected == pytest.approx(sum(n * fit.expected(AHEAD / 7, int(x), float(t_x), float(age)) for x, t_x, age, n in raw), rel=1e-4)
    note = next(n for n in got.notes if getattr(n, "code", None) == "LIFETIME_FIT")
    assert f"r = {fit.r:.3g}"[:6] in note
    assert "Gamma-Gamma" in " ".join(got.notes)
    assert sum(r[5] for r in got.rows) == pytest.approx(expected * P * GAMMA / (Q - 1), rel=0.25)      # purchases times the mean value
    assert got.sql.count("lifetime_entities") >= 1


def test_what_cannot_be_fitted_is_refused(shop):
    engine, _ = shop
    with pytest.raises(FitError, match="no entity has a repeat purchase"):
        fit_bgnbd([Pattern(0, 0.0, 10.0, 50), Pattern(0, 0.0, 20.0, 50)])
    with pytest.raises(QueryError, match="not a dimension of the entity"):        # a column of the order, not of the customer
        Engine(build(MODEL | {"dimensions": MODEL["dimensions"] | {"status": {"table": "orders", "expr": "status"}}}),
               con=engine.con).lifetime("orders", 30, by=["status"])
    with pytest.raises(QueryError, match="a base measure"):
        engine.lifetime("aov", 30)
    with pytest.raises(QueryError, match="a sum over the fact"):
        engine.lifetime("orders", 30, money="orders")
    with pytest.raises(QueryError, match="no entity has a repeat purchase"):       # one day of data: nobody came back
        engine.lifetime("orders", 30, filters={"country": ["de"]}, as_of="2024-08-20")
    few = engine.lifetime("orders", 30, filters={"country": ["fr"]}, as_of="2024-11-01")
    assert any(getattr(n, "code", None) == "LIFETIME_UNSURE" for n in few.notes)


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_the_request_of_a_fit_compiles_on_every_database(dialect):
    model, body = request_of(build(MODEL), "orders", ["country"], None, "2026-01-29", "revenue")
    sql = compile_query(model, body, dialect=dialect).sql
    assert "lifetime_entities" in sql and "1970-01-01" in sql


def test_the_edges_of_the_dates_and_the_horizon(shop):
    engine, _ = shop
    with pytest.raises(QueryError, match="no entity has a purchase up to as_of"):      # before all the data
        engine.lifetime("orders", 30, as_of="2020-01-01")
    with pytest.raises(QueryError, match="no entity has a repeat purchase"):          # as_of is the first day of data: T = 0 for all
        engine.lifetime("orders", 30, as_of=engine.con.execute("SELECT CAST(min(order_date) AS VARCHAR) FROM orders").fetchone()[0])
    far = engine.lifetime("orders", 3650, as_of=END.isoformat())                       # ten years ahead: more than in one, still a number
    year = engine.lifetime("orders", 365, as_of=END.isoformat())
    assert math.isfinite(far.rows[0][2]) and far.rows[0][2] > year.rows[0][2] > 0
    # a customer whose first purchase is on as_of (x = 0, T = 0): counted, alive, and expected to buy
    try:
        engine.con.execute("INSERT INTO customers VALUES (100000, 'new', DATE '2025-12-01')")
        engine.con.execute("INSERT INTO orders VALUES (100000, ?, 50, 'paid')", [END])
        got = engine.lifetime("orders", 30, by=["country"], as_of=END.isoformat())
    finally:
        engine.con.execute("DELETE FROM orders WHERE customer_id = 100000")
        engine.con.execute("DELETE FROM customers WHERE customer_id = 100000")
    new = next(r for r in got.rows if r[0] == "new")
    assert new[1:3] == (1, 0) and new[4] == 1.0 and new[3] > 0


# by hand: customer 4 has orders (1 and 15 January, 10 and 20) and no row in `customers`: by section 17 it is an entity of
# the fit, in the empty group of `country`: x = 1, t_x = 14, T = 28, the day after the first worth 20
def test_an_entity_its_table_does_not_hold_is_counted_in_the_empty_group():
    con = duckdb.connect()
    con.execute(FEW)
    con.execute("INSERT INTO orders VALUES (4, '2026-01-01', 10, 'paid'), (4, '2026-01-15', 20, 'paid'), (NULL, '2026-01-09', 500, 'paid')")
    engine = Engine(build(MODEL), con=con)
    model, body = request_of(engine.model, "orders", ["country"], None, "2026-01-29", "revenue")
    got = Engine(model, con=con, check_keys=False).run(body)
    found = histories(got.rows, 1, got.dates["as_of"], "day", True)
    assert sorted(((h.group, h.pattern, h.mean) for h in found), key=repr) == [
        (("de",), Pattern(0, 0.0, 21.0, 1), None), (("de",), Pattern(1, 14.0, 28.0, 1), 30.0), (("fr",), Pattern(2, 21.0, 28.0, 1), 30.0),
        ((None,), Pattern(1, 14.0, 28.0, 1), 20.0)]
    model, body = request_of(engine.model, "orders", [], {"country": ["de"]}, "2026-01-29", None)     # no country: passes no filter
    got = Engine(model, con=con, check_keys=False).run(body)
    assert sum(h.pattern.n for h in histories(got.rows, 0, got.dates["as_of"], "day", False)) == 2


# the means of the purchases of 600 entities drawn from the Gamma-Gamma model itself, in some units and in others
def values() -> list[tuple[int, float, int]]:
    rnd = random.Random(3)
    out = []
    for _ in range(600):
        x, rate = rnd.randint(1, 5), rnd.gammavariate(Q, 1 / GAMMA)
        out.append((x, sum(rnd.gammavariate(P, 1 / rate) for _ in range(x)) / x, 1))
    return out


VALUES = values()


@pytest.mark.parametrize("scale", [1e-4, 1.0, 1e4])
def test_the_unit_of_money_changes_nothing_but_the_values(scale):
    base = fit_money(VALUES)
    got = fit_money([(x, m * scale, n) for x, m, n in VALUES])
    assert (got.p, got.q) == (pytest.approx(base.p, rel=1e-6), pytest.approx(base.q, rel=1e-6))
    assert got.gamma == pytest.approx(base.gamma * scale, rel=1e-6)
    assert got.expected(2, 9.0 * scale) == pytest.approx(base.expected(2, 9.0) * scale, rel=1e-6)
    # the log-likelihood is that of the values as given, by the paper's density
    p, q, g = got.p, got.q, got.gamma
    lg = math.lgamma
    by_hand = sum(n * (lg(p * x + q) - lg(p * x) - lg(q) + q * math.log(g) + (p * x - 1) * math.log(m * scale) + p * x * math.log(x)
                       - (p * x + q) * math.log(g + x * m * scale)) for x, m, n in VALUES)
    assert got.log_likelihood == pytest.approx(by_hand, rel=1e-9)


def test_expected_value_scales_with_the_money(shop):
    engine, _ = shop
    base = engine.lifetime("orders", AHEAD, as_of=END.isoformat(), money="revenue").rows[0]
    for scale in (1e-4, 1e4):
        raw = MODEL | {"measures": MODEL["measures"] | {"revenue": {"fact": "orders", "agg": "sum", "expr": f"amount * {scale!r}", "where": PAID}}}
        got = Engine(build(raw), con=engine.con).lifetime("orders", AHEAD, as_of=END.isoformat(), money="revenue").rows[0]
        assert got[-1] == pytest.approx(base[-1] * scale, rel=1e-5)


@pytest.mark.parametrize("bad", [{"unit": "month"}, {"unit": "weeks"}, {"days": 1.5}, {"days": True}, {"days": 0}])
def test_a_unit_or_a_horizon_it_does_not_take_is_refused_in_words(shop, bad):
    engine, _ = shop
    with pytest.raises(QueryError, match="day or week|a whole number"):
        engine.lifetime("orders", **({"days": 30} | bad))
