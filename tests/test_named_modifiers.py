"""Modifiers that name what they compare with (`@share(X)`, `@delta(n, unit)`, `@relative_change(n, unit)`): the same numbers in
every order of the other modifiers, and the refusals and texts (test_renamed_modifiers.py: without the brackets)."""
from __future__ import annotations

import itertools

import jsonschema
import pytest
from conftest import MODEL

from maratus import Engine, QueryError


def _ordered(parts: list[str]) -> list[str]:
    return ["@".join(["revenue", *p]) for p in itertools.permutations(parts)]


def test_every_order_of_share_with_filters_and_a_shift_gives_the_same_numbers(check):
    """`revenue@paid@shift(-1, month)@share(paid)` (and every other order of the three) is paid revenue of last month over
    all revenue of last month."""
    parts = ["paid", "shift(-1, month)", "share(paid)"]
    measures = _ordered(parts)
    ratio = "coalesce(p.paid, 0) / nullif(coalesce(p.total, 0), 0)"
    check({"measures": measures, "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"},
          f"""WITH m AS (SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m,
                              sum(o.amount) AS total,
                              sum(o.amount) FILTER (WHERE c.channel = 'paid') AS paid
                       FROM orders o JOIN campaigns c USING (campaign_id) GROUP BY 1)
              SELECT m.m, {", ".join([ratio] * len(measures))}
              FROM m LEFT JOIN m p ON p.m = m.m - INTERVAL 1 MONTH
              WHERE m.m BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' ORDER BY 1""")


def test_every_order_of_change_and_delta_with_filters_gives_the_same_numbers(check):
    """`revenue@paid@completed@relative_change(-1, month)` (and every order) is the month-over-month change of revenue without
    refunds; `delta(-1, month)` is the difference."""
    chg, dlt = "(nv - pv) / nullif(pv, 0)", "nv - pv"
    parts = ["paid", "completed", "relative_change(-1, month)"]
    changes = _ordered(parts)
    deltas = _ordered(["paid", "completed", "delta(-1, month)"])
    measures = changes + deltas
    check({"measures": measures, "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"},
          f"""WITH m AS (SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m,
                              sum(o.amount) FILTER (WHERE c.channel = 'paid' AND o.status <> 'refunded') AS v
                       FROM orders o JOIN campaigns c USING (campaign_id) GROUP BY 1),
                   x AS (SELECT m.m, m.v AS nv, coalesce(p.v, 0) AS pv
                         FROM m LEFT JOIN m p ON p.m = m.m - INTERVAL 1 MONTH)
              SELECT m, {", ".join([chg] * len(changes) + [dlt] * len(deltas))}
              FROM x WHERE m BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' ORDER BY 1""")


def test_share_of_a_life_window(check):
    """`revenue@D7@share(paid)` is paid revenue of the first 7 days over their whole revenue, and every order of D7,
    `paid` and `share(paid)` with it (paid named once or twice)."""
    measures = _ordered(["D7", "paid", "share(paid)"]) + ["revenue@D7@share(paid)", "new_customers@D7"]
    ratio = "coalesce(r.paid, 0) / nullif(coalesce(r.total, 0), 0)"
    check({"measures": measures, "by": ["cohort_month"], "as_of": "2026-03-20"},
          f"""WITH c AS (SELECT * FROM customers WHERE first_order_date <= DATE '2026-03-20' - 6),
                   r AS (SELECT CAST(date_trunc('month', c.first_order_date) AS DATE) AS m,
                                sum(o.amount) AS total,
                                sum(o.amount) FILTER (WHERE ca.channel = 'paid') AS paid
                         FROM orders o JOIN c ON c.customer_id = o.customer_id JOIN campaigns ca USING (campaign_id)
                         WHERE date_diff('day', c.first_order_date, o.order_date) < 7 GROUP BY 1),
                   n AS (SELECT CAST(date_trunc('month', first_order_date) AS DATE) AS m, count(*) AS v FROM c GROUP BY 1)
              SELECT n.m, {", ".join([ratio] * (len(measures) - 1))}, n.v
              FROM n LEFT JOIN r ON r.m = n.m ORDER BY 1""", notes=["PARTLY_LIVED"])


