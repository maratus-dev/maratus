"""Like-for-like comparisons (`@same_entities`): a comparison of two periods over the entities that have rows of the
measure's fact in both, as retail's same-store sales and DAX Patterns' like-for-like comparison. The engine against SQL
written by hand on the raw tables (docs/design/like-for-like.md)."""
from __future__ import annotations

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL

from maratus import Engine, build
from maratus.errors import Conflict
from maratus.model import ModelError

M = "CAST(date_trunc('month', {}) AS DATE)"
PRESENT = f"""pres AS (SELECT DISTINCT customer_id c, {M.format('order_date')} m FROM orders),
              pair AS (SELECT a.c, a.m FROM pres a JOIN pres p ON p.c = a.c AND p.m = CAST(a.m - INTERVAL 1 MONTH AS DATE))"""
PER_MONTH = f"v AS (SELECT customer_id c, {M.format('order_date')} m, sum(amount) r, count(*) n FROM orders GROUP BY 1, 2)"
PERIOD = {"period": ["2026-02-01", "2026-04-30"], "as_of": "2026-05-31"}


def test_the_change_over_the_customers_with_orders_in_both_months(check):
    """New customers grow the total (February 73 thousand -> 265 thousand, +263 %, as most of February's buyers had no order
    in January) and the customers of January fall by 1.5 %: `@same_entities` before the shift counts, in each month and
    in the month before, the orders of the customers that have orders in both. The plain change next to it is what it
    was."""
    check({"measures": ["revenue@same_entities@delta(-1, month)", "revenue@same_entities@relative_change(-1, month)", "revenue@relative_change(-1, month)",
                        "orders@same_entities@relative_change(-1, month)"], "by": ["month"], **PERIOD},
          f"""WITH {PRESENT}, {PER_MONTH},
                  j AS (SELECT b.m, sum(n.r) now, sum(p.r) was, sum(n.n) n_now, sum(p.n) n_was
                        FROM pair b JOIN v n ON n.c = b.c AND n.m = b.m JOIN v p ON p.c = b.c AND p.m = CAST(b.m - INTERVAL 1 MONTH AS DATE) GROUP BY b.m),
                  t AS (SELECT m, sum(r) r FROM v GROUP BY m)
             SELECT j.m, j.now - j.was, (j.now - j.was) / nullif(j.was, 0), (t.r - q.r) / nullif(q.r, 0), (j.n_now - j.n_was) / nullif(j.n_was, 0)
             FROM j JOIN t USING (m) JOIN t q ON q.m = CAST(j.m - INTERVAL 1 MONTH AS DATE)
             WHERE j.m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' ORDER BY 1""", notes=["SAME_ENTITIES", "SAME_ENTITIES"])


def test_without_a_date_key_the_whole_period_is_the_cell(check):
    """March against the same days of February: the customers with orders in both, however the months of the answer would
    split them. The total row of a breakdown by month is this comparison of the whole period, not the months added up."""
    march = {"period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-31"}
    sql = """WITH pm AS (SELECT DISTINCT customer_id c FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                    pf AS (SELECT DISTINCT customer_id c FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'),
                    b AS (SELECT c FROM pm JOIN pf USING (c))
               SELECT (SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM b) AND order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31')
                      - (SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM b) AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28')"""
    check({"measures": ["revenue@same_entities@delta(-1, month)"], **march}, sql, notes=["SAME_ENTITIES"])


def test_the_total_row_is_the_comparison_of_the_whole_period(check):
    """The total row of a breakdown by month: the customers with orders in February-April and in January-March (moved a
    month), not the three months added up."""
    got = check({"measures": ["revenue@same_entities@delta(-1, month)"], "by": ["month"], "totals": True, **PERIOD},
                f"""WITH {PRESENT}, {PER_MONTH},
                         j AS (SELECT b.m, sum(n.r) - sum(p.r) d FROM pair b JOIN v n ON n.c = b.c AND n.m = b.m
                               JOIN v p ON p.c = b.c AND p.m = CAST(b.m - INTERVAL 1 MONTH AS DATE) GROUP BY b.m),
                         pn AS (SELECT DISTINCT customer_id c FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30'),
                         pt AS (SELECT DISTINCT customer_id c FROM orders WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'),
                         w AS (SELECT c FROM pn JOIN pt USING (c))
                     SELECT m, d, false FROM j WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30'
                     UNION ALL SELECT NULL, (SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM w) AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30')
                                          - (SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM w) AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'), true
                     ORDER BY 1 NULLS LAST""", notes=["SAME_ENTITIES"])
    assert got[-1][0] is None


