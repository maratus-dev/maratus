"""The answer rows whose windows are read, without `period`. The windows of a measure that makes rows read the periods from the first one a row
of theirs can be in, up to the last day read (window_ends.py); one that only gives values reads the answer's rows (g), but on ClickHouse, which plans
a CTE again at every reference: there it reads its own periods too, and the values meet the answer's rows when they are joined to them. Every engine test compares with SQL written by hand, on every database."""
from __future__ import annotations

import sqlglot
from conftest import shop_engine
from sqlglot import exp

AS_OF = "2026-04-30"

# the months of the answer: those of spend (1 January to 10 May) up to as_of; no window holds rows in another month (the
# hand-written queries read the tables as they stood on as_of, conftest.known)
MONTHS = "SELECT DISTINCT CAST(date_trunc('month', day) AS DATE) m FROM ad_spend"


def readers_of_g(sql: str, dialect: str) -> list[str]:
    """The CTEs of the statement (and of the inner ones) that read the answer's rows g, besides h, which joins values to them."""
    tree = sqlglot.parse_one(sql, read=dialect)
    return [c.alias for w in tree.find_all(exp.With) for c in w.expressions
            if not c.alias.startswith("h") and any(t.name.split("_")[0] == "g" for t in c.this.find_all(exp.Table))]


def test_windows_by_month_without_period(check):
    """Revenue over the last 3 months, the last month without its top customer, and the month before's revenue in a
    window of a month (a shift by months: the window reads the rows' own dates), next to spend by month, as of 30 April."""
    check({"measures": ["spend", "revenue@last(3, month)", "revenue@no_top1@last(1, month)", "revenue@last(1, month)@shift(-1, month)"],
           "by": ["month"], "as_of": AS_OF},
          f"""WITH m AS ({MONTHS}),
                   per AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, customer_id, sum(amount) s FROM orders
                           WHERE order_date <= DATE '{AS_OF}' GROUP BY 1, 2),
                   top AS (SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY m ORDER BY s DESC, customer_id) rn FROM per) WHERE rn = 1)
              SELECT m.m, (SELECT sum(cost) FROM ad_spend WHERE CAST(date_trunc('month', day) AS DATE) = m.m),
                     CASE WHEN m.m <= DATE '{AS_OF}' THEN (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date >= m.m - INTERVAL 2 MONTH
                        AND order_date < m.m + INTERVAL 1 MONTH AND order_date <= DATE '{AS_OF}') END,
                     CASE WHEN m.m <= DATE '{AS_OF}' THEN (SELECT coalesce(sum(s), 0) FROM per
                        WHERE per.m = m.m AND customer_id NOT IN (SELECT customer_id FROM top WHERE top.m = m.m)) END,
                     CASE WHEN m.m <= DATE '{AS_OF}' THEN (SELECT coalesce(sum(amount), 0) FROM orders
                        WHERE order_date >= m.m - INTERVAL 1 MONTH AND order_date < m.m) END
              FROM m ORDER BY 1""", notes=1)


def test_a_window_by_week_over_days_without_period(check):
    """Orders in the 7 days up to each week's end and buyers in the 30, by week: the weeks start on the Monday before
    the first day of spend (29 December), so the first week's window holds the orders of 2 to 4 January only; the
    week of as_of ends on it."""
    check({"measures": ["spend", "orders@last(7, day)", "buyers@last(30, day)"], "by": ["week"], "as_of": AS_OF},
          f"""WITH w AS (SELECT DISTINCT CAST(date_trunc('week', day) AS DATE) w FROM ad_spend),
                   e AS (SELECT w, least(w + 6, DATE '{AS_OF}') e FROM w)
              SELECT e.w, (SELECT sum(cost) FROM ad_spend WHERE CAST(date_trunc('week', day) AS DATE) = e.w),
                     CASE WHEN e.w <= DATE '{AS_OF}' THEN (SELECT count(*) FROM orders WHERE order_date BETWEEN e.e - 6 AND e.e) END,
                     CASE WHEN e.w <= DATE '{AS_OF}' THEN (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date BETWEEN e.e - 29 AND e.e) END
              FROM e ORDER BY 1""")


def test_windows_without_period_do_not_read_the_answer_rows_on_clickhouse():
    """On ClickHouse the windows read the periods from their rows, not g: with g, each window planned every part again
    (a request with three windows, a trim and subtotals: 7-10 s to plan, 1.8-2.3 s without). Elsewhere g is read by a window
    that only gives values (a share's), as it is computed once."""
    req = {"measures": ["spend", "revenue@last(3, month)", "revenue@no_top1@last(1, month)", "orders@last(7, day)",
                        "revenue@share(channel)@last(1, month)"], "by": ["month", "channel"], "as_of": AS_OF, "totals": True}
    assert readers_of_g(shop_engine("clickhouse").compile(req).sql, "clickhouse") == []
    assert readers_of_g(shop_engine("duckdb").compile(req).sql, "duckdb") != []
