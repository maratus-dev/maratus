"""Funnels beyond steps in order: exclusions (no row of a kind between two steps), a strict order (no row at all between
a step and the next), any order after the first step, and the time to convert (SEMANTICS section 4). Each request is
checked on every database against a query written by hand with correlated subqueries, which finds each step's row
and looks for an excluded row between two steps with NOT EXISTS."""
from __future__ import annotations

from functools import cache

import duckdb
import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build

STEPS = {"viewed": "event_type = 'view'", "carted": "event_type = 'cart'", "bought": "event_type = 'purchase'"}
TYPES = ("view", "cart", "purchase")


@cache
def model():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["funnels"] |= {
        "strict_buy": {"fact": "events", "within": "1 day", "order": "strict", "steps": STEPS, "times": {"minutes": {"agg": "max", "unit": "minute"}}},
        "any_buy": {"fact": "events", "within": "1 day", "order": "any", "steps": STEPS, "exclude": {"looked": "event_type = 'view'"},
                    "times": {"hours": {"agg": "quantile(0.75)", "unit": "hour"}}},
        "held_buy": {"fact": "events", "within": "1 day", "hold": "product", "steps": STEPS,
                     "times": {"to_cart": {"agg": "avg", "to": "carted", "unit": "minute"}, "to_buy": {"agg": "avg", "from": "carted", "unit": "minute"}}},
    }
    return build(raw)


@pytest.fixture()
def answer(con, backend):
    """The engine's rows on the backend == the rows of a query by hand in DuckDB (numbers within a small tolerance)."""
    def _answer(request: dict, by_hand: str) -> list[tuple]:
        got = backend.query(Engine(model(), dialect=backend.name).compile(request).sql)
        want = con.execute(by_hand).fetchall()
        assert len(got) == len(want) and got, (got, want)
        for g, w in zip(got, want):
            assert len(g) == len(w) and all(a == (pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(b, float) else b) for a, b in zip(g, w)), (g, w)
        return got
    return _answer


def by_hand(period: tuple[str, str], as_of: str, row: str, *, order: str = "ordered", gaps: tuple[tuple[int, int, str], ...] = (),
            hold: str | None = None, times: tuple[tuple[int, int, int], ...] = ()) -> str:
    """The keys of a funnel viewed -> carted -> bought within a day, per customer: every start (a view in the period whose
    day has passed by as_of); each later step's time t<k>, the earliest at or after the previous one's (any order: at or
    after the start's); the step is reached when it and those before are within the day and no row meeting a gap's
    condition lies strictly between its two steps; the start that got furthest, the earliest of those. Each time
    (start, end, seconds in its unit) is d<n>, the shortest among the starts that tie as the best. Ends with `b`."""
    held = f"e.{hold}" if hold else "0"
    out = [f"""e AS (SELECT e.customer_id AS k, {held} AS h, e.event_time AS t, e.event_type AS y, ca.channel, cu.country FROM events e
                     LEFT JOIN campaigns ca USING (campaign_id) LEFT JOIN customers cu USING (customer_id) WHERE e.event_time < DATE '{as_of}' + 1 AND {held} IS NOT NULL)""",
           f"""s1 AS (SELECT a.k, a.h, a.t AS t1, {row} AS r FROM e a WHERE a.y = 'view'
                      AND CAST(a.t AS DATE) BETWEEN DATE '{period[0]}' AND DATE '{period[1]}' AND a.t + INTERVAL 1 DAY <= DATE '{as_of}' + 1)"""]
    for n in (2, 3):
        since = "s.t1" if order == "any" else f"s.t{n - 1}"
        out.append(f"s{n} AS (SELECT s.*, (SELECT min(x.t) FROM e x WHERE x.k = s.k AND x.h = s.h AND x.y = '{TYPES[n - 1]}' AND x.t >= {since}) AS t{n} FROM s{n - 1} s)")
    clear = lambda a, b, cond: f"NOT EXISTS (SELECT 1 FROM e x WHERE x.k = s.k AND x.h = s.h AND ({cond}) AND x.t > s.t{a} AND x.t < s.t{b})"
    terms = []
    for n in (2, 3):
        reached = [f"s.t{m} <= s.t1 + INTERVAL 1 DAY" for m in (range(2, n + 1) if order == "any" else [n])]
        terms.append(" AND ".join([*reached, *(clear(a, b, c) for a, b, c in gaps if b <= n)]))
    level = "1 + " + " + ".join(f"CASE WHEN {t} THEN 1 ELSE 0 END" for t in terms)
    spans = [f"CASE WHEN lvl >= {b} THEN epoch({'greatest(t2, t3)' if order == 'any' and b == 3 else f't{b}'} - t{a}) / {unit} END AS d{m}"
             for m, (a, b, unit) in enumerate(times)]
    out.append(f"v AS (SELECT s.*, {level} AS lvl FROM s3 s)")
    out.append(f"w AS (SELECT *{''.join(f', {d}' for d in spans)} FROM v)")
    shortest = "".join(f", min(d{m}) OVER (PARTITION BY k, lvl, t1, r) AS d{m}" for m in range(len(times)))
    out.append(f"b AS (SELECT k, r, lvl{shortest} FROM w QUALIFY row_number() OVER (PARTITION BY k ORDER BY lvl DESC, t1, r NULLS LAST) = 1)")
    return "WITH " + ",\n".join(out) + "\n"