def test_who_was_present_does_not_depend_on_the_filters(check):
    """A customer with organic orders in February and a paid order in March is present in both months: under
    `channel = paid` the paid revenue of March has its customers of February's organic orders too."""
    check({"measures": ["revenue@same_entities@delta(-1, month)"], "by": ["month"], "filters": {"channel": "paid"}, **PERIOD},
          f"""WITH {PRESENT},
                  v AS (SELECT customer_id c, {M.format('order_date')} m, sum(amount) r FROM orders JOIN campaigns USING (campaign_id)
                        WHERE channel = 'paid' GROUP BY 1, 2)
             SELECT b.m, coalesce(sum(n.r), 0) - coalesce(sum(p.r), 0) FROM pair b LEFT JOIN v n ON n.c = b.c AND n.m = b.m
             LEFT JOIN v p ON p.c = b.c AND p.m = CAST(b.m - INTERVAL 1 MONTH AS DATE)
             WHERE b.m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' GROUP BY b.m ORDER BY 1""", notes=["SAME_ENTITIES"])


def test_each_side_can_be_written_out(check):
    """`revenue@same_entities(-1, month)` is this month's revenue of the customers present in both, and the same with
    `@shift(-1, month)` last month's: the two sides of what `@same_entities@delta(-1, month)` subtracts."""
    check({"measures": ["revenue@same_entities(-1, month)", "revenue@same_entities(-1, month)@shift(-1, month)"], "by": ["month"], **PERIOD},
          f"""WITH {PRESENT}, {PER_MONTH}
             SELECT b.m, sum(n.r), sum(p.r) FROM pair b JOIN v n ON n.c = b.c AND n.m = b.m
             JOIN v p ON p.c = b.c AND p.m = CAST(b.m - INTERVAL 1 MONTH AS DATE)
             WHERE b.m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' GROUP BY b.m ORDER BY 1""", notes=["SAME_ENTITIES"])


def test_a_derived_measure_goes_down_to_its_base_measures(check):
    """The change of the average order over the customers in both months: each side is revenue over orders of those
    customers, the formula is not copied (a change of the averages of everybody would differ)."""
    check({"measures": ["aov@same_entities@relative_change(-1, month)"], "by": ["month"], **PERIOD},
          f"""WITH {PRESENT}, {PER_MONTH},
                  j AS (SELECT b.m, sum(n.r) / sum(n.n) now, sum(p.r) / sum(p.n) was
                        FROM pair b JOIN v n ON n.c = b.c AND n.m = b.m JOIN v p ON p.c = b.c AND p.m = CAST(b.m - INTERVAL 1 MONTH AS DATE) GROUP BY b.m)
             SELECT m, (now - was) / nullif(was, 0) FROM j WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' ORDER BY 1""",
          notes=["SAME_ENTITIES", "SAME_ENTITIES"])


def test_a_trim_ranks_the_customers_compared(check):
    """`@no_top1` drops the customer of the most revenue in each cell among those present in both months, on each side
    (ranked among the entities the measure counts)."""
    check({"measures": ["revenue@no_top1@same_entities@delta(-1, month)"], "by": ["month"], **PERIOD},
          f"""WITH {PRESENT}, {PER_MONTH},
                  j AS (SELECT b.m, b.c, n.r now, p.r was FROM pair b JOIN v n ON n.c = b.c AND n.m = b.m
                        JOIN v p ON p.c = b.c AND p.m = CAST(b.m - INTERVAL 1 MONTH AS DATE)),
                  k AS (SELECT *, row_number() OVER (PARTITION BY m ORDER BY now DESC) rn, row_number() OVER (PARTITION BY m ORDER BY was DESC) rw FROM j)
             SELECT m, sum(CASE WHEN rn > 1 THEN now END) - sum(CASE WHEN rw > 1 THEN was END) FROM k
             WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' GROUP BY m ORDER BY 1""", notes=["SAME_ENTITIES", "NOT_RANKED"])