def test_named_change_by_the_previous_period_and_a_share_with_arguments(check):
    """`relative_change(-1, period)` compares with the same number of days before `period`; `share(last(7, day))` and
    `share(paid)` read a modifier whose own argument has parentheses."""
    check({"measures": ["revenue@relative_change(-1, period)", "revenue@paid@relative_change(-1, period)"],
           "period": ["2026-03-15", "2026-03-20"], "as_of": "2026-04-30"},
          """WITH n AS (SELECT sum(amount) AS r, sum(amount) FILTER (WHERE channel = 'paid') AS p
                            FROM orders JOIN campaigns USING (campaign_id)
                            WHERE order_date BETWEEN DATE '2026-03-15' AND DATE '2026-03-20'),
                  p AS (SELECT sum(amount) AS r, sum(amount) FILTER (WHERE channel = 'paid') AS p
                            FROM orders JOIN campaigns USING (campaign_id)
                            WHERE order_date BETWEEN DATE '2026-03-09' AND DATE '2026-03-14')
             SELECT (n.r - p.r) / nullif(p.r, 0), (n.p - p.p) / nullif(p.p, 0) FROM n, p""")
    check({"measures": ["revenue@paid@share(last(7, day))", "revenue@last(7, day)@share(paid)"],
           "by": ["day"], "period": ["2026-03-15", "2026-03-20"], "as_of": "2026-04-30"},
          """WITH d AS (SELECT CAST(range AS DATE) AS d FROM range(DATE '2026-03-15', DATE '2026-03-21', INTERVAL 1 DAY))
             SELECT d.d,
                    (SELECT coalesce(sum(o.amount), 0) FROM orders o JOIN campaigns c USING (campaign_id)
                      WHERE c.channel = 'paid' AND o.order_date BETWEEN d.d - 6 AND d.d)
                    / nullif((SELECT coalesce(sum(o.amount), 0) FROM orders o JOIN campaigns c USING (campaign_id)
                               WHERE c.channel = 'paid' AND o.order_date = d.d), 0),
                    (SELECT coalesce(sum(o.amount), 0) FROM orders o JOIN campaigns c USING (campaign_id)
                      WHERE c.channel = 'paid' AND o.order_date BETWEEN d.d - 6 AND d.d)
                    / nullif((SELECT coalesce(sum(o.amount), 0) FROM orders o
                               WHERE o.order_date BETWEEN d.d - 6 AND d.d), 0)
             FROM d ORDER BY 1""")


def test_named_forms_that_do_not_make_sense_are_refused(engine):
    for ref in ["revenue@share()", "revenue@share(paid, D7)", "revenue@share(nope)", "revenue@share(share(paid))",
                "revenue@share(paid)@relative_change(-1, month)", "revenue@share(paid)@delta(-1, month)", "revenue@relative_change(-1, month)@delta(-1, month)",
                "revenue@relative_change(-1, fortnight)", "revenue@relative_change(0, month)"]:
        with pytest.raises(QueryError, match="share|delta|relative_change|unknown|expected"):
            engine.compile({"measures": [ref], "by": ["month"], "as_of": "2026-03-20"})
    with pytest.raises(QueryError, match="big@share\\(paid\\): big is a flag, true or false"):
        engine.compile({"measures": ["big@share(paid)"], "formulas": {"big": "revenue > 1000"}, "by": ["month"], "as_of": "2026-03-20"})
    with pytest.raises(QueryError, match="needs the request's `period`"):
        engine.compile({"measures": ["revenue@relative_change(-1, period)"], "by": ["month"], "as_of": "2026-03-20"})


def test_explain_describe_and_the_schema_name_the_named_forms(engine):
    text = engine.explain("revenue@D7@share(paid)")
    assert "revenue@paid@D7" in text and "revenue@D7" in text and "NULLIF" in text
    assert "revenue@shift(-1, month)" in engine.explain("revenue@relative_change(-1, month)")
    described = engine.describe()
    for word in ["share(X)", "delta(n, unit)", "relative_change(n, unit)"]:
        assert word in described
    schema = engine.request_schema()
    valid = jsonschema.Draft202012Validator(schema)
    for ref in ["revenue@D7@share(paid)", "revenue@share(shift(-1, month))", "revenue@paid@relative_change(-1, month)",
                "revenue@relative_change(-1, period)", "revenue@same_entities@relative_change(-1, month)"]:
        assert valid.is_valid({"measures": [ref], "by": ["month"], "as_of": "2026-03-20"}), (ref, schema["properties"]["measures"]["items"]["pattern"])


def test_a_relative_change_is_a_fraction_where_the_column_change_is_a_difference(con):
    """One growth, two numbers: the column `change` of engine.change_by is this month less last month in money, `@relative_change` that over last month.
    Under the one word `change` (before 23 Dec 2026) the same growth was read as 0.26 here and as 69,835 there."""
    march = {"period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30"}
    now, before = con.execute("""SELECT sum(amount) FILTER (WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                                        sum(amount) FILTER (WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28') FROM orders""").fetchone()
    engine = Engine.from_file(MODEL)
    (row,) = engine.run({"measures": ["revenue@delta(-1, month)", "revenue@relative_change(-1, month)"], **march}, con=con).rows
    assert tuple(row) == (pytest.approx(now - before), pytest.approx((now - before) / before)) and now - before > 1000 and 0 < row[1] < 1
    table = engine.change_by({"measures": ["revenue"], **march}, "country", (-1, "month"), con=con)
    whole = next(r for r in table.rows if r[table.columns.index("is_total")])
    assert whole[table.columns.index("change")] == pytest.approx(now - before)