STEP_COUNTS = "count(*), count(*) FILTER (WHERE lvl >= 2), count(*) FILTER (WHERE lvl >= 3)"
PERIOD = ("2026-01-01", "2026-03-31")
MONTH = "CAST(date_trunc('month', a.t) AS DATE)"


def test_an_exclusion_between_two_steps_stops_the_journey_before_the_later_one(answer):
    """checkout: a view, a cart, then a purchase with no other view between the cart and the purchase, per customer. A
    customer who looked at something again before buying reached the cart only, from that start; its next start may do
    better. Fewer customers buy than in the funnel without the exclusion."""
    request = {"by": ["month"], "period": list(PERIOD), "as_of": "2026-03-31"}
    got = answer({**request, "measures": ["checkout.viewed", "checkout.carted", "checkout.bought"]},
                 by_hand(PERIOD, "2026-03-31", MONTH, gaps=((2, 3, "x.y = 'view'"),)) + f"SELECT r, {STEP_COUNTS} FROM b GROUP BY 1 ORDER BY 1")
    free = answer({**request, "measures": ["purchase.viewed", "purchase.carted", "purchase.bought"]},
                  by_hand(PERIOD, "2026-03-31", MONTH) + f"SELECT r, {STEP_COUNTS} FROM b GROUP BY 1 ORDER BY 1")
    assert sum(g[1] for g in got) == sum(f[1] for f in free) and sum(g[3] for g in got) < sum(f[3] for f in free) * 0.8, (got, free)


def test_the_time_to_convert_is_the_time_between_two_steps_of_the_best_start(answer):
    """checkout.hours_to_buy: the median time from the view to the purchase, in hours, over the customers whose best
    start bought; minutes_to_cart: the average from the view to the cart over those who carted. By the channel of the
    start, totals over every customer once."""
    got = answer({"measures": ["checkout.carted", "checkout.hours_to_buy", "checkout.minutes_to_cart"], "by": ["channel"],
                  "period": ["2026-02-01", "2026-03-15"], "as_of": "2026-04-30", "totals": True},
                 by_hand(("2026-02-01", "2026-03-15"), "2026-04-30", "a.channel", gaps=((2, 3, "x.y = 'view'"),), times=((1, 3, 3600), (1, 2, 60)))
                 + """SELECT r, count(*) FILTER (WHERE lvl >= 2), median(d0), avg(d1), GROUPING(r) = 1 FROM b GROUP BY ROLLUP (r) ORDER BY GROUPING(r), 1 NULLS LAST""")
    assert all(g[2] is not None and 0 < g[2] < 24 and g[3] > 0 for g in got), got


