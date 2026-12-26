"""Several anchors per entity: a request's `anchor` moves the start of every life (cohorts, `cohort`, life windows,
steps of life, stages, trims, dimensions from measures) to another column of the entity table. Every engine test
compares with SQL written by hand against the raw tables, on data where sign-up and first-order cohorts differ."""
from __future__ import annotations

import jsonschema
import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, QueryError, build

M = "CAST(date_trunc('month', {}) AS DATE)"
AS_OF = "2026-03-20"


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def test_the_two_anchors_give_different_cohorts(con):
    """The data must tell one anchor from the other: most customers sign up in another month than they first order,
    some after it (an order as a guest)."""
    moved, later = con.execute(f"SELECT count(*) FILTER (WHERE {M.format('signup_date')} <> {M.format('first_order_date')}), "
                               "count(*) FILTER (WHERE signup_date > first_order_date) FROM customers").fetchone()
    assert moved > 100 and later > 10


def test_life_windows_and_the_cohort_window_follow_the_anchor(check, engine):
    """The first week after sign-up: the sign-up cohorts of December to February old enough, those who placed a first
    order in that week, and their revenue in it. The default anchor gives other numbers."""
    req = {"measures": ["signed_up@D7", "new_customers@D7", "conversion@D7", "revenue@D7"], "by": ["cohort_month"],
           "anchor": "signup", "as_of": AS_OF, "cohort": ["2025-12-01", "2026-02-28"]}
    got = check(req, f"""WITH c AS (SELECT * FROM customers WHERE signup_date BETWEEN DATE '2025-12-01' AND DATE '2026-02-28'
                                                                AND signup_date <= DATE '{AS_OF}' - 6),
                              r AS (SELECT o.customer_id, sum(o.amount) v FROM orders o JOIN c USING (customer_id)
                                    WHERE o.order_date BETWEEN c.signup_date AND c.signup_date + 6 GROUP BY 1)
                         SELECT {M.format('signup_date')}, count(*), count(*) FILTER (WHERE first_order_date BETWEEN signup_date AND signup_date + 6),
                                count(*) FILTER (WHERE first_order_date BETWEEN signup_date AND signup_date + 6) / count(*), coalesce(sum(r.v), 0)
                         FROM c LEFT JOIN r USING (customer_id) GROUP BY 1 ORDER BY 1""")
    assert len(got) == 3
    default = engine.compile({k: v for k, v in req.items() if k != "anchor"}).sql
    assert default != engine.compile(req).sql
    assert engine.compile({**req, "anchor": "first_order"}).sql == default     # the default, named


def test_the_triangle_follows_the_anchor(check):
    """Steps of life counted from the sign-up; a cell is shown once its whole sign-up cohort has lived through it; orders
    before the sign-up belong to no cohort."""
    as_of = "2026-04-30"
    check({"measures": ["revenue", "buyers"], "by": ["cohort_month", "life_month"], "anchor": "signup", "as_of": as_of, "fill": False},
          f"""WITH r AS (SELECT o.customer_id, o.amount, {M.format('c.signup_date')} m,
                                CAST(floor(date_diff('day', c.signup_date, o.order_date) / 30) AS INTEGER) s
                         FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date >= c.signup_date)
              SELECT m, s, sum(amount), count(DISTINCT customer_id) FROM r
              WHERE least(last_day(m), DATE '{as_of}') + 30 * s + 29 <= DATE '{as_of}' GROUP BY 1, 2 ORDER BY 1, 2""")


