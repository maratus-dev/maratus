"""Trims of something other than the entity (`per`), the rows a trim does not rank (`unranked`), `{as_of}` in a model's
conditions and the model's minimum group with calendar keys: the engine against SQL written by hand on the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known, said

from maratus import Engine, ModelError, build

M = "CAST(date_trunc('month', {}) AS DATE)"
PERIOD = ("2026-01-01", "2026-03-31")
IN_PERIOD = f"order_date BETWEEN DATE '{PERIOD[0]}' AND DATE '{PERIOD[1]}'"
# orders whose customer is unknown to the shop: a tenth of them, the guests of a real shop (no customer_id)
GUESTS = ("(SELECT order_id, CASE WHEN order_id % 10 = 0 THEN NULL ELSE customer_id END AS customer_id, campaign_id, order_date, amount, "
          "status, tip, currency FROM orders)")


def raw_model(**extra: dict) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"] |= {"order": {"table": "orders", "expr": "order_id", "description": "an order"},
                          "last_order": {"measure": "last_order_day", "description": "the day of the customer's last order up to as_of"}}
    raw["measures"] |= {"last_order_day": {"fact": "orders", "agg": "max", "expr": "order_date"},
                        "late_orders": {"fact": "orders", "agg": "count", "where": "order_date > {as_of} - 20"}}
    raw["modifiers"] |= {"no_big_orders": {"trim": {"measure": "revenue", "per": "order", "drop_above": 0.9}},
                         "no_top_channel": {"trim": {"measure": "revenue", "per": "channel", "drop_largest": 1}},
                         "orders_capped_each": {"cap": {"measure": "revenue", "per": "order", "quantile": 0.9}},
                         "known_no_whales": {"trim": {"measure": "revenue", "drop_above": 0.9, "unranked": "drop"}},
                         "kept_no_whales": {"trim": {"measure": "revenue", "drop_above": 0.9}},
                         "lapsed": {"where": "{last_order} <= {as_of} - 30"}}
    for section, items in extra.items():
        raw[section] = {**raw.get(section, {}), **items} if isinstance(items, dict) else items
    return raw


def rows(backend, engine: Engine, query: dict) -> tuple[list[tuple], tuple]:
    compiled = engine.compile(query)
    got = [tuple(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in r) for r in backend.query(compiled.sql)]
    return got, compiled.notes


def same(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert g == tuple(pytest.approx(float(v), rel=1e-9, abs=1e-9) if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                          for v in w), (g, w)


def test_a_trim_per_order_leaves_out_the_largest_orders_of_each_month(backend, con):
    """`per: order` ranks orders by their revenue in each month of the breakdown, within `period`: the largest 10 % of a
    month's orders are left out of revenue, orders and aov, in one request. Neither the customers' ranking nor one
    threshold over the whole period gives these numbers."""
    engine = Engine(build(raw_model()), dialect=backend.name)
    got, notes = rows(backend, engine, {"measures": ["revenue@no_big_orders", "orders@no_big_orders", "aov@no_big_orders"], "by": ["month"],
                                        "period": list(PERIOD), "as_of": "2026-03-31"})
    def hand(per_month: bool) -> list[tuple]:
        part = "PARTITION BY m" if per_month else ""
        return con.execute(f"""
            WITH o AS (SELECT {M.format('order_date')} m, order_id, sum(amount) s FROM orders WHERE {IN_PERIOD} GROUP BY 1, 2),
                 q AS (SELECT m, order_id, s, quantile_cont(s, 0.9) OVER ({part}) h FROM o)
            SELECT {M.format('order_date')}, sum(amount), count(*), sum(amount) / count(*) FROM orders
            WHERE {IN_PERIOD} AND order_id NOT IN (SELECT order_id FROM q WHERE s > h) GROUP BY 1 ORDER BY 1""").fetchall()
    same(got, hand(per_month=True))
    assert hand(per_month=False) != hand(per_month=True)
    assert [n.code for n in notes] == ["NOT_RANKED"] and "without a value of order" in notes[0]


def test_a_trim_per_channel_ranks_channels_and_cuts_a_fact_without_customers(backend, con):
    """The top channel of each month by revenue is left out of revenue and of ad spend: spend has no customer, but it has
    a channel, so the trim reaches it (a trim of customers takes it whole)."""
    engine = Engine(build(raw_model()), dialect=backend.name)
    got, notes = rows(backend, engine, {"measures": ["revenue@no_top_channel", "spend@no_top_channel", "new_customers@no_top_channel"],
                                        "by": ["month"], "period": list(PERIOD), "as_of": "2026-03-31"})
    want = con.execute(f"""
        WITH r AS (SELECT {M.format('o.order_date')} m, c.channel, sum(o.amount) s FROM orders o JOIN campaigns c USING (campaign_id)
                   WHERE {IN_PERIOD.replace('order_date', 'o.order_date')} GROUP BY 1, 2),
             top AS (SELECT m, channel FROM (SELECT *, row_number() OVER (PARTITION BY m ORDER BY s DESC, channel) rn FROM r) WHERE rn = 1),
             rev AS (SELECT {M.format('o.order_date')} m, sum(o.amount) v FROM orders o JOIN campaigns c USING (campaign_id)
                     WHERE {IN_PERIOD.replace('order_date', 'o.order_date')}
                       AND NOT EXISTS (SELECT 1 FROM top t WHERE t.m = {M.format('o.order_date')} AND t.channel = c.channel) GROUP BY 1),
             sp AS (SELECT {M.format('a.day')} m, sum(a.cost) v FROM ad_spend a JOIN campaigns c USING (campaign_id)
                    WHERE a.day BETWEEN DATE '{PERIOD[0]}' AND DATE '{PERIOD[1]}'
                      AND NOT EXISTS (SELECT 1 FROM top t WHERE t.m = {M.format('a.day')} AND t.channel = c.channel) GROUP BY 1),
             nc AS (SELECT {M.format('first_order_date')} m, count(*) v FROM customers
                    WHERE first_order_date BETWEEN DATE '{PERIOD[0]}' AND DATE '{PERIOD[1]}' GROUP BY 1)
        SELECT rev.m, rev.v, coalesce(sp.v, 0), nc.v FROM rev LEFT JOIN sp USING (m) JOIN nc USING (m) ORDER BY 1""").fetchall()
    same(got, want)
    assert any(w[2] == 0 for w in want)          # a month whose top channel (paid) has all the spend: none left
    codes = sorted(n.code for n in said(notes, backend))
    assert codes == ["NOT_RANKED", "NOT_RANKED", "NOT_TRIMMED", "TRIM_KEYS_DIFFER"] and any("new_customers: not trimmed by no_top_channel" in n for n in notes)


def test_a_cap_per_order_counts_a_large_order_as_the_threshold(backend, con):
    engine = Engine(build(raw_model()), dialect=backend.name)
    got, _ = rows(backend, engine, {"measures": ["revenue@orders_capped_each", "orders@orders_capped_each", "revenue"], "as_of": "2026-03-31"})
    want = known(con, "2026-03-31").execute("""WITH o AS (SELECT order_id, sum(amount) s FROM orders GROUP BY 1), q AS (SELECT quantile_cont(s, 0.9) h FROM o)
                          SELECT sum(least(s, h)), (SELECT count(*) FROM orders), (SELECT sum(amount) FROM orders) FROM o, q""").fetchall()
    same(got, want)
    assert got[0][0] < got[0][2]


def test_rows_without_a_customer_are_kept_by_a_trim_or_left_out_with_empty_false(backend, con):
    """A guest's order has no customer: no trim ranks it. A trim keeps it whole, as a filter's `not` keeps a row without
    a value, unless the trim says `unranked: drop`; the note says which, and `check` counts them."""
    engine = Engine(build(raw_model()), tables={"orders": GUESTS}, dialect=backend.name)
    got, notes = rows(backend, engine, {"measures": ["revenue@kept_no_whales", "revenue@known_no_whales", "revenue"], "as_of": "2026-03-31"})
    want = known(con, "2026-03-31").execute(f"""
        WITH g AS {GUESTS}, s AS (SELECT customer_id, sum(amount) v FROM g WHERE customer_id IS NOT NULL GROUP BY 1),
             o AS (SELECT customer_id FROM s WHERE v > (SELECT quantile_cont(v, 0.9) FROM s))
        SELECT sum(amount) FILTER (WHERE customer_id IS NULL OR customer_id NOT IN (SELECT customer_id FROM o)),
               sum(amount) FILTER (WHERE customer_id IS NOT NULL AND customer_id NOT IN (SELECT customer_id FROM o)), sum(amount) FROM g""").fetchall()
    same(got, want)
    assert got[0][0] > got[0][1]
    assert [n.code for n in notes] == ["NOT_RANKED", "NOT_RANKED"]
    assert "kept, whole" in notes[0] and "left out (`unranked: drop`" in notes[1]
    if backend.name == "duckdb":
        guests = con.execute(f"SELECT count(*) FILTER (WHERE customer_id IS NULL), count(*) FROM {GUESTS}").fetchone()
        report = Engine(build(raw_model()), tables={"orders": GUESTS}, con=con).check()
        assert any(f"fact orders: {guests[0]:,} rows ({guests[0] / guests[1]:.1%}) have no customer_id; no trim ranks them" in n for n in report.notes)


def test_an_entity_whose_score_is_the_threshold_itself_is_kept(backend, con):
    """`drop_above: 0.5` leaves out the customers whose revenue in the month is above the month's median, `drop_below: 0.5` those
    below it: a customer exactly at the median (an odd number of customers: the middle one's own revenue, as Excel's
    PERCENTILE.INC gives it) stays in both. Found by mutation testing (docs/design/mutations.md): `<=` for `<` at the
    lower threshold passed every test, whose thresholds (0.9, 0.95, 0.99) never fell on a customer's own score; the
    upper one was caught by a request the min_group differential test happened to draw."""
    engine = Engine(build(raw_model(modifiers={"upper_half_out": {"trim": {"measure": "revenue", "drop_above": 0.5}},
                                               "lower_half_out": {"trim": {"measure": "revenue", "drop_below": 0.5}}})), dialect=backend.name)
    got, _ = rows(backend, engine, {"measures": ["revenue@upper_half_out", "revenue@lower_half_out"], "by": ["month"],
                                    "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30"})
    want = con.execute(f"""
        WITH s AS (SELECT {M.format('order_date')} m, customer_id, round(sum(amount), 6) v FROM orders
                   WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' AND customer_id IS NOT NULL GROUP BY 1, 2),
             q AS (SELECT m, quantile_cont(v, 0.5) h FROM s GROUP BY 1)
        SELECT {M.format('o.order_date')} m,
               sum(o.amount) FILTER (WHERE NOT EXISTS (SELECT 1 FROM s JOIN q USING (m) WHERE s.m = {M.format('o.order_date')} AND s.customer_id = o.customer_id AND s.v > q.h)),
               sum(o.amount) FILTER (WHERE NOT EXISTS (SELECT 1 FROM s JOIN q USING (m) WHERE s.m = {M.format('o.order_date')} AND s.customer_id = o.customer_id AND s.v < q.h))
        FROM orders o WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' GROUP BY 1 ORDER BY 1""").fetchall()
    same(got, want)
    at = con.execute(f"""WITH s AS (SELECT {M.format('order_date')} m, customer_id, round(sum(amount), 6) v FROM orders
                                    WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' GROUP BY 1, 2)
                         SELECT count(*) FROM s JOIN (SELECT m, quantile_cont(v, 0.5) h FROM s GROUP BY 1) q USING (m) WHERE v = h""").fetchone()[0]
    assert at >= 2          # the data has customers at the threshold: the test tells `>` from `>=`


def test_scores_equal_to_their_rounding_tie_and_the_tie_goes_to_the_entity_first_in_order():
    """`no_top1` (`drop_largest: 1` by revenue) in a February of three orders: customer 20 spends 0.1 + 0.2, customer 10 spends
    0.3. As floats the first sum is 0.30000000000000004, a bit above; rounded to the score's places they tie, and the
    tie leaves out the customer first in order (10), whose one order goes, not customer 20's two. A score taken to the
    last bit would rank by the order the database happened to add in (Trino and ClickHouse add again at each read of
    it). Found by mutation testing (docs/design/mutations.md)."""
    import duckdb
    from conftest import DATA
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("DELETE FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'")
    con.execute("INSERT INTO orders VALUES (95001, 20, 1, DATE '2026-02-10', 0.1, 'completed', NULL, 'EUR', NULL), "
                "(95002, 20, 1, DATE '2026-02-11', 0.2, 'completed', NULL, 'EUR', NULL), (95003, 10, 1, DATE '2026-02-12', 0.3, 'completed', NULL, 'EUR', NULL)")
    assert con.execute("SELECT sum(amount) FILTER (WHERE customer_id = 20) > sum(amount) FILTER (WHERE customer_id = 10) FROM orders WHERE order_id > 95000").fetchone()[0]
    sql = Engine(build(yaml.safe_load(MODEL.read_text(encoding="utf-8")))).compile(
        {"measures": ["orders@no_top1", "orders"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30"}).sql
    assert [tuple(r[1:]) for r in con.execute(sql).fetchall()] == [(2, 3)]


def test_as_of_in_a_condition_is_the_requests_day(backend, con):
    """`{as_of}` in the `where` of a modifier (lapsed: the last order 30 days or more before as_of) and of a measure (the
    orders of the 20 days up to as_of): the same request as of two days gives each day's answer, no date in the model."""
    engine = Engine(build(raw_model()), dialect=backend.name)
    for as_of in ("2026-03-01", "2026-04-30"):
        got, _ = rows(backend, engine, {"measures": ["new_customers@lapsed", "late_orders", "revenue@lapsed"], "as_of": as_of})
        day = f"DATE '{as_of}'"
        want = known(con, as_of).execute(f"""
            WITH last AS (SELECT customer_id, max(order_date) d FROM orders WHERE order_date <= {day} GROUP BY 1)
            SELECT (SELECT count(*) FROM customers c JOIN last USING (customer_id) WHERE last.d <= {day} - 30),
                   (SELECT count(*) FROM orders WHERE order_date > {day} - 20),
                   (SELECT sum(amount) FROM orders JOIN last USING (customer_id) WHERE last.d <= {day} - 30)""").fetchall()
        same(got, want)
        assert got[0][0] > 0 and got[0][1] > 0


@pytest.mark.parametrize("extra, message", [
    ({"dimensions": {"as_of": {"table": "orders", "expr": "order_date"}}}, "the name is reserved"),
    ({"dimensions": {"age": {"table": "orders", "expr": "{as_of} - order_date"}}}, "dimension age: reads {as_of}"),
    ({"measures": {"days_ago": {"fact": "orders", "agg": "avg", "expr": "{as_of} - order_date"}}}, "measure days_ago: expr: reads {as_of}"),
    ({"rollups": {"late": {"measures": ["late_orders"], "dimensions": ["country"], "grain": "day"}}}, "rollup late: late_orders's condition reads {as_of}"),
    ({"modifiers": {"bad": {"trim": {"measure": "revenue", "per": "nope", "drop_above": 0.9}}}}, "trim.per: 'nope' is not a dimension"),
    ({"modifiers": {"bad": {"trim": {"measure": "revenue", "per": "segment", "drop_above": 0.9}}}}, "is not a dimension of a table|has no link|several values"),
    ({"modifiers": {"bad": {"trim": {"measure": "revenue", "per": "visit_orders", "drop_above": 0.9}}}}, "a dimension from a measure"),
    ({"modifiers": {"bad": {"trim": {"measure": "revenue", "per": "product", "drop_above": 0.9}}}}, "revenue \\(fact orders\\) has no link to product"),
    ({"modifiers": {"bad": {"trim": {"measure": "revenue", "drop_above": 0.9, "unranked": "no"}}}}, "trim.unranked: expected keep"),
])
def test_bad_trims_and_as_of_are_refused_at_load(extra, message):
    with pytest.raises(ModelError, match=message):
        build(raw_model(**extra))


def test_min_group_keeps_the_calendar_and_holds_only_where_its_facts_are_read(backend, con):
    """`min_group: "buyers >= 30"` by month and country merges the small countries of each month into that month's row
    is_other: a month is never merged. A request that reads no fact of the condition (ad spend by channel) is not merged."""
    raw = raw_model()
    raw["min_group"] = "buyers >= 30"
    engine = Engine(build(raw), dialect=backend.name)
    got, notes = rows(backend, engine, {"measures": ["buyers", "revenue"], "by": ["month", "country"], "as_of": "2026-03-31"})
    want = known(con, "2026-03-31").execute(f"""
        WITH r AS (SELECT {M.format('order_date')} m, country, customer_id, amount FROM orders JOIN customers USING (customer_id)),
             g AS (SELECT m, country, count(DISTINCT customer_id) < 30 small FROM r GROUP BY ALL)
        SELECT r.m, CASE WHEN g.small THEN NULL ELSE r.country END c, count(DISTINCT customer_id), sum(amount), g.small
        FROM r JOIN g ON g.m = r.m AND g.country IS NOT DISTINCT FROM r.country GROUP BY 1, 2, 5 ORDER BY 5, 1, 2 NULLS LAST""").fetchall()
    same(got, want)
    assert sum(1 for w in want if w[-1]) > 1 and len({w[0] for w in want if w[-1]}) > 1     # several months have a row is_other
    assert any("one per value of month" in n for n in notes)
    assert engine.compile({"measures": ["spend"], "by": ["channel"]}).columns == ("channel", "spend")
    assert engine.compile({"measures": ["buyers"], "by": ["month"]}).columns == ("month", "buyers")     # nothing to merge
    assert engine.compile({"measures": ["spend", "buyers"], "by": ["channel"]}).columns[-1] == "is_other"