def test_a_strict_order_allows_no_other_row_between_a_step_and_the_next(answer):
    """strict_buy: the cart is the customer's next event after the view, the purchase the next after the cart (events
    at the same minute count in either order): fewer reach each step than in order. The time: the longest, in minutes."""
    request = {"by": ["month"], "period": list(PERIOD), "as_of": "2026-04-30"}
    every = "TRUE"
    got = answer({**request, "measures": ["strict_buy.viewed", "strict_buy.carted", "strict_buy.bought", "strict_buy.minutes"]},
                 by_hand(PERIOD, "2026-04-30", MONTH, gaps=((1, 2, every), (2, 3, every)), times=((1, 3, 60),))
                 + f"SELECT r, {STEP_COUNTS}, max(d0) FROM b GROUP BY 1 ORDER BY 1")
    free = answer({**request, "measures": ["purchase.viewed", "purchase.carted", "purchase.bought"]},
                  by_hand(PERIOD, "2026-04-30", MONTH) + f"SELECT r, {STEP_COUNTS} FROM b GROUP BY 1 ORDER BY 1")
    assert all(g[2] < f[2] and g[3] < f[3] for g, f in zip(got, free)) and all(g[3] > 0 for g in got), (got, free)


def test_any_order_takes_each_step_at_or_after_the_start(answer):
    """any_buy: after the view, the cart and the purchase in any order within the day, with no other view after the start
    before either: a purchase before the cart counts. The time: to the later of the two, its third quartile in hours."""
    request = {"by": ["channel"], "period": list(PERIOD), "as_of": "2026-04-30"}
    got = answer({**request, "measures": ["any_buy.viewed", "any_buy.carted", "any_buy.bought", "any_buy.hours"]},
                 by_hand(PERIOD, "2026-04-30", "a.channel", order="any", gaps=((1, 2, "x.y = 'view'"), (1, 3, "x.y = 'view'")), times=((1, 3, 3600),))
                 + f"SELECT r, {STEP_COUNTS}, quantile_cont(d0, 0.75) FROM b GROUP BY 1 ORDER BY 1 NULLS LAST")
    plain = answer({**request, "measures": ["purchase.bought"]},
                   by_hand(PERIOD, "2026-04-30", "a.channel") + "SELECT r, count(*) FILTER (WHERE lvl >= 3) FROM b GROUP BY 1 ORDER BY 1 NULLS LAST")
    assert sum(g[3] for g in got) != sum(p[1] for p in plain), (got, plain)


def test_a_held_funnel_takes_the_shortest_time_of_the_starts_that_tie(answer):
    """held_buy: views of two products at the same second, each carted and bought (12 February): both starts reach the
    purchase, and each time is the shorter one: from the view to the cart (product 2), from the cart to the purchase
    (product 1)."""
    got = answer({"measures": ["held_buy.bought", "held_buy.to_cart", "held_buy.to_buy"], "period": ["2026-02-11", "2026-02-13"], "as_of": "2026-03-31"},
                 by_hand(("2026-02-11", "2026-02-13"), "2026-03-31", "0", hold="product_id", times=((1, 2, 60), (2, 3, 60)))
                 + "SELECT count(*) FILTER (WHERE lvl >= 3), avg(d0), avg(d1) FROM b")
    assert got[0][0] >= 1, got


def test_a_funnel_whose_rows_do_not_come_from_its_start_is_answered_by_window_funnel_on_clickhouse(answer):
    """No key of the answer from the start row (none, or the customer's country): ClickHouse answers with windowFunnel,
    the others with the window functions; the same numbers. Holding the product, the best of each customer's products."""
    request = {"period": ["2026-02-01", "2026-03-15"], "as_of": "2026-04-30"}
    for by, row in [([], "0"), (["country"], "a.country")]:
        q = {**request, "by": by, "measures": ["purchase.viewed", "purchase.carted", "purchase.bought", "product_purchase.carted", "product_purchase.bought"]}
        assert "windowFunnel" in Engine(model(), dialect="clickhouse").compile(q).sql
        answer(q, f"""WITH f AS ({by_hand(("2026-02-01", "2026-03-15"), "2026-04-30", row)} SELECT r, {STEP_COUNTS} FROM b GROUP BY 1),
                         h AS ({by_hand(("2026-02-01", "2026-03-15"), "2026-04-30", row, hold="product_id")}
                               SELECT r, count(*) FILTER (WHERE lvl >= 2) AS c, count(*) FILTER (WHERE lvl >= 3) AS b FROM b GROUP BY 1)
                      SELECT {'f.r, ' if by else ''}f.*  EXCLUDE (r), h.c, h.b FROM f JOIN h ON f.r IS NOT DISTINCT FROM h.r ORDER BY f.r NULLS LAST""")
    by_start = {**request, "by": ["channel"], "measures": ["purchase.bought"]}       # the channel of the start's event
    assert "windowFunnel" not in Engine(model(), dialect="clickhouse").compile(by_start).sql


