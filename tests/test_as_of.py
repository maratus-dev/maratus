"""`as_of` is the last complete day: no row dated after it is read by any measure (SEMANTICS section 2). Each test holds the engine to a query written by hand over the raw tables; before the rule a plain
measure counted its rows after `as_of` (review of 16 Dec 2026, finding A2: as of 10 February, by month, February's
`revenue` was the whole month next to `revenue@shift(-1, month)` of 1-10 January)."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL
from test_properties_more import _ask, _problems

from maratus import Engine, ModelError, build

MID = "2026-02-10"          # a day inside February: the shop has orders from 2 January to 9 May


def codes(compiled) -> list[str]:
    return [n.code for n in compiled.notes]


def test_a_plain_measure_counts_no_row_after_as_of(check):
    """By month as of 10 February: February is 1-10 February, there is no row of March, and the comparison's two
    columns count the same days, so `@delta` is the formula written out."""
    check({"measures": ["revenue", "orders", "revenue@shift(-1, month)", "revenue@delta(-1, month)", "d"],
           "formulas": {"d": "revenue - revenue@shift(-1, month)"}, "by": ["month"], "as_of": MID},
          f"""WITH o AS (SELECT * FROM orders WHERE order_date <= DATE '{MID}'),
                   cur AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, sum(amount) r, count(*) n FROM o GROUP BY 1),
                   prev AS (SELECT CAST(date_trunc('month', order_date + INTERVAL 1 MONTH) AS DATE) m, sum(amount) r FROM o
                            WHERE order_date + INTERVAL 1 MONTH <= DATE '{MID}' GROUP BY 1)
              SELECT m, coalesce(cur.r, 0), coalesce(cur.n, 0), coalesce(prev.r, 0), coalesce(cur.r, 0) - coalesce(prev.r, 0),
                     coalesce(cur.r, 0) - coalesce(prev.r, 0)
              FROM cur FULL JOIN prev USING (m) ORDER BY 1""")


def test_without_a_period_the_total_is_the_rows_up_to_as_of(check, con):
    """No `period`, no `by`: every row up to `as_of`, and the rows without a date (after no day)."""
    assert con.execute(f"SELECT count(*) FROM orders WHERE order_date > DATE '{MID}'").fetchone()[0] > 0
    check({"measures": ["revenue", "orders", "buyers", "aov"], "as_of": MID},
          f"""SELECT sum(amount), count(*), count(DISTINCT customer_id), sum(amount) / count(*) FROM orders
              WHERE order_date <= DATE '{MID}' OR order_date IS NULL""")
    check({"measures": ["spend", "revenue"], "by": ["channel"], "as_of": MID},
          f"""WITH s AS (SELECT c.channel ch, sum(a.cost) v FROM ad_spend a LEFT JOIN campaigns c USING (campaign_id) WHERE a.day <= DATE '{MID}' GROUP BY 1),
                   r AS (SELECT c.channel ch, sum(o.amount) v FROM orders o LEFT JOIN campaigns c USING (campaign_id) WHERE o.order_date <= DATE '{MID}' GROUP BY 1)
              SELECT ch, coalesce(s.v, 0), coalesce(r.v, 0) FROM s FULL JOIN r USING (ch) ORDER BY 1 NULLS LAST""")


def test_a_measure_on_another_date_counts_no_row_dated_after_as_of(check, con):
    """`date: refunded`: a refund is counted on the day of the refund, so one after `as_of` is not known yet, though
    its order is."""
    late = con.execute(f"SELECT count(*) FROM orders WHERE order_date <= DATE '{MID}' AND refunded_on > DATE '{MID}'").fetchone()[0]
    assert late > 0, "the data must hold an order up to as_of refunded after it"
    check({"measures": ["refunds", "refunded_amount"], "as_of": MID},
          f"SELECT count(*), sum(amount) FROM orders WHERE refunded_on <= DATE '{MID}' AND order_date <= DATE '{MID}'")
    check({"measures": ["refunds", "orders"], "by": ["month"], "as_of": MID},
          f"""WITH r AS (SELECT CAST(date_trunc('month', refunded_on) AS DATE) m, count(*) n FROM orders
                         WHERE refunded_on <= DATE '{MID}' AND order_date <= DATE '{MID}' GROUP BY 1),
                   o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, count(*) n FROM orders WHERE order_date <= DATE '{MID}' GROUP BY 1)
              SELECT m, coalesce(r.n, 0), coalesce(o.n, 0) FROM r FULL JOIN o USING (m) ORDER BY 1""")


def test_the_row_after_is_the_next_row_known_on_as_of(con, backend):
    """`next:` reads the entity's next row among the rows known: an order whose next one comes after `as_of` is the
    customer's last order so far."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["repeats"] = {"table": "orders", "date": "order_date", "time": "order_id", "entity": "customer_id",
                               "next": {"next_order_date": "order_date", "next_amount": "amount"}}
    raw["measures"]["followed"] = {"fact": "repeats", "agg": "count", "where": "next_order_date IS NOT NULL"}
    raw["measures"]["next_amounts"] = {"fact": "repeats", "agg": "sum", "expr": "next_amount"}
    engine = Engine(build(raw), dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["followed", "next_amounts"], "by": ["month"], "as_of": MID}).sql)
    want = con.execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE), count(nd), sum(na)
                           FROM (SELECT *, lead(order_date) OVER w AS nd, lead(amount) OVER w AS na FROM orders WHERE order_date <= DATE '{MID}'
                                 WINDOW w AS (PARTITION BY customer_id ORDER BY order_date, order_id))
                           GROUP BY 1 ORDER BY 1""").fetchall()
    assert [g[:2] for g in got] == [w[:2] for w in want], (got, want)
    assert [g[2] for g in got] == pytest.approx([w[2] for w in want]), (got, want)
    over_all = con.execute(f"""SELECT count(nd) FROM (SELECT *, lead(order_date) OVER (PARTITION BY customer_id ORDER BY order_date, order_id) AS nd FROM orders)
                               WHERE order_date <= DATE '{MID}'""").fetchone()[0]
    assert over_all > sum(w[1] for w in want), "the data must hold an order up to as_of followed by one after it"


def test_a_shift_forward_reads_no_row_after_as_of(check, engine):
    """`revenue@shift(1, month)` shows the month after: January's row shows 1-10 February as of 10 February, and
    February's row is empty, not 0: nothing of March is known. A note says where it is empty."""
    q = {"measures": ["revenue", "revenue@shift(1, month)"], "by": ["month"], "as_of": MID}
    check(q, f"""WITH o AS (SELECT * FROM orders WHERE order_date <= DATE '{MID}'),
                      cur AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, sum(amount) r FROM o GROUP BY 1),
                      nxt AS (SELECT CAST(date_trunc('month', order_date - INTERVAL 1 MONTH) AS DATE) m, sum(amount) r FROM o GROUP BY 1)
                 SELECT m, coalesce(cur.r, 0), CASE WHEN m + INTERVAL 1 MONTH <= DATE '{MID}' THEN coalesce(nxt.r, 0) END
                 FROM cur FULL JOIN nxt USING (m) ORDER BY 1""", notes=1)
    assert codes(engine.compile(q)) == ["AFTER_AS_OF"]


