"""Words of a request (docs/design/calculations-over-rows.md, docs/design/filter-words.md): strict
comparisons and a prefix in filters, under `or` and in `having`; running, first, previous and next restarting on fewer keys,
previous(x, n); a rank in the totals row and among the rows of every level; a fact's `next` values; a dimension
whose value each fact gives its rows. Every answer is compared with SQL written by hand, on every database."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, said

from maratus import Engine, ModelError, QueryError, build
from maratus.compiler import values_sql

M = "CAST(date_trunc('month', {}) AS DATE)"
VISITS = "(SELECT customer_id, order_date, count(*) AS n FROM orders GROUP BY 1, 2)"     # a visit: a customer's orders of one day


def test_strict_comparisons_and_a_prefix_in_filters(check, con):
    """`gt` and `lt` are strict: a visit of exactly one order is not `gt: 1` (it is `between: [1, null]`); `starts_with`
    keeps the texts that begin with the letters as written: U is USD, not EUR, which only contains a U."""
    check({"measures": ["revenue", "orders"], "by": ["country"], "filters": {"visit_orders": {"gt": 1}, "currency": {"starts_with": "U"}}, "as_of": "2026-06-30"},
          f"""SELECT cu.country, sum(o.amount), count(*) FROM orders o JOIN {VISITS} v USING (customer_id, order_date)
              JOIN currencies c ON c.currency = o.currency LEFT JOIN customers cu USING (customer_id)
              WHERE v.n > 1 AND c.currency LIKE 'U%' GROUP BY 1 ORDER BY 1 NULLS LAST""")
    singles = con.execute(f"SELECT count(*) FROM {VISITS} WHERE n = 1").fetchone()[0]
    assert singles > 0                                    # the data tells > from >=
    assert con.execute("SELECT count(*) FROM orders WHERE currency LIKE '%U%' AND currency NOT LIKE 'U%'").fetchone()[0] > 0   # ... and a prefix from a part
    check({"measures": ["orders"], "by": ["channel"], "filters": {"visit_orders": {"lt": 2, "gt": 0}, "country": {"starts_with": ["D", "U"]}}, "as_of": "2026-06-30"},
          f"""SELECT k.channel, count(*) FROM orders o JOIN {VISITS} v USING (customer_id, order_date) LEFT JOIN campaigns k USING (campaign_id)
              LEFT JOIN customers cu USING (customer_id) WHERE v.n < 2 AND (cu.country LIKE 'D%' OR cu.country LIKE 'U%') GROUP BY 1 ORDER BY 1 NULLS LAST""")


TICKETS = """
name: tickets
tables: {people: {key: id}}
entity: {table: people, key: id, anchor: joined}
facts: {tickets: {table: tickets, date: d, entity: person}}
dimensions: {subject: {table: tickets}, urgency: {table: tickets}}
measures: {tickets: {fact: tickets, agg: count}, hours: {fact: tickets, agg: sum, expr: h}}
modifiers:
  refunds: {filters: {subject: {contains: refund, case_sensitive: false}}}
"""
# a ticket's hours are a power of two: a sum says which rows it is of
SUBJECTS = [("Refund please", 1, 1), ("no refund yet", 2, 2), ("REFUND", 3, 4), ("100% off", 3, 8), ("100 off", 4, 16), ("a_b", 4, 32), ("aXb", 5, 64), (None, 5, 128)]


@pytest.fixture
def hours(con, backend):
    """The engine's `hours` under a filter: the sum of the rows it kept."""
    con.execute("CREATE OR REPLACE TABLE rw_people AS SELECT 1 AS id, DATE '2026-01-01' AS joined")
    con.execute("CREATE OR REPLACE TABLE rw_tickets (person INTEGER, d DATE, subject VARCHAR, urgency INTEGER, h INTEGER)")
    con.executemany("INSERT INTO rw_tickets VALUES (1, DATE '2026-01-05', ?, ?, ?)", SUBJECTS)
    tables = backend.load(["people", "tickets"], prefix="rw_") or {"people": "rw_people", "tickets": "rw_tickets"}
    engine = Engine(build(yaml.safe_load(TICKETS)), tables, dialect=backend.name)

    def of(measure: str = "hours", **filters: object) -> int:
        return int(backend.query(engine.compile({"measures": [measure], "filters": filters, "as_of": "2026-01-31"}).sql)[0][0] or 0)
    return of


