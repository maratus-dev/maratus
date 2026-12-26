"""A request's `define` (docs/design/define.md): measures made in a request from the model's parts, compared with SQL
written by hand on the raw tables; the YAML draft, the refusals, and where else a definition shows."""
from __future__ import annotations

import json

import jsonschema
import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, QueryError, build
from maratus.__main__ import main
from maratus.catalog import request_schema

AS_OF = "2026-03-20"
M = "CAST(date_trunc('month', {}) AS DATE)"
MATURE7 = "first_order_date <= DATE '2026-03-20' - 6"
# an order of a customer in the segment vip or b2b: a customer may be in both, and in vip twice, so a join would count
# the order two or three times
SEGMENT = "EXISTS (SELECT 1 FROM customer_segments s WHERE s.customer_id = o.customer_id AND s.segment IN ('vip', 'b2b'))"
DEFINE = {"revenue_seg": {"of": "revenue", "filters": {"segment": ["vip", "b2b"]}},
          "agencies_used": {"agg": "count_distinct", "of": "agency", "fact": "orders"},
          "largest": {"of": "revenue", "agg": "max", "description": "the largest order"},
          "refunded_n": {"fact": "orders", "filters": {"or": [{"status": "refunded"}, {"acq_channel": "paid", "country": {"not": ["DE"]}}]}}}


def test_a_filtered_measure_through_a_bridge_is_counted_once_per_order(check):
    """revenue of the customers in vip or b2b: an order counts once, though its customer is in both segments or in vip
    twice (a join to the segments would count it two or three times); by country, with the totals row."""
    check({"measures": ["revenue_seg", "revenue"], "by": ["country"], "totals": True, "define": DEFINE},
          f"""SELECT * FROM (SELECT cu.country, sum(o.amount) FILTER (WHERE {SEGMENT}), sum(o.amount), false t
                             FROM orders o LEFT JOIN customers cu USING (customer_id) GROUP BY 1
                             UNION ALL SELECT NULL, sum(o.amount) FILTER (WHERE {SEGMENT}), sum(o.amount), true FROM orders o)
              ORDER BY t, 1 NULLS LAST""", notes=2)          # DEFINED, and UNUSED_NAME of the definitions not named


def test_a_distinct_count_of_a_dimension_two_joins_away_and_a_maximum_of_a_measures_values(check):
    """The agencies of a month's orders (order -> campaign -> agency, an order of the campaign without one not counted),
    the largest order, and a count of the orders under an OR of the order's status and its customer's acquisition
    channel and country (a table three joins away and one of the entity's)."""
    check({"measures": ["agencies_used", "largest", "refunded_n"], "by": ["month"], "define": DEFINE, "as_of": AS_OF},
          f"""SELECT {M.format('o.order_date')}, count(DISTINCT a.agency), max(o.amount),
                     count(*) FILTER (WHERE o.status = 'refunded' OR (acq.channel = 'paid' AND (cu.country IS NULL OR cu.country <> 'DE')))
              FROM orders o LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id LEFT JOIN agencies a ON a.agency_id = ca.agency_id
                   LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns acq ON acq.campaign_id = cu.acq_campaign_id
              GROUP BY 1 ORDER BY 1""", notes=2)          # DEFINED, and UNUSED_NAME of the definitions not named


def test_a_definition_with_a_life_window_a_filter_modifier_and_a_trim(check):
    """French revenue in a customer's first week, of paid campaigns (the model's modifier, the order's campaign), with
    the whales left out: the trim ranks the customers by the model's revenue@D7, every country, and leaves out their
    French orders too; by cohort month, the cohorts that lived 7 days."""
    define = {"revenue_fr": {"of": "revenue", "filters": {"country": "FR"}}}
    got = check({"measures": ["revenue_fr@D7@paid", "revenue_fr@D7@no_whales", "revenue_fr@D7"], "by": ["cohort_month"], "as_of": AS_OF, "define": define},
                f"""WITH c AS (SELECT *, {M.format('first_order_date')} m FROM customers WHERE {MATURE7}),
                         o AS (SELECT c.m, o.customer_id, o.amount, c.country, ca.channel FROM orders o JOIN c USING (customer_id)
                               JOIN campaigns ca ON ca.campaign_id = o.campaign_id
                               WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 7),
                         per AS (SELECT m, customer_id, sum(amount) s FROM o GROUP BY 1, 2),
                         x AS (SELECT m, customer_id FROM (SELECT *, quantile_cont(s, 0.99) OVER (PARTITION BY m) q FROM per) WHERE s > q)
                    SELECT m, coalesce(sum(amount) FILTER (WHERE country = 'FR' AND channel = 'paid'), 0),
                           coalesce(sum(amount) FILTER (WHERE country = 'FR' AND customer_id NOT IN (SELECT customer_id FROM x WHERE x.m = o.m)), 0),
                           coalesce(sum(amount) FILTER (WHERE country = 'FR'), 0)
                    FROM o GROUP BY 1 ORDER BY 1""", notes=3)
    assert any(trimmed < whole for _, _, trimmed, whole in got)      # a French whale: the trim changes the answer


