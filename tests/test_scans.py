"""Reading a fact fewer times: dimensions per value of the same `per` in one GROUP BY, a value read near the period when
the model says how long it lasts (`longest`), the end of a row of intervals when `to` is a date. Each answer is compared
with SQL written by hand; the reads are counted in DuckDB's plan."""
from __future__ import annotations

import json
import re
from collections import Counter

import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, build
from maratus.model.days_only import dated as _dated

AS_OF = "2026-03-20"


def scans(con, sql: str) -> Counter[str]:
    """Table -> the number of times DuckDB's physical plan reads it."""
    out: Counter[str] = Counter()

    def walk(node: dict) -> None:
        if node.get("name") in ("SEQ_SCAN", "TABLE_SCAN"):
            out[str(node.get("extra_info", {}).get("Table", "?")).rsplit(".", 1)[-1]] += 1
        for child in node.get("children", []):
            walk(child)
    for root in json.loads(con.execute("EXPLAIN (FORMAT json) " + sql).fetchall()[0][1]):
        walk(root)
    return out


def shop(**changes) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for section, entries in changes.items():
        raw[section].update(entries)
    return raw


VISITS = f"""v AS (SELECT concat(customer_id, '/', order_date) AS k, count(*) AS n, count(*) FILTER (WHERE status = 'refunded') AS r
                   FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1)"""