@pytest.mark.parametrize("spec, want", [
    ({"contains": "refund"}, 2),                                            # as written: neither "Refund please" nor "REFUND"
    ({"contains": "refund", "case_sensitive": False}, 1 + 2 + 4),
    ({"starts_with": "refund", "case_sensitive": False}, 1 + 4),
    ({"starts_with": "refund"}, 0),
    ({"ends_with": "off"}, 8 + 16), ({"ends_with": ["FUND", "b"]}, 4 + 32 + 64),
    ({"ends_with": "OFF", "case_sensitive": False}, 8 + 16),
    ({"contains": "%"}, 8), ({"contains": "0% o"}, 8), ({"contains": "a_b"}, 32), ({"ends_with": "_b"}, 32), ({"contains": "A_B", "case_sensitive": False}, 32),   # letters, not wildcards
    ({"in": ["refund", "A_b"], "case_sensitive": False}, 4 + 32),
    ({"not": ["refund"], "case_sensitive": False}, 255 - 4),                # the row without a subject passes `not`, as it does without the word
    ({"not": ["refund"], "case_sensitive": False, "empty": False}, 127 - 4),
    ({"not": ["REFUND"], "contains": "refund", "case_sensitive": False}, 1 + 2),
    ({"in": ["REFUND"], "case_sensitive": True}, 4),
])
def test_the_parts_of_a_text_and_its_case(hours, spec, want):
    assert hours(subject=spec) == want
    assert hours(**{"or": [{"subject": spec}, {"urgency": 99}]}) == want


def test_the_ends_that_are_taken_in(hours):
    """Urgency 3 holds 4 + 8 hours: `gte` and `lte` take them in, `gt` and `lt` do not."""
    assert hours(urgency={"gte": 3}) == 255 - 3 and hours(urgency={"gt": 3}) == 255 - 15
    assert hours(urgency={"lte": 3}) == 15 and hours(urgency={"lt": 3}) == 3
    assert hours(urgency={"gte": 3, "lte": 3}) == 12 and hours(urgency={"gte": 2, "lt": 4}) == 2 + 12
    assert hours(day_of_month={"gte": 5}) == 255 and hours(day_of_month={"gte": 6}) == 0
    assert hours(month={"lte": "2026-01"}) == 255 and hours(month={"lte": "2025-12"}) == 0
    assert hours("hours@refunds") == 7


def test_strict_comparisons_and_a_prefix_under_or_and_in_having(check, con):
    """Under `or` they join the other conditions with OR; in `having` `gt` is strict on a measure's value: the country
    with exactly that many orders is left out."""
    check({"measures": ["orders"], "by": ["country"], "filters": {"or": [{"country": {"starts_with": "F"}}, {"visit_orders": {"gt": 2}}]}, "as_of": "2026-06-30"},
          f"""SELECT cu.country, count(*) FROM orders o JOIN {VISITS} v USING (customer_id, order_date) LEFT JOIN customers cu USING (customer_id)
              WHERE cu.country LIKE 'F%' OR v.n > 2 GROUP BY 1 ORDER BY 1 NULLS LAST""")
    n = con.execute("SELECT count(*) FROM orders LEFT JOIN customers USING (customer_id) GROUP BY country ORDER BY 1 DESC LIMIT 1 OFFSET 1").fetchone()[0]
    for word, op in (("gt", ">"), ("lt", "<")):          # the second country by orders: in neither answer
        check({"measures": ["orders"], "by": ["country"], "having": {"orders": {word: n}}, "as_of": "2026-06-30"},
              f"""SELECT country, count(*) FROM orders LEFT JOIN customers USING (customer_id) GROUP BY 1 HAVING count(*) {op} {n} ORDER BY 1 NULLS LAST""")