def test_stages_follow_the_anchor(check):
    """New: an order in the month of the sign-up; an order before the sign-up has no stage; the sign-up cohort's own size
    is all new."""
    check({"measures": ["revenue", "signed_up"], "by": ["stage_month"], "anchor": "signup"},
          """SELECT s, sum(v), sum(n) FROM (
                 SELECT CASE WHEN o.order_date < c.signup_date THEN NULL
                             WHEN date_trunc('month', o.order_date) = date_trunc('month', c.signup_date) THEN 'new' ELSE 'returning' END s,
                        o.amount v, 0 n
                 FROM orders o JOIN customers c USING (customer_id)
                 UNION ALL SELECT 'new', 0, 1 FROM customers) t
             GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_trim_ranks_the_entities_of_each_sign_up_cohort(check):
    """no_whales inside the first 30 days after sign-up: customers above the 99th percentile of their sign-up cohort's
    revenue in those days are left out of the revenue and of the cohort size."""
    check({"measures": ["revenue@D30@no_whales", "signed_up@D30@no_whales"], "by": ["cohort_month"], "anchor": "signup", "as_of": AS_OF},
          f"""WITH c AS (SELECT * FROM customers WHERE signup_date <= DATE '{AS_OF}' - 29),
                   sc AS (SELECT c.customer_id, {M.format('c.signup_date')} m, sum(o.amount) s FROM orders o JOIN c USING (customer_id)
                          WHERE o.order_date BETWEEN c.signup_date AND c.signup_date + 29 GROUP BY 1, 2),
                   th AS (SELECT m, quantile_cont(s, 0.99) q FROM sc GROUP BY 1),
                   x AS (SELECT customer_id FROM sc JOIN th USING (m) WHERE s > q)
              SELECT {M.format('c.signup_date')}, coalesce(sum(sc.s) FILTER (WHERE x.customer_id IS NULL), 0), count(*) FILTER (WHERE x.customer_id IS NULL)
              FROM c LEFT JOIN sc USING (customer_id) LEFT JOIN x USING (customer_id) GROUP BY 1 ORDER BY 1""", notes=2)


def test_a_dimension_from_a_measure_follows_the_anchor(check):
    """orders_d7 is the orders of a customer's first 7 days after the sign-up; none for a customer who signed up less
    than 7 days before as_of."""
    check({"measures": ["signed_up"], "by": ["orders_d7"], "anchor": "signup", "as_of": AS_OF},
          f"""SELECT CASE WHEN c.signup_date <= DATE '{AS_OF}' - 6 THEN
                         (SELECT count(*) FROM orders o WHERE o.customer_id = c.customer_id
                                 AND o.order_date BETWEEN c.signup_date AND c.signup_date + 6) END v, count(*)
              FROM customers c WHERE c.signup_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=1)     # a sign-up after as_of is not known yet


def test_a_wrong_anchor_is_refused(engine):
    with pytest.raises(QueryError, match="anchor: expected one of first_order, signup, got 'sign_up'; did you mean signup"):
        engine.compile({"measures": ["revenue"], "anchor": "sign_up"})
    with pytest.raises(QueryError, match="anchor: expected one of"):
        engine.compile({"measures": ["revenue"], "anchor": ["signup"]})
    raw = _raw()
    del raw["entity"]["anchors"]
    raw["entity"]["anchor"] = "first_order_date"
    raw["saved"] = raw["controls"] = {}
    with pytest.raises(QueryError, match="anchor: the model has one anchor, first_order_date; other ones are named in entity.anchors"):
        Engine(build(raw)).compile({"measures": ["revenue"], "anchor": "signup"})
    plain = build({"tables": {"t": {}}, "facts": {"t": {"date": "d"}}, "measures": {"n": {"fact": "t", "agg": "count"}}})
    with pytest.raises(QueryError, match="anchor: the model has no entity"):
        Engine(plain).compile({"measures": ["n"], "anchor": "signup"})


@pytest.mark.parametrize("anchors, error", [
    ({"signup": "signup_date", "joined": "signup_date"}, "entity: anchors signup and joined are the same column signup_date; keep one name"),
    ({"sign up": "signup_date"}, "entity: anchors: expected a plain name"),
    (["signup_date"], "entity: anchors: expected a mapping"),
])
def test_a_wrong_list_of_anchors_is_refused_at_load(anchors, error):
    raw = _raw()
    raw["entity"]["anchors"] = anchors
    raw["entity"]["anchor"] = "first_order_date"
    with pytest.raises(ModelError, match=error):
        build(raw)


def test_the_default_anchor_is_a_column_or_a_name(engine):
    ent = engine.model.entity
    assert (ent.anchor, ent.anchor_name, ent.anchors) == ("first_order_date", "first_order", {"first_order": "first_order_date", "signup": "signup_date"})
    raw = _raw()
    raw["entity"]["anchor"] = "signup_date"            # a column: the same as naming signup
    assert build(raw).entity.anchor_name == "signup"


def test_the_catalog_the_schema_and_the_description_know_the_anchors(engine):
    assert engine.catalog()["anchors"] == [{"name": "first_order", "column": "first_order_date", "default": True},
                                           {"name": "signup", "column": "signup_date", "default": False}]
    schema = engine.request_schema()
    assert schema["properties"]["anchor"]["enum"] == ["first_order", "signup"]
    v = jsonschema.Draft202012Validator(schema)
    assert v.is_valid({"measures": ["arpu@D7"], "by": ["cohort_month"], "anchor": "signup"})
    assert not v.is_valid({"measures": ["arpu@D7"], "anchor": "trial"})
    text = engine.describe()
    assert "## Anchors" in text and "- `signup`: the column signup_date." in text and "- `first_order`: the column first_order_date (the default)." in text
    assert "- `anchor`: the day each entity's life starts" in text
    raw = _raw()
    del raw["entity"]["anchors"]
    raw["entity"]["anchor"] = "first_order_date"
    raw["saved"] = raw["controls"] = {}
    one = Engine(build(raw))
    assert "anchors" not in one.catalog() and "anchor" not in one.request_schema()["properties"] and "## Anchors" not in one.describe()