def test_a_nested_definition_over_a_definition_and_a_formula(check):
    """The largest French first month of a customer (a nested measure over a definition), and a formula over two
    definitions: the share of the vip and b2b revenue."""
    define = {"revenue_fr": {"of": "revenue", "filters": {"country": "FR"}}, "best_fr": {"agg": "max", "of": "revenue_fr@D30", "per": "entity"},
              "revenue_seg": DEFINE["revenue_seg"]}
    check({"measures": ["best_fr", "seg_share"], "by": ["acq_channel"], "as_of": AS_OF, "define": define,
           "formulas": {"seg_share": "revenue_seg / nullif(revenue, 0)"}},
          f"""WITH per AS (SELECT cu.acq_campaign_id, o.customer_id, sum(o.amount) s FROM orders o JOIN customers cu USING (customer_id)
                           WHERE cu.country = 'FR' AND date_diff('day', cu.first_order_date, o.order_date) + 1 <= 30
                                 AND cu.first_order_date <= DATE '{AS_OF}' - 29 GROUP BY 1, 2),
                  b AS (SELECT ca.channel, max(s) v FROM per JOIN campaigns ca ON ca.campaign_id = per.acq_campaign_id GROUP BY 1),
                  r AS (SELECT ca.channel, sum(o.amount) FILTER (WHERE {SEGMENT}) / sum(o.amount) v FROM orders o JOIN customers cu USING (customer_id)
                        JOIN campaigns ca ON ca.campaign_id = cu.acq_campaign_id GROUP BY 1)
             SELECT r.channel, b.v, r.v FROM r LEFT JOIN b USING (channel) ORDER BY 1""", notes=3)          # DEFINED, UNUSED_NAME of the definitions not named, and YOUNG_COHORTS of best_fr