@pytest.mark.parametrize("change, why", [
    ({"order": "sideways"}, "order must be one of ordered, strict, any"),
    ({"exclude": {"x": {"where": "event_type = 'view'", "between": ["bought", "viewed"]}}}, "between: two steps of the funnel, the earlier first"),
    ({"exclude": {"x": {"where": "event_type = 'view'", "between": ["viewed", "nope"]}}}, "between: two steps"),
    ({"order": "any", "exclude": {"x": {"where": "event_type = 'view'", "between": ["viewed", "bought"]}}}, "in any order have no order to be between"),
    ({"exclude": {"x": {"where": "nope = 1", "between": ["viewed", "bought"], "also": 1}}}, "unknown key 'also'"),
    ({"exclude": {"x": {"between": ["viewed", "bought"]}}}, "expected an SQL condition"),
    ({"exclude": {"x": "{orders_d7} > 1"}}, "reads orders_d7, a dimension from a measure"),
    ({"times": {"t": {"agg": "sum"}}}, "agg must be one of avg, median, min, max"),
    ({"times": {"t": {"from": "bought", "to": "viewed"}}}, "from and to: two steps of the funnel, the earlier first"),
    ({"times": {"t": {"unit": "fortnight"}}}, "unit must be one of second, minute, hour, day"),
    ({"times": {"viewed": {}}}, "the measure purchase.viewed exists already"),
    ({"order": "any", "times": {"t": {"from": "carted"}}}, "in any order the time is counted from the first step"),
])
def test_what_a_funnel_refuses(change, why):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    with pytest.raises(ModelError, match=why):
        build({**raw, "funnels": {"purchase": {**raw["funnels"]["purchase"], **change}}})


def test_how_a_time_to_convert_is_described(engine):
    item = next(m for m in engine.catalog()["measures"] if m["name"] == "checkout.minutes_to_cart")
    assert (item["kind"], item["agg"], item["from"], item["to"], item["unit"]) == ("funnel time", "avg", "viewed", "carted", "minute")
    text = engine.explain("checkout.hours_to_buy")
    assert "median of the time from viewed to bought, in hours" in text and "no row where event_type = 'view' between carted and bought" in text
    with pytest.raises(Exception, match="a funnel's step takes filters"):
        engine.compile({"measures": ["checkout.hours_to_buy@D7"]})


@pytest.mark.parametrize("beside", [[], ["units"]])
@pytest.mark.parametrize("period", [None, ["2026-06-01", "2026-06-30"]])
def test_a_row_without_a_date_is_no_step(beside, period):
    """Person 1 has an "a" that was timed and never booked, person 2 a booked "a" and a "b" without a date: by hand one key reaches a, none b,
    whatever stands beside the funnel. The sum beside it reads the rows without a date where nothing asks one: 1 + 2 + 4, in a period 2."""
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT range AS id, TIMESTAMP '2026-06-01' AS joined FROM range(4)")
    con.execute("CREATE TABLE ev AS SELECT * FROM (VALUES (1, 1, NULL::DATE, TIMESTAMP '2026-06-04 01:00', 'a'), (2, 2, DATE '2026-06-04', "
                "TIMESTAMP '2026-06-04 01:00', 'a'), (4, 2, NULL, TIMESTAMP '2026-06-04 02:00', 'b')) t(units, person, booked, ts, s)")
    m = build({"name": "g", "tables": {"people": {"key": "id"}, "ev": {}}, "entity": {"table": "people", "key": "id", "anchor": "joined"},
               "facts": {"ev": {"date": "booked", "time": "ts", "entity": "person"}}, "measures": {"units": {"fact": "ev", "agg": "sum", "expr": "units"}},
               "funnels": {"f": {"fact": "ev", "within": "5 hours", "steps": {"a": "s = 'a'", "b": "s = 'b'"}}}})
    rows = Engine(m, con=con).run({"measures": ["f.a", "f.b", *beside], "as_of": "2026-06-30", **({"period": period} if period else {})}).rows
    assert rows == ((1, 0, *([2 if period else 7] if beside else [])),)