def test_the_answer_says_which_anchor_it_counted_from(con):
    engine = Engine.from_file(MODEL, con=con)
    req = {"measures": ["signed_up"], "by": ["cohort_month"], "as_of": AS_OF}
    assert engine.run({**req, "anchor": "signup"}).to_dict()["dates"]["anchor"] == "signup"
    assert "anchor" not in engine.run(req).to_dict()["dates"]


def test_check_reads_every_anchor_column(con):
    raw = _raw()
    raw["entity"]["anchors"]["trial"] = "trial_started_on"
    report = Engine(build(raw), con=con).check()
    assert "table customers: column trial_started_on, read by entity.anchors.trial, is not there" in str(report), str(report)


# --- an anchor per measure: @anchor(name), as DAX's USERELATIONSHIP inside one measure

def test_two_anchors_in_one_answer(check, engine):
    """revenue@D7 counts the first week after the first order, revenue@D7@anchor(signup) the first week after the sign-up,
    side by side by cohort month: each measure's cohort month is that of its own anchor (DAX: the calendar filters the
    sign-up date through USERELATIONSHIP for that measure only). Cohorts old enough by as_of for each."""
    old = f"DATE '{AS_OF}' - 6"
    got = check({"measures": ["revenue@D7", "revenue@D7@anchor(signup)", "signed_up@anchor(signup)"], "by": ["cohort_month"], "as_of": AS_OF},
                f"""WITH f AS (SELECT {M.format('c.first_order_date')} m, sum(o.amount) v FROM orders o JOIN customers c USING (customer_id)
                               WHERE c.first_order_date <= {old} AND o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6 GROUP BY 1),
                         s AS (SELECT {M.format('c.signup_date')} m, coalesce(sum(o.amount), 0) v, count(DISTINCT c.customer_id) n FROM customers c
                               LEFT JOIN orders o ON o.customer_id = c.customer_id AND o.order_date BETWEEN c.signup_date AND c.signup_date + 6
                               WHERE c.signup_date <= {old} GROUP BY 1),
                         n AS (SELECT {M.format('signup_date')} m, count(*) n FROM customers WHERE signup_date <= DATE '{AS_OF}' GROUP BY 1)
                    SELECT m, CASE WHEN m <= {old} THEN coalesce(f.v, 0) END, CASE WHEN m <= {old} THEN coalesce(s.v, 0) END, n.n
                    FROM n FULL JOIN f USING (m) FULL JOIN s USING (m) ORDER BY 1""", notes=2)       # too young for a week: empty (AFTER_AS_OF); a part lived (PARTLY_LIVED)
    assert any(r[1] != pytest.approx(r[2]) for r in got) and got[0][1] == 0      # a sign-up month before any first order
    same = engine.compile({"measures": ["revenue@D7@anchor(first_order)"], "by": ["cohort_month"], "as_of": AS_OF}).sql
    assert same.replace("@anchor(first_order)", "") == engine.compile({"measures": ["revenue@D7"], "by": ["cohort_month"], "as_of": AS_OF}).sql   # the anchor in use: nothing changes


def test_a_window_over_dates_under_another_anchor_ends_on_every_row_of_the_answer(check):
    """refunded money of the last 7 days, counted from another anchor, by country and day next to the orders: a day with
    orders and no refund of its own has the window's money too, not 0 (found by the differential test, 21 Dec 2026: the
    windows ended on the days of the measure's own rows only); so has a day without orders whose window holds a refund: a row of its own."""
    got = check({"measures": ["orders", "revenue@refunded@anchor(signup)@last(7, day)"], "by": ["country", "day"], "as_of": AS_OF, "fill": False},
                f"""WITH o AS (SELECT c.country, o.order_date AS d, o.amount, o.status FROM orders o LEFT JOIN customers c USING (customer_id)
                               WHERE o.order_date <= DATE '{AS_OF}'),
                         k AS (SELECT country, d, sum(n) n FROM (SELECT country, d, 1 n FROM o UNION ALL
                                   SELECT country, d + CAST(i AS INTEGER), 0 FROM o, range(7) t(i) WHERE status = 'refunded' AND d + CAST(i AS INTEGER) <= DATE '{AS_OF}') GROUP BY ALL)
                    SELECT k.country, k.d, k.n, coalesce((SELECT sum(w.amount) FROM o w WHERE w.country IS NOT DISTINCT FROM k.country
                                                          AND w.status = 'refunded' AND w.d BETWEEN k.d - 6 AND k.d), 0) FROM k ORDER BY 1, 2""")
    days = {r[1] for r in check({"measures": ["revenue@refunded"], "by": ["country", "day"], "as_of": AS_OF, "fill": False},
                                f"""SELECT c.country, o.order_date, sum(o.amount) FROM orders o LEFT JOIN customers c USING (customer_id)
                                    WHERE o.order_date <= DATE '{AS_OF}' AND o.status = 'refunded' GROUP BY ALL ORDER BY 1, 2""")}
    assert any(r[1] not in days and r[3] for r in got)       # the data has a day without a refund, whose window has some