def test_a_count_of_a_state_filtered_keeps_its_reading_by_days(check):
    """A definition of a measure of a fact of intervals keeps how it reads the rows: subscription days of German customers,
    by month (a subscription's days in each month it holds, up to as_of)."""
    check({"measures": ["days_de"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF,
           "define": {"days_de": {"of": "subscription_days", "filters": {"country": "DE"}}}},
          f"""WITH d AS (SELECT CAST(range AS DATE) AS day FROM range(DATE '2026-01-01', DATE '2026-03-21', INTERVAL 1 DAY))
              SELECT {M.format('d.day')}, count(s.customer_id) FROM d LEFT JOIN (subscriptions s JOIN customers cu USING (customer_id))
                     ON s.started_on <= d.day AND (s.ended_on IS NULL OR s.ended_on > d.day) AND cu.country = 'DE'
              GROUP BY 1 ORDER BY 1""", notes=1)



def test_a_hostile_value_in_a_definition_stays_one_literal(check):
    """Values of a definition's `filters` reach SQL as literals on every database: a quote, a backslash before it and a
    comment are text to compare, so only the German orders are counted (an injection would count them all)."""
    hostile = ["x' OR 1=1 --", "x\\' OR 1=1 --", "DE"]
    check({"measures": ["de_orders"], "define": {"de_orders": {"fact": "orders", "filters": {"country": hostile}}}},
          "SELECT count(*) FILTER (WHERE cu.country = 'DE') FROM orders o LEFT JOIN customers cu USING (customer_id)", notes=1)

def test_the_answer_says_the_measures_are_defined_by_the_request(engine):
    c = engine.compile({"measures": ["revenue_seg", "agencies_used", "largest", "refunded_n"], "define": DEFINE})
    note = next(n for n in c.notes if n.code == "DEFINED")
    assert note == ("revenue_seg (revenue where segment in (vip, b2b)), agencies_used (count_distinct of agency over orders), largest (max of the "
                    "values of revenue), refunded_n (count of orders where status in (refunded) or (acq_channel in (paid) and country not in (DE))): "
                    "defined by the request, in no model; no one owns these definitions yet (the command `define` writes them for the model)")
    assert "DEFINED" not in {n.code for n in engine.compile({"measures": ["revenue"]}).notes}


def test_the_draft_is_a_model_entry_that_gives_the_same_answer(con, engine):
    """The YAML the command writes, added to the model, answers the request without `define` with the same rows."""
    request = {"measures": ["revenue_seg@D7", "agencies_used", "largest", "refunded_n", "best"], "by": ["cohort_month"], "as_of": AS_OF,
               "define": {**DEFINE, "best": {"agg": "max", "of": "revenue_seg@D30", "per": ["entity", "country"]}}}
    text = engine.define_yaml(request)
    assert text.splitlines()[1:] == [
        "measures:",
        '  revenue_seg: {fact: orders, agg: sum, expr: amount, where: "{segment} IN (\'vip\', \'b2b\')"}',
        '  agencies_used: {fact: orders, agg: count_distinct, expr: "{agency}"}',
        "  largest: {fact: orders, agg: max, expr: amount, description: the largest order}",
        ('  refunded_n: {fact: orders, agg: count, where: "({status} IN (\'refunded\')) OR (({acq_channel} IN (\'paid\')) AND '
         '(({country} IS NULL OR NOT {country} IN (\'DE\'))))"}'),
        '  best: {agg: max, of: revenue_seg@D30, per: ["entity", "country"]}']
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"].update(yaml.safe_load(text)["measures"])
    plain = Engine(build(raw))
    want = con.execute(plain.compile({k: v for k, v in request.items() if k != "define"}).sql).fetchall()
    got = con.execute(engine.compile(request).sql).fetchall()
    approx = lambda rows: [tuple(pytest.approx(v) if isinstance(v, float) else v for v in r) for r in rows]   # sums in another order
    assert got == approx(want) and len(got) > 2


def test_the_command_writes_the_draft(capsys):
    request = {"measures": ["largest"], "define": {"largest": {"of": "revenue", "agg": "max"}}}
    assert main(["define", str(MODEL), "--request", json.dumps(request)]) == 0
    assert capsys.readouterr().out.endswith("measures:\n  largest: {fact: orders, agg: max, expr: amount}\n")
    assert main(["define", str(MODEL), "--request", json.dumps({"measures": ["x"], "define": {"x": {"of": "nope"}}})]) == 2


@pytest.mark.parametrize(("define", "code", "message"), [
    ("brands", "BAD_VALUE", "define: expected a mapping of name -> definition"),
    ({"x y": {"fact": "orders"}}, "BAD_VALUE", "define: 'x y' must be a name"),
    ({"select": {"fact": "orders"}}, "BAD_VALUE", "define: 'select' is a word of SQL"),
    ({"revenue": {"of": "revenue", "agg": "max"}}, "BAD_VALUE", "define.revenue: revenue is already a measure of the model"),
    ({"country": {"fact": "orders"}}, "BAD_VALUE", "define.country: country is already a dimension of the model"),
    ({"paid": {"fact": "orders"}}, "BAD_VALUE", "define.paid: paid is already a modifier of the model"),
    ({"is_total": {"fact": "orders"}}, "BAD_VALUE", "define.is_total: is_total is already a column of an answer"),
    ({"x": {"expr": "amount"}}, "UNKNOWN_KEY", "define.x: unknown key 'expr': of, agg, fact, filters, per, measure, period, bins, peers, description (a definition takes no SQL)"),
    ({"x": {"of": "revnue", "filters": {"country": "DE"}}}, "UNKNOWN_MEASURE", "define.x.of: unknown measure or dimension 'revnue'"),
    ({"x": {"fact": "order"}}, "BAD_VALUE", "define.x.fact: unknown fact 'order'"),
    ({"x": {"fact": "orders", "filters": {"contry": "DE"}}}, "UNKNOWN_DIMENSION", "define.x.filters: unknown dimension 'contry'"),
    ({"x": {"of": "revenue@paid"}}, "UNKNOWN_MEASURE", "define.x.of: unknown measure or dimension 'revenue@paid'"),
    ({"x": {"of": "aov", "filters": {"country": "DE"}}}, "BAD_VALUE", "define.x.of: aov is a formula over measures"),
    ({"x": {"of": "median_aov", "filters": {"country": "DE"}}}, "BAD_VALUE", "define.x.of: median_aov is a nested measure"),
    ({"x": {"of": "purchase.bought", "filters": {"country": "DE"}}}, "BAD_VALUE", "define.x.of: purchase.bought is a funnel's step"),
    ({"x": {"of": "revenue", "fact": "spend", "filters": {"country": "DE"}}}, "CONFLICT", "define.x.fact: revenue counts orders, not spend"),
    ({"x": {"of": "revenue"}}, "BAD_VALUE", "define.x: the same as revenue: name revenue itself"),
    ({"x": {"of": "revenue", "agg": "sum"}}, "BAD_VALUE", "define.x: the same as revenue"),
    ({"x": {"of": "orders", "agg": "max"}}, "CONFLICT", "define.x.agg: orders counts rows and has no value to max"),
    ({"x": {"of": "revenue", "agg": "mode"}}, "BAD_VALUE", "define.x.agg: one of sum, count"),
    ({"x": {"of": "country", "fact": "orders"}}, "BAD_VALUE", "define.x.agg: how to aggregate country"),
    ({"x": {"of": "country", "agg": "count_distinct"}}, "BAD_VALUE", "define.x.fact: the fact whose rows give country its values"),
    ({"x": {"fact": "orders", "agg": "sum"}}, "BAD_VALUE", "define.x.agg: sum aggregates values"),
    ({"x": {"agg": "count"}}, "BAD_VALUE", "define.x: give `of`"),
    ({"x": {"of": "country", "agg": "count_distinct", "fact": "spend"}}, "CONFLICT", "define.x.of: spend has no link to country"),
    ({"x": {"fact": "spend", "filters": {"country": "DE"}}}, "CONFLICT", "define.x.filters: spend has no link to country"),
    ({"x": {"of": "category", "agg": "avg", "fact": "events"}}, "CONFLICT", "define.x.agg: category has several values per row of events"),
    ({"x": {"of": "subscription_days", "agg": "max"}}, "CONFLICT", "define.x.agg: subscription_days counts rows and has no value to max"),
    ({"x": {"agg": "max", "of": "revenue", "per": "entity", "filters": {"country": "DE"}}}, "BAD_VALUE", "define.x: a nested measure counts `of` per group"),
    ({"x": {"agg": "count_distinct", "of": "revenue", "per": "entity"}}, "BAD_VALUE", "define.x.agg: a nested measure's agg is one of"),
    ({"x": {"agg": "max", "of": "revenue", "per": "nope"}}, "BAD_VALUE", "define.x: per nope: not entity"),
    ({"x": {"agg": "max", "of": "y", "per": "entity"}, "y": {"agg": "max", "of": "x", "per": "entity"}}, "BAD_VALUE", "define: x: refers to itself"),
    ({"x": {"of": "y", "filters": {"country": "DE"}}, "y": {"of": "x", "filters": {"country": "FR"}}}, "BAD_VALUE", "define.x.of: names itself (x -> y -> x)"),
    ({"x": {"of": "y", "filters": {"country": "DE"}}, "y": {"agg": "max", "of": "revenue", "per": "entity"}}, "BAD_VALUE", "define.x.of: y is a nested measure of the request"),
])
def test_refusals(engine, define, code, message):
    with pytest.raises(QueryError) as e:
        engine.compile({"measures": ["revenue"], "define": define})
    assert e.value.code == code and str(e.value).startswith(message), str(e.value)


def test_a_formula_named_as_a_definition_is_refused(engine):
    with pytest.raises(QueryError, match="already a measure"):
        engine.compile({"measures": ["x"], "define": {"x": {"fact": "orders"}}, "formulas": {"x": "orders + 1"}})


def test_a_definition_of_another_definition_and_one_that_follows_another_date(engine, con):
    """A definition may copy another (in any order): its condition added to the other's; one of a measure that follows
    another date of its fact keeps that date (refunds in the month of the refund; a month with refunds only has no
    orders: empty, as `orders@de@paid` there)."""
    got = con.execute(engine.compile({"measures": ["de_paid", "late_refunds"], "by": ["month"], "as_of": AS_OF, "define": {
        "de_paid": {"of": "de_orders", "filters": {"channel": "paid"}}, "de_orders": {"fact": "orders", "filters": {"country": "DE"}},
        "late_refunds": {"of": "refunded_amount", "filters": {"country": "FR"}}}}).sql).fetchall()
    want = known(con, AS_OF).execute(f"""SELECT m, sum(a), sum(b) FROM (
        SELECT {M.format('o.order_date')} m, count(*) FILTER (WHERE cu.country = 'DE' AND ca.channel = 'paid') a, 0 b
        FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id GROUP BY 1
        UNION ALL SELECT {M.format('o.refunded_on')}, NULL, sum(o.amount) FROM orders o JOIN customers cu USING (customer_id)
        WHERE o.refunded_on <= DATE '{AS_OF}' AND cu.country = 'FR' GROUP BY 1) GROUP BY 1 ORDER BY 1""").fetchall()     # a refund after as_of is not known yet
    assert [(m, a, float(b)) for m, a, b in got] == [(m, a, pytest.approx(float(b))) for m, a, b in want]


def test_a_guard_naming_the_measure_names_the_definition(engine):
    """A definition keeps its measure's guard; where the guard names the measure itself, it names the definition."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["guarded"] = {"fact": "orders", "agg": "count", "guard": "guarded >= 30 AND buyers >= 5"}
    e = Engine(build(raw))
    text = e.define_yaml({"measures": ["g_de"], "define": {"g_de": {"of": "guarded", "filters": {"country": "DE"}}}})
    assert 'guard: "g_de >= 30 AND buyers >= 5"' in text
    assert "GUARD" in {n.code for n in e.compile({"measures": ["g_de"], "define": {"g_de": {"of": "guarded", "filters": {"country": "DE"}}}}).notes}


def test_the_schema_takes_a_request_with_definitions():
    schema = request_schema(Engine.from_file(MODEL).model)
    valid = jsonschema.Draft202012Validator(schema)
    request = {"measures": ["revenue_seg@D7", "largest"], "define": DEFINE}
    assert not list(valid.iter_errors(request))
    assert list(valid.iter_errors({"measures": ["revenue"], "define": {"x": {"expr": "amount"}}}))
    assert list(valid.iter_errors({"measures": ["revenue"], "define": {"x": {"fact": "nope"}}}))
    assert list(valid.iter_errors({"measures": ["largest"]}))         # without define (or formulas), only the model's measures
    assert "`define`" in Engine.from_file(MODEL).describe()


def test_nearest_never_drops_or_renames_a_definition(engine):
    """The names a request defines are known names; a refused definition gets no alternatives (its message says what to
    fix); a measure of the request refused for its modifiers loses the modifier, the definition kept."""
    refused = engine.nearest({"measures": ["x"], "define": {"x": {"of": "revnue", "filters": {"country": "DE"}}}})
    assert [r.code for r in refused.refused] == ["UNKNOWN_MEASURE"] and not refused.alternatives
    answered = engine.nearest({"measures": ["x"], "by": ["country"], "define": {"x": {"fact": "orders", "filters": {"country": "DE"}}}})
    assert not answered.refused
    typo = engine.nearest({"measures": ["x", "revenu"], "define": {"x": {"fact": "orders", "filters": {"country": "DE"}}}})
    assert typo.alternatives and all(a.request["define"] == {"x": {"fact": "orders", "filters": {"country": "DE"}}} for a in typo.alternatives)
    assert all(a.request["measures"][0] == "x" for a in typo.alternatives)
    windows = engine.nearest({"measures": ["x@D7@D30"], "define": {"x": {"fact": "orders", "filters": {"country": "DE"}}}})
    assert windows.refused and windows.alternatives and all("define" in a.request for a in windows.alternatives)


def test_a_difference_from_a_measure_to_its_definition(con):
    """revenue -> revenue of German customers: a difference whose measure differs, the definition taken from the end request."""
    e = Engine.from_file(MODEL, con=con)
    got = e.difference({"measures": ["revenue"], "as_of": AS_OF},
                   {"measures": ["revenue_de"], "as_of": AS_OF, "define": {"revenue_de": {"of": "revenue", "filters": {"country": "DE"}}}})
    whole, de = known(con, AS_OF).execute("SELECT sum(amount), sum(amount) FILTER (WHERE country = 'DE') FROM orders LEFT JOIN customers USING (customer_id)").fetchone()
    values = {r[1].split(":")[0]: r[2] for r in got.rows}
    assert "measure: revenue -> revenue_de" in got.rows[1][1]
    assert values["start"] == pytest.approx(float(whole)) and values["end"] == pytest.approx(float(de))
    with pytest.raises(QueryError, match="the definition x of the requests differs"):
        e.compile_difference({"measures": ["x"], "define": {"x": {"fact": "orders"}}}, {"measures": ["x"], "define": {"x": {"fact": "spend"}}})