def test_a_modifier_filters_with_the_same_words(con, backend):
    """A filter modifier of the model takes the words of a request's filters."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["modifiers"]["repeat_visit"] = {"filters": {"visit_orders": {"gt": 1}}}
    raw["modifiers"]["u_currency"] = {"filters": {"currency": {"starts_with": "U"}}}
    engine = Engine(build(raw), dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["orders@repeat_visit", "orders@u_currency"], "as_of": "2026-06-30"}).sql)
    want = con.execute(f"""SELECT (SELECT count(*) FROM orders JOIN {VISITS} v USING (customer_id, order_date) WHERE v.n > 1),
                                  (SELECT count(*) FROM orders JOIN currencies USING (currency) WHERE currency LIKE 'U%')""").fetchall()
    assert got == want


@pytest.mark.parametrize("key, spec, message", [
    ("filters", {"country": {"gt": ["DE", "FR"]}}, "gt expects one value"),
    ("filters", {"country": {"starts_with": ""}}, "starts_with expects a non-empty text"),
    ("filters", {"country": {"starts_with": "D", "empty": True}}, "empty: true leaves no value"),
    ("having", {"orders": {"starts_with": "1"}}, "starts_with is for a dimension's text"),
    ("having", {"orders": {"gt": "a"}}, "compared with a number"),
    ("having", {"orders": {"contains": "1"}}, "contains is for a dimension's text"),
    ("filters", {"country": {"contains": ["D", ""]}}, "contains expects a non-empty text"),
    ("filters", {"visit_orders": {"gte": 2, "between": [1, 3]}}, "gte is an end of `between`"),
    ("filters", {"visit_orders": {"gte": 3, "lte": 2}}, "the low end 3 is above the high end 2"),
    ("filters", {"visit_orders": {"gt": None}}, "gt expects one value"),
    ("filters", {"visit_orders": {"lte": None}}, "lte expects one value"),
    ("filters", {"visit_orders": {"in": [1], "case_sensitive": False}}, "case_sensitive: false is for texts"),
    ("filters", {"country": {"case_sensitive": False, "empty": False}}, "says how texts are compared"),
    ("filters", {"month": {"contains": "2026"}}, "a period of a date: .* not contains"),
])
def test_the_filter_words_refuse_what_they_cannot_mean(engine, key, spec, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["orders"], "by": ["country"], key: spec})


def test_running_first_previous_and_next_restart_on_the_keys_they_name(check, engine):
    """running(x, country) adds up along the months and, within a month, the channels, restarting on each country (DAX's
    RUNNINGSUM with a reset by a column, Tableau's "restarting every"); first, next the same; previous(x, 2) reads two
    rows back along the month for each country and channel, next(x, 2, country) two rows on in the country's order."""
    check({"formulas": {"cum": "running(revenue, country)", "first_of_country": "first(revenue, country)", "two_back": "previous(revenue, 2)",
                        "two_on": "next(revenue, 2, country)"},
           "measures": ["revenue", "cum", "first_of_country", "two_back", "two_on"], "by": ["country", "month", "channel"], "fill": False, "as_of": "2026-06-30"},
          f"""WITH r AS (SELECT cu.country c, {M.format('o.order_date')} m, k.channel ch, sum(o.amount) v
                         FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id) GROUP BY 1, 2, 3)
              SELECT c, m, ch, v, sum(v) OVER (PARTITION BY c ORDER BY m, ch NULLS LAST ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW),
                     first_value(v) OVER (PARTITION BY c ORDER BY m, ch NULLS LAST), lag(v, 2) OVER (PARTITION BY c, ch ORDER BY m),
                     lead(v, 2) OVER (PARTITION BY c ORDER BY m, ch NULLS LAST)
              FROM r ORDER BY c NULLS LAST, m, ch NULLS LAST""")
    with pytest.raises(QueryError, match="it goes along month"):
        engine.compile({"formulas": {"r": "running(revenue, month)"}, "measures": ["r"], "by": ["country", "month"]})
    with pytest.raises(QueryError, match="channel is not a key of `by`"):
        engine.compile({"formulas": {"r": "first(revenue, channel)"}, "measures": ["r"], "by": ["country", "month"]})
    with pytest.raises(QueryError, match="nope is not a dimension"):
        engine.compile({"formulas": {"r": "running(revenue, nope)"}, "measures": ["r"], "by": ["country", "month"]})
    for bad in ("previous(revenue, 0)", "previous(revenue, 1.5)", "next(revenue, orders)", "previous(revenue, -1)"):
        with pytest.raises(QueryError, match="is not allowed"):
            engine.compile({"formulas": {"r": bad}, "measures": ["r"], "by": ["month"]})


def test_previous_n_rows_back_with_the_days_filled(check):
    """With `fill` every day of `period` is a row: two rows back is two days back, 0 on a day without refunds."""
    check({"formulas": {"before": "previous(revenue@refunded, 2)"}, "measures": ["revenue@refunded", "before"], "by": ["day"],
           "period": ["2026-01-10", "2026-01-31"], "as_of": "2026-06-30"},
          """WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-01-10', DATE '2026-02-01', INTERVAL 1 DAY)),
                  r AS (SELECT order_date d, sum(amount) v FROM orders WHERE status = 'refunded' GROUP BY 1),
                  s AS (SELECT d.d, coalesce(r.v, 0) v FROM d LEFT JOIN r USING (d))
             SELECT d, v, lag(v, 2) OVER (ORDER BY d) FROM s ORDER BY d""")


def test_a_rank_in_the_totals_row_ranks_it_among_itself(check):
    """The totals row is the one row of its level: its rank is 1 (as SQL's rank over a ROLLUP), not empty;
    running, first, previous and next stay empty there, with the note."""
    check({"formulas": {"place": "rank(revenue)", "smallest": "rank(-revenue, country)"},
           "measures": ["revenue", "place", "smallest"], "by": ["country"], "totals": True, "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id)),
                  r AS (SELECT c, sum(amount) v FROM o GROUP BY 1)
             SELECT * FROM (SELECT c, v, rank() OVER (ORDER BY v DESC), 1, false FROM r
                            UNION ALL SELECT NULL, sum(amount), 1, 1, true FROM o) ORDER BY 5, 1 NULLS LAST""")
    check({"formulas": {"cum": "running(revenue)"}, "measures": ["revenue", "cum"], "by": ["month"], "totals": True,
           "as_of": "2026-06-30"},
          """WITH r AS (SELECT date_trunc('month', order_date)::DATE m, sum(amount) v FROM orders WHERE order_date <= DATE '2026-06-30' GROUP BY 1)
             SELECT * FROM (SELECT m, v, sum(v) OVER (ORDER BY m), false FROM r
                            UNION ALL SELECT NULL, sum(v), NULL, true FROM r) ORDER BY 4, 1 NULLS LAST""", notes=1)


def test_a_rank_among_the_rows_of_every_level(check, engine):
    """rank(x, country, all_levels) ranks the rows of every level at once within the country, as SQL's rank over a GROUP BY
    ROLLUP: a country's subtotal outranks its channels; the totals row adds the country up, so it does not
    rank with the customers without a country (GROUPING() in the PARTITION BY: their subtotal is the first of the empty
    country, not the second after the totals row); `having` on it keeps or drops rows of every level. rank(x) of the
    same request ranks the subtotal rows among their siblings."""
    check({"formulas": {"rk": "rank(revenue, country, all_levels)", "sib": "rank(revenue, country)"}, "measures": ["revenue", "rk", "sib"],
           "by": ["country", "channel"], "subtotals": ["country"], "totals": True, "having": {"rk": {"lt": 3}}, "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, k.channel ch, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)),
                  g AS (SELECT c, ch, sum(amount) v, grouping(ch) = 1 s, grouping(c) = 1 t FROM o GROUP BY ROLLUP (c, ch)),
                  r AS (SELECT *, rank() OVER (PARTITION BY c, t ORDER BY v DESC) rk,
                               CASE WHEN t THEN 1 ELSE rank() OVER (PARTITION BY s, t, CASE WHEN NOT s THEN c END ORDER BY v DESC) END sib FROM g)
             SELECT c, ch, v, rk, sib, s, t FROM r WHERE rk < 3 ORDER BY t, c NULLS LAST, s, ch NULLS LAST""")
    # a key the rank is within and a subtotal adds up: the subtotal rows by country rank with the totals row (both add
    # the channel up), not with the rows without a channel
    check({"formulas": {"rk": "rank(revenue, channel, all_levels)"}, "measures": ["revenue", "rk"], "by": ["country", "channel"], "subtotals": True,
           "totals": True, "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, k.channel ch, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)),
                  g AS (SELECT c, ch, sum(amount) v, grouping(ch) = 1 s, grouping(c) = 1 t FROM o GROUP BY ROLLUP (c, ch))
             SELECT c, ch, v, rank() OVER (PARTITION BY ch, s ORDER BY v DESC), s, t FROM g ORDER BY t, c NULLS LAST, s, ch NULLS LAST""")
    check({"formulas": {"rk": "rank(-revenue, all_levels)"}, "measures": ["revenue", "rk"], "by": ["country", "channel"], "subtotals": True,
           "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, k.channel ch, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)),
                  g AS (SELECT c, ch, sum(amount) v, grouping(ch) = 1 s FROM o GROUP BY GROUPING SETS ((c, ch), (c)))
             SELECT c, ch, v, rank() OVER (ORDER BY v), s FROM g ORDER BY c NULLS LAST, s, ch NULLS LAST""")
    # without total rows it is the rank within the country
    check({"formulas": {"rk": "rank(revenue, country, all_levels)"}, "measures": ["revenue", "rk"], "by": ["country", "channel"], "as_of": "2026-06-30"},
          """WITH r AS (SELECT cu.country c, k.channel ch, sum(o.amount) v FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id) GROUP BY 1, 2)
             SELECT c, ch, v, rank() OVER (PARTITION BY c ORDER BY v DESC) FROM r ORDER BY 1 NULLS LAST, 2 NULLS LAST""")
    # `limit` cuts the rows after they are ranked (and after `having` on the rank), in the order of `sort`, the rank's too:
    # the first rows of the same answer without it, the totals row kept (the rows were cut first: ranked 1 to 3)
    check({"formulas": {"rk": "rank(revenue, all_levels)"}, "measures": ["revenue", "rk"], "by": ["country", "channel"], "totals": True,
           "having": {"rk": {"gt": 3}}, "sort": ["rk", "asc"], "limit": 2, "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, k.channel ch, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)),
                  g AS (SELECT c, ch, sum(amount) v, grouping(c) = 1 t FROM o GROUP BY GROUPING SETS ((c, ch), ())),
                  r AS (SELECT *, rank() OVER (ORDER BY v DESC) rk FROM g)
             SELECT c, ch, v, rk, t FROM r WHERE rk > 3 ORDER BY t, rk, c NULLS LAST, ch NULLS LAST LIMIT 2""")
    check({"formulas": {"rk": "rank(revenue, country, all_levels)"}, "measures": ["revenue", "rk"], "by": ["country", "channel"], "totals": True,
           "sort": ["channel", "desc"], "limit": 3, "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, k.channel ch, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)),
                  g AS (SELECT c, ch, sum(amount) v, grouping(c) = 1 t FROM o GROUP BY GROUPING SETS ((c, ch), ())),
                  r AS (SELECT *, rank() OVER (PARTITION BY c, t ORDER BY v DESC) rk, row_number() OVER (ORDER BY t, ch DESC NULLS LAST, c NULLS LAST) n FROM g)
             SELECT c, ch, v, rk, t FROM r WHERE t OR n <= 3 ORDER BY n""")
    with pytest.raises(QueryError, match="a formula of its own"):
        engine.compile({"formulas": {"rk": "rank(revenue, all_levels) + 1"}, "measures": ["rk"], "by": ["country"], "totals": True})
    with pytest.raises(QueryError, match="ask for it in `measures`"):
        engine.compile({"formulas": {"rk": "rank(revenue, all_levels)"}, "measures": ["revenue"], "by": ["country"], "totals": True, "having": {"rk": {"lt": 2}}})


def test_a_fact_reads_the_next_row_of_the_same_entity(con, backend):
    """`next:` on a fact: the value in the entity's row after, among ALL its rows (SQL's LEAD over the table): the
    orders followed by another one, and how the next amount differs; a filter of the request does not change which row
    is the next one (a completed order before a refunded one has the refunded one after it)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["repeats"] = {"table": "orders", "date": "order_date", "time": "order_id", "entity": "customer_id",
                               "previous": {"previous_amount": "amount"}, "next": {"next_order_date": "order_date", "next_amount": "amount"}}
    raw["measures"]["followed"] = {"fact": "repeats", "agg": "count", "where": "next_order_date IS NOT NULL"}
    raw["measures"]["next_change"] = {"fact": "repeats", "agg": "sum", "expr": "next_amount - amount"}
    raw["measures"]["between_two"] = {"fact": "repeats", "agg": "count", "where": "previous_amount IS NOT NULL AND next_amount IS NOT NULL"}
    engine = Engine(build(raw), dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["followed", "next_change", "between_two"], "by": ["month"], "filters": {"status": ["completed"]}}).sql)
    led = """(SELECT *, lead(order_date) OVER w AS nd, lead(amount) OVER w AS na, lag(amount) OVER w AS pa FROM orders
              WINDOW w AS (PARTITION BY customer_id ORDER BY order_date, order_id))"""
    want = con.execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE), count(nd), sum(na - amount), count(*) FILTER (WHERE pa IS NOT NULL AND na IS NOT NULL)
                           FROM {led} WHERE status = 'completed' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[0], g[1], g[3]) for g in got] == [(w[0], w[1], w[3]) for w in want], (got, want)
    assert [g[2] for g in got] == pytest.approx([w[2] for w in want]), (got, want)
    only = con.execute("""SELECT count(nd) FROM (SELECT *, lead(order_date) OVER (PARTITION BY customer_id ORDER BY order_date, order_id) AS nd
                          FROM orders WHERE status = 'completed')""").fetchone()[0]
    assert sum(w[1] for w in want) != only, only                          # the data tells the whole table from the filtered rows
    raw["facts"]["repeats"]["next"] = {"previous_amount": "order_date"}
    with pytest.raises(ModelError, match="a value of the previous row too"):
        build(raw)
    raw["facts"]["repeats"]["next"] = {"amount": "amount"}
    with pytest.raises(ModelError, match="give the next value a name of its own"):
        build(raw)


def _facts_model() -> dict:
    """The shop with a dimension each fact gives its rows: money in (orders) and out (ad spend)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["flow"] = {"facts": {"orders": "'in'", "spend": "'out'"}, "description": "money in or out"}
    raw["measures"]["net"] = {"expr": "revenue - spend"}
    return raw


def test_a_dimension_each_fact_gives_its_rows(con, backend):
    """`flow: {facts: {orders: "'in'", spend: "'out'"}}`: a measure over both facts broken down by it stacks their rows by
    fact; a filter on it keeps one fact's rows; a measure of a fact it does not name
    is empty, with a note; `values` adds up each fact's rows."""
    engine = Engine(build(_facts_model()), dialect=backend.name)
    compiled = engine.compile({"formulas": {"place": "rank(net, flow)"}, "measures": ["revenue", "spend", "net", "new_customers", "place"],
                               "by": ["flow", "channel"], "as_of": "2026-06-30"})
    got = backend.query(compiled.sql)
    want = con.execute("""WITH r AS (SELECT 'in' f, k.channel ch, sum(o.amount) rv, 0 sp FROM orders o LEFT JOIN campaigns k USING (campaign_id) GROUP BY 2
                                     UNION ALL SELECT 'out', k.channel, 0, sum(s.cost) FROM ad_spend s LEFT JOIN campaigns k USING (campaign_id) GROUP BY 2)
                          SELECT f, ch, rv, sp, rv - sp, NULL, rank() OVER (PARTITION BY f ORDER BY rv - sp DESC) FROM r ORDER BY 1, 2 NULLS LAST""").fetchall()
    assert [g[:2] + g[5:] for g in got] == [w[:2] + w[5:] for w in want], (got, want)
    assert [g[2:5] for g in got] == [pytest.approx(w[2:5]) for w in want], (got, want)
    assert [n.code for n in said(compiled.notes, backend)] == ["NO_LINK"], compiled.notes
    got = backend.query(engine.compile({"measures": ["net"], "by": ["channel"], "filters": {"flow": ["out"]}, "as_of": "2026-06-30"}).sql)
    want = con.execute("""SELECT k.channel, -sum(s.cost) FROM ad_spend s LEFT JOIN campaigns k USING (campaign_id) GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert got == [tuple(w) for w in want], (got, want)
    values = backend.query(values_sql(engine.model, "flow", dialect=backend.name))
    assert values == con.execute("SELECT 'in', (SELECT count(*) FROM orders) UNION ALL SELECT 'out', (SELECT count(*) FROM ad_spend) ORDER BY 2 DESC").fetchall()


@pytest.mark.parametrize("facts, message", [({"nope": "'x'"}, "unknown fact nope"), ({"orders": ""}, "expected SQL over the columns of orders"),
                                            ({"orders": "campaigns.channel"}, "reads campaigns"), ({}, "name the facts")])
def test_a_dimension_of_facts_is_refused_when_it_names_no_fact_or_reads_another_table(facts, message):
    raw = _facts_model()
    raw["dimensions"]["flow"] = {"facts": facts}
    with pytest.raises(ModelError, match=message):
        build(raw)