def test_a_formula_takes_the_anchor_down_to_its_measures(check):
    """conversion@D7@anchor(signup) in a request of the default anchor: first orders within a week of signing up over the
    sign-up cohort, by sign-up month; the request's own measures stay on the first order."""
    old = f"DATE '{AS_OF}' - 6"
    check({"measures": ["conversion@D7@anchor(signup)", "new_customers"], "by": ["cohort_month"], "as_of": AS_OF, "fill": False},
          f"""WITH s AS (SELECT {M.format('signup_date')} m, count(*) FILTER (WHERE first_order_date BETWEEN signup_date AND signup_date + 6) / count(*) v
                         FROM customers WHERE signup_date <= {old} GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) n FROM customers WHERE first_order_date <= DATE '{AS_OF}' GROUP BY 1)
              SELECT m, s.v, coalesce(n.n, 0) FROM n FULL JOIN s USING (m) ORDER BY 1""", notes=2)


def test_a_dimension_from_a_measure_pinned_to_its_anchor(backend, con):
    """first_d7 = orders@D7@anchor(first_order): the orders of the first week after the first order, also in a report by
    sign-up cohorts (where orders_d7 counts from the sign-up); none for a customer whose first order was less than 7 days
    before as_of, even when the sign-up is older."""
    raw = _raw()
    raw["dimensions"]["first_d7"] = {"measure": "orders@D7@anchor(first_order)"}
    engine = Engine(build(raw), dialect=backend.name)
    req = {"measures": ["signed_up"], "by": ["cohort_month", "first_d7", "orders_d7"], "anchor": "signup", "as_of": AS_OF, "fill": False}
    got = backend.query(engine.sql(req))
    d7 = "(SELECT count(*) FROM orders o WHERE o.customer_id = c.customer_id AND o.order_date BETWEEN c.{0} AND c.{0} + 6)"
    want = con.execute(f"""SELECT {M.format('c.signup_date')}, CASE WHEN c.first_order_date <= DATE '{AS_OF}' - 6 THEN {d7.format('first_order_date')} END f,
                                  CASE WHEN c.signup_date <= DATE '{AS_OF}' - 6 THEN {d7.format('signup_date')} END s, count(*)
                           FROM customers c WHERE c.signup_date <= DATE '{AS_OF}' GROUP BY 1, 2, 3 ORDER BY 1, 2 NULLS LAST, 3 NULLS LAST""").fetchall()
    assert got == want and any(r[1] is None and r[2] is not None for r in got) and any(r[1] != r[2] for r in got)
    # signed_up@D7 counts the customers a week past the sign-up: some of them are less than a week past the first order
    young = {"measures": ["signed_up@D7"], "anchor": "signup", "as_of": AS_OF}
    assert [n.code for n in engine.compile(young | {"by": ["first_d7"]}).notes] == ["YOUNG_ENTITIES", "YOUNG_COHORTS"]
    assert [n.code for n in engine.compile(young | {"by": ["orders_d7"]}).notes] == ["YOUNG_COHORTS"]


def test_a_wrong_anchor_of_a_measure_is_refused(engine):
    with pytest.raises(QueryError, match=r"revenue@anchor\(sign_up\): expected one of the anchors first_order, signup; did you mean signup"):
        engine.compile({"measures": ["revenue@anchor(sign_up)"]})
    with pytest.raises(QueryError, match="already counts from another anchor, signup"):
        engine.compile({"measures": ["revenue@anchor(signup)@anchor(first_order)"]})
    raw = _raw()
    raw["measures"]["x"] = {"expr": "revenue@anchor(trial)"}
    with pytest.raises(ModelError, match=r"measure x: @anchor\(trial\): expected one of the anchors first_order, signup"):
        build(raw)
    raw = _raw()
    raw["dimensions"]["x"] = {"measure": "orders@anchor(signup)", "per": "visit"}
    with pytest.raises(ModelError, match="a value of visit has no anchor"):
        build(raw)
    assert "revenue@D7@anchor(signup): sum of amount in orders" in engine.explain("revenue@D7@anchor(signup)")