def test_a_period_after_as_of_is_empty_not_0(check, engine):
    """`period` (or `cohort`) starting after `as_of`: nothing is known of it, so every measure is empty, with a note.
    A period that reaches past `as_of` keeps the rows `fill` adds there, empty."""
    q = {"measures": ["revenue", "orders", "aov"], "period": ["2026-03-01", "2026-04-30"], "as_of": MID}
    check(q, "SELECT CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE)", notes=1)
    assert codes(engine.compile(q)) == ["AFTER_AS_OF"]
    check({"measures": ["revenue", "orders"], "cohort": ["2026-03-01", "2026-04-30"], "as_of": MID},
          "SELECT CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE)", notes=1)
    check({"measures": ["revenue", "orders"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": MID},
          f"""WITH m AS (SELECT unnest([DATE '2026-01-01', DATE '2026-02-01', DATE '2026-03-01', DATE '2026-04-01']) m),
                   o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, sum(amount) r, count(*) n FROM orders
                         WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '{MID}' GROUP BY 1)
              SELECT m, r, n FROM m LEFT JOIN o USING (m) ORDER BY 1""", notes=1)


def test_a_cut_after_as_of_is_empty_not_0(check, engine):
    """`@after(d)` with d after `as_of` asks for days of which nothing is known: empty, not 0, with a note; a cut that
    starts by `as_of` counts its days up to it, and `@before` reads no row after `as_of` either."""
    q = {"measures": ["revenue@after(2026-03-01)", "orders@after(2026-03-01)", "revenue@after(2026-02-01)", "orders@before(2026-03-01)"],
         "by": ["country"], "as_of": MID}
    got = check(q, f"""SELECT c.country, CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), coalesce(sum(o.amount) FILTER (WHERE o.order_date >= DATE '2026-02-01'), 0),
                              count(*) FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date <= DATE '{MID}'
                       GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=1)
    assert codes(engine.compile(q)) == ["AFTER_AS_OF"] and "revenue@after(2026-03-01), orders@after(2026-03-01): empty" in engine.compile(q).notes[0]
    assert all(r[3] > 0 for r in got)


def test_a_window_cut_after_as_of_is_empty_not_0(check, engine):
    """A window whose own cut (`@after`) starts after `as_of` asks for days of which nothing is known, as a plain measure
    does: empty, not 0 (a drawn case, 17 Dec 2026: the year to date showed 0); a cut that starts by `as_of` counts the
    window's days from it."""
    q = {"measures": ["orders@to_date(year)@after(2026-03-01)", "buyers@last(7, day)@after(2026-03-01)", "orders@to_date(year)@after(2026-02-01)",
                      "orders@to_date(year)"], "by": ["country"], "as_of": MID}
    got = check(q, f"""SELECT c.country, CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE), count(*) FILTER (WHERE o.order_date >= DATE '2026-02-01'), count(*)
                       FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '{MID}'
                       GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=1)
    assert codes(engine.compile(q)) == ["AFTER_AS_OF"]
    assert "orders@to_date(year)@after(2026-03-01), buyers@last(7, day)@after(2026-03-01): empty" in engine.compile(q).notes[0]
    assert all(0 < r[3] < r[4] for r in got)


LATE = "2026-03-20"         # a day inside March: subscriptions and tickets end on 21-31 March too


def test_a_state_and_an_end_shifted_forward_read_no_day_after_as_of(check, con):
    """Review R1 of 20 Dec 2026, finding 1. Shifted a month forward, February's row reads March's days up to `as_of`
    only: the subscribers at the end of 20 March (139), not of 31 March (118, which the ends of 21-31 March made), and
    the ends of 1-20 March (53, not 75). March's row moves past `as_of`: empty, with a note. November's row reads
    December, the first month of the data: the close of 31 December (46), as December's row unshifted, not 0."""
    later = con.execute(f"SELECT count(*) FROM subscriptions WHERE started_on <= DATE '{LATE}' AND ended_on BETWEEN DATE '{LATE}' + 1 AND DATE '2026-03-31'").fetchone()[0]
    assert later > 0, "the data must hold subscriptions known on as_of that end later in its month"
    check({"measures": ["subscribers@shift(1, month)", "mrr@shift(1, month)", "ended_subscriptions@shift(1, month)", "subscribers"],
           "by": ["month"], "as_of": LATE},
          f"""WITH lo AS (SELECT min(started_on) AS lo FROM subscriptions),
                   ms AS (SELECT CAST(t.m AS DATE) AS m FROM lo, range(CAST(date_trunc('month', lo.lo - INTERVAL 1 MONTH) AS TIMESTAMP), TIMESTAMP '{LATE}',
                                                                      INTERVAL 1 MONTH) t(m)),
                   r AS (SELECT m, CAST(m + INTERVAL 1 MONTH AS DATE) AS f, least(CAST(m + INTERVAL 2 MONTH - INTERVAL 1 DAY AS DATE), DATE '{LATE}') AS rd,
                                least(CAST(m + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE), DATE '{LATE}') AS d0 FROM ms),
                   held AS (SELECT r.m, count(DISTINCT s.customer_id) AS n, coalesce(sum(s.mrr), 0) AS v FROM r LEFT JOIN subscriptions s
                            ON s.started_on <= r.rd AND (s.ended_on IS NULL OR s.ended_on > r.rd) GROUP BY 1),
                   ended AS (SELECT r.m, count(s.started_on) AS n FROM r LEFT JOIN subscriptions s
                             ON s.ended_on IS NOT NULL AND greatest(s.ended_on, s.started_on) BETWEEN r.f AND r.rd GROUP BY 1),
                   now AS (SELECT r.m, count(DISTINCT s.customer_id) AS n FROM r LEFT JOIN subscriptions s
                           ON s.started_on <= r.d0 AND (s.ended_on IS NULL OR s.ended_on > r.d0) GROUP BY 1)
              SELECT r.m, CASE WHEN r.f <= DATE '{LATE}' THEN held.n END, CASE WHEN r.f <= DATE '{LATE}' THEN held.v END,
                     CASE WHEN r.f <= DATE '{LATE}' THEN ended.n END, CASE WHEN r.d0 >= lo.lo THEN now.n END
              FROM r CROSS JOIN lo JOIN held USING (m) JOIN ended USING (m) JOIN now USING (m) ORDER BY 1""", notes=["AFTER_AS_OF"])


def test_the_flows_shifted_forward_add_up_as_of_a_day(check):
    """The opening, the opened, the closed and the census of tickets a month ahead, as of 20 March: February's row is
    1-20 March, so the opening plus the opened less the closed is the census of 20 March (34 + 47 - 40 = 41; it was
    34 + 47 - 43 = 38, the census of 31 March with the closings of 21-31 March). The opening of the data's first day
    is empty (its eve is before the data starts), March's row too (its days are after as_of)."""
    got = check({"measures": ["open_tickets_before@shift(1, month)", "tickets_opened@shift(1, month)", "tickets_closed@shift(1, month)",
                               "open_tickets@shift(1, month)"], "by": ["month"], "as_of": LATE},
                f"""WITH t AS (SELECT CAST(opened_at AS DATE) AS o, CASE WHEN closed_at IS NOT NULL THEN greatest(CAST(closed_at AS DATE), CAST(opened_at AS DATE)) END AS c,
                                      opened_at, closed_at FROM tickets),
                         ms AS (SELECT CAST(t.m AS DATE) AS m FROM range(TIMESTAMP '2025-12-01', TIMESTAMP '{LATE}', INTERVAL 1 MONTH) t(m)),
                         r AS (SELECT m, CAST(m + INTERVAL 1 MONTH AS DATE) AS f, least(CAST(m + INTERVAL 2 MONTH - INTERVAL 1 DAY AS DATE), DATE '{LATE}') AS rd FROM ms),
                         x AS (SELECT r.m, r.f,
                                      count(*) FILTER (WHERE t.opened_at < r.f AND (t.closed_at IS NULL OR t.closed_at >= r.f)) AS before,
                                      count(*) FILTER (WHERE t.o BETWEEN r.f AND r.rd) AS opened, count(*) FILTER (WHERE t.c BETWEEN r.f AND r.rd) AS closed,
                                      count(*) FILTER (WHERE t.opened_at < r.rd + 1 AND (t.closed_at IS NULL OR t.closed_at >= r.rd + 1)) AS open
                               FROM r CROSS JOIN t GROUP BY 1, 2)
                    SELECT m, CASE WHEN f <= DATE '{LATE}' AND f > (SELECT min(o) FROM t) THEN before END, CASE WHEN f <= DATE '{LATE}' THEN opened END,
                           CASE WHEN f <= DATE '{LATE}' THEN closed END, CASE WHEN f <= DATE '{LATE}' THEN open END
                    FROM x ORDER BY 1""", notes=["AFTER_AS_OF"])
    assert all((a or 0) + b - c == d for _, a, b, c, d in got if d is not None) and got[-1][1:] == (None,) * 4, got


def test_a_nested_measure_and_a_median_after_as_of_have_the_note(check, engine):
    """Review R1, finding 10: a row `fill` adds after `as_of` is empty in every measure, with the note AFTER_AS_OF; a
    nested measure and a median (empty without rows anyway) had no note."""
    q = {"measures": ["median_customer", "daily_revenue", "weakest_country", "median_order"], "by": ["month"],
         "period": ["2026-01-01", "2026-04-30"], "as_of": MID}
    check(q, f"""WITH o AS (SELECT o.*, c.country, CAST(date_trunc('month', o.order_date) AS DATE) AS m FROM orders o LEFT JOIN customers c USING (customer_id)
                            WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '{MID}'),
                      ms AS (SELECT unnest([DATE '2026-01-01', DATE '2026-02-01', DATE '2026-03-01', DATE '2026-04-01']) AS m),
                      a AS (SELECT m, median(s) AS v FROM (SELECT m, customer_id, sum(amount) AS s FROM o WHERE customer_id IS NOT NULL GROUP BY 1, 2) GROUP BY 1),
                      b AS (SELECT m, avg(s) AS v FROM (SELECT m, order_date, sum(amount) AS s FROM o GROUP BY 1, 2) GROUP BY 1),
                      c AS (SELECT m, min(s) AS v FROM (SELECT m, country, sum(amount) AS s FROM o WHERE country IS NOT NULL GROUP BY 1, 2) GROUP BY 1),
                      d AS (SELECT m, median(amount) AS v FROM o GROUP BY 1)
                 SELECT ms.m, a.v, b.v, c.v, d.v FROM ms LEFT JOIN a USING (m) LEFT JOIN b USING (m) LEFT JOIN c USING (m) LEFT JOIN d USING (m)
                 ORDER BY 1""", notes=["AFTER_AS_OF"])
    note = engine.compile(q).notes[0]
    assert all(m in note.split(": ")[0] for m in q["measures"]), note


def test_one_note_per_cause_after_as_of(con, engine):
    """Review R1, finding 11: the inner statement of a nested measure said again that its base measure is empty after
    `as_of`, next to the note of the statement around that names them all. Every measure asks for days after `as_of`:
    none has a row, so the answer has none."""
    q = {"measures": ["revenue@after(2026-02-10)", "median_customer@after(2026-02-10)", "orders@after(2026-02-10)@last(7, day)",
                      "daily_revenue@after(2026-02-10)"], "by": ["month"], "as_of": "2026-02-08"}
    compiled = engine.compile(q)
    assert con.execute(compiled.sql).fetchall() == [] and codes(compiled) == ["AFTER_AS_OF"], compiled.notes
    assert compiled.notes[0].startswith("revenue@after(2026-02-10), median_customer@after(2026-02-10), orders@last(7, day)@after(2026-02-10), "
                                                  "daily_revenue@after(2026-02-10): empty")


def test_as_of_later_than_the_data_changes_nothing(check):
    """An `as_of` after the last row: the answer is the one over every row."""
    check({"measures": ["revenue", "orders"], "by": ["month"], "as_of": "2027-01-31"},
          "SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount), count(*) FROM orders WHERE order_date IS NOT NULL GROUP BY 1 ORDER BY 1")


IDENTITIES = {"a comparison = its two columns", "a share added = the part over the whole"}
MONTHLY = {"measures": ["revenue", "orders@paid"], "by": ["month"], "as_of": MID}


def test_a_comparison_and_a_share_are_the_formulas_of_their_columns(con):
    """The two identities of a request (properties_identities.py) as of a day inside a month: `m@delta(-1, month)`
    is `m - m@shift(-1, month)` and `m@share(x)` is `m@x / m` in every row. Before the rule the first failed in February:
    the measure alone was the whole month, the current side of `@delta` its first ten days."""
    report = _ask(con, MONTHLY, sorted(IDENTITIES))
    assert report.ok and {o.name for o in report.outcomes} == IDENTITIES, str(report)
    assert all(o.rows > 0 for o in report.outcomes), str(report)


def test_a_comparison_under_a_trim_is_left_out_with_a_note(con):
    """A comparison reads a trim's threshold over both sides together (TRIM_POOLED), its two columns each their own: not a difference."""
    report = _ask(con, {**MONTHLY, "measures": ["revenue@no_whales"]}, "a comparison")
    assert report.ok and all("not checked" in n and "TRIM_POOLED" in n for o in report.outcomes for n in o.notes) and "TRIM_POOLED" in str(report), str(report)


def test_a_comparison_with_another_month_is_caught(con):
    def two(q):
        q["measures"] = [m.replace("@delta(-1, month)", "@delta(-2, month)") for m in q["measures"]]
    problems = _problems(_ask(con, MONTHLY, "a comparison", two), "a comparison = its two columns")
    assert problems and all("@delta(-1, month): row (2026-0" in p for p in problems), problems


def test_a_share_added_over_the_wrong_whole_is_caught(con):
    def whole(q):
        q["measures"] = [m.replace("orders@share(paid)", "orders@paid@share(de)") for m in q["measures"]]
    problems = _problems(_ask(con, MONTHLY, "a share added", whole), "a share added = the part over the whole")
    assert problems and all(p.startswith("orders@share(paid): row (2026-0") for p in problems), problems


ROWS = {"tables": {"customers": {"key": "customer_id"}}, "facts": {"orders": {"date": "order_date", "entity": "customer_id"}},
        "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order"}, "measures": {"orders": {"fact": "orders", "agg": "count"}}}


@pytest.mark.parametrize("change", [
    {"facts": {"orders": {"date": "least(order_date, {as_of})", "entity": "customer_id"}}},
    {"facts": {"orders": {"from": "order_date", "to": "coalesce(refunded_on, {as_of})", "entity": "customer_id"}}},
    {"facts": {"orders": {"date": "order_date", "entity": "customer_id", "previous": {"days": "{as_of} - order_date"}}}},
    {"facts": {"orders": {"date": "order_date", "entity": "customer_id", "ties": "{as_of}"}}},
    {"tables": {"groups": {"groups": {"of": "orders", "per": "customer_id", "columns": {"last": {"agg": "max", "expr": "order_date", "where": "order_date < {as_of}"}}}}}},
    {"tables": {"log": {"union": {"columns": ["day"], "parts": {"a": {"table": "orders", "columns": {"day": "order_date"}}, "b": {"table": "orders", "columns": {"day": "{as_of}"}}}}}}},
    {"entity": {**ROWS["entity"], "axes": {"since_then": {"since": "coalesce(first_order, {as_of})"}}}},
], ids=["date", "to", "previous", "ties", "groups", "union", "axis"])
def test_the_rows_of_a_table_do_not_read_as_of(change):
    """{as_of} is read in a condition of a measure or a modifier. In what makes the rows of a table it was accepted when the model was loaded, and the
    answer died in the database: no column named "as_of" (24 Dec 2026)."""
    build(ROWS)
    with pytest.raises(ModelError, match="as_of"):
        build({**ROWS, **{k: {**ROWS[k], **v} if k == "tables" else v for k, v in change.items()}})