def test_the_entities_left_out_are_counted_in_the_note_of_a_run():
    """`run` counts, inside the statement it sends, the customers (in a month) present in both periods and those left out
    on each side."""
    import duckdb
    from conftest import DATA
    con = duckdb.connect()
    con.execute(DATA)
    answer = Engine.from_file(MODEL).run({"measures": ["revenue@same_entities@relative_change(-1, month)"], "by": ["month"], **PERIOD}, con)
    want = con.execute(f"""WITH {PRESENT.split('pair AS')[0].rstrip().rstrip(',')},
                              a AS (SELECT c, m FROM pres WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30'),
                              z AS (SELECT c, CAST(m + INTERVAL 1 MONTH AS DATE) m FROM pres WHERE CAST(m + INTERVAL 1 MONTH AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-04-30')
                          SELECT count(*) FILTER (WHERE a.c IS NOT NULL AND z.c IS NULL), count(*) FILTER (WHERE z.c IS NOT NULL AND a.c IS NULL),
                                 count(*) FILTER (WHERE a.c IS NOT NULL AND z.c IS NOT NULL)
                          FROM a FULL OUTER JOIN z ON a.c = z.c AND a.m = z.m""").fetchone()
    note = next(n for n in answer.notes if n.code == "SAME_ENTITIES_LEFT_OUT")
    assert f"{want[2]} customers in a month have rows of orders in both periods" in str(note)
    assert f"{want[0]} with rows in the period only, {want[1]} with rows only in the period 1 month back" in str(note)
    assert want[0] > 0 and want[1] > 0


@pytest.mark.parametrize("measure, why", [
    ("revenue@same_entities", "names no other period"),
    ("spend@same_entities(-1, month)", "has no entity"),
    ("revenue@D7@same_entities(-1, month)", "life window"),
    ("revenue@last(7, day)@same_entities(-1, month)", "window over dates"),
    ("revenue@same_entities(-1, month)@same_entities(-2, month)", "already like-for-like"),
    ("revenue@same_entities(-1, month)@parallel(-1, month)", "whole periods"),
])
def test_where_it_means_nothing_it_is_refused(engine, measure, why):
    with pytest.raises(Conflict, match=why):
        engine.compile({"measures": [measure], "by": ["month"], **PERIOD})


def test_two_date_keys_are_refused(engine):
    with pytest.raises(Conflict, match="several date keys"):
        engine.compile({"measures": ["revenue@same_entities@relative_change(-1, month)"], "by": ["month", "week"], **PERIOD})