@pytest.mark.parametrize("period", [None, ["2026-02-01", "2026-02-28"]])
def test_two_dimensions_per_visit_are_counted_in_one_read_of_the_orders(engine, con, backend, period):
    """visit_orders and visit_refunds, both per visit over orders: one GROUP BY counts both (the refunds' condition inside
    its count), joined once; the orders are read twice (the rows and the visits), three times with a period (the visits
    of the period's rows), not three and five times. The answer is that of the visits counted by hand."""
    request = {"measures": ["orders", "revenue"], "by": ["visit_orders", "visit_refunds"], "as_of": AS_OF, **({"period": period} if period else {})}
    sql = Engine(engine.model, dialect=backend.name).compile(request).sql
    if backend.name == "duckdb":
        assert scans(con, engine.sql(request))["orders"] == (3 if period else 2)
    within = f"WHERE o.order_date BETWEEN DATE '{period[0]}' AND DATE '{period[1]}'" if period else ""
    want = known(con, AS_OF).execute(f"""WITH {VISITS} SELECT coalesce(v.n, 0), coalesce(v.r, 0), count(*), sum(o.amount)
                           FROM orders o LEFT JOIN v ON v.k = concat(o.customer_id, '/', o.order_date) {within} GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    got = backend.query(sql)
    assert len(got) == len(want) > 3
    for g, w in zip(got, want):
        assert g[:3] == w[:3] and g[3] == pytest.approx(w[3])


def test_dimensions_per_session_with_conditions_of_their_own_share_one_read(con, backend):
    """Carts and views of the same session: two measures over events with conditions of their own, counted in one
    GROUP BY (each condition inside its count, the rows of neither left out), as a filter and a breakdown."""
    raw = shop(measures={"views": {"fact": "events", "agg": "count", "where": "event_type = 'view'"}},
               dimensions={"session_views": {"measure": "views", "per": "session"}})
    engine = Engine(build(raw), dialect=backend.name)
    request = {"measures": ["carts"], "by": ["session_views"], "filters": {"session_carts": {"between": [1, None]}},
               "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF}
    sql = engine.compile(request).sql
    assert len(re.findall(r'GROUP BY r\."?__k\b', sql)) == 1         # Oracle quotes a name that starts with _
    if backend.name == "duckdb":
        assert scans(con, sql)["events"] == 3
    want = con.execute(f"""WITH s AS (SELECT visit_id, count(*) FILTER (WHERE event_type = 'cart') AS c, count(*) FILTER (WHERE event_type = 'view') AS v
                                      FROM events WHERE CAST(event_time AS DATE) <= DATE '{AS_OF}' GROUP BY 1)
                           SELECT s.v, count(*) FILTER (WHERE e.event_type = 'cart') FROM events e JOIN s USING (visit_id)
                           WHERE CAST(e.event_time AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND s.c >= 1
                           GROUP BY 1 ORDER BY 1""").fetchall()
    got = backend.query(sql)
    assert got == want and len(got) > 2


SESSIONS = {"sessions": {"fact": "events", "agg": "count_distinct", "expr": "visit_id"}}
NEAR = """WITH s AS (SELECT visit_id, count(*) FILTER (WHERE event_type = 'cart') AS n FROM events
                      WHERE CAST(event_time AS DATE) BETWEEN {} AND {} GROUP BY 1)
           SELECT s.n, count(DISTINCT e.visit_id) FROM events e JOIN s USING (visit_id)
           WHERE CAST(e.event_time AS DATE) = DATE '2026-02-12' GROUP BY 1 ORDER BY 1"""


@pytest.mark.parametrize("lasts, near", [("2 days", ("DATE '2026-02-10'", "DATE '2026-02-14'")), ("1 day", ("DATE '2026-02-11'", "DATE '2026-02-13'"))])
def test_a_session_is_counted_near_the_period_when_the_model_says_how_long_it_lasts(con, backend, lasts, near):
    """Sessions of 12 February by their carts. The shop's sessions last two days at most (`longest: 2 days`): session_carts
    reads the events from 10 to 14 February, and every session is counted whole (session 383 has its two carts on 10
    February, a view on 12 February). With `longest: 1 day` the model's promise is broken by that session (34 hours): its
    rows from 11 to 13 February are counted, no cart, as the model says (nothing in the data promises that a session ends)."""
    raw = shop(measures=SESSIONS)
    raw["dimensions"]["session"]["longest"] = lasts
    request = {"measures": ["sessions"], "by": ["session_carts"], "period": ["2026-02-12", "2026-02-12"], "as_of": AS_OF}
    sql = Engine(build(raw), dialect=backend.name).compile(request).sql
    if backend.name == "duckdb":
        assert ("event_time >= CAST('2026-02-10' AS DATE) AND events.event_time < CAST('2026-02-15' AS DATE)" in sql) is (lasts == "2 days")
    got = backend.query(sql)
    want = con.execute(NEAR.format(*near)).fetchall()
    whole = con.execute(NEAR.format("DATE '1900-01-01'", f"DATE '{AS_OF}'")).fetchall()
    assert got == want and (want == whole) is (lasts == "2 days")


def test_longest_is_a_time():
    raw = shop()
    raw["dimensions"]["session"]["longest"] = "a while"
    with pytest.raises(ModelError, match="dimension session: longest: the longest time from a value's first row to its last"):
        build(raw)


@pytest.mark.parametrize("sql, dated", [
    ("inv_date + 7", True), ("(inv_date + 7)", True), ("7 + inv_date", True), ("ended_on - 1", True), ("CAST(ended_at AS DATE)", True),
    ("DATE '2026-01-01'", True), ("ended_on", False), ("ended_at + INTERVAL 7 DAY", False), ("CAST(ended_at AS TIMESTAMP) + 7", False),
    ("ended_on + 1.5", False), ("least(ended_on, DATE '2026-01-01')", False),
])
def test_a_date_is_told_by_its_form(sql, dated):
    assert _dated(sql) is dated


def test_a_row_that_ends_on_a_date_holds_through_the_day_before(backend):
    """A trial of 30 days from the start of each subscription (`to: started_on + 30`, a date): it holds at the end of
    each day from its start to the 29th day after, not on the day of `to`; the engine skips the test of midnight then."""
    raw = shop(facts={"trials": {"table": "subscriptions", "from": "started_on", "to": "started_on + 30", "entity": "customer_id"}},
               measures={"on_trial": {"fact": "trials", "agg": "count"}, "trial_days": {"fact": "trials", "agg": "count", "read": "each_day"}})
    engine = Engine(build(raw), dialect=backend.name)
    request = {"measures": ["on_trial", "trial_days"], "by": ["week"], "period": ["2026-01-05", "2026-03-01"], "as_of": AS_OF}
    sql = engine.compile(request).sql
    assert "date_trunc('day', subscriptions.started_on + 30)" not in sql.lower()
    got = backend.query(sql)
    want = backend.duck.execute("""WITH d AS (SELECT CAST(x AS DATE) AS d FROM range(DATE '2026-01-05', DATE '2026-03-02', INTERVAL 1 DAY) t(x)),
                                        h AS (SELECT d.d, count(s.customer_id) AS n FROM d LEFT JOIN subscriptions s
                                              ON s.started_on <= d.d AND d.d < s.started_on + 30 GROUP BY 1)
                                   SELECT CAST(date_trunc('week', d) AS DATE) AS w, arg_max(n, d), sum(n) FROM h GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and len(want) == 8 and len({r[1] for r in want}) > 3