def test_a_split_of_a_like_for_like_change_reads_the_customers_present_in_both_periods(con):
    """`mix_rate` of `aov@same_entities(-1, month)` by country: February's numbers are those of the customers with orders
    in March too, March's those of the customers with orders in February too (the two periods are two requests, each with
    the other period as its own)."""
    from maratus.change import compile_split, split_rows
    engine = Engine.from_file(MODEL)
    s = compile_split(engine.model, {"measures": ["aov@same_entities(-1, month)"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-31"}, "country",
                      None, None, engine.tables, engine.dialect)
    out = split_rows(s, con.execute(s.sql).fetchall())
    want = {c: (a0, a1, b0, b1) for c, a0, a1, b0, b1 in con.execute("""
        WITH f AS (SELECT DISTINCT customer_id FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'),
             m AS (SELECT DISTINCT customer_id FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
             b AS (SELECT customer_id FROM f JOIN m USING (customer_id))
        SELECT c.country, sum(o.amount) FILTER (WHERE o.order_date < DATE '2026-03-01'), sum(o.amount) FILTER (WHERE o.order_date >= DATE '2026-03-01'),
               count(*) FILTER (WHERE o.order_date < DATE '2026-03-01'), count(*) FILTER (WHERE o.order_date >= DATE '2026-03-01')
        FROM orders o JOIN b USING (customer_id) JOIN customers c USING (customer_id)
        WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31' AND (o.order_date <= DATE '2026-02-28' OR o.order_date >= DATE '2026-03-01')
        GROUP BY 1""").fetchall()}
    assert out.keys and set(out.keys) == set(want)
    for key, side in zip(out.keys, out.sides):
        a0, a1, b0, b1 = want[key]
        assert (float(side.a[0]), float(side.a[1]), float(side.b[0]), float(side.b[1])) == pytest.approx((a0, a1, b0, b1))


def test_a_split_names_the_period_it_compares_with(engine):
    from maratus.change import compile_split
    with pytest.raises(Conflict, match="another period"):
        compile_split(engine.model, {"measures": ["aov@same_entities(-2, month)"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-31"}, "country",
                      None, None, engine.tables, engine.dialect)


def _shop_raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def _present_engine(con, present: str = "subscriptions") -> Engine:
    raw = _shop_raw()
    raw["entity"]["present"] = present
    return Engine(build(raw), con=con)


def _same_rows(engine: Engine, con, query: dict, reference: str) -> None:
    """The engine's rows on DuckDB == the rows of the hand-written reference query."""
    got = con.execute(engine.compile(query).sql).fetchall()
    want = con.execute(reference).fetchall()
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        assert len(g) == len(w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def test_one_set_of_entities_present_in_every_period_of_the_answer(check):
    """`@same_entities(all)` keeps, in every month, only the customers with orders in every month of the answer
    (February, March and April): the levels make one series and their changes chain, while the plain shifted change
    does not use one set of customers."""
    check({"measures": ["revenue@same_entities(all)", "revenue@same_entities(all)@relative_change(-1, month)"], "by": ["month"],
           "totals": True, **PERIOD},
          f"""WITH cells(m) AS (VALUES (DATE '2026-02-01'), (DATE '2026-03-01'), (DATE '2026-04-01')),
                     pres AS (SELECT DISTINCT customer_id c, {M.format('order_date')} m FROM orders),
                     keep AS (SELECT c FROM pres JOIN cells USING (m) GROUP BY c HAVING count(*) = 3),
                     v AS (SELECT customer_id c, {M.format('order_date')} m, sum(amount) r FROM orders GROUP BY 1, 2),
                     per_m AS (SELECT cells.m, (SELECT sum(v.r) FROM v WHERE v.c IN (SELECT c FROM keep) AND v.m = cells.m) r FROM cells),
                     prev AS (SELECT cells.m, (SELECT sum(v.r) FROM v WHERE v.c IN (SELECT c FROM keep)
                                               AND v.m = CAST(cells.m - INTERVAL 1 MONTH AS DATE)) r FROM cells),
                     body AS (SELECT p.m, p.r, (p.r - q.r) / nullif(q.r, 0), false FROM per_m p JOIN prev q USING (m))
                 SELECT * FROM body
                 UNION ALL
                 SELECT NULL,
                        (SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM keep)
                           AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30'),
                        ((SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM keep)
                            AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30')
                         - (SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM keep)
                              AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'))
                        / nullif((SELECT sum(amount) FROM orders WHERE customer_id IN (SELECT c FROM keep)
                                    AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'), 0),
                        true
                 ORDER BY 1 NULLS LAST""", notes=["SAME_ENTITIES"])


def test_all_counts_the_entities_left_out_in_the_note_of_a_run():
    """`run` counts the customers present in every month of the answer and those with rows in some months only, in
    SAME_ENTITIES_LEFT_OUT."""
    con = duckdb.connect()
    con.execute(DATA)
    engine = Engine.from_file(MODEL, con=con)
    answer = engine.run({"measures": ["revenue@same_entities(all)"], "by": ["month"], **PERIOD}, con=con)
    total, keep = con.execute(f"""WITH pres AS (SELECT DISTINCT customer_id c, {M.format('order_date')} m FROM orders
                                         WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30')
                                  SELECT count(DISTINCT c), count(DISTINCT CASE WHEN n = 3 THEN c END)
                                  FROM (SELECT c, count(*) n FROM pres GROUP BY c) t""").fetchone()
    note = next(n for n in answer.notes if n.code == "SAME_ENTITIES_LEFT_OUT")
    assert f"{keep} customers have rows of orders in all 3 months of the answer and are counted" in str(note)
    assert f"left out of every row: {total - keep} with rows in some periods only" in str(note)
    assert keep > 0 and total > keep


def test_presence_read_from_a_state_fact_in_both_periods(con):
    """With `entity.present: subscriptions`, a customer is present in a month when a subscription is in force on a day
    of the month: the change counts the customers with a subscription in both months, whatever their orders."""
    engine = _present_engine(con)
    q = {"measures": ["revenue@same_entities@relative_change(-1, month)"], "by": ["month"], **PERIOD}
    _same_rows(engine, con, q, f"""WITH months(s, e) AS (VALUES (DATE '2026-01-01', DATE '2026-01-31'), (DATE '2026-02-01', DATE '2026-02-28'),
                                                         (DATE '2026-03-01', DATE '2026-03-31'), (DATE '2026-04-01', DATE '2026-04-30')),
             pres AS (SELECT DISTINCT s.customer_id c, m.s m FROM subscriptions s JOIN months m
                      ON s.started_on <= m.e AND (s.ended_on IS NULL OR s.ended_on > m.s) AND (s.ended_on IS NULL OR s.ended_on > s.started_on)),
             pair AS (SELECT a.c, a.m FROM pres a JOIN pres b ON b.c = a.c AND b.m = CAST(a.m - INTERVAL 1 MONTH AS DATE)),
             cur AS (SELECT b.m, sum(o.amount) r FROM pair b JOIN orders o ON o.customer_id = b.c AND {M.format('order_date')} = b.m GROUP BY b.m),
             prev AS (SELECT b.m, sum(o.amount) r FROM pair b JOIN orders o ON o.customer_id = b.c
                      AND {M.format('order_date')} = CAST(b.m - INTERVAL 1 MONTH AS DATE) GROUP BY b.m)
        SELECT cur.m, (cur.r - prev.r) / nullif(prev.r, 0) FROM cur LEFT JOIN prev USING (m)
        WHERE cur.m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' ORDER BY 1""")


def test_presence_read_from_a_state_fact_in_every_period(con):
    """The same state fact with `@same_entities(all)`: one set of customers with a subscription in force on a day of
    every month of the answer, for every row."""
    engine = _present_engine(con)
    q = {"measures": ["revenue@same_entities(all)", "revenue@same_entities(all)@relative_change(-1, month)"], "by": ["month"], **PERIOD}
    _same_rows(engine, con, q, f"""WITH months(s, e) AS (VALUES (DATE '2026-02-01', DATE '2026-02-28'), (DATE '2026-03-01', DATE '2026-03-31'),
                                                         (DATE '2026-04-01', DATE '2026-04-30')),
             pres AS (SELECT DISTINCT s.customer_id c, m.s m FROM subscriptions s JOIN months m
                      ON s.started_on <= m.e AND (s.ended_on IS NULL OR s.ended_on > m.s) AND (s.ended_on IS NULL OR s.ended_on > s.started_on)),
             keep AS (SELECT c FROM pres GROUP BY c HAVING count(*) = 3),
             cur AS (SELECT m.s m, sum(o.amount) r FROM (SELECT DISTINCT m.s FROM months m) m
                     JOIN orders o ON o.customer_id IN (SELECT c FROM keep) AND {M.format('order_date')} = m.s GROUP BY m.s),
             prev AS (SELECT m.s m, sum(o.amount) r FROM (SELECT DISTINCT m.s FROM months m) m
                      JOIN orders o ON o.customer_id IN (SELECT c FROM keep) AND {M.format('order_date')} = CAST(m.s - INTERVAL 1 MONTH AS DATE) GROUP BY m.s)
        SELECT cur.m, cur.r, (cur.r - prev.r) / nullif(prev.r, 0) FROM cur LEFT JOIN prev USING (m)
        WHERE cur.m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' ORDER BY 1""")


@pytest.mark.parametrize("measure", ["revenue@same_entities(all)", "revenue@same_entities(-1, month)"])
def test_a_state_counts_on_the_days_of_the_period_only(con, measure):
    """A period of 5 to 25 March: a subscription that ended on 3 March, or began on the 28th, is not in force in it,
    though it is in the month the row stands for. (In the pair form both months are cut as the shift reads them.)"""
    engine = _present_engine(con)
    pair = "(-1, month)" in measure
    before = """AND c IN (SELECT customer_id FROM subscriptions WHERE started_on <= DATE '2026-02-25'
                          AND (ended_on IS NULL OR (ended_on > DATE '2026-02-05' AND ended_on > started_on)))""" if pair else ""
    _same_rows(engine, con, {"measures": [measure], "by": ["month"], "period": ["2026-03-05", "2026-03-25"], "as_of": "2026-05-31"},
               f"""WITH pres AS (SELECT DISTINCT customer_id c FROM subscriptions WHERE started_on <= DATE '2026-03-25'
                                 AND (ended_on IS NULL OR (ended_on > DATE '2026-03-05' AND ended_on > started_on)))
                   SELECT DATE '2026-03-01', sum(amount) FROM orders
                   WHERE order_date BETWEEN DATE '2026-03-05' AND DATE '2026-03-25' AND customer_id IN (SELECT c FROM pres WHERE true {before})""")


def test_the_entities_left_out_with_a_state_fact_are_counted_in_the_note_of_a_run():
    con = duckdb.connect()
    con.execute(DATA)
    engine = _present_engine(con)
    answer = engine.run({"measures": ["revenue@same_entities(all)"], "by": ["month"], **PERIOD}, con=con)
    total, keep = con.execute("""WITH months(s, e) AS (VALUES (DATE '2026-02-01', DATE '2026-02-28'), (DATE '2026-03-01', DATE '2026-03-31'),
                                                            (DATE '2026-04-01', DATE '2026-04-30')),
                                      pres AS (SELECT DISTINCT s.customer_id c, m.s m FROM subscriptions s JOIN months m
                                               ON s.started_on <= m.e AND (s.ended_on IS NULL OR s.ended_on > m.s)
                                               AND (s.ended_on IS NULL OR s.ended_on > s.started_on))
                                 SELECT count(DISTINCT c), count(DISTINCT CASE WHEN n = 3 THEN c END)
                                 FROM (SELECT c, count(*) n FROM pres GROUP BY c) t""").fetchone()
    note = next(n for n in answer.notes if n.code == "SAME_ENTITIES_LEFT_OUT")
    assert f"{keep} customers have a row of subscriptions in force on a day of all 3 months of the answer and are counted" in str(note)
    assert f"left out of every row: {total - keep} with rows in some periods only" in str(note)


@pytest.mark.parametrize(("present", "says"), [
    ("nope", "is not a fact of the model"),
    ("orders", "is not a state fact"),
    ("spend", "is not a state fact"),
])
def test_present_is_checked_when_the_model_is_loaded(present, says):
    raw = _shop_raw()
    raw["entity"]["present"] = present
    with pytest.raises(ModelError, match=says):
        build(raw)


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_it_compiles_for_every_database(dialect):
    """The rows of a comparison, the statement `run` sends with the count of the entities left out, and a split."""
    from conftest import shop_engine

    from maratus.change import compile_split
    engine = shop_engine(dialect)
    c = engine.compile({"measures": ["revenue@same_entities@relative_change(-1, month)", "aov@same_entities(-1, month)"], "by": ["month", "country"],
                        "totals": True, **PERIOD})
    assert "INTERSECT" in c.sql and c.probe is not None and "FULL" in c.probe.sql
    split = compile_split(engine.model, {"measures": ["aov@same_entities(-1, month)"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-05-31"},
                          "country", None, None, engine.tables, engine.dialect)
    assert "INTERSECT" in split.sql


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_the_all_form_and_presence_from_a_state_compile_for_every_database(dialect):
    """`@same_entities(all)` and a state fact's presence compile for all seven databases, with the probe and without."""
    from maratus.dialect import dialect as get_dialect
    raw = _shop_raw()
    raw["entity"]["present"] = "subscriptions"
    engine = Engine(build(raw), dialect=dialect)
    c = engine.compile({"measures": ["revenue@same_entities(all)", "revenue@same_entities@relative_change(-1, month)"], "by": ["month"],
                        **PERIOD})
    assert engine.compile({"measures": ["revenue@same_entities(all)"], "by": ["month"], **PERIOD}).probe is not None
    assert c.sql and c.probe is not None and get_dialect(dialect).name == dialect


SCHOOLS = {"name": "schools", "entity": {"table": "s", "key": "k"},
           "facts": {"attendance": {"table": "att", "date": "d", "entity": "k"}, "snapshot": {"table": "snap", "date": "d", "entity": "k"},
                     "budget": {"table": "budget", "date": "d"}},
           "measures": {"register": {"fact": "attendance", "agg": "sum", "expr": "n"}, "students": {"fact": "snapshot", "agg": "sum", "expr": "n"},
                        "spent": {"fact": "budget", "agg": "sum", "expr": "n"}, "largest_day": {"agg": "max", "of": "students", "per": "day"}}}


def test_a_measure_of_another_fact_is_not_like_for_like():
    """School a reports in February and March, school b in February only: like for like February's register is a's 100. The students of
    February beside it are those of both schools, 110 + 60 = 170, where a's 110 is the number to compare with: the values stay as written and
    the note names the column (schools, 23 Dec 2026: 1,079,253 beside 947,370)."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE s AS SELECT * FROM (VALUES ('a'), ('b')) t(k);
        CREATE TABLE att AS SELECT * FROM (VALUES ('a', DATE '2026-02-02', 100), ('a', DATE '2026-03-02', 101), ('b', DATE '2026-02-02', 50)) t(k, d, n);
        CREATE TABLE snap AS SELECT * FROM (VALUES ('a', DATE '2026-02-02', 110), ('b', DATE '2026-02-02', 60)) t(k, d, n);
        CREATE TABLE budget AS SELECT DATE '2026-02-02' AS d, 7 AS n""")
    engine = Engine(build(SCHOOLS), con=con)
    march = {"period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"}
    alike = "register@shift(-1, month)@same_entities(-1, month)"

    def asked(*measures):
        r = engine.run({"measures": list(measures), **march})
        return r.rows, [str(n) for n in r.notes if n.code == "SAME_ENTITIES_PARTLY"]
    rows, said = asked(alike, "students@shift(-1, month)")
    assert rows == ((100, 170),) and len(said) == 1 and "students@shift(-1, month): counts all its entities" in said[0] and alike in said[0]
    assert asked(alike, "register", "register@shift(-1, month)") == (((100, 101, 150),), [])     # one fact: the level beside its like-for-like
    assert asked(alike, "spent@shift(-1, month)") == (((100, 7),), [])                           # no entity: nothing it could be cut to
    assert asked("register", "students@shift(-1, month)")[1] == []
    # a nested measure has no fact of its own: counted through the one under it, and alone it has nothing to be compared with
    assert asked(alike, "largest_day@shift(-1, month)")[0] == ((100, 170),) and "largest_day" in asked(alike, "largest_day@shift(-1, month)")[1][0]
    assert asked("largest_day@shift(-1, month)") == (((170,),), [])
