"""Every test compares the compiled query with a reference written by hand against the raw tables."""
from __future__ import annotations

import copy
import json
import re

import pytest
import yaml
from conftest import DATA, MODEL, known, rates_note

from maratus import Engine, Model, ModelError, QueryError, build

M = "CAST(date_trunc('month', {}) AS DATE)"
AS_OF = "2026-03-20"
MATURE7 = "first_order_date <= DATE '2026-03-20' - 6"


def test_sum_count_ratio_by_month(check):
    check({"measures": ["revenue", "orders", "aov"], "by": ["month"]},
          f"SELECT {M.format('order_date')} m, sum(amount), count(*), sum(amount) / count(*) FROM orders GROUP BY 1 ORDER BY 1")


def test_filter_modifier_goes_into_both_sides_of_a_ratio(check):
    paid = "FILTER (WHERE ca.channel = 'paid')"
    check({"measures": ["aov@paid", "revenue@share(paid)", "paid_share"], "by": ["country"]},
          f"""SELECT cu.country, sum(amount) {paid} / nullif(count(*) {paid}, 0), sum(amount) {paid} / sum(amount), sum(amount) {paid} / sum(amount)
              FROM orders o JOIN customers cu USING (customer_id) JOIN campaigns ca ON ca.campaign_id = o.campaign_id GROUP BY 1 ORDER BY 1""")


def test_where_modifier_and_chain(check):
    check({"measures": ["revenue@completed", "revenue@completed@paid", "paid_share@de"]},
          """SELECT sum(amount) FILTER (WHERE status <> 'refunded'),
                    sum(amount) FILTER (WHERE status <> 'refunded' AND ca.channel = 'paid'),
                    sum(amount) FILTER (WHERE ca.channel = 'paid' AND cu.country = 'DE') / sum(amount) FILTER (WHERE cu.country = 'DE')
             FROM orders o JOIN customers cu USING (customer_id) JOIN campaigns ca ON ca.campaign_id = o.campaign_id""")


def test_measures_alike_in_their_first_63_bytes_are_two_columns(check, engine):
    """PostgreSQL cuts a name to 63 bytes: two references alike up to there were one column ("ambiguous"). The dialect
    shortens every longer name it defines, uniquely; the answer's columns keep the full names."""
    wide = "revenue" + "@total(country, channel)" * 3
    got = check({"measures": [f"{wide}@paid", f"{wide}@completed", "revenue@total(country, channel)"], "by": ["month"], "sort": [f"{wide}@paid", "desc"]},
                f"""SELECT {M.format('order_date')} m, sum(amount) FILTER (WHERE ca.channel = 'paid'), sum(amount) FILTER (WHERE status <> 'refunded'), sum(amount)
                    FROM orders o JOIN campaigns ca ON ca.campaign_id = o.campaign_id GROUP BY 1 ORDER BY 2 DESC""")
    assert len(got[0]) == 4
    assert engine.compile({"measures": [f"{wide}@paid", f"{wide}@completed"], "by": ["month"]}).columns == ("month", f"{wide}@paid", f"{wide}@completed")


def test_a_long_name_is_cut_at_a_character_not_inside_one():
    """The limit is in bytes of UTF-8: a name of two-byte letters is cut between letters, and two names alike up to
    there stay two."""
    import sqlglot

    from maratus.dialect import short_names
    a, b = "выручка" * 6 + "_a", "выручка" * 6 + "_b"
    tree = short_names(sqlglot.parse_one(f'SELECT 1 AS "{a}", 2 AS "{b}", t."{a}" FROM t'), 63)
    names = [i.name for i in tree.find_all(sqlglot.exp.Identifier) if i.name not in ("t",)]
    assert len(set(names)) == 2 and names[0] == names[2] and all(len(n.encode("utf-8")) <= 63 for n in names)
    assert all(n.startswith("выручка") for n in names)


def test_a_filter_modifier_takes_the_mappings_of_a_request_filter(check, engine):
    """`not` lets customers without a country through, as in a request's filters: `in (FR, US)` would drop them."""
    got = check({"measures": ["revenue@outside_de", "buyers@outside_de"], "by": ["month"]},
                f"""SELECT {M.format('order_date')} m, sum(amount) FILTER (WHERE cu.country IS NULL OR cu.country <> 'DE'),
                           count(DISTINCT customer_id) FILTER (WHERE cu.country IS NULL OR cu.country <> 'DE')
                    FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1 ORDER BY 1""")
    same = check({"measures": ["revenue"], "by": ["month"], "filters": {"country": {"not": ["DE"]}}},
                 f"SELECT {M.format('order_date')} m, sum(amount) FROM orders o JOIN customers cu USING (customer_id) "
                 "WHERE cu.country IS NULL OR cu.country <> 'DE' GROUP BY 1 ORDER BY 1")
    assert [r[1] for r in got] == pytest.approx([r[1] for r in same])
    item = next(m for m in engine.catalog()["modifiers"] if m["name"] == "outside_de")
    assert item["filters"] == {"country": {"not": ["DE"]}}
    assert "outside_de: country not in (DE)" in engine.explain("revenue@outside_de")


@pytest.mark.parametrize("spec, error", [({"nope": ["DE"]}, "expected values or a mapping"), ({"between": [3, 1]}, "between: the low end"), ([], "no values")])
def test_a_filter_modifier_with_a_bad_mapping_is_refused_at_load(spec, error):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["modifiers"]["outside_de"] = {"filters": {"country": spec}}
    with pytest.raises(ModelError, match=f"modifier outside_de: filters.country: {error}"):
        build(raw)


def test_a_sum_of_only_empty_values_is_empty_and_a_sum_of_no_rows_is_0(check):
    """January has orders and no tip: empty, as SQL's sum (and DAX, Looker) gives, not a 0 that reads as "nobody tipped".
    Days after the last order have no rows: 0. The same in a window, per customer and in the totals row."""
    got = check({"measures": ["tips", "tips@last(1, month)", "orders"], "by": ["month"], "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-06-30"},
                f"""WITH m AS (SELECT CAST(range AS DATE) m FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH)),
                        o AS (SELECT {M.format('order_date')} m, sum(tip) t, count(*) n FROM orders GROUP BY 1)
                   SELECT m.m, CASE WHEN o.n IS NULL THEN 0 ELSE o.t END, CASE WHEN o.n IS NULL THEN 0 ELSE o.t END, coalesce(o.n, 0)
                   FROM m LEFT JOIN o USING (m) ORDER BY 1""")
    assert got[0][1] is None and got[1][1] > 0 and got[-1][1:] == (0, 0, 0)       # January empty, June without orders 0
    got = check({"measures": ["tips"], "by": ["country"], "totals": True, "period": ["2026-01-01", "2026-01-31"]},
                """SELECT cu.country, sum(tip), false FROM orders o JOIN customers cu USING (customer_id)
                   WHERE order_date <= DATE '2026-01-31' GROUP BY 1
                   UNION ALL SELECT NULL, sum(tip), true FROM orders WHERE order_date <= DATE '2026-01-31' ORDER BY 3, 1""")
    assert all(v is None for _, v, _ in got)


def test_two_facts_do_not_multiply_rows(check):
    check({"measures": ["revenue", "spend", "roas"], "by": ["month", "channel"]},
          f"""WITH r AS (SELECT {M.format('order_date')} m, channel, sum(amount) v FROM orders JOIN campaigns USING (campaign_id) GROUP BY 1, 2),
                   s AS (SELECT {M.format('day')} m, channel, sum(cost) v FROM ad_spend JOIN campaigns USING (campaign_id) GROUP BY 1, 2)
              SELECT m, channel, coalesce(r.v, 0), coalesce(s.v, 0), coalesce(r.v, 0) / nullif(coalesce(s.v, 0), 0)
              FROM r FULL JOIN s USING (m, channel) ORDER BY 1, 2""")


def test_measure_is_empty_when_its_fact_has_no_link_to_the_dimension(con, engine, check):
    check({"measures": ["revenue", "spend", "cac@de"], "by": ["country"]},
          "SELECT country, sum(amount), NULL, NULL FROM orders JOIN customers USING (customer_id) GROUP BY 1 ORDER BY 1", notes=2)
    c = engine.compile({"measures": ["spend"], "by": ["country"]})
    assert con.execute(c.sql).fetchall() == [] and "no link to country" in c.notes[0]
    c = engine.compile({"measures": ["spend"], "filters": {"country": "DE"}})
    assert con.execute(c.sql).fetchall() == [(None,)]


ACQ = "campaigns aq ON aq.campaign_id = cu.acq_campaign_id"     # the campaign that brought the customer


def test_role_of_a_table_through_the_entity(con, check):
    """acq_channel: orders reach it through their customer, customers directly, ad spend by its own campaign."""
    got = check({"measures": ["revenue", "new_customers", "arpu", "spend", "cac"], "by": ["acq_channel"]},
                f"""WITH a AS (SELECT cu.customer_id, aq.channel FROM customers cu JOIN {ACQ}),
                         r AS (SELECT channel, sum(amount) v FROM orders JOIN a USING (customer_id) GROUP BY 1),
                         n AS (SELECT channel, count(*) v FROM a GROUP BY 1),
                         s AS (SELECT channel, sum(cost) v FROM ad_spend JOIN campaigns USING (campaign_id) GROUP BY 1)
                    SELECT channel, r.v, n.v, r.v / n.v, coalesce(s.v, 0), coalesce(s.v, 0) / n.v
                    FROM r JOIN n USING (channel) LEFT JOIN s USING (channel) ORDER BY 1""")
    by_order = dict(con.execute("SELECT channel, sum(amount) FROM orders JOIN campaigns USING (campaign_id) GROUP BY 1").fetchall())
    assert all(rev != pytest.approx(by_order[ch]) for ch, rev, *_ in got)       # the data tells the two roles apart


def test_both_roles_in_one_query(check):
    check({"measures": ["revenue", "revenue@paid", "orders@acq_paid"], "by": ["channel"], "filters": {"acq_channel": "paid"}},
          f"""SELECT ca.channel, sum(amount), coalesce(sum(amount) FILTER (WHERE ca.channel = 'paid'), 0), count(*)
              FROM orders o JOIN customers cu USING (customer_id) JOIN campaigns ca ON ca.campaign_id = o.campaign_id JOIN {ACQ}
              WHERE aq.channel = 'paid' GROUP BY 1 ORDER BY 1""")


def test_cohorts_by_acquisition_channel(check):
    check({"measures": ["new_customers@D7", "arpu@D7", "retention@DAY6"], "by": ["cohort_month", "acq_channel"], "as_of": AS_OF},
          f"""WITH c AS (SELECT cu.*, aq.channel, {M.format('first_order_date')} m FROM customers cu JOIN {ACQ} WHERE {MATURE7}),
                   r AS (SELECT m, channel, sum(amount) v,
                                count(DISTINCT customer_id) FILTER (WHERE date_diff('day', c.first_order_date, o.order_date) = 6) d6
                         FROM orders o JOIN c USING (customer_id) WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 7 GROUP BY 1, 2),
                   n AS (SELECT m, channel, count(*) v FROM c GROUP BY 1, 2)
              SELECT m, channel, n.v, coalesce(r.v, 0) / n.v, coalesce(r.d6, 0) / n.v FROM n LEFT JOIN r USING (m, channel) ORDER BY 1, 2""", notes=1)


def test_order_channel_is_not_a_customer_attribute(con, engine):
    c = engine.compile({"measures": ["new_customers", "arpu"], "by": ["channel"]})
    rows = con.execute(c.sql).fetchall()
    assert rows and all(n is None and arpu is None for _, n, arpu in rows)
    assert "customers has no link to channel" in c.notes[0]


def test_cohort_window_has_two_date_roles(check):
    feb = "BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'"
    check({"measures": ["revenue", "spend", "new_customers"], "by": ["month"], "cohort": ["2026-02-01", "2026-02-28"]},
          f"""WITH r AS (SELECT {M.format('order_date')} m, sum(amount) v FROM orders JOIN customers c USING (customer_id)
                         WHERE c.first_order_date {feb} GROUP BY 1),
                   s AS (SELECT {M.format('day')} m, sum(cost) v FROM ad_spend WHERE day {feb} GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM customers WHERE first_order_date {feb} GROUP BY 1)
              SELECT m, coalesce(r.v, 0), coalesce(s.v, 0), coalesce(n.v, 0) FROM r FULL JOIN s USING (m) FULL JOIN n USING (m) ORDER BY 1""")


def test_cohort_breakdown_leaves_out_rows_without_a_cohort():
    import datetime as dt

    import duckdb

    from maratus import Engine
    con = duckdb.connect()
    con.execute("""CREATE TABLE customers AS SELECT 1 AS customer_id, DATE '2026-01-10' AS signup;
                   CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 10.0),    -- before the customer's anchor
                                                                (1, DATE '2026-01-12', 20.0),
                                                                (2, DATE '2026-01-07', 5.0))      -- a customer the table does not know
                                                         t(customer_id, order_date, amount)""")
    engine = Engine(build({"entity": {"table": "customers", "key": "customer_id", "anchor": "signup"},
                           "facts": {"orders": {"date": "order_date", "entity": "customer_id"}},
                           "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}}}), con=con)
    assert engine.run({"measures": ["revenue"], "by": ["cohort_month"]}).rows == ((dt.date(2026, 1, 1), 20.0),)
    assert engine.run({"measures": ["revenue"], "by": ["month"]}).rows[0][1] == 35.0
    assert engine.run({"measures": ["revenue"]}).rows == ((35.0,),)


@pytest.mark.parametrize("by", ["month", "cohort_month"])
def test_life_window_counts_only_cohorts_old_enough(check, by):
    check({"measures": ["revenue@D7", "new_customers@D7", "arpu@D7"], "by": [by], "as_of": AS_OF},
          f"""WITH c AS (SELECT * FROM customers WHERE {MATURE7}),
                   r AS (SELECT {M.format('c.first_order_date')} m, sum(amount) v FROM orders o JOIN c USING (customer_id)
                         WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 7 GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM c GROUP BY 1)
              SELECT m, coalesce(r.v, 0), n.v, coalesce(r.v, 0) / n.v FROM n LEFT JOIN r USING (m) ORDER BY 1""", notes=1)



def test_life_windows_in_weeks_and_months_are_7_and_30_days(check, engine):
    """D14 is the first 14 days of life, only cohorts that lived 14 days. A window has one name: `W2` and `M3` say what to write."""
    check({"measures": ["revenue@D14", "new_customers@D14"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""WITH c AS (SELECT * FROM customers WHERE first_order_date <= DATE '{AS_OF}' - 13),
                   r AS (SELECT {M.format('c.first_order_date')} m, sum(amount) v FROM orders o JOIN c USING (customer_id)
                         WHERE date_diff('day', c.first_order_date, o.order_date) <= 13 GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM c GROUP BY 1)
              SELECT m, coalesce(r.v, 0), n.v FROM n LEFT JOIN r USING (m) ORDER BY 1""", notes=1)
    for short, days in [("W4", "D28"), ("M3", "D90"), ("m1", "D30")]:
        with pytest.raises(QueryError, match=f"`@{short}` is now `@{days}`"):
            engine.sql({"measures": [f"arpu@{short}"], "by": ["cohort_month"], "as_of": AS_OF})
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["month1"] = {"expr": "arpu@M1"}
    with pytest.raises(ModelError, match="`@M1` is now `@D30`"):
        build(raw)


def test_a_modifier_cannot_take_the_name_of_a_life_window():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["modifiers"]["DAY0"] = {"filters": {"country": "DE"}}
    with pytest.raises(ModelError, match="reserved"):
        build(raw)

def test_retention_on_exactly_day_n(check):
    got = check({"measures": ["retention@DAY6", "retention@D7"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF},
          f"""WITH c AS (SELECT * FROM customers WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' AND {MATURE7}),
                   a AS (SELECT {M.format('c.first_order_date')} m,
                                count(DISTINCT o.customer_id) FILTER (WHERE date_diff('day', c.first_order_date, o.order_date) = 6) d6,
                                count(DISTINCT o.customer_id) FILTER (WHERE date_diff('day', c.first_order_date, o.order_date) <= 6) w7
                         FROM orders o JOIN c USING (customer_id) GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM c GROUP BY 1)
              SELECT m, coalesce(a.d6, 0) / n.v, coalesce(a.w7, 0) / n.v FROM n LEFT JOIN a USING (m) ORDER BY 1""")
    assert all(0 < day6 < week <= 1 for _, day6, week in got)       # the data has orders on day 6 and on other days of the week


def test_a_huge_fact_is_read_only_for_a_period(check):
    """needs_period: 92 on orders: a request reading orders gives a period of at most 92 days; ad spend is not held to it."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["needs_period"] = 92
    raw.pop("saved"), raw.pop("controls")                   # their requests read every order: they would be refused at load
    engine = Engine(build(raw))
    with pytest.raises(QueryError, match="orders is read only for a `period`"):
        engine.compile({"measures": ["spend", "aov"]})
    with pytest.raises(QueryError, match="at most 92 days.*has 120"):
        engine.compile({"measures": ["revenue"], "period": ["2026-01-01", "2026-04-30"]})
    assert engine.compile({"measures": ["revenue"], "period": "last 3 months"}).sql and engine.compile({"measures": ["spend"]}).sql
    for bad in [0, "yes", -1]:
        raw["facts"]["orders"]["needs_period"] = bad
        with pytest.raises(ModelError, match="needs_period is true"):
            build(raw)


def test_relative_periods_count_back_from_as_of(check, engine, con):
    """'last 2 months' is the two complete months before as_of; 'this month' is the month to as_of; the answer says which
    dates it counted."""
    check({"measures": ["revenue", "new_customers"], "by": ["month"], "period": "last 2 months", "cohort": "last 3 months", "as_of": "2026-03-20"},
          f"""WITH o AS (SELECT {M.format('o.order_date')} m, sum(o.amount) r FROM orders o JOIN customers c USING (customer_id)
                         WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'
                           AND c.first_order_date BETWEEN DATE '2025-12-01' AND DATE '2026-02-28' GROUP BY 1),
                   n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM customers
                         WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' GROUP BY 1)
              SELECT m, coalesce(r, 0), coalesce(v, 0) FROM o FULL JOIN n USING (m) ORDER BY 1""")
    check({"measures": ["revenue"], "period": "this month", "as_of": "2026-03-20"},
          "SELECT sum(amount) FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-20'")
    data = json.loads(Engine.from_file(MODEL, con=con).run({"measures": ["revenue"], "period": "last 7 days", "as_of": "2026-03-20"}).json())
    assert data["dates"] == {"as_of": "2026-03-20", "period": ["2026-03-14", "2026-03-20"], "cohort": None}
    for bad in ["next month", "this day", "last 0 days", "last 3 fortnights"]:
        with pytest.raises(QueryError, match="counted back from as_of"):
            engine.compile({"measures": ["revenue"], "period": bad})


def test_retention_on_day_n_or_later(check, engine, con):
    """DAY29+: the customers of a cohort old enough for day 29 who bought on day 29 or any later day up to as_of (an
    order after as_of is not seen); a younger cohort is not counted, as with DAY29, and a cohort month all younger is
    empty, not 0. In a formula the plus ends the modifier when a space, `@` or `)` follows it."""
    as_of = "2026-04-15"                                           # the data has orders after it
    mature = f"first_order_date <= DATE '{as_of}' - 29"
    got = check({"measures": ["retention@DAY29+", "retention@DAY29", "new_customers@DAY29+", "buyers"], "by": ["cohort_month"], "as_of": as_of},
                f"""WITH c AS (SELECT * FROM customers WHERE {mature}),
                         a AS (SELECT {M.format('c.first_order_date')} m,
                                      count(DISTINCT o.customer_id) FILTER (WHERE date_diff('day', c.first_order_date, o.order_date) >= 29
                                                                            AND o.order_date <= DATE '{as_of}') later,
                                      count(DISTINCT o.customer_id) FILTER (WHERE date_diff('day', c.first_order_date, o.order_date) = 29) d29
                               FROM orders o JOIN c USING (customer_id) GROUP BY 1),
                         n AS (SELECT {M.format('first_order_date')} m, count(*) v FROM c GROUP BY 1),
                         b AS (SELECT {M.format('c.first_order_date')} m, count(DISTINCT o.customer_id) v      -- every order, also after as_of
                               FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date >= c.first_order_date GROUP BY 1)
                    SELECT m, coalesce(a.later, 0) / n.v, coalesce(a.d29, 0) / n.v, CASE WHEN m <= DATE '{as_of}' - 29 THEN coalesce(n.v, 0) END, b.v
                    FROM b LEFT JOIN n USING (m) LEFT JOIN a USING (m) ORDER BY 1""", notes=2)       # April: too young
    assert all(on < later for _, later, on, _, _ in got[:-2])
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["late"] = {"expr": "buyers@DAY29+ / nullif(new_customers@DAY29+, 0)"}
    late = Engine(build(raw), con=con).run({"measures": ["late"], "by": ["cohort_month"], "as_of": as_of}).rows
    assert {r[0]: r[1] for r in late if r[1] is not None} == pytest.approx({r[0]: r[1] for r in got if r[1] is not None}) and len(late) >= 3
    assert "day 29 or later" in engine.explain("buyers@DAY29+")
    for bad, why in [("buyers@D30+", "only DAY30\\+ is open"), ("buyers@DAY29+@D7", "another life window")]:
        with pytest.raises(QueryError, match=why):
            engine.compile({"measures": [bad]})



def test_a_cap_keeps_every_entity_and_caps_its_value(check):
    """revenue@capped: each customer's revenue in a country, capped at that country's 95th percentile, then summed;
    arpu@capped divides by every customer (nobody is left out), and new_customers is not changed, with a note."""
    check({"measures": ["revenue@capped", "revenue", "arpu@capped", "orders@orders_capped"], "by": ["country"]}, notes=3, reference=
          """WITH per AS (SELECT country, customer_id, sum(amount) s, count(*) n FROM orders JOIN customers USING (customer_id) GROUP BY 1, 2),
                  q AS (SELECT country, quantile_cont(s, 0.95) qs, quantile_cont(n, 0.9) qn FROM per GROUP BY 1),
                  c AS (SELECT country, count(*) v FROM customers GROUP BY 1)
             SELECT per.country, sum(least(s, qs)), sum(s), sum(least(s, qs)) / c.v, sum(least(n, qn))
             FROM per JOIN q ON per.country IS NOT DISTINCT FROM q.country JOIN c ON per.country IS NOT DISTINCT FROM c.country
             GROUP BY per.country, c.v ORDER BY 1 NULLS LAST""")


def test_a_cap_is_counted_in_the_context_of_the_measure(check, engine):
    """revenue@D7@capped by cohort month: the threshold is the 95th percentile of the first week's revenue in each cohort."""
    assert engine.compile({"measures": ["arpu@capped"]}).notes == ("new_customers: not changed by capped, which caps revenue only",
                                                             ("revenue: the rows of orders without an entity (customer_id empty) are not ranked by capped: "
                                                              "they are not capped, counted as they are"))
    check({"measures": ["revenue@D7@capped"], "by": ["cohort_month"], "as_of": AS_OF}, reference=
          f"""WITH c AS (SELECT * FROM customers WHERE {MATURE7}),
                   per AS (SELECT {M.format('c.first_order_date')} m, customer_id, sum(amount) s FROM orders o JOIN c USING (customer_id)
                           WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 7 GROUP BY 1, 2),
                   q AS (SELECT m, quantile_cont(s, 0.95) qs FROM per GROUP BY 1),
                   n AS (SELECT DISTINCT {M.format('first_order_date')} m FROM c)
              SELECT n.m, coalesce(sum(least(s, qs)), 0) FROM n LEFT JOIN per USING (m) LEFT JOIN q USING (m) GROUP BY 1 ORDER BY 1""", notes=2)

def test_trim_top_entity_in_every_group(check, engine):
    assert engine.compile({"measures": ["roas@no_top1"]}).notes == ("spend: not trimmed by no_top1, because spend has no entity",
                                                             ("revenue: the rows of orders without an entity (customer_id empty) are not ranked by no_top1: "
                                                              "they are kept, whole (`unranked: drop` on the trim leaves them out)"))
    check({"measures": ["revenue@no_top1", "buyers@no_top1", "spend@no_top1"], "by": ["channel"]}, notes=2, reference=
          """WITH per AS (SELECT channel, customer_id, sum(amount) s FROM orders JOIN campaigns USING (campaign_id) GROUP BY 1, 2),
                  x AS (SELECT channel, customer_id FROM (SELECT *, row_number() OVER (PARTITION BY channel ORDER BY s DESC, customer_id) rn FROM per) WHERE rn = 1),
                  r AS (SELECT channel, sum(s) v, count(*) b FROM per ANTI JOIN x USING (channel, customer_id) GROUP BY 1),
                  s AS (SELECT channel, sum(cost) v FROM ad_spend JOIN campaigns USING (campaign_id) GROUP BY 1)
             SELECT channel, r.v, r.b, coalesce(s.v, 0) FROM r LEFT JOIN s USING (channel) ORDER BY 1""")


def test_trim_by_quantile_inside_a_life_window(check):
    got = check({"measures": ["arpu@D7@no_whales", "arpu@D7"], "by": ["cohort_month"], "as_of": AS_OF},
                f"""WITH c AS (SELECT *, {M.format('first_order_date')} m FROM customers WHERE {MATURE7}),
                         per AS (SELECT c.m, customer_id, sum(amount) s FROM orders o JOIN c USING (customer_id)
                                 WHERE date_diff('day', c.first_order_date, o.order_date) + 1 <= 7 GROUP BY 1, 2),
                         x AS (SELECT m, customer_id FROM (SELECT *, quantile_cont(s, 0.99) OVER (PARTITION BY m) q FROM per) WHERE s > q),
                         r AS (SELECT m, sum(s) v FROM per GROUP BY 1),
                         rt AS (SELECT m, sum(s) v FROM per ANTI JOIN x USING (m, customer_id) GROUP BY 1),
                         n AS (SELECT m, count(*) v FROM c GROUP BY 1),
                         nt AS (SELECT m, count(*) v FROM c ANTI JOIN x USING (m, customer_id) GROUP BY 1)
                    SELECT m, rt.v / nt.v, r.v / n.v FROM n JOIN nt USING (m) JOIN r USING (m) JOIN rt USING (m) ORDER BY 1""", notes=2)
    assert any(trimmed < plain for _, trimmed, plain in got)       # the data has whales, so trimming changes the answer


def test_trim_both_sides_without_breakdown(check):
    check({"measures": ["revenue@core", "buyers@core"]},
          """WITH per AS (SELECT customer_id, sum(amount) s FROM orders GROUP BY 1),
                  q AS (SELECT quantile_cont(s, 0.95) hi, quantile_cont(s, 0.05) lo FROM per)
             SELECT sum(s), count(*) FROM per, q WHERE NOT (s > hi OR s < lo)""", notes=1)


def test_filters_sort_limit(check):
    check({"measures": ["revenue"], "by": ["country"], "filters": {"channel": ["paid"]}, "sort": ["revenue", "desc"], "limit": 2},
          """SELECT cu.country, sum(amount) v FROM orders o JOIN customers cu USING (customer_id) JOIN campaigns ca ON ca.campaign_id = o.campaign_id
             WHERE ca.channel = 'paid' GROUP BY 1 ORDER BY 2 DESC LIMIT 2""")


def test_filters_beyond_a_list_of_values(check):
    """`not` keeps the rows without a value (as Looker, Tableau and Power BI do), `empty` asks for them or drops them,
    `between` is closed and may be open on one side."""
    check({"measures": ["revenue", "orders"], "by": ["country"], "filters": {"country": {"not": ["DE"]}, "status": {"empty": False}}},
          """SELECT cu.country, sum(o.amount), count(*) FROM orders o LEFT JOIN customers cu USING (customer_id)
             WHERE (cu.country IS NULL OR cu.country <> 'DE') AND o.status IS NOT NULL GROUP BY 1 ORDER BY 1 NULLS LAST""")
    check({"measures": ["new_customers", "buyers"], "by": ["acq_channel"], "filters": {"country": {"empty": True}}},
          """SELECT ca.channel, count(DISTINCT cu.customer_id), count(DISTINCT cu.customer_id)
             FROM customers cu JOIN campaigns ca ON ca.campaign_id = cu.acq_campaign_id
             WHERE cu.country IS NULL GROUP BY 1 ORDER BY 1""")
    check({"measures": ["new_customers"], "by": ["country"], "filters": {"country": {"between": ["DE", "FR"], "not": ["FR"]}}},
          "SELECT country, count(*) FROM customers WHERE country BETWEEN 'DE' AND 'FR' AND country <> 'FR' GROUP BY 1")
    check({"measures": ["new_customers"], "by": ["country"], "filters": {"country": {"between": ["E", None]}}},
          "SELECT country, count(*) FROM customers WHERE country >= 'E' GROUP BY 1 ORDER BY 1")


def test_having_keeps_the_rows_whose_measures_hold(check):
    """`having` is a condition on the value of a requested measure (a derived one too) in the rows of the answer, before
    sort and limit; the totals row counts every row, with a note."""
    check({"measures": ["revenue", "aov", "buyers"], "by": ["day"], "having": {"aov": {"between": [100, 300]}, "buyers": {"between": [10, 100]}},
           "sort": "revenue", "limit": 5, "totals": True},
          """WITH d AS (SELECT order_date, sum(amount) r, sum(amount) / count(*) a, count(DISTINCT customer_id) b FROM orders GROUP BY 1)
             SELECT * FROM (SELECT * FROM (SELECT order_date, r, a, b, false t FROM d WHERE a BETWEEN 100 AND 300 AND b BETWEEN 10 AND 100 ORDER BY r DESC LIMIT 5)
                            UNION ALL SELECT NULL, sum(amount), sum(amount) / count(*), count(DISTINCT customer_id), true FROM orders)
             ORDER BY t, r DESC""", notes=1)
    # two facts: a month without spend has no value and fails a condition on spend
    check({"measures": ["revenue", "spend"], "by": ["month"], "having": {"spend": {"between": [None, 9000]}, "revenue": {"between": [100000, None]}}},
          f"""WITH o AS (SELECT {M.format('order_date')} m, sum(amount) r FROM orders GROUP BY 1),
                   s AS (SELECT {M.format('day')} m, sum(cost) c FROM ad_spend GROUP BY 1)
              SELECT m, r, c FROM o FULL JOIN s USING (m) WHERE c <= 9000 AND r >= 100000 ORDER BY m""")


def test_formulas_of_a_request_are_measures_of_that_request(check):
    """A formula is a derived measure of one request: a modifier on it goes down to its measures, sort and having name it."""
    paid = "ca.channel = 'paid'"
    check({"formulas": {"per_order": "revenue / nullif(orders, 0)", "big": "CASE WHEN revenue > 250000 THEN 1 ELSE 0 END",
                        "margin": "round(revenue - spend, 2)", "margin_share": "margin / nullif(revenue, 0)"},
           "measures": ["per_order", "per_order@paid", "big", "margin", "margin_share"], "by": ["month"], "sort": "margin",
           "having": {"margin": {"between": [0, None]}}},
          f"""WITH o AS (SELECT {M.format('o.order_date')} m, sum(o.amount) r, count(*) n, sum(o.amount) FILTER (WHERE {paid}) rp,
                                count(*) FILTER (WHERE {paid}) np FROM orders o LEFT JOIN campaigns ca USING (campaign_id) GROUP BY 1),
                   s AS (SELECT {M.format('day')} m, sum(cost) c FROM ad_spend GROUP BY 1)
              SELECT m, r / nullif(n, 0), rp / nullif(np, 0), CASE WHEN r > 250000 THEN 1 ELSE 0 END, round(r - c, 2), round(r - c, 2) / nullif(r, 0)
              FROM o JOIN s USING (m) WHERE round(r - c, 2) >= 0 ORDER BY 5 DESC""")


def test_having_on_a_measure_the_answer_does_not_show_and_on_a_flag(check):
    """`having` may name a measure that `measures` does not list, as SQL's HAVING an aggregate the SELECT does not show
    (a report that keeps the items returned in all three channels without showing the counts): computed, left out of the
    answer; the totals row counts every row. A formula that compares (BETWEEN too) is a flag, compared with true or
    false; a row whose flag is empty is neither (`not` lets it through, as in filters)."""
    months = f"""WITH o AS (SELECT {M.format('order_date')} m, sum(amount) r, count(*) n FROM orders GROUP BY 1),
                      s AS (SELECT {M.format('day')} m, sum(cost) c FROM ad_spend GROUP BY 1),
                      d AS (SELECT * FROM o FULL JOIN s USING (m))"""
    check({"measures": ["revenue"], "by": ["month"], "having": {"orders": {"between": [1000, None]}, "spend": {"between": [None, 9000]}}, "totals": True},
          f"""{months} SELECT * FROM (SELECT m, r, false t FROM d WHERE n >= 1000 AND c <= 9000 UNION ALL SELECT NULL, sum(r), true FROM d)
              ORDER BY t, m""", notes=1)       # HAVING_NOT_IN_TOTALS
    flags = {"big": "revenue BETWEEN 100000 AND 300000", "cheap": "spend < revenue / 30"}
    check({"formulas": flags, "measures": ["revenue", "cheap"], "by": ["month"], "having": {"big": True, "cheap": False}},
          f"{months} SELECT m, r, c < r / 30 FROM d WHERE r BETWEEN 100000 AND 300000 AND NOT c < r / 30 ORDER BY m")
    check({"formulas": flags, "measures": ["revenue"], "by": ["month"], "having": {"big": {"not": [True]}}},
          f"{months} SELECT m, r FROM d WHERE r NOT BETWEEN 100000 AND 300000 ORDER BY m", notes=1)    # UNUSED_NAME: nothing names `cheap`
    # spend has no link to the country: the flag is empty in every row, neither true nor false
    check({"formulas": flags, "measures": ["revenue"], "by": ["country"], "having": {"cheap": {"empty": True}}},
          "SELECT country, sum(amount) FROM orders LEFT JOIN customers USING (customer_id) GROUP BY 1 ORDER BY 1", notes=2)          # NO_LINK, UNUSED_NAME of `big`
    check({"formulas": flags, "measures": ["revenue"], "by": ["country"], "having": {"cheap": {"not": [True]}, "orders": {"between": [300, None]}}},
          "SELECT country, sum(amount) FROM orders LEFT JOIN customers USING (customer_id) GROUP BY 1 HAVING count(*) >= 300 ORDER BY 1", notes=2)
    # a calculation over the rows that only `having` reads: computed over every row, then left out
    check({"formulas": {"cum": "running(revenue)"}, "measures": ["revenue"], "by": ["month", "country"], "having": {"cum": {"between": [100000, None]}}},
          f"""WITH r AS (SELECT {M.format('o.order_date')} m, cu.country c, sum(o.amount) v FROM orders o LEFT JOIN customers cu USING (customer_id) GROUP BY 1, 2)
              SELECT m, c, v FROM (SELECT *, sum(v) OVER (PARTITION BY c ORDER BY m) cum FROM r) WHERE cum >= 100000 ORDER BY m, c NULLS LAST""")


def test_having_on_a_formula_with_an_empty_measure_in_it(check):
    """New customers have no link to the channel: empty, a column of NULL. ClickHouse folded that constant into the
    formula and refused the condition on it ("non constant in source stream but must be constant") until it was made a
    column (found by the differential test)."""
    check({"formulas": {"mix": "revenue@D7 / nullif(new_customers, 0) + revenue@paid / nullif(revenue, 0)"}, "measures": ["mix", "orders"],
           "filters": {"channel": ["paid"]}, "having": {"mix": {"empty": True}}},
          """SELECT CAST(NULL AS DOUBLE), count(*) FROM orders o JOIN campaigns c USING (campaign_id) WHERE c.channel = 'paid'""",
          notes=3)        # NO_LINK; LIFE_MIXED: revenue@D7 counts old enough cohorts, new_customers every one; UNITS_MIXED: a value per
                          # customer plus a share


def test_rounding_keeps_every_place_asked_for_on_every_database(check):
    """round(x, 5) on PostgreSQL goes through numeric, which must have no precision of its own: read back as DuckDB's
    DECIMAL it was DECIMAL(18, 3), three places, and the average order rounded to five lost two of them."""
    check({"formulas": {"r5": "round(revenue / nullif(orders, 0), 5)", "r0": "round(revenue / nullif(orders, 0) * 1000, 0)"},
           "measures": ["r5", "r0"], "by": ["month"]},
          f"""SELECT {M.format('order_date')} m, round(sum(amount) / count(*), 5), round(sum(amount) / count(*) * 1000, 0)
              FROM orders GROUP BY 1 ORDER BY 1""")


def test_calculations_over_the_rows_of_the_answer(check, engine):
    """running and first go along the month for each country, rank ranks the countries of each month; `having` keeps rows
    once they are computed, the totals row has neither running nor first (with notes) and the rank 1, the one row of its level."""
    check({"formulas": {"cum": "running(revenue)", "vs_first": "revenue / first(revenue)", "place": "rank(revenue)"},
           "measures": ["revenue", "cum", "vs_first", "place"], "by": ["month", "country"], "totals": True, "having": {"cum": {"between": [100000, None]}}},
          f"""WITH r AS (SELECT {M.format('o.order_date')} m, cu.country c, sum(o.amount) v FROM orders o LEFT JOIN customers cu USING (customer_id) GROUP BY 1, 2),
                   w AS (SELECT m, c, v, sum(v) OVER (PARTITION BY c ORDER BY m) cum, v / first_value(v) OVER (PARTITION BY c ORDER BY m) f,
                                rank() OVER (PARTITION BY m ORDER BY v DESC) rk FROM r)
              SELECT * FROM (SELECT m, c, v, cum, f, rk, false t FROM w WHERE cum >= 100000
                             UNION ALL SELECT NULL, NULL, sum(amount), NULL, NULL, 1, true FROM orders) ORDER BY t, m, c NULLS LAST""", notes=2)
    with pytest.raises(QueryError, match="goes along a date"):
        engine.compile({"formulas": {"cum": "running(revenue)"}, "measures": ["cum"], "by": ["country"]})
    with pytest.raises(QueryError, match="is not allowed"):
        engine.compile({"formulas": {"f": "lag(revenue)"}, "measures": ["f"], "by": ["month"]})


def test_payback_is_the_first_step_of_life_where_the_running_revenue_per_customer_reaches_the_cac(check):
    """CAC payback per cohort (Equals, ChartMogul's cohort view): along the weeks of life, the first week at which the
    cohort's cumulative revenue per customer reaches its cost per customer. The target is a value of each row (cac by
    cohort, repeated over the weeks); cohorts pay back in different weeks and one never does (empty). The totals row has
    none, with a note."""
    check({"formulas": {"ltv": "running(arpu)", "payback_week": "payback(arpu, cac@total(life_week) * 12)"},
           "measures": ["ltv", "payback_week"], "by": ["life_week", "cohort_month"], "as_of": "2026-06-30", "fill": False, "totals": True},
          f"""WITH cu AS (SELECT customer_id, first_order_date a, {M.format('first_order_date')} cm FROM customers),
                   size AS (SELECT cm, count(*) n FROM cu GROUP BY 1),
                   sp AS (SELECT {M.format('day')} cm, sum(cost) s FROM ad_spend GROUP BY 1),
                   r AS (SELECT (o.order_date - cu.a) // 7 w, cu.cm, sum(o.amount) v FROM orders o JOIN cu USING (customer_id) GROUP BY 1, 2),
                   x AS (SELECT r.w, r.cm, r.v / size.n arpu, sp.s / size.n * 12 t FROM r JOIN size USING (cm) LEFT JOIN sp USING (cm)
                         WHERE least(last_day(r.cm), DATE '2026-06-30') + CAST(7 * r.w + 6 AS INTEGER) <= DATE '2026-06-30'),
                   y AS (SELECT *, sum(arpu) OVER (PARTITION BY cm ORDER BY w) run FROM x)
              SELECT * FROM (SELECT w, cm, run, min(CASE WHEN run >= t THEN w END) OVER (PARTITION BY cm), false FROM y
                             UNION ALL SELECT NULL, NULL, NULL, NULL, true) ORDER BY 5, 1, 2""", notes=2)


def test_calculations_go_along_the_step_of_life_wherever_it_stands_in_by(check):
    """`by: [cohort_month, life_week]` is the same triangle as `[life_week, cohort_month]`: running, payback and first go
    along the weeks of life of each cohort, and rank ranks the cohorts of each week (they went along the cohorts, the
    first date or cohort of `by`, before). A step of life after a category goes along it within each value: the cohorts
    of January and February brought by each channel pay back in different weeks."""
    check({"formulas": {"ltv": "running(arpu)", "payback_week": "payback(arpu, cac@total(life_week) * 12)", "vs_first": "arpu / first(arpu)",
                        "place": "rank(arpu)"},
           "measures": ["ltv", "payback_week", "vs_first", "place"], "by": ["cohort_month", "life_week"], "as_of": "2026-06-30", "fill": False},
          f"""WITH cu AS (SELECT customer_id, first_order_date a, {M.format('first_order_date')} cm FROM customers),
                   size AS (SELECT cm, count(*) n FROM cu GROUP BY 1),
                   sp AS (SELECT {M.format('day')} cm, sum(cost) s FROM ad_spend GROUP BY 1),
                   r AS (SELECT (o.order_date - cu.a) // 7 w, cu.cm, sum(o.amount) v FROM orders o JOIN cu USING (customer_id) GROUP BY 1, 2),
                   x AS (SELECT r.w, r.cm, r.v / size.n arpu, sp.s / size.n * 12 t FROM r JOIN size USING (cm) LEFT JOIN sp USING (cm)
                         WHERE least(last_day(r.cm), DATE '2026-06-30') + CAST(7 * r.w + 6 AS INTEGER) <= DATE '2026-06-30'),
                   y AS (SELECT *, sum(arpu) OVER (PARTITION BY cm ORDER BY w) run FROM x)
              SELECT cm, w, run, min(CASE WHEN run >= t THEN w END) OVER (PARTITION BY cm), arpu / first_value(arpu) OVER (PARTITION BY cm ORDER BY w),
                     rank() OVER (PARTITION BY w ORDER BY arpu DESC) FROM y ORDER BY 1, 2""")
    check({"formulas": {"ltv": "running(arpu)", "payback_week": "payback(arpu, 1200)"}, "measures": ["arpu", "ltv", "payback_week"],
           "by": ["acq_channel", "life_week"], "cohort": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-30", "fill": False},
          """WITH cu AS (SELECT c.customer_id, c.first_order_date a, k.channel ch FROM customers c LEFT JOIN campaigns k ON k.campaign_id = c.acq_campaign_id
                         WHERE c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
                  size AS (SELECT ch, count(*) n FROM cu GROUP BY 1),
                  r AS (SELECT cu.ch, (o.order_date - cu.a) // 7 w, sum(o.amount) v FROM orders o JOIN cu USING (customer_id) GROUP BY 1, 2),
                  x AS (SELECT r.ch, r.w, r.v / size.n arpu FROM r JOIN size ON size.ch IS NOT DISTINCT FROM r.ch
                        WHERE DATE '2026-02-28' + CAST(7 * r.w + 6 AS INTEGER) <= DATE '2026-04-30'),
                  y AS (SELECT *, sum(arpu) OVER (PARTITION BY ch ORDER BY w) run FROM x)
             SELECT ch, w, arpu, run, min(CASE WHEN run >= 1200 THEN w END) OVER (PARTITION BY ch) FROM y ORDER BY ch NULLS LAST, w""")


def test_payback_by_day_against_a_number_and_against_a_running_cost(check, engine):
    """The day when the running revenue of each channel reaches 20 000, and the day when it first reaches 2.6 times the running
    ad spend: paid reaches it on 23 January and falls below it on the 24th, so the first day is not the last crossing;
    organic has no spend and pays back on its first day (0 >= 0). The target may itself run along the rows; the empty
    days of `period` are rows too."""
    check({"formulas": {"day_20k": "payback(revenue, 20000)", "day_x": "payback(revenue, running(spend) * 2.6)"},
           "measures": ["revenue", "spend", "day_20k", "day_x"], "by": ["day", "channel"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-06-30"},
          """WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-01-01', DATE '2026-02-01', INTERVAL 1 DAY)),
                  ch AS (SELECT DISTINCT channel FROM campaigns),
                  rv AS (SELECT o.order_date d, c.channel, sum(o.amount) v FROM orders o JOIN campaigns c USING (campaign_id)
                         WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' GROUP BY 1, 2),
                  sp AS (SELECT s.day d, c.channel, sum(s.cost) v FROM ad_spend s JOIN campaigns c USING (campaign_id)
                         WHERE s.day BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' GROUP BY 1, 2),
                  x AS (SELECT d.d, ch.channel, coalesce(rv.v, 0) r, coalesce(sp.v, 0) s FROM d CROSS JOIN ch LEFT JOIN rv USING (d, channel) LEFT JOIN sp USING (d, channel)),
                  y AS (SELECT *, sum(r) OVER w cr, sum(s) OVER w cs FROM x WINDOW w AS (PARTITION BY channel ORDER BY d))
             SELECT d, channel, r, s, min(CASE WHEN cr >= 20000 THEN d END) OVER (PARTITION BY channel),
                    min(CASE WHEN cr >= cs * 2.6 THEN d END) OVER (PARTITION BY channel) FROM y ORDER BY d, channel""")
    with pytest.raises(QueryError, match="goes along a date"):
        engine.compile({"formulas": {"p": "payback(revenue, 100)"}, "measures": ["p"], "by": ["country"]})
    with pytest.raises(QueryError, match="may not hold running"):
        engine.compile({"formulas": {"p": "payback(running(revenue), 100)"}, "measures": ["p"], "by": ["month"]})


def test_a_fact_reads_the_previous_row_of_the_same_entity(con, backend):
    """`previous:` on a fact: the value in the entity's row before, among ALL its rows (as LAG over the table, the dbt
    mrr-playbook's previous_mrr): a filter of the request does not change which row is the previous one. Here a completed
    order after a refunded one has the refunded one before it; a LAG over the completed orders only would differ."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["repeats"] = {"table": "orders", "date": "order_date", "time": "order_id", "entity": "customer_id",   # time: a day's orders by number
                               "previous": {"previous_order_date": "order_date", "previous_amount": "amount"}}
    raw["measures"]["repeat_orders"] = {"fact": "repeats", "agg": "count", "where": "previous_order_date IS NOT NULL"}
    raw["measures"]["amount_change"] = {"fact": "repeats", "agg": "sum", "expr": "amount - previous_amount"}
    raw["measures"]["bigger_than_before"] = {"fact": "repeats", "agg": "count", "where": "amount > 2 * previous_amount"}
    engine = Engine(build(raw), dialect=backend.name)
    q = {"measures": ["repeat_orders", "amount_change", "bigger_than_before"], "by": ["month"], "filters": {"status": ["completed"]}}
    got = backend.query(engine.compile(q).sql)
    lagged = """(SELECT *, lag(order_date) OVER w AS pd, lag(amount) OVER w AS pa FROM orders
                 WINDOW w AS (PARTITION BY customer_id ORDER BY order_date, order_id))"""
    want = con.execute(f"""SELECT CAST(date_trunc('month', order_date) AS DATE), count(pd), sum(amount - pa),
                                  count(*) FILTER (WHERE amount > 2 * pa)
                           FROM {lagged} WHERE status = 'completed' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[0], g[1], g[3]) for g in got] == [(w[0], w[1], w[3]) for w in want], (got, want)
    assert [g[2] for g in got] == pytest.approx([w[2] for w in want]), (got, want)
    only = con.execute("""SELECT count(pd) FROM (SELECT *, lag(order_date) OVER (PARTITION BY customer_id ORDER BY order_date, order_id) AS pd
                           FROM orders WHERE status = 'completed')""").fetchone()[0]
    assert sum(w[1] for w in want) != only, only                          # the data tells the whole table from the filtered rows
    with pytest.raises(ModelError, match="has no `entity`"):
        raw["facts"]["repeats"].pop("entity")
        build(raw)


def test_previous_and_next_row_along_the_date(check, engine):
    """previous(x) and next(x): x in the row before and after along the day, for each country (SQL's LAG and LEAD, DAX's
    PREVIOUS and NEXT). Refunds are rare, so a country has days without one: with `fill` every day of `period` has its row
    and the previous row is the day before (0 there); with `"fill": false` it is the previous day with a refund."""
    sql = """WITH r AS (SELECT o.order_date d, cu.country c, sum(o.amount) v FROM orders o LEFT JOIN customers cu USING (customer_id)
                        WHERE o.status = 'refunded' AND o.order_date BETWEEN DATE '2026-01-10' AND DATE '2026-02-10' GROUP BY 1, 2){spine}
             SELECT d, c, v, lag(v) OVER (PARTITION BY c ORDER BY d), lead(v) OVER (PARTITION BY c ORDER BY d), v - lag(v) OVER (PARTITION BY c ORDER BY d)
             FROM {rows} ORDER BY d, c NULLS LAST"""
    query = {"formulas": {"before": "previous(revenue@refunded)", "after": "next(revenue@refunded)", "change": "revenue@refunded - previous(revenue@refunded)"},
             "measures": ["revenue@refunded", "before", "after", "change"], "by": ["day", "country"], "period": ["2026-01-10", "2026-02-10"], "as_of": "2026-06-30"}
    check({**query, "fill": False}, sql.format(spine="", rows="r"))
    check(query, sql.format(spine=""",
             s AS (SELECT CAST(range AS DATE) d, k.c, coalesce(r.v, 0) v FROM range(DATE '2026-01-10', DATE '2026-02-11', INTERVAL 1 DAY)
                   CROSS JOIN (SELECT DISTINCT c FROM r) k LEFT JOIN r ON r.d = CAST(range AS DATE) AND r.c IS NOT DISTINCT FROM k.c)""", rows="s"))
    with pytest.raises(QueryError, match="goes along a date"):
        engine.compile({"formulas": {"p": "previous(revenue)"}, "measures": ["p"], "by": ["country"]})


def test_rank_within_keys_of_by_and_in_subtotal_rows(check, engine):
    """rank(x, country) ranks the channels of each country (SQL's PARTITION BY, DAX's RANK with PARTITIONBY); rank(-x) ranks
    the smallest first. In the subtotal rows of country the countries are ranked among each other, the rank within the parent (a country's subtotal ranked within itself would always be 1); the totals row is 1, as
    SQL's rank over the ROLLUP gives it."""
    check({"formulas": {"in_country": "rank(revenue, country)", "smallest": "rank(-revenue)"}, "measures": ["revenue", "in_country", "smallest"],
           "by": ["country", "channel"], "subtotals": ["country"], "totals": True, "as_of": "2026-06-30"},
          """WITH o AS (SELECT cu.country c, k.channel ch, o.amount FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns k USING (campaign_id)),
                  leaf AS (SELECT c, ch, sum(amount) v FROM o GROUP BY 1, 2),
                  sub AS (SELECT c, sum(amount) v FROM o GROUP BY 1)
             SELECT * FROM (
               SELECT c, ch, v, rank() OVER (PARTITION BY c ORDER BY v DESC), rank() OVER (ORDER BY v), false s, false t FROM leaf
               UNION ALL SELECT c, NULL, v, rank() OVER (ORDER BY v DESC), rank() OVER (ORDER BY v), true, false FROM sub
               UNION ALL SELECT NULL, NULL, sum(amount), 1, 1, true, true FROM o)
             ORDER BY t, c NULLS LAST, s, ch NULLS LAST""")
    with pytest.raises(QueryError, match="month is not a key of `by`"):
        engine.compile({"formulas": {"r": "rank(revenue, month)"}, "measures": ["r"], "by": ["country"]})
    with pytest.raises(QueryError, match="is not allowed"):
        engine.compile({"formulas": {"r": "rank(revenue, orders)"}, "measures": ["r"], "by": ["country"]})


def test_calculations_in_subtotal_rows_go_along_their_own_rows(check):
    """A subtotal row is the request by fewer keys, computed again, the calculations too: the running revenue of the
    months adds up every channel in the month rows, and of each channel in its own rows."""
    check({"formulas": {"cum": "running(revenue)"}, "measures": ["revenue", "cum"], "by": ["month", "channel"], "subtotals": ["month"], "as_of": "2026-06-30"},
          f"""WITH o AS (SELECT {M.format('o.order_date')} m, k.channel ch, o.amount FROM orders o LEFT JOIN campaigns k USING (campaign_id)),
                   leaf AS (SELECT m, ch, sum(amount) v FROM o GROUP BY 1, 2),
                   sub AS (SELECT m, sum(amount) v FROM o GROUP BY 1)
              SELECT * FROM (SELECT m, ch, v, sum(v) OVER (PARTITION BY ch ORDER BY m), false s FROM leaf
                             UNION ALL SELECT m, NULL, v, sum(v) OVER (ORDER BY m), true FROM sub)
              ORDER BY m, s, ch NULLS LAST""")


@pytest.mark.parametrize("formulas, message", [
    ({"f": "revenue; DROP TABLE orders"}, "not valid SQL"),
    ({"f": "(SELECT sum(amount) FROM orders)"}, "is not allowed"),
    ({"f": "amount * 2"}, "'amount' is not allowed"),
    ({"f": "revenue /* a comment */ + 1"}, "is not allowed"),
    ({"f": "revenue || 'x'"}, "is not allowed"),
    ({"f": "'big'"}, "big'\"? is not allowed"),
    ({"f": "cast(revenue AS INTEGER)"}, "is not allowed"),
    ({"f": "read_csv('secret.csv')"}, "is not allowed"),
    ({"f": "revenue@nope"}, "unknown modifier nope"),
    ({"revenue": "orders"}, "already a measure, dimension or modifier"),
    ({"paid": "orders"}, "already a measure, dimension or modifier"),
    ({"select": "orders"}, "a word of SQL"),
    ({"left": "orders"}, "a word of SQL"),
    # a word of the calculations: forecast(orders, 2, holt, ...) read `holt` as the formula, refused as a bad method (9 Dec 2026)
    ({"holt": "forecast(orders, 2, holt, 0.5, 0.2)"}, "a word of the calculations over the rows"),
    ({"Linear": "orders * 2", "f": "forecast(orders, 2, linear)"}, "a word of the calculations over the rows"),
    ({"mad": "orders"}, "a word of the calculations over the rows"),
    ({"a": "b + 1", "b": "a * 2"}, "refers to itself"),
    ({"f": 1}, "expected a mapping of name -> formula"),
])
def test_formulas_hold_only_arithmetic_over_measures(engine, formulas, message):
    """A request's formula comes from outside: only arithmetic and comparisons over measures and numbers reach the SQL,
    rebuilt by sqlglot; anything else is refused with what was found."""
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": formulas, "measures": ["revenue"]})


def test_values_of_a_dimension(con, backend):
    """The values of a dimension in its own table (a role reads its table), the most frequent first, a search case aside;
    on every database."""
    from maratus.compiler import values_sql
    engine = Engine.from_file(MODEL, dialect=backend.name)
    for name, search, limit, want in [
        ("country", None, 50, "SELECT country, count(*) FROM customers WHERE country IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1"),
        ("acq_channel", "PAI", 50, "SELECT channel, count(*) FROM campaigns WHERE channel ILIKE '%pai%' GROUP BY 1 ORDER BY 2 DESC, 1"),
        ("product", None, 2, "SELECT product_id, count(*) FROM events WHERE product_id IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 2")]:
        assert backend.query(values_sql(engine.model, name, search, limit, dialect=backend.name)) == con.execute(want).fetchall()


@pytest.mark.parametrize("name, search, limit, message", [
    ("nope", None, 50, "unknown dimension"), ("cohort_month", None, 50, "a calendar dimension"), ("orders_d7", None, 50, "filter it with between"),
    ("country", " ", 50, "search is a non-empty text"), ("country", None, 0, "limit is a whole number"),
])
def test_bad_values_are_refused(engine, name, search, limit, message):
    with pytest.raises(QueryError, match=message):
        engine.values(name, search, limit)


def test_the_model_as_markdown_for_a_system_prompt(engine, capsys):
    """Every measure, dimension and modifier, in the model's words, and the keys of a request; the command prints it."""
    from maratus.__main__ import main
    text = engine.describe()
    assert all(f"- `{name}`" in text for name in [*engine.model.measures, *engine.model.dimensions, *engine.model.modifiers])
    assert "- `revenue`: sum of amount in orders. Also called: sales, turnover. Answers: How much did we sell last month?" in text
    assert "- `country`. Also called: market. Values such as: DE, FR, US." in text and "- `DAY<n>+`: day n and every later day" in text
    assert "- `having`:" in text and "purchase.viewed (" not in text            # the measures are listed once
    assert main(["describe", str(MODEL)]) == 0 and capsys.readouterr().out == text


def test_words_for_an_assistant(engine):
    """Synonyms, example values and questions reach the catalog; a synonym names one thing only."""
    cat = engine.catalog()
    revenue = next(m for m in cat["measures"] if m["name"] == "revenue")
    country = next(d for d in cat["dimensions"] if d["name"] == "country")
    assert revenue["synonyms"] == ["sales", "turnover"] and revenue["questions"] == ["How much did we sell last month?"]
    assert country["examples"] == ["DE", "FR", "US"] and "synonyms" not in next(m for m in cat["measures"] if m["name"] == "orders")
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for where, key, value, why in [("measures", "orders", ["Sales"], "already names measure revenue"),
                                   ("dimensions", "status", ["country"], "already names dimension country"),
                                   ("measures", "orders", "sales", "a list of texts"), ("dimensions", "status", [True], "a list of values"),
                                   ("measures", "orders", [""], "a list of texts")]:
        bad = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
        bad[where][key] = {**bad[where][key], ("examples" if "values" in why else "synonyms"): value}
        with pytest.raises(ModelError, match=why):
            build(bad)
    assert build(raw).measures["revenue"].synonyms == ("sales", "turnover")


@pytest.mark.parametrize("having, message", [
    ({"order": {"between": [1, None]}}, "unknown measure 'order'; did you mean orders"),
    ({"revenue": {"between": ["a", None]}}, "compared with a number"),
    ({"revenue": True}, "compared with a number"),
    ({"revenue@nope": {"between": [1, None]}}, "nope"),
    ({"revenue": {"between": [5, 1]}}, "low end"),
    (["revenue"], "expected a mapping"),
])
def test_bad_having_is_refused(engine, having, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], "by": ["day"], "having": having})


@pytest.mark.parametrize("spec, message", [
    ({}, "expected values or a mapping"),
    ({"is": ["DE"]}, "expected values or a mapping"),
    ({"not": []}, "no values for 'not'"),
    ({"in": [None]}, "a value must be"),
    ({"not": [""]}, "a value must be"),
    ({"between": ["DE"]}, "between expects"),
    ({"between": [None, None]}, "between expects"),
    ({"between": ["US", "DE"]}, "low end"),
    ({"empty": "yes"}, "true or false"),
    ({"empty": True, "in": ["DE"]}, "leaves no value"),
])
def test_bad_filters_are_refused(engine, spec, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], "filters": {"country": spec}})


def test_filter_values_are_literals(con, engine):
    c = engine.compile({"measures": ["revenue"], "by": ["country"], "filters": {"country": ["D'E; DROP TABLE orders --"]}})
    assert "'D''E; DROP TABLE orders --'" in c.sql
    assert con.execute(c.sql).fetchall() == []
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == 5000


@pytest.mark.parametrize("query, message", [
    ({"measures": ["nope"]}, "unknown measure"),
    ({"measures": ["revenue@nope"]}, "unknown modifier"),
    ({"measures": ["revenue@D7@D14"]}, "another life window"),
    ({"measures": ["revenue@no_top1@core"]}, "already trimmed"),
    ({"measures": ["revenue@share"]}, "says in brackets what the share is of"),
    ({"measures": ["revenue@share(paid"]}, "cut at a comma"),
    ({"measures": ["revenue"], "by": ["nope"]}, "unknown dimension"),
    ({"measures": ["revenue"], "filters": {"nope": 1}}, "unknown dimension"),
    ({"measures": ["revenue"], "sort": ["orders", "desc"]}, "sort"),
    ({"measures": ["revenue"], "period": ["2026-02-01", "2026-01-01"]}, "later than"),
    ({"measures": ["revenue; DROP TABLE orders"]}, "unknown measure"),
    ({"measures": ["revenue"], "limit": "10; DROP"}, "limit"),
    ({"measures": ["revenue", "revenue"]}, "listed twice"),
    ({"measures": ["revenue@share(paid)@share(D7)"]}, "appear once"),
])
def test_bad_queries_are_refused(engine, query, message):
    with pytest.raises(QueryError, match=message):
        engine.compile(query)


def test_bad_models_are_refused():
    with pytest.raises(ModelError, match="unknown fact"):
        build({"measures": {"a": {"fact": "nope", "agg": "sum", "expr": "x"}}})
    with pytest.raises(ModelError, match="refers to itself"):
        from maratus import compile_query
        compile_query(build({"measures": {"a": {"expr": "b + 1"}, "b": {"expr": "a + 1"}}}), {"measures": ["a"]})
    with pytest.raises(ModelError, match="reserved"):
        build({"facts": {"f": {"date": "d"}}, "dimensions": {"x": {"table": "f"}}, "modifiers": {"D7": {"filters": {"x": 1}}}})


SHOP = {"facts": {"orders": {"date": "order_date"}}, "dimensions": {"status": {"table": "orders"}},
        "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"}}}


@pytest.mark.parametrize("extra, message", [
    ({"measures": {"aov": {"expr": "revenue / nullif(order, 0)"}}}, "unknown measure order"),
    ({"measures": {"aov": {"expr": "revenue / nullif(orders, 0"}}}, "not valid SQL"),
    ({"measures": {"aov": {"expr": "t.revenue / orders"}}}, "unknown measure revenue"),
    ({"measures": {"aov": {"expr": "revenue@nope / orders"}}}, "unknown modifier nope"),
    ({"measures": {"select": {"fact": "orders", "agg": "count"}}}, "SQL keyword"),
    ({"measures": {"a": {"expr": "b + 1"}, "b": {"expr": "orders + a"}}}, "refers to itself"),
    ({"modifiers": {"x": {"where": "{status} = = 1"}}}, "not valid SQL"),
    ({"modifiers": {"x": {"where": "{nope} = 1"}}}, "unknown dimension nope"),
    # a column of another table: nothing joins that table for this expression
    ({"dimensions": {"x": {"table": "orders", "expr": "date_trunc('month', customers.first_order_date)"}}}, "reads customers"),
    ({"measures": {"m": {"fact": "orders", "agg": "sum", "expr": "amount * campaigns.campaign_id"}}}, "reads campaigns"),
    ({"measures": {"m": {"fact": "orders", "agg": "count", "where": "customers.country = 'DE'"}}}, "reads customers"),
    ({"modifiers": {"x": {"where": "orders.amount > 0 AND {status} = 'completed'"}}}, "reads orders"),
    # a value read through a dimension: one the model has, one the fact reaches
    ({"measures": {"x": {"fact": "orders", "agg": "sum", "expr": "amount * {nope}"}}}, r"measure x: expr: unknown dimension nope"),
    ({"tables": {"customers": {"key": "customer_id"}}, "dimensions": {"country": {"table": "customers"}},
      "measures": {"x": {"fact": "orders", "agg": "sum", "expr": "amount * ({country} = 'DE')"}}}, r"measure x: expr reads \{country\}, and orders has no link"),
    ({"dimensions": {"y": {"table": "orders", "expr": "{country} || status"}}}, r"dimension y: expr reads \{country\}"),
])
def test_formulas_are_checked_when_the_model_is_loaded(extra, message):
    raw = {k: dict(v) for k, v in SHOP.items()}
    for section, items in extra.items():
        raw.setdefault(section, {}).update(items)
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_invalid_sql_in_a_base_measures_expr_is_a_model_error_that_names_it():
    raw = {k: dict(v) for k, v in SHOP.items()}
    raw["measures"]["revenue"] = {"fact": "orders", "agg": "sum", "expr": "amount); DROP TABLE x; --"}
    with pytest.raises(ModelError) as e:
        build(raw)
    assert str(e.value) == "measure revenue: expr: not valid SQL: 'amount); DROP TABLE x; --'"


def test_formulas_are_read_as_sql_not_as_text(con):
    from maratus import Engine
    raw = {k: dict(v) for k, v in SHOP.items()}
    raw["measures"].update({
        "quoted": {"expr": "CASE WHEN length('a revenue') = 9 THEN revenue END"},                  # a name inside a string
        "called": {"expr": "round(revenue, 2) + abs(orders) - orders"},                               # functions, not measures
    })
    raw["modifiers"] = {"literal": {"where": "{status} IS NOT NULL AND length('{status}') = 8"}}     # a placeholder inside a string
    engine = Engine(build(raw), con=con)
    got = engine.run({"measures": ["quoted", "called", "revenue@literal", "revenue"]}).rows[0]
    assert got[0] == pytest.approx(got[3]) and got[1] == pytest.approx(round(got[3], 2)) and got[2] == pytest.approx(got[3])


def test_an_expression_may_name_its_own_table(con):
    from maratus import Engine
    raw = {k: dict(v) for k, v in SHOP.items()}
    raw["dimensions"]["status_q"] = {"table": "orders", "expr": "upper(orders.status)"}
    raw["measures"]["revenue_q"] = {"fact": "orders", "agg": "sum", "expr": "orders.amount", "where": "orders.amount > 0"}
    engine = Engine(build(raw), con=con)
    a = engine.run({"measures": ["revenue_q"], "by": ["status_q"]}).rows
    b = [(x.upper(), y) for x, y in engine.run({"measures": ["revenue"], "by": ["status"]}).rows]
    assert len(a) == len(b) and all(x[0] == y[0] and x[1] == pytest.approx(y[1]) for x, y in zip(a, b))


ENTITY = {"table": "customers", "key": "customer_id", "anchor": "first_order_date"}


@pytest.mark.parametrize("raw, message", [
    ({"tables": {"a": {"table": "campaigns", "key": "id"}, "b": {"table": "a", "key": "id"}}}, "itself a role"),
    ({"tables": {"a": {"table": "campaigns"}}}, "a role needs `key`"),
    ({"entity": {**ENTITY, "joins": {"campaigns": "acq_campaign_id"}}}, "no key in `tables`"),
    ({"tables": {"campaigns": {"key": "campaign_id"}}, "entity": {**ENTITY, "joins": {"campaigns": "acq_campaign_id"}},
      "facts": {"orders": {"date": "order_date", "entity": "customer_id", "joins": {"campaigns": "campaign_id"}}}}, "reached both"),
    ({"tables": {"customers": {"key": "customer_id"}}, "entity": ENTITY,
      "facts": {"orders": {"date": "order_date", "entity": "customer_id", "joins": {"customers": "campaign_id"}}}}, "reached both"),
    ({"tables": {"orders": {"key": "order_id"}}, "facts": {"orders": {"date": "order_date", "joins": {"orders": "order_id"}}}}, "its own table"),
])
def test_bad_roles_are_refused(raw, message):
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_run_returns_rows_and_show_prints_a_table(con, capsys):
    from conftest import MODEL

    from maratus import Engine
    engine = Engine.from_file(MODEL, con=con)
    query = {"measures": ["revenue", "aov@paid", "spend"], "by": ["country"]}
    result = engine.run(query)
    assert result.columns == ("country", "revenue", "aov@paid", "spend") and len(result) == 4
    assert [r["country"] for r in result] == ["DE", "FR", "US", None] and result.dicts()[0]["spend"] is None
    sent = engine.compile(query)       # the statement run sends: the answer with its parts' orphan counts (orphans.py)
    assert result.sql == (sent.probe.sql if sent.probe is not None else sent.sql) and "no link to country" in result.notes[0]
    engine.show(query)
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["country", "revenue", "aov@paid", "spend"] and out[2].startswith("DE") and out[2].endswith("—")
    assert out[-1].startswith("note: spend: empty")
    engine.show({"measures": ["revenue"], "by": ["day"]}, max_rows=3)
    assert "more rows" in capsys.readouterr().out
    assert "<table>" in result._repr_html_()


def test_a_decimal_prints_with_separators_as_a_double():
    """A marketplace and a bank: a DECIMAL sum printed as 13494400.74 next to a count printed as 98,207."""
    from decimal import Decimal

    from maratus.result import Result
    out = Result(columns=("gmv", "orders"), rows=((Decimal("13494400.744"), 98207), (None, 5))).text().splitlines()
    assert out[2].split() == ["13,494,400.74", "98,207"] and out[3].split() == ["—", "5"] and out[3].startswith(" ")


def test_an_answer_as_json(con):
    """Columns with their role and type, dates as ISO text, NaN and Decimal as JSON can hold them, the notes (spend is
    empty by country and has a value in the totals row)."""
    import datetime as dt
    import json
    import math
    from decimal import Decimal

    from conftest import MODEL

    from maratus import Engine, Result
    engine = Engine.from_file(MODEL, con=con)
    data = json.loads(engine.run({"measures": ["revenue", "spend"], "by": ["month", "country"], "totals": True}).json())
    assert data["columns"] == [{"name": "month", "role": "key", "type": "date"}, {"name": "country", "role": "key", "type": "string"},
                               {"name": "revenue", "role": "measure", "type": "number"}, {"name": "spend", "role": "measure", "type": "number"},
                               {"name": "is_total", "role": "total", "type": "boolean"}]
    assert data["rows"][0][:2] == ["2026-01-01", "DE"] and data["rows"][-1][-1] is True and data["notes"][0]["code"] == "NO_LINK" and "no link to country" in data["notes"][0]["text"]
    odd = Result(("day", "x", "y"), ((dt.datetime(2026, 1, 1, 12), Decimal("1.5"), math.nan),), keys=("day",)).to_dict()
    assert odd["rows"] == [["2026-01-01T12:00:00", 1.5, None]] and [c["type"] for c in odd["columns"]] == ["timestamp", "number", "number"]



def test_an_answer_as_parquet_keeps_its_types_and_notes(con, tmp_path):
    """Read back by DuckDB: the same rows, dates as dates, and the notes (spend has no link to country) in the metadata."""
    import json

    import pyarrow.parquet as pq
    from conftest import MODEL

    from maratus import Engine
    result = Engine.from_file(MODEL, con=con).run({"measures": ["revenue", "spend"], "by": ["month", "country"], "totals": True})
    result.to_parquet(tmp_path / "answer.parquet")
    path = str(tmp_path / "answer.parquet").replace("\\", "/")
    back = con.execute(f"SELECT * FROM read_parquet('{path}')")
    assert [d[0] for d in back.description] == list(result.columns)
    assert [tuple(r) for r in back.fetchall()] == list(result.rows)
    types = dict(con.execute(f"SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM read_parquet('{path}'))").fetchall())
    assert types["month"] == "DATE" and types["country"] == "VARCHAR" and types["is_total"] == "BOOLEAN"
    meta = json.loads(pq.read_schema(tmp_path / "answer.parquet").metadata[b"maratus"])
    assert meta["notes"] == [{"code": n.code, "text": n} for n in result.notes] and "no link to country" in meta["notes"][0]["text"]
    assert meta["keys"] == ["month", "country"] and meta["sql"] == result.sql


def read_xlsx(path) -> dict[str, list[list[tuple]]]:
    """Sheets of a workbook read with the standard library: each cell as (value, number format, bold)."""
    import re
    import xml.etree.ElementTree as ET
    import zipfile
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as z:
        strings = ["".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        st = ET.fromstring(z.read("xl/styles.xml"))
        codes = {f.get("numFmtId"): f.get("formatCode") for f in st.iterfind("m:numFmts/m:numFmt", ns)}
        bold = [f.find("m:b", ns) is not None for f in st.iterfind("m:fonts/m:font", ns)]
        xfs = [(codes.get(x.get("numFmtId"), ""), bold[int(x.get("fontId"))]) for x in st.iterfind("m:cellXfs/m:xf", ns)]
        book = ET.fromstring(z.read("xl/workbook.xml"))
        out = {}
        for k, sheet in enumerate(book.iterfind("m:sheets/m:sheet", ns), start=1):
            rows = []
            for r in ET.fromstring(z.read(f"xl/worksheets/sheet{k}.xml")).iterfind("m:sheetData/m:row", ns):
                cells = []
                for c in r.iterfind("m:c", ns):
                    col = sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(re.match(r"[A-Z]+", c.get("r"))[0]))) - 1
                    cells += [(None, "", False)] * (col - len(cells))
                    v, t = c.findtext("m:v", None, ns), c.get("t")
                    value = None if v is None else strings[int(v)] if t == "s" else v == "1" if t == "b" else float(v)
                    cells.append((value, *xfs[int(c.get("s", 0))]))
                rows.append(cells)
            out[sheet.get("name")] = rows
    return out


def test_an_answer_as_xlsx_keeps_its_types_and_notes(con, tmp_path):
    """Dates are dates of Excel, numbers are numbers, empty is an empty cell, the totals row is bold; the notes, the
    request and the SQL are on the second sheet."""
    import datetime as dt

    from conftest import MODEL

    from maratus import Engine
    request = {"measures": ["revenue", "spend"], "by": ["month", "country"], "totals": True}
    result = Engine.from_file(MODEL, con=con).run(request)
    result.to_xlsx(tmp_path / "answer.xlsx")
    book = read_xlsx(tmp_path / "answer.xlsx")
    sheet = book["answer"]
    assert [c[0] for c in sheet[0]] == list(result.columns) and all(c[2] for c in sheet[0])
    assert len(sheet) == len(result.rows) + 1
    for cells, row in zip(sheet[1:-1], result.rows[:-1]):
        month, country, revenue, spend, total = (*(c[0] for c in cells), *(None,) * (5 - len(cells)))
        assert cells[0][1] == "yyyy-mm-dd" and month == (row[0] - dt.date(1899, 12, 30)).days
        assert country == row[1] and revenue == pytest.approx(float(row[2])) and spend is None and total is False
        assert not any(c[2] for c in cells)
    last = sheet[-1]
    assert last[0][0] is None and last[3][0] == pytest.approx(float(result.rows[-1][3])) and last[4][0] is True
    assert all(c[2] for c in last)
    notes = [c[0][0] for c in book["notes"] if c]
    assert notes[:2] == ["notes", result.notes[0]] and "no link to country" in notes[1]
    assert '"totals": true' in notes[notes.index("request") + 1]
    assert notes[notes.index("sql") + 1:] == result.sql.splitlines()

def test_a_bracket_of_days_of_life_is_read_by_its_label(con, engine, tmp_path):
    """The key of a bracket stays its first day (1), so that the rows sort and `running` goes along them; people read
    "1-6" (Amplitude's custom brackets, Looker's tiers): in the answer's column metadata, the text table, the Excel cell
    (the number 1 shown through a number format "1-6", so sorting and filtering go by the number), the Parquet metadata,
    the catalog and the description of the model. A step of n days needs no label (the second fortnight)."""
    import json

    import pyarrow.parquet as pq
    from conftest import MODEL

    from maratus import Engine
    from maratus.catalog import markdown
    labels = [{"value": 0, "label": "0"}, {"value": 1, "label": "1-6"}, {"value": 7, "label": "7-29"}, {"value": 30, "label": "30+"}]
    result = Engine.from_file(MODEL, con=con).run({"measures": ["buyers"], "by": ["cohort_month", "life_bracket"], "as_of": "2026-04-30", "totals": True})
    assert [r[1] for r in result.rows[:4]] == [0, 1, 7, 30]                     # the rows keep the key
    columns = result.to_dict()["columns"]
    assert columns[1] == {"name": "life_bracket", "role": "key", "type": "number", "labels": labels}
    assert all("labels" not in c for c in [columns[0], *columns[2:]])
    assert [line.split()[1] for line in result.text().splitlines()[2:6]] == ["0", "1-6", "7-29", "30+"]
    result.to_xlsx(tmp_path / "answer.xlsx")
    sheet = read_xlsx(tmp_path / "answer.xlsx")["answer"]
    assert [(c[1][0], c[1][1]) for c in sheet[1:5]] == [(0.0, '"0"'), (1.0, '"1-6"'), (7.0, '"7-29"'), (30.0, '"30+"')]
    assert sheet[-1][1][0] is None and sheet[-1][-1][2]                           # the totals row: no key, bold
    result.to_parquet(tmp_path / "answer.parquet")
    assert json.loads(pq.read_schema(tmp_path / "answer.parquet").metadata[b"maratus"])["labels"] == {"life_bracket": [[0, "0"], [1, "1-6"], [7, "7-29"], [30, "30+"]]}
    plain = Engine.from_file(MODEL, con=con).run({"measures": ["buyers"], "by": ["cohort_month", "life_fortnight"], "as_of": "2026-04-30"})
    assert all("labels" not in c for c in plain.to_dict()["columns"]) and not plain.labels
    steps = {s["name"]: s for s in engine.catalog()["steps"]}
    assert steps["life_bracket"] == {"name": "life_bracket", "brackets": labels} and steps["life_fortnight"] == {"name": "life_fortnight", "days": 14}
    assert steps["life_week"] == {"name": "life_week", "days": 7}
    assert "- `life_bracket`: brackets of days of life, 0 = day 0, 1 = days 1-6, 7 = days 7-29, 30 = days 30+" in markdown(engine.model)


def test_engine_without_a_connection_reads_files(con, tmp_path):
    from conftest import MODEL

    from maratus import Engine
    tables = {}
    for t in ("orders", "customers", "campaigns", "ad_spend"):
        con.execute(f"COPY {t} TO '{tmp_path / t}.parquet' (FORMAT parquet)")
        tables[t] = f"read_parquet('{tmp_path / t}.parquet')"
    got = Engine.from_file(MODEL, tables=tables).run({"measures": ["revenue", "orders"]}).rows
    assert got == tuple(con.execute("SELECT sum(amount), count(*) FROM orders").fetchall())
    # a role reads the file of its table
    q = {"measures": ["revenue", "new_customers"], "by": ["acq_channel"]}
    from_files, from_con = Engine.from_file(MODEL, tables=tables).run(q).rows, Engine.from_file(MODEL, con=con).run(q).rows
    assert [(ch, n) for ch, _, n in from_files] == [(ch, n) for ch, _, n in from_con]
    assert [r for _, r, _ in from_files] == pytest.approx([r for _, r, _ in from_con])


def test_columnar_answers(con):
    from conftest import MODEL

    from maratus import Engine
    engine = Engine.from_file(MODEL, con=con)
    query = {"measures": ["revenue", "orders"], "by": ["status"]}
    rows = engine.run(query).rows
    df = engine.df(query)
    assert list(df.columns) == ["status", "revenue", "orders"] and [tuple(r) for r in df.itertuples(index=False)] == list(rows)
    assert engine.pl(query).rows() == list(rows)
    assert engine.arrow(query).num_rows == 2
    arrays = engine.numpy(query)
    assert arrays["revenue"].sum() == pytest.approx(sum(r[1] for r in rows))
    assert engine.run(query).df().equals(df) and engine.run(query).pl().rows() == list(rows)


def test_run_on_every_database(con, backend):
    from conftest import MODEL

    from maratus import Engine
    connection = con if backend.name == "duckdb" else getattr(backend.other, "con", None) or backend.other.client
    query = {"measures": ["revenue", "arpu@D7"], "by": ["acq_channel"], "as_of": "2026-03-20"}
    got = Engine.from_file(MODEL, con=connection, dialect=backend.name).run(query)
    want = Engine.from_file(MODEL, con=con).run(query)
    assert got.columns == want.columns and [r[0] for r in got.rows] == [r[0] for r in want.rows]
    assert [float(v) for r in got.rows for v in r[1:]] == pytest.approx([float(v) for r in want.rows for v in r[1:]])
    if backend.name != "duckdb":
        with pytest.raises(ValueError, match="columnar"):
            Engine.from_file(MODEL, con=connection, dialect=backend.name).df(query)


def test_check_agrees_with_the_tables_on_every_database(con, backend):
    """The shop's only note: orders in a currency without a rate in force (GBP has none, EUR none before 5 January)."""
    from conftest import MODEL, rates_note

    from maratus import Engine
    connection = con if backend.name == "duckdb" else getattr(backend.other, "con", None) or backend.other.client
    report = Engine.from_file(MODEL, con=connection, dialect=backend.name).check()
    assert report.ok and report.notes == (rates_note(con),), report


def test_a_breakdown_by_life_without_cohorts_says_why_it_is_short(engine):
    """A hospital: by life_day with no cohort bounds only day 0 is shown, by life_month nothing: now with a note."""
    codes = lambda q: [n.code for n in engine.compile(q).notes]
    assert "LIFE_UNBOUNDED" in codes({"measures": ["revenue"], "by": ["life_month"], "as_of": "2026-12-31"})
    for bound in ({"cohort": ["2026-01-01", "2026-05-31"]}, {"period": ["2026-01-01", "2026-05-31"]}, {"by": ["cohort_month", "life_month"]}):
        assert "LIFE_UNBOUNDED" not in codes({"measures": ["revenue"], "by": ["life_month"], "as_of": "2026-12-31", **bound})


def test_a_comma_of_yaml_cutting_a_value_says_to_quote_it(engine):
    """HR, a music service, a hospital: `[a, a@last(7, day)]` and `{description: one, two}` in YAML split at the comma."""
    with pytest.raises(QueryError, match=r"cut at a comma; in a YAML list write it in quotes") as e:
        engine.compile({"measures": ["revenue", "revenue@last(7", "day)"]})
    assert e.value.suggestion is None
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8").replace("  aov: {expr: \"revenue / nullif(orders, 0)\"}",
                                                                   "  aov: {expr: \"revenue / nullif(orders, 0)\", description: revenue, per order}"))
    with pytest.raises(ModelError, match=r"unknown key 'per order'.*write it in quotes"):
        build(raw)
    # the store model of 12 Dec 2026: the part after the comma has no space (`description: hour of the day, 0-23`)
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8").replace("  aov: {expr: \"revenue / nullif(orders, 0)\"}",
                                                                   "  aov: {expr: \"revenue / nullif(orders, 0)\", description: per order, 0-23}"))
    with pytest.raises(ModelError, match=r"unknown key '0-23'.*write it in quotes"):
        build(raw)


def test_check_reads_a_placeholder_as_a_value_of_its_type(con):
    """A bank and a hospital: `{dimension} + INTERVAL` in a `where` failed in check (an untyped NULL) and ran in every request."""
    import yaml
    from conftest import MODEL

    from maratus import Engine
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["first_day"] = {"table": "customers", "expr": "first_order_date"}
    raw["measures"]["first_week_orders"] = {"fact": "orders", "agg": "count", "where": "order_date < {first_day} + INTERVAL 7 DAY"}
    engine = Engine(build(raw), con=con)
    assert engine.check().ok, engine.check()
    got = engine.run({"measures": ["first_week_orders"]}).rows[0][0]
    want = con.execute("SELECT count(*) FROM orders JOIN customers USING (customer_id) WHERE order_date < first_order_date + INTERVAL 7 DAY").fetchone()[0]
    assert got == want


def test_check_finds_what_is_wrong(con):
    import yaml
    from conftest import MODEL

    from maratus import Engine
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["channel"]["expr"] = "chanel"                                  # a typo
    raw["measures"]["bad_sum"] = {"fact": "orders", "agg": "sum", "expr": "status"}  # sum of text
    tables = {"campaigns": "(SELECT * FROM campaigns UNION ALL SELECT * FROM campaigns WHERE campaign_id <= 2)",  # repeated keys
              "customers": "(SELECT * FROM customers WHERE customer_id > 5)",                                       # unknown customers
              "ad_spend": "no_such_table"}
    report = Engine(build(raw), tables, con=con).check()
    unknown = con.execute("SELECT count(*) FROM orders WHERE customer_id <= 5").fetchone()[0]
    text = str(report)
    assert not report.ok and len(report.problems) == 4, text
    assert "table ad_spend (no_such_table) cannot be read" in text
    assert "column chanel, read by dimension channel, is not there" in text
    assert "measure bad_sum: fails" in text
    assert "table campaigns: 2 rows repeat a value of the key campaign_id" in text
    events = con.execute("SELECT count(*) FROM events WHERE customer_id <= 5").fetchone()[0]
    note = ("fact {}: {:,} rows have a customer_id with no row in customers; they belong to no cohort "
            "and are left out of life windows and cohort breakdowns")
    count = {t: con.execute(f"SELECT count(*) FROM {t} WHERE customer_id <= 5").fetchone()[0] for t in ("subscriptions", "tickets", "wallet", "checkouts")}
    assert report.notes == (note.format("orders", unknown), note.format("events", events), *(note.format(t, n) for t, n in count.items()),
                            rates_note(con)), text


def test_catalog_says_which_breakdowns_a_measure_has():
    """A dimension is listed for a measure exactly when breaking the measure down by it leaves nothing empty."""
    import yaml
    from conftest import MODEL

    from maratus import Engine
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"completed_spend": {"fact": "spend", "agg": "sum", "expr": "cost", "where": "{status} = 'completed'"},  # never reachable
                        "de_cac": {"expr": "spend@de / nullif(new_customers, 0)"},                                         # spend has no country
                        "trimmed_cac": {"expr": "spend / nullif(new_customers@no_whales@acq_paid, 0)"}}
    engine = Engine(build(raw))
    c = engine.catalog()
    measures = {m["name"]: m for m in c["measures"]}
    assert measures["arpu"]["base_measures"] == ["revenue", "new_customers"] and measures["arpu"]["dimensions"] == ["acq_channel", "acq_agency", "segment", "country", "orders_d7",
                                                                                                             "customer_aov", "plan_then", "plan_before", "tier_then", "wallet_then"]
    assert {d["name"]: d["facts"] for d in c["dimensions"]}["channel"] == ["orders", "spend", "events"]
    assert measures["completed_spend"]["dimensions"] == measures["de_cac"]["dimensions"] == []
    assert (measures["weakest_country"]["kind"], measures["weakest_country"]["per"], measures["weakest_country"]["base_measures"]) ==         ("nested", "country", ["revenue"])
    for name, m in measures.items():
        for d in engine.model.dimensions:
            empty = any("empty" in n for n in engine.compile({"measures": [name], "by": [d]}).notes)
            assert empty == (d not in m["dimensions"]), (name, d)


def test_explain_breaks_a_reference_down(engine):
    text = engine.explain("roas@D7@no_whales")
    assert text.splitlines()[0] == "roas@D7@no_whales = (revenue@D7@no_whales / NULLIF(spend@D7, 0))"
    assert ("revenue@D7@no_whales: sum of amount in orders; days 0..6 of each entity's life, cohorts that lived 7 days by as_of; "
            "without the entities above the 0.99 quantile of revenue@D7 in each row of the breakdown") in text
    assert "spend@D7: sum of cost in spend; days old enough for 7 days by as_of" in text
    assert "note: spend: not trimmed by no_whales, because spend has no entity" in text
    assert "buyers@DAY6: count of distinct customer_id in orders; day 6 of" in engine.explain("retention@DAY6")
    assert "revenue@shift(-2, week): sum of amount in orders; rows 2 weeks earlier, counted in the row of the current period"         in engine.explain("revenue@shift(-2, week)")
    assert "revenue@total(country)@ignore(country): sum of amount in orders; not broken down by country; the request's filters on "            "country do not apply" in engine.explain("revenue@ignore(country)@total(country)")
    assert "one value for every row of the breakdown" in engine.explain("revenue@total")
    assert "revenue@last(7, day): sum of amount in orders; the 7 days up to the last day of each row" in engine.explain("revenue@last(7, day)")
    assert "from the start of the month up to the last day of each row" in engine.explain("revenue@to_date(month)")
    assert ("median_customer@D7: median over every entity of: sum of amount in orders; days 0..6 of each entity's life"
            in engine.explain("median_customer@D7"))
    assert "min over every value of country of: sum of amount in orders; paid: channel in (paid)" in engine.explain("weakest_country@paid")


def test_total_counts_a_measure_outside_some_dimensions_of_the_breakdown(check):
    """Revenue of a country, of all countries in the month, of everything: the second and third repeat in every row."""
    check({"measures": ["revenue", "revenue@total(country)", "revenue@total"], "by": ["month", "country"]},
          f"""WITH r AS (SELECT {M.format('o.order_date')} AS m, cu.country, sum(o.amount) AS v
                         FROM orders o LEFT JOIN customers cu USING (customer_id) GROUP BY 1, 2),
                  mm AS (SELECT {M.format('order_date')} AS m, sum(amount) AS v FROM orders GROUP BY 1)
             SELECT r.m, r.country, r.v, mm.v, (SELECT sum(amount) FROM orders) FROM r JOIN mm USING (m) ORDER BY 1, 2 NULLS LAST""")


def test_total_alone_takes_the_rows_of_the_measure_without_it(check):
    """No other measure gives the rows: they are the countries revenue has, each with the revenue of all of them."""
    check({"measures": ["revenue@total(country)"], "by": ["country"]},
          """SELECT DISTINCT cu.country, (SELECT sum(amount) FROM orders) FROM orders o LEFT JOIN customers cu USING (customer_id)
             ORDER BY 1 NULLS LAST""")


def test_ignore_lifts_a_filter_of_the_request_for_one_measure(check):
    """Revenue of customers without a country, of all customers, and ad spend, which has no country: the filter does not
    reach it. The rows are the days of the filtered revenue, not every day with orders."""
    check({"measures": ["revenue", "revenue@ignore(country)", "spend@ignore(country)"], "by": ["day"],
           "filters": {"country": {"empty": True}}},
          """WITH a AS (SELECT o.order_date AS d, sum(o.amount) FILTER (WHERE cu.country IS NULL) AS none, sum(o.amount) AS every
                        FROM orders o LEFT JOIN customers cu USING (customer_id) GROUP BY 1),
                  s AS (SELECT day AS d, sum(cost) AS v FROM ad_spend GROUP BY 1)
             SELECT a.d, a.none, a.every, s.v FROM a LEFT JOIN s USING (d) WHERE a.none IS NOT NULL ORDER BY 1""")


def test_total_and_ignore_together_give_the_share_of_a_filtered_country(check):
    """With the country filtered and broken down, its share of all countries needs both: total(country) and ignore(country)."""
    check({"measures": ["revenue", "revenue@total(country)@ignore(country)", "buyers@total(country)"], "by": ["country"],
           "filters": {"country": ["DE", "FR"]}},
          """SELECT cu.country, sum(o.amount), (SELECT sum(amount) FROM orders),
                    (SELECT count(DISTINCT o2.customer_id) FROM orders o2 JOIN customers c2 USING (customer_id) WHERE c2.country IN ('DE', 'FR'))
             FROM orders o JOIN customers cu USING (customer_id) WHERE cu.country IN ('DE', 'FR') GROUP BY 1 ORDER BY 1""")


def test_by_breaks_a_measure_down_only_by_the_dimensions_it_names(check):
    """`@by(country)` in a breakdown by country and channel is the country's measure in each of its channels' rows
    (Malloy's all(x, country), Cube's keep_only): a distinct count counted over the country, outliers ranked among its
    customers. A dimension it names that `by` has not (status) changes nothing, so a model's formula can name it; two
    of them keep what both keep."""
    check({"measures": ["revenue", "revenue@by(country)", "buyers@by(country, channel)@by(country, status)", "revenue@no_whales@by(country)"],
           "by": ["country", "channel"]},
          """WITH r AS (SELECT cu.country AS c, ca.channel AS ch, o.customer_id, o.amount FROM orders o JOIN customers cu USING (customer_id)
                        LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id),
                  s AS (SELECT c, customer_id, sum(amount) AS s FROM r GROUP BY ALL),
                  q AS (SELECT c, quantile_cont(s, 0.99) AS q FROM s GROUP BY ALL),
                  w AS (SELECT s.c, sum(s.s) FILTER (WHERE s.s <= q.q) AS v FROM s JOIN q ON q.c IS NOT DISTINCT FROM s.c GROUP BY s.c),
                  k AS (SELECT c, count(DISTINCT customer_id) AS b, sum(amount) AS v FROM r GROUP BY c)
             SELECT r.c, r.ch, sum(r.amount), any_value(k.v), any_value(k.b), any_value(w.v)
             FROM r JOIN k ON k.c IS NOT DISTINCT FROM r.c JOIN w ON w.c IS NOT DISTINCT FROM r.c
             GROUP BY r.c, r.ch ORDER BY 1 NULLS LAST, 2 NULLS LAST""", notes=1)


def test_ignore_period_counts_the_whole_history_next_to_the_period(check):
    """Revenue and buyers of February next to every order up to the data's end, by country; the share of February in
    it; a 7-day window that ends on as_of, not on the last day of `period`; the 7-day revenue of cohorts of any day,
    trimmed among all of them. The rows stay those of the period's revenue."""
    feb = "o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'"
    check({"measures": ["revenue", "revenue@ignore(period)", "buyers@ignore(period)", "revenue@share(ignore(period))",
                        "revenue@last(7, day)@ignore(period)", "revenue@D7@no_whales@ignore(period)"],
           "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF},
          f"""WITH d7 AS (SELECT cu.country AS c, o.customer_id, sum(o.amount) AS s FROM orders o JOIN customers cu USING (customer_id)
                          WHERE cu.{MATURE7} AND o.order_date - cu.first_order_date < 7 GROUP BY ALL),
                  q AS (SELECT c, quantile_cont(s, 0.99) AS q FROM d7 GROUP BY ALL),
                  w AS (SELECT d7.c, sum(d7.s) FILTER (WHERE d7.s <= q.q) AS v FROM d7 JOIN q ON q.c IS NOT DISTINCT FROM d7.c GROUP BY d7.c)
             SELECT cu.country, sum(o.amount) FILTER (WHERE {feb}), sum(o.amount), count(DISTINCT o.customer_id),
                    sum(o.amount) / sum(o.amount) FILTER (WHERE {feb}),
                    sum(o.amount) FILTER (WHERE o.order_date BETWEEN DATE '{AS_OF}' - 6 AND DATE '{AS_OF}'), any_value(w.v)
             FROM orders o JOIN customers cu USING (customer_id) LEFT JOIN w ON w.c IS NOT DISTINCT FROM cu.country
             GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=["NOT_RANKED", "YOUNG_COHORTS"])


def test_period_is_a_reserved_name():
    with pytest.raises(ModelError, match="reserved"):
        build({**SHOP, "dimensions": {**SHOP["dimensions"], "period": {"table": "orders", "expr": "status"}}})


@pytest.mark.parametrize("ref, message", [
    ("revenue@total()", "expected dimension names"),
    ("revenue@ignore", "name the dimensions"),
    ("revenue@by", "name the dimensions to break"),
    ("revenue@by(nope)", "nope is not a dimension"),
    ("revenue@total(nope)", "nope is not a dimension"),
    ("revenue@ignore(month)", "filters take no calendar"),
])
def test_bad_scopes_are_refused(engine, ref, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": [ref], "by": ["month"]})


def test_a_model_with_a_bad_scope_is_refused():
    with pytest.raises(ModelError, match="nope is not a dimension"):
        build({**SHOP, "measures": {**SHOP["measures"], "x": {"expr": "revenue / revenue@total(nope)"}}})
    with pytest.raises(ModelError, match="reserved"):
        build({**SHOP, "modifiers": {"ignore": {"filters": {"country": ["DE"]}}}})


def test_nested_measures_count_per_customer_first(check):
    """The average number of campaigns per customer is not campaigns / buyers; the median customer is not the median order."""
    check({"measures": ["campaigns_per_customer", "median_customer", "median_order"], "by": ["month"]},
          f"""WITH c AS (SELECT {M.format('order_date')} AS m, customer_id, count(DISTINCT campaign_id) AS n, sum(amount) AS s
                         FROM orders GROUP BY 1, 2),
                  o AS (SELECT {M.format('order_date')} AS m, quantile_cont(amount, 0.5) AS q FROM orders GROUP BY 1)
             SELECT c.m, avg(c.n), quantile_cont(c.s, 0.5), any_value(o.q) FROM c JOIN o USING (m) GROUP BY 1 ORDER BY 1""")


def test_nested_measures_take_the_context_and_skip_rows_without_a_group(check):
    """The median customer of the first 30 days by acquisition channel; the weakest country leaves out customers without one."""
    check({"measures": ["median_customer@D30", "weakest_country"], "by": ["acq_channel"], "as_of": AS_OF},
          f"""WITH c AS (SELECT cu.customer_id, ca.channel, cu.first_order_date FROM customers cu
                         JOIN campaigns ca ON ca.campaign_id = cu.acq_campaign_id WHERE cu.first_order_date <= DATE '{AS_OF}' - 29),
                  s AS (SELECT c.channel, o.customer_id, sum(o.amount) AS v FROM orders o JOIN c USING (customer_id)
                        WHERE o.order_date BETWEEN c.first_order_date AND c.first_order_date + 29 GROUP BY 1, 2),
                  k AS (SELECT ca.channel, cu.country, sum(o.amount) AS v FROM orders o JOIN customers cu USING (customer_id)
                        JOIN campaigns ca ON ca.campaign_id = cu.acq_campaign_id WHERE cu.country IS NOT NULL GROUP BY 1, 2)
             SELECT s.channel, quantile_cont(s.v, 0.5), (SELECT min(v) FROM k WHERE k.channel = s.channel) FROM s GROUP BY 1 ORDER BY 1""", notes=["YOUNG_COHORTS"])


@pytest.mark.parametrize("measure, message", [
    ({"agg": "median", "of": "spend", "per": "entity"}, "spend has no entity"),
    ({"agg": "avg", "of": "roas", "per": "entity"}, "spend has no entity"),                       # a formula over a fact without one
    ({"agg": "avg", "of": "x", "per": "entity"}, "refers to itself"),
    ({"agg": "avg", "of": "revenue@share(paid)", "per": "entity"}, "makes a ratio"),
    ({"agg": "avg", "of": "revenue", "per": "nope"}, "not entity, a dimension, a calendar period"),
    ({"agg": "avg", "of": "spend", "per": "country"}, "spend has no link to it"),
    ({"agg": "count_distinct", "of": "revenue", "per": "entity"}, "agg must be one of"),
    ({"agg": "avg", "of": "revenue", "per": "entity", "fact": "orders"}, r"has both fact .* and of .*one of them"),
    ({"agg": "avg", "of": "revenue@nope", "per": "entity"}, "unknown modifier"),
])
def test_bad_nested_measures_are_refused(measure, message):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["x"] = measure
    raw["measures"] |= {"per_customer": {"expr": "median_customer / 2"}}
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_a_measure_cannot_be_of_a_fact_and_of_a_measure():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["x"] = {"fact": "orders", "agg": "sum", "expr": "amount", "of": "revenue"}
    with pytest.raises(ModelError) as e:
        build(raw)
    assert str(e.value) == ("measure x: has both fact (a measure of a fact) and of (a measure over another measure's values): "
                            "it takes one of them")



@pytest.mark.parametrize("path, value, message", [
    (("measures", "x"), {"fact": "orders", "agg": "count", "filters": {"status": "completed"}}, "unknown key 'filters'.*put them in a modifier"),
    (("measures", "x"), {"fact": "orders", "agg": "sum", "expr": "amount", "descripton": "x"}, "unknown key 'descripton', did you mean description"),
    (("measures", "x"), {"expr": "revenue", "where": "{status} = 'completed'"}, "unknown key 'where'.*it takes expr, round, drill, description, caveat, guard"),
    (("modifiers", "x"), {"filters": {"status": "completed"}, "window": 7}, "unknown key 'window'"),
    (("modifiers", "x"), {"trim": {"measure": "revenue", "drop_above": 0.9, "drop_belw": 0.1}}, "trim: unknown key 'drop_belw', did you mean drop_below"),
    (("dimensions", "x"), {"table": "customers", "exp": "country"}, "unknown key 'exp', did you mean expr"),
    (("facts", "x"), {"table": "orders", "date": "order_date", "entitty": "customer_id"}, "did you mean entity"),
    (("tables", "x"), {"table": "campaigns", "kye": "campaign_id"}, "did you mean key"),
    (("entity", "anchr"), "first_order_date", "entity: unknown key 'anchr'"),
    (("measuers",), {}, "model: unknown key 'measuers', did you mean measures"),
])
def test_a_key_the_model_does_not_read_is_refused(path, value, message):
    """A typo or a key in the wrong place would be dropped silently and change the numbers: a filter written on a
    measure filtered nothing, a where on a derived measure was ignored."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    *parents, last = path
    target = raw
    for k in parents:
        target = target[k]
    target[last] = value
    with pytest.raises(ModelError, match=message):
        build(raw)


def test_a_modifier_has_a_label_in_the_catalog(engine):
    labels = {m["name"]: m.get("description") for m in engine.catalog()["modifiers"]}
    assert labels["repeat_d7"] == "customers with two orders or more in their first 7 days" and labels["paid"] is None

def test_windows_reach_back_before_the_period(check):
    """Buyers of the 7 days up to each day, revenue from the start of its month and from the start: the first days of
    March see February."""
    check({"measures": ["buyers", "buyers@last(7, day)", "revenue@to_date(month)", "revenue@to_date"], "by": ["day"],
           "period": ["2026-03-01", "2026-03-05"], "as_of": "2026-04-30"},
          """SELECT d, (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date = d),
                    (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date BETWEEN d - 6 AND d),
                    (SELECT sum(amount) FROM orders WHERE order_date BETWEEN date_trunc('month', d) AND d),
                    (SELECT sum(amount) FROM orders WHERE order_date <= d)
             FROM (SELECT DISTINCT order_date AS d FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-05') ORDER BY 1""")


def test_a_window_ends_on_the_last_day_of_a_row_not_after_as_of(check):
    """By month: January and February end on their last day, March on as_of; April and May start after it and have no
    window: empty, not 0 (nothing is known there)."""
    check({"measures": ["orders", "buyers@last(7, day)", "revenue@to_date(year)"], "by": ["month"], "as_of": AS_OF},
          f"""WITH e AS (SELECT {M.format('order_date')} AS m, count(*) AS n FROM orders GROUP BY 1),
                  x AS (SELECT m, n, least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{AS_OF}') AS e FROM e)
             SELECT m, n,
                    CASE WHEN m <= DATE '{AS_OF}' THEN (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date BETWEEN x.e - 6 AND x.e) END,
                    CASE WHEN m <= DATE '{AS_OF}' THEN (SELECT sum(amount) FROM orders WHERE order_date BETWEEN date_trunc('year', x.e) AND x.e) END
             FROM x ORDER BY 1""")


@pytest.mark.parametrize("as_of", ["2026-03-30", "2026-04-30"])
def test_a_window_of_months_ending_on_a_month_end_is_whole_months(check, as_of):
    """last(1, month) on 28 February is February, not 29 January on (28 January + a day); on 30 April it is April. Ending
    on 30 March it is 1-30 March: the later of the two starts, not 28 February (31 March - a month)."""
    check({"measures": ["revenue", "revenue@last(1, month)", "buyers@last(1, month)"], "by": ["month"], "as_of": as_of},
          f"""WITH e AS (SELECT {M.format('order_date')} AS m, sum(amount) AS v FROM orders GROUP BY 1),
                  x AS (SELECT m, v, least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{as_of}') AS e FROM e),
                  w AS (SELECT *, CASE WHEN e = CAST(m + INTERVAL 1 MONTH AS DATE) - 1 THEN m ELSE CAST(e - INTERVAL 1 MONTH AS DATE) + 1 END AS s FROM x)
             SELECT m, v,
                    CASE WHEN m <= DATE '{as_of}' THEN (SELECT sum(amount) FROM orders WHERE order_date BETWEEN w.s AND w.e) END,
                    CASE WHEN m <= DATE '{as_of}' THEN (SELECT count(DISTINCT customer_id) FROM orders WHERE order_date BETWEEN w.s AND w.e) END
             FROM w ORDER BY 1""")


@pytest.mark.parametrize("ref, message", [
    ("revenue@last(7, day)@last(30, day)", "another window"),
    ("revenue@last(0, day)", "unknown modifier"),
    ("revenue@to_date(day)", "unknown modifier"),
])
def test_bad_windows_are_refused(engine, ref, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": [ref], "by": ["month"]})


def test_a_window_over_a_life_window_reads_cohort_days(check):
    """revenue@D7@last(7, day) by day: the first 7 days of life of the cohorts of the 7 days up to each day (DAX's
    DATESINPERIOD on a measure that follows the anchor date; Amplitude's average over the cohorts of a range). A day
    after the last cohort day old enough for the life window (as_of - 6) has no value, with a note: not 0."""
    old = "DATE '2026-03-14'"
    window = f"c.a BETWEEN d.d - 6 AND d.d AND d.d <= {old}"
    check({"measures": ["new_customers", "new_customers@D7@last(7, day)", "revenue@D7@last(7, day)", "buyers@life(1, 6)@last(7, day)"],
           "by": ["day"], "period": ["2026-03-01", "2026-03-20"], "as_of": AS_OF},
          f"""WITH d AS (SELECT CAST(x AS DATE) AS d FROM range(DATE '2026-03-01', DATE '2026-03-21', INTERVAL 1 DAY) t(x)),
                  c AS (SELECT customer_id, first_order_date AS a FROM customers WHERE first_order_date <= {old}),
                  o AS (SELECT o.customer_id, o.amount, o.order_date - c.a AS day, c.a FROM orders o JOIN c USING (customer_id))
             SELECT d.d, (SELECT count(*) FROM customers WHERE first_order_date = d.d),
                    CASE WHEN d.d <= {old} THEN (SELECT count(*) FROM c WHERE {window}) END,
                    CASE WHEN d.d <= {old} THEN (SELECT coalesce(sum(amount), 0) FROM o c WHERE {window} AND day <= 6) END,
                    CASE WHEN d.d <= {old} THEN (SELECT count(DISTINCT customer_id) FROM o c WHERE {window} AND day BETWEEN 1 AND 6) END
             FROM d ORDER BY 1""", notes=3)


def test_a_cohort_too_young_for_a_life_window_is_empty_not_0(check):
    """buyers@life(1, 89) by cohort month next to new_customers gave 0 for the cohorts none of whose
    customers had lived 90 days, a drop that is not one. As a window over a life window (and Amplitude's and Mixpanel's
    incomplete cohorts) a row whose cohorts are all too young has no value, with a note; a cohort month partly old
    enough counts its old enough days. The same by a calendar key (the cohort date over a life window) and over a
    nested measure; a request formula that mixes a life window with a measure without one has a note."""
    old = "DATE '2026-01-16'"          # as_of - 89
    got = check({"measures": ["new_customers", "buyers@life(1, 89)", "revenue@D90", "tips@D90", "r"], "by": ["cohort_month"], "as_of": "2026-04-15",
                 "formulas": {"r": "buyers@life(1, 89) / nullif(new_customers, 0)"}},
                f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers
                               WHERE first_order_date <= DATE '2026-04-15'),       -- a first order after as_of is not known yet
                        o AS (SELECT c.m, o.customer_id, o.amount, o.tip, o.order_date - c.a AS day FROM orders o JOIN c USING (customer_id)
                              WHERE c.a <= {old}),
                        b AS (SELECT m, count(DISTINCT customer_id) FILTER (WHERE day BETWEEN 1 AND 89) AS b,
                                     coalesce(sum(amount) FILTER (WHERE day <= 89), 0) AS v, sum(tip) FILTER (WHERE day <= 89) AS t,
                                     count(*) FILTER (WHERE day <= 89) AS n FROM o GROUP BY 1)
                   SELECT c.m, count(*), CASE WHEN c.m <= {old} THEN coalesce(any_value(b.b), 0) END,
                          CASE WHEN c.m <= {old} THEN coalesce(any_value(b.v), 0) END,
                          CASE WHEN c.m <= {old} THEN CASE WHEN coalesce(any_value(b.n), 0) = 0 THEN 0 ELSE any_value(b.t) END END,
                          CASE WHEN c.m <= {old} THEN coalesce(any_value(b.b), 0) / count(*) END
                   FROM c LEFT JOIN b USING (m) GROUP BY 1 ORDER BY 1""", notes=3)
    assert [r[2] is None for r in got] == [False, True, True, True] and got[0][2] > 0, got
    got = check({"measures": ["orders", "revenue@D7"], "by": ["month"], "period": ["2026-03-01", "2026-04-30"], "as_of": "2026-04-03"},
                f"""WITH m AS (SELECT * FROM (VALUES (DATE '2026-03-01'), (DATE '2026-04-01')) t(m)),
                        r AS (SELECT {M.format('c.first_order_date')} AS m, sum(o.amount) AS v FROM orders o JOIN customers c USING (customer_id)
                              WHERE c.first_order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-28' AND o.order_date - c.first_order_date < 7 GROUP BY 1)
                   SELECT m.m, (SELECT count(*) FROM orders WHERE {M.format('order_date')} = m.m),
                          CASE WHEN m.m <= DATE '2026-03-28' THEN coalesce(r.v, 0) END
                   FROM m LEFT JOIN r USING (m) ORDER BY 1""", notes=2)
    assert got[1][2] is None


def test_a_trim_in_a_window_ranks_entities_in_the_window(check):
    """revenue@no_top1@last(2, month) by month: the top customer of each row's two months is left out, ranked on those two
    months (as DAX computes the outliers inside the window's filter); capped: each customer's revenue in the window
    counts at most the 95th percentile of the window's customers."""
    check({"measures": ["revenue@last(2, month)", "revenue@no_top1@last(2, month)", "revenue@capped@last(2, month)"],
           "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-20"},
          """WITH w AS (SELECT * FROM (VALUES (DATE '2026-01-01', DATE '2025-12-01', DATE '2026-01-31'), (DATE '2026-02-01', DATE '2026-01-01', DATE '2026-02-28'),
                                      (DATE '2026-03-01', DATE '2026-02-01', DATE '2026-03-31'), (DATE '2026-04-01', DATE '2026-02-21', DATE '2026-04-20')) t(m, s, e)),
                  x AS (SELECT w.m, o.customer_id, sum(o.amount) AS v FROM w JOIN orders o ON o.order_date BETWEEN w.s AND w.e GROUP BY 1, 2),
                  top AS (SELECT m, customer_id FROM (SELECT *, row_number() OVER (PARTITION BY m ORDER BY v DESC, customer_id) AS rn FROM x) WHERE rn = 1),
                  q AS (SELECT m, quantile_cont(v, 0.95) AS h FROM x GROUP BY 1)
             SELECT w.m, (SELECT sum(v) FROM x WHERE x.m = w.m),
                    (SELECT sum(v) FROM x WHERE x.m = w.m AND customer_id NOT IN (SELECT customer_id FROM top WHERE top.m = w.m)),
                    (SELECT sum(least(v, q.h)) FROM x JOIN q USING (m) WHERE x.m = w.m)
             FROM w ORDER BY 1""", notes=2)


def test_the_cohort_triangle(check):
    """By month of the cohort and month of life (30 days): a cell is shown once its whole cohort has lived through it, so
    January has three months, February two, March one (31 January + 89 days is exactly 30 April); the cohort size repeats."""
    check({"measures": ["buyers", "revenue", "retention", "new_customers"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30"},
          f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers),
                  n AS (SELECT m, count(*) AS n FROM c GROUP BY 1),
                  x AS (SELECT c.m, (o.order_date - c.a) // 30 AS k, o.customer_id, o.amount FROM orders o JOIN c USING (customer_id)
                        WHERE c.a <= DATE '2026-04-30')
             SELECT x.m, x.k, count(DISTINCT x.customer_id), sum(x.amount), count(DISTINCT x.customer_id) / any_value(n.n), any_value(n.n)
             FROM x JOIN n USING (m)
             WHERE least(CAST(x.m + INTERVAL 1 MONTH AS DATE) - 1, DATE '2026-04-30') + CAST(x.k * 30 + 29 AS INTEGER) <= DATE '2026-04-30'
             GROUP BY 1, 2 ORDER BY 1, 2""")


def test_a_measure_over_all_cohorts_adds_up_the_cohorts_that_have_lived_the_step(check, con):
    """revenue@total(cohort_month) by cohort month and month of life, as of 9 May: in each row, the revenue of that month of
    life of every cohort that has lived it (the column of the triangle added up: January to March in the first month,
    January and February in the second, as DAX's ALL(cohort) under a month of life adds the cohorts with rows there), not
    0 until the youngest cohort up to as_of has lived it (it was 0 in every row). March's orders of its second month,
    which it has not lived whole, are not in it. With `cohort`, a cohort month is the days of it in the range. Distinct
    buyers and a ratio alike; @by(life_month) is the same measure. A week inside a month: each (week, month) cell on
    its own."""
    as_of = "2026-05-09"

    def by_hand(last: str, where: str = "TRUE") -> str:
        lived = f"least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{last}') + CAST(k * 30 + 29 AS INTEGER) <= DATE '{as_of}'"
        return f"""WITH x AS (SELECT {M.format('c.first_order_date')} AS m, (o.order_date - c.first_order_date) // 30 AS k, o.customer_id, o.amount
                             FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date >= c.first_order_date AND {where}),
                       l AS (SELECT * FROM x WHERE {lived}),
                       a AS (SELECT k, sum(amount) AS r, count(DISTINCT customer_id) AS b, count(*) AS n FROM l GROUP BY 1)
                  SELECT l.m, l.k, sum(l.amount), any_value(a.r), any_value(a.b), any_value(a.r) / any_value(a.n), any_value(a.r)
                  FROM l JOIN a USING (k) GROUP BY 1, 2 ORDER BY 1, 2"""
    measures = ["revenue", "revenue@total(cohort_month)", "buyers@total(cohort_month)", "aov@total(cohort_month)", "revenue@by(life_month)"]
    rows = check({"measures": measures, "by": ["cohort_month", "life_month"], "as_of": as_of}, by_hand(as_of))
    assert [(r[0].month, r[1]) for r in rows] == [(1, 0), (1, 1), (2, 0), (2, 1), (3, 0)]
    assert rows[1][3] == pytest.approx(rows[1][2] + rows[3][2]) and rows[0][3] == pytest.approx(rows[0][2] + rows[2][2] + rows[4][2])
    assert con.execute("""SELECT count(*) FROM orders o JOIN customers c USING (customer_id)        -- the plausible wrong sum has these
                          WHERE c.first_order_date >= DATE '2026-03-01' AND c.first_order_date < DATE '2026-04-01'
                            AND o.order_date - c.first_order_date BETWEEN 30 AND 59 AND o.order_date <= DATE '2026-05-09'""").fetchone()[0] > 100
    check({"measures": measures, "by": ["cohort_month", "life_month"], "cohort": ["2026-01-01", "2026-02-10"], "as_of": as_of},
          by_hand("2026-02-10", "c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-10'"))
    W = "CAST(date_trunc('week', {}) AS DATE)"
    cell = f"least({W.format('c.first_order_date')} + 6, CAST({M.format('c.first_order_date')} + INTERVAL 1 MONTH AS DATE) - 1, DATE '{as_of}')"
    check({"measures": ["revenue", "revenue@total(cohort_week)", "revenue@total(cohort_week, cohort_month)"], "by": ["cohort_week", "cohort_month", "life_month"],
           "as_of": as_of},
          f"""WITH x AS (SELECT {W.format('c.first_order_date')} AS w, {M.format('c.first_order_date')} AS m,
                               (o.order_date - c.first_order_date) // 30 AS k, o.amount
                        FROM orders o JOIN customers c USING (customer_id)
                        WHERE o.order_date >= c.first_order_date AND {cell} + CAST(((o.order_date - c.first_order_date) // 30) * 30 + 29 AS INTEGER) <= DATE '{as_of}')
             SELECT w, m, k, sum(amount), (SELECT sum(amount) FROM x y WHERE y.m = x.m AND y.k = x.k), (SELECT sum(amount) FROM x y WHERE y.k = x.k)
             FROM x GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""")


def test_a_whale_is_left_out_of_every_step_of_its_life(check):
    """Outliers are ranked per cohort over its whole life, not per week: the top customer of a cohort month is out of every
    week, and out of the cohort size."""
    check({"measures": ["revenue@no_top1", "retention@no_top1"], "by": ["cohort_month", "life_week"], "as_of": AS_OF},
          f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers),
                  s AS (SELECT c.m, o.customer_id, sum(o.amount) AS v FROM orders o JOIN c USING (customer_id) GROUP BY 1, 2),
                  w AS (SELECT customer_id FROM (SELECT *, row_number() OVER (PARTITION BY m ORDER BY v DESC, customer_id) AS rn FROM s) WHERE rn = 1),
                  n AS (SELECT m, count(*) AS n FROM c WHERE customer_id NOT IN (SELECT customer_id FROM w) GROUP BY 1),
                  x AS (SELECT c.m, (o.order_date - c.a) // 7 AS k, o.customer_id, o.amount FROM orders o JOIN c USING (customer_id)
                        WHERE c.a <= DATE '{AS_OF}' AND o.customer_id NOT IN (SELECT customer_id FROM w))
             SELECT x.m, x.k, sum(x.amount), count(DISTINCT x.customer_id) / any_value(n.n)
             FROM x JOIN n USING (m)
             WHERE least(CAST(x.m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{AS_OF}') + CAST(x.k * 7 + 6 AS INTEGER) <= DATE '{AS_OF}'
             GROUP BY 1, 2 ORDER BY 1, 2""", notes=1)


def test_a_step_of_life_takes_cohorts_from_the_period(check):
    """The period picks the cohort days (February), not the days of the orders (March orders of February customers count);
    ad spend has no day of life and says so."""
    check({"measures": ["buyers", "spend"], "by": ["life_week"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30"},
          """SELECT (o.order_date - c.first_order_date) // 7 AS k, count(DISTINCT o.customer_id), CAST(NULL AS DOUBLE)
             FROM orders o JOIN customers c USING (customer_id)
             WHERE c.first_order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'
             GROUP BY 1 HAVING DATE '2026-02-28' + CAST(k * 7 + 6 AS INTEGER) <= DATE '2026-04-30' ORDER BY 1""", notes=1)


def test_a_step_of_life_counts_no_customer_who_came_after_as_of(check):
    """March customers who came after as_of are in no step, even when revenue of every day of life reads March to its end.
    Every day of life up to the last one found is a row of each cohort that has lived it (day 4: nobody came back)."""
    check({"measures": ["buyers", "revenue@total(life_day)"], "by": ["cohort_month", "life_day"], "as_of": AS_OF},
          f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers),
                  r AS (SELECT c.m, sum(o.amount) AS v FROM orders o JOIN c USING (customer_id) GROUP BY 1),
                  x AS (SELECT c.m, o.order_date - c.a AS k, o.customer_id FROM orders o JOIN c USING (customer_id)
                        WHERE c.a <= DATE '{AS_OF}'),
                  lived AS (SELECT * FROM x WHERE least(CAST(x.m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{AS_OF}') + CAST(x.k AS INTEGER) <= DATE '{AS_OF}'),
                  cells AS (SELECT m, CAST(s.k AS INTEGER) AS k FROM (SELECT DISTINCT m FROM lived) CROSS JOIN range(0, (SELECT max(k) FROM lived) + 1) s(k)
                            WHERE least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{AS_OF}') + CAST(s.k AS INTEGER) <= DATE '{AS_OF}')
             SELECT cells.m, cells.k, count(DISTINCT l.customer_id), any_value(r.v) FROM cells LEFT JOIN lived l USING (m, k) JOIN r USING (m)
             GROUP BY 1, 2 ORDER BY 1, 2""")


def test_steps_of_life_need_a_measure_of_another_fact(engine):
    notes = engine.compile({"measures": ["new_customers"], "by": ["cohort_month", "life_week"]}).notes
    assert any("come from measures of other facts than the entity's own" in n for n in notes)
    assert any("spend: empty in the rows broken down by life_week: spend has no link to life_week" in n for n in engine.compile({"measures": ["spend"], "by": ["life_week"]}).notes)
    with pytest.raises(QueryError, match="does not go with a breakdown by life_week"):
        engine.compile({"measures": ["buyers@last(7, day)"], "by": ["life_week"]})
    with pytest.raises(QueryError, match="unknown dimension"):
        engine.compile({"measures": ["buyers"], "by": ["life_year"]})
    assert {"life_week", "life_quarter", "life_fortnight", "life_bracket"} <= set(engine.catalog()["calendar"])


def test_steps_of_life_of_the_models_own(check):
    """The shop's own steps: life_fortnight (14 days a step, numbered as life_week) and life_bracket (days 0, 1-6, 7-29,
    30 and later, each named by its first day); life_quarter is 90 days. A cell is shown once its cohort has lived the
    step's last day (an open bracket: its first, and its orders up to as_of, as DAY30+)."""
    as_of = "DATE '2026-04-30'"
    cohort = f"WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers WHERE first_order_date <= {as_of})"
    lived = lambda last: f"least(CAST(x.m + INTERVAL 1 MONTH AS DATE) - 1, {as_of}) + CAST({last} AS INTEGER) <= {as_of}"
    bracket = "CASE WHEN d = 0 THEN 0 WHEN d BETWEEN 1 AND 6 THEN 1 WHEN d BETWEEN 7 AND 29 THEN 7 ELSE 30 END"
    # orders@total(life_bracket) reads every order of the cohort, also after as_of: the open bracket still stops at as_of
    check({"measures": ["buyers", "revenue", "retention", "orders@total(life_bracket)"], "by": ["cohort_month", "life_bracket"], "as_of": "2026-04-30"},
          f"""{cohort}, n AS (SELECT m, count(*) AS n FROM c GROUP BY 1),
                  a AS (SELECT c.m, count(*) AS n FROM orders o JOIN c USING (customer_id) WHERE o.order_date >= c.a GROUP BY 1),
                  x AS (SELECT c.m, {bracket} AS k, o.customer_id, o.amount FROM orders o JOIN c USING (customer_id),
                        LATERAL (SELECT o.order_date - c.a AS d) WHERE o.order_date <= {as_of})
             SELECT x.m, x.k, count(DISTINCT x.customer_id), sum(x.amount), count(DISTINCT x.customer_id) / any_value(n.n), any_value(a.n)
             FROM x JOIN n USING (m) JOIN a USING (m) WHERE {lived("CASE x.k WHEN 0 THEN 0 WHEN 1 THEN 6 WHEN 7 THEN 29 ELSE 30 END")}
             GROUP BY 1, 2 ORDER BY 1, 2""")
    for step, days in [("life_fortnight", 14), ("life_quarter", 90)]:
        check({"measures": ["revenue", "orders"], "by": ["cohort_month", step], "as_of": "2026-04-30"},
              f"""{cohort}, x AS (SELECT c.m, (o.order_date - c.a) // {days} AS k, o.amount FROM orders o JOIN c USING (customer_id))
                 SELECT x.m, x.k, sum(x.amount), count(*) FROM x WHERE {lived(f"x.k * {days} + {days - 1}")} GROUP BY 1, 2 ORDER BY 1, 2""")


@pytest.mark.parametrize("steps, message", [
    ({"fortnight": 14}, "named life_<something>"),
    ({"life_week": 7}, "built in"),
    ({"life_x": 0}, "from 1 to 9999 days"),
    ({"life_x": [1, "8-2"]}, "comes after the last"),
    ({"life_x": ["31+", 40]}, "only the last bracket is open"),
    ({"life_x": [1, "1-7"]}, "do not overlap"),
    ({"life_x": ["a week"]}, "not a bracket of days of life"),
    ({"life_x": []}, "a list of brackets"),
])
def test_bad_steps_of_life_are_refused(steps, message):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["entity"]["steps"] = steps
    with pytest.raises(ModelError, match=re.escape(message) if "<" in message else message):
        build(raw)


def test_a_dimension_cannot_take_the_name_of_a_step_of_the_model():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["life_fortnight"] = {"table": "customers", "expr": "country"}
    with pytest.raises(ModelError, match="reserved for calendar dimensions"):
        build(raw)


def test_a_guard_leaves_a_measure_empty_where_the_sample_is_small(check):
    """arppu is guarded by buyers >= 20: days with fewer buyers have no value, the totals row has one; a note says so."""
    check({"measures": ["buyers", "arppu"], "by": ["day"], "totals": True},
          """SELECT order_date, count(DISTINCT customer_id),
                    CASE WHEN count(DISTINCT customer_id) >= 20 THEN sum(amount) / count(DISTINCT customer_id) END, false
             FROM orders GROUP BY 1
             UNION ALL
             SELECT NULL, count(DISTINCT customer_id), sum(amount) / count(DISTINCT customer_id), true FROM orders
             ORDER BY 4, 1""", notes=1)



def test_a_request_can_turn_the_guards_off_and_is_told(check, engine):
    """"guards": false shows arppu on the days with fewer than 20 buyers too, with a note that its guard is off."""
    check({"measures": ["arppu", "aov"], "by": ["day"], "guards": False},
          """SELECT order_date, sum(amount) / count(DISTINCT customer_id), sum(amount) / count(*)
             FROM orders GROUP BY 1 ORDER BY 1""", notes=1)
    notes = engine.compile({"measures": ["arppu@paid"], "guards": False}).notes
    assert notes == ("arppu: shown without its guard buyers >= 20, which the request turned off (the values it would hide are shown)",)
    with pytest.raises(QueryError, match="guards: expected true or false"):
        engine.compile({"measures": ["arppu"], "guards": "no"})

def test_a_guard_counts_its_sample_in_the_context_of_the_measure(check):
    """arppu@paid is guarded by buyers@paid, not by all buyers: a week with 20 buyers but fewer paid ones is empty."""
    check({"measures": ["buyers", "buyers@paid", "arppu@paid", "arppu@D7"], "by": ["week"], "as_of": AS_OF},
          """WITH o AS (SELECT o.*, ca.channel, date_diff('day', cu.first_order_date, o.order_date) AS day_of_life,
                                cu.first_order_date <= DATE '2026-03-20' - 6 AS mature
                         FROM orders o JOIN campaigns ca USING (campaign_id) JOIN customers cu USING (customer_id)),
                  p AS (SELECT CAST(date_trunc('week', order_date) AS DATE) w, count(DISTINCT customer_id) b,
                               count(DISTINCT customer_id) FILTER (WHERE channel = 'paid') bp,
                               sum(amount) FILTER (WHERE channel = 'paid') vp
                        FROM o GROUP BY 1),
                  d AS (SELECT CAST(date_trunc('week', cu.first_order_date) AS DATE) w, count(DISTINCT o.customer_id) b, sum(amount) v
                        FROM o JOIN customers cu USING (customer_id) WHERE mature AND day_of_life <= 6 GROUP BY 1)
             SELECT w, coalesce(p.b, 0), coalesce(p.bp, 0), CASE WHEN p.bp >= 20 THEN p.vp / p.bp END, CASE WHEN d.b >= 20 THEN d.v / d.b END
             FROM p FULL JOIN d USING (w) ORDER BY 1""", notes=3)      # the guard; the weeks of cohorts too young for D7


def test_a_guard_is_a_condition_on_measures():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for guard, why in [("1 = 1", "names no measure"), ("customer_id > 3", "unknown measure customer_id"), ("buyers@nope > 3", "unknown modifier"),
                       ("buyers >=", "not valid SQL"), (5, "must be an SQL condition")]:
        raw["measures"]["arppu"]["guard"] = guard
        with pytest.raises(ModelError, match=why):
            build(raw)


def test_the_catalog_shows_a_guard(engine):
    arppu = next(x for x in engine.catalog()["measures"] if x["name"] == "arppu")
    assert arppu["guard"] == "buyers >= 20"
    assert engine.compile({"measures": ["arppu", "arppu@paid"]}).notes == (
        "arppu: shown only where buyers >= 20 (the model's guard)",)
    assert engine.explain("arppu@paid").splitlines()[0] == (
        "arppu@paid = CASE WHEN (buyers@paid >= 20) THEN (revenue@paid / NULLIF(buyers@paid, 0)) END")


N7 = """SELECT cu.customer_id, cu.first_order_date,
                 CASE WHEN cu.first_order_date <= DATE '2026-03-20' - 6 THEN
                      (SELECT count(*) FROM orders o WHERE o.customer_id = cu.customer_id AND o.order_date - cu.first_order_date < 7) END AS n
          FROM customers cu WHERE cu.first_order_date <= DATE '2026-03-20'"""      # orders in each customer's first 7 days, as of 20 March; none for the
                                                                                  # young; a customer whose first order comes later is not known yet


def test_a_measure_per_customer_is_a_dimension(check):
    """orders_d7 = orders@D7 per customer: the customers who have not lived 7 days by as_of are the empty group."""
    check({"measures": ["new_customers", "revenue", "buyers@D7"], "by": ["orders_d7"], "as_of": AS_OF},
          f"""WITH c AS ({N7})
              SELECT c.n, count(DISTINCT c.customer_id), coalesce(sum(o.amount), 0),
                     count(DISTINCT o.customer_id) FILTER (WHERE o.order_date - c.first_order_date < 7 AND c.n IS NOT NULL)
              FROM c LEFT JOIN orders o USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=["YOUNG_ENTITIES", "YOUNG_COHORTS"])


def test_a_condition_on_behaviour_gives_the_share_of_a_cohort(check):
    """repeat_share = new_customers@D7@share(repeat_d7): the customers of a cohort with two orders or more in their first
    week, among those who lived it."""
    check({"measures": ["new_customers@D7", "new_customers@D7@repeat_d7", "repeat_share"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""WITH c AS ({N7})
              SELECT {M.format('first_order_date')} m, count(n), count(*) FILTER (WHERE n >= 2), count(*) FILTER (WHERE n >= 2) / count(n)
              FROM c WHERE n IS NOT NULL GROUP BY 1 ORDER BY 1""", notes=1)     # no note: @D7 counts only customers who lived the week


def test_a_dimension_from_a_measure_is_counted_in_its_own_context(check):
    """The period and the request's filters cut the revenue, not the first week behind orders_d7: February revenue of
    German customers by their first week, the week counted whole whatever its days and the orders' countries."""
    check({"measures": ["revenue"], "by": ["orders_d7"], "period": ["2026-02-01", "2026-02-28"], "filters": {"country": "DE",
           "orders_d7": {"between": [3, 6]}}, "as_of": AS_OF},
          f"""WITH c AS ({N7})
              SELECT c.n, sum(o.amount) FROM orders o JOIN c USING (customer_id) JOIN customers cu USING (customer_id)
              WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND cu.country = 'DE' AND c.n BETWEEN 3 AND 6
              GROUP BY 1 ORDER BY 1""", notes=1)


def test_a_dimension_from_a_measure_counts_rows_up_to_as_of(con):
    """spent = revenue per customer as of 20 March: the orders after it are not counted, so the spend of a customer is
    what was known on that day; a customer who came later is not known at all (no row of April, after as_of)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["spent"] = {"measure": "revenue"}
    raw["modifiers"]["big_spender"] = {"where": "{spent} >= 1000"}
    engine = Engine(build(raw))
    got = con.execute(engine.sql({"measures": ["new_customers", "new_customers@big_spender", "revenue@big_spender"], "by": ["month"], "as_of": AS_OF})).fetchall()
    want = con.execute(f"""WITH s AS (SELECT cu.customer_id, cu.first_order_date,
                                             CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN coalesce((SELECT sum(amount) FROM orders o
                                                  WHERE o.customer_id = cu.customer_id AND o.order_date <= DATE '{AS_OF}'), 0) END AS v
                                      FROM customers cu WHERE cu.first_order_date <= DATE '{AS_OF}'),
                                n AS (SELECT {M.format('first_order_date')} m, count(*) n, count(*) FILTER (WHERE v >= 1000) b FROM s GROUP BY 1),
                                r AS (SELECT {M.format('order_date')} m, sum(amount) r FROM orders JOIN s USING (customer_id)
                                      WHERE v >= 1000 AND order_date <= DATE '{AS_OF}' GROUP BY 1)
                           SELECT m, CASE WHEN m <= DATE '{AS_OF}' THEN coalesce(n.n, 0) ELSE n.n END,
                                  CASE WHEN m <= DATE '{AS_OF}' THEN coalesce(n.b, 0) ELSE nullif(n.b, 0) END,
                                  CASE WHEN m <= DATE '{AS_OF}' THEN coalesce(r.r, 0) ELSE r.r END FROM n FULL JOIN r USING (m) ORDER BY 1""").fetchall()
    assert got == [tuple(pytest.approx(v) if isinstance(v, float) else v for v in w) for w in want] and len(got) == 3
    assert all(str(w[0]) <= AS_OF for w in want) and con.execute(f"SELECT count(*) FROM customers WHERE first_order_date > DATE '{AS_OF}'").fetchone()[0]


def test_a_dimension_from_a_measure_is_checked_when_the_model_is_loaded(engine):
    assert any("spend: empty in the rows broken down by orders_d7: spend has no link to orders_d7" in n for n in engine.compile({"measures": ["spend"], "by": ["orders_d7"]}).notes)
    assert next(d for d in engine.catalog()["dimensions"] if d["name"] == "orders_d7")["measure"] == "orders@D7"
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for spec, why in [({"measure": "spend"}, "spend counts spend, which has no entity"), ({"measure": "roas"}, "spend counts spend, which has no entity"),
                      ({"measure": "orders@last(7, day)"}, "a window over dates needs a row of the answer"), ({"measure": "orders@total"}, "no breakdown or filters"),
                      ({"measure": "aov", "bins": [5, 1]}, "ascending order"),
                      ({"measure": "aov", "bins": "5"}, "ascending order"), ({"measure": "arpu@D7", "per": "visit"}, "a value of visit has no anchor"),
                      ({"measure": "orders@repeat_d7"}, "reads orders_d7, another dimension from a measure"),
                      ({"measure": "nope"}, "is not a reference to a measure"), ({"measure": "orders", "table": "customers"}, "unknown key .table.*it takes measure, per, peers, agg, bins, labels, description"),
                      ({"measure": "orders", "per": "nope"}, "per: nope is not a dimension of a table"),
                      ({"measure": "orders", "per": "orders_d7"}, "per: orders_d7 is not a dimension of a table"),
                      ({"measure": "orders@D7", "per": "visit"}, "a value of visit has no anchor"),
                      ({"measure": "spend", "per": "visit"}, "spend counts spend, which has no link to visit"),
                      ({"measure": "orders@repeat_d7", "per": "visit"}, "reads orders_d7, another dimension from a measure")]:
        r = {**raw, "dimensions": {**raw["dimensions"], "x": spec}}
        with pytest.raises(ModelError, match=why):
            build(r)


def test_new_and_returning_in_one_column(check):
    """stage_month: an order in the customer's first month is new, a later one returning; the cohort size is all new;
    the share of new customers' revenue in a month is revenue over revenue@total(stage_month)."""
    check({"measures": ["revenue", "buyers", "new_customers", "revenue@total(stage_month)"], "by": ["month", "stage_month"], "as_of": "2026-05-31"},
          f"""WITH o AS (SELECT {M.format('o.order_date')} m,
                                CASE WHEN date_trunc('month', o.order_date) = date_trunc('month', c.first_order_date) THEN 'new' ELSE 'returning' END s,
                                o.customer_id, o.amount
                         FROM orders o JOIN customers c USING (customer_id)),
                   r AS (SELECT m, s, sum(amount) v, count(DISTINCT customer_id) b FROM o GROUP BY 1, 2),
                   n AS (SELECT {M.format('first_order_date')} m, 'new' s, count(*) n FROM customers GROUP BY 1),
                   a AS (SELECT m, sum(amount) v FROM o GROUP BY 1)
              SELECT m, s, coalesce(r.v, 0), coalesce(r.b, 0), coalesce(n.n, 0), a.v
              FROM r FULL JOIN n USING (m, s) JOIN a USING (m) ORDER BY 1, 2""")


def test_a_stage_needs_an_entity_and_its_name_is_reserved(engine):
    assert any("spend: empty in the rows broken down by stage_week: spend has no link to stage_week" in n for n in engine.compile({"measures": ["spend"], "by": ["stage_week"]}).notes)
    assert "stage_quarter" in engine.catalog()["calendar"]
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["stage_month"] = {"table": "customers", "expr": "country"}
    with pytest.raises(ModelError, match="reserved"):
        build(raw)


def test_quantiles_and_the_standard_deviation(check):
    """quantile(0.9) is interpolated like the median (PERCENTILE_CONT); stddev is the sample one, empty for one value;
    nested, the 90th percentile of a customer's revenue."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    assert build({**raw, "measures": {**raw["measures"], "x": {"agg": "quantile(0.9)", "of": "revenue", "per": "entity"}}}).measures["x"].agg == "quantile(0.9)"
    check({"measures": ["p90_order", "order_spread", "median_order"], "by": ["day"], "period": ["2026-01-01", "2026-01-10"]},
          """SELECT CAST(t.d AS DATE), quantile_cont(amount, 0.9), CASE WHEN count(amount) > 1 THEN stddev_samp(amount) END, median(amount)
             FROM range(DATE '2026-01-01', DATE '2026-01-11', INTERVAL 1 DAY) t(d) LEFT JOIN orders ON order_date = t.d
             GROUP BY 1 ORDER BY 1""")      # 1 January has no orders: a row with nothing in it (the date spine)


def test_an_aggregate_is_checked_when_the_model_is_loaded():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for agg in ["quantile(1.5)", "quantile(0)", "quantile", "quantile(q)", "p90", "stdev"]:
        with pytest.raises(ModelError, match="agg must be one of"):
            build({**raw, "measures": {**raw["measures"], "x": {"fact": "orders", "agg": agg, "expr": "amount"}}})


def test_a_dimension_cannot_take_the_name_of_a_step_of_life():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["life_week"] = {"table": "customers", "expr": "country"}
    with pytest.raises(ModelError, match="reserved"):
        build(raw)


def test_a_life_window_is_refused_for_a_measure_counted_by_the_event_date():
    raw = {k: dict(v) for k, v in SHOP.items()}
    raw["tables"] = {"customers": {"key": "customer_id"}}
    raw["entity"] = ENTITY
    raw["facts"] = {"orders": {"date": "order_date", "entity": "customer_id"}}
    raw["measures"] = {**raw["measures"], "by_day": {"fact": "orders", "agg": "sum", "expr": "amount", "life": False}}
    raw["modifiers"] = {"top": {"trim": {"measure": "by_day", "drop_largest": 1}}}
    from maratus import Engine
    engine = Engine(build(raw))
    for ref in ("by_day@D7", "revenue@D7@top"):
        with pytest.raises(QueryError, match="counted by the date of the event"):
            engine.compile({"measures": [ref]})
    engine.compile({"measures": ["by_day", "revenue@D7"]})


def test_notes_say_when_a_trim_or_a_share_does_less_than_it_seems(engine):
    def notes(query):
        return " | ".join(n for n in engine.compile(query).notes if n.code != "NOT_RANKED")
    # a customer is ranked by the month of each order, but counted in the month of the first one
    assert "new_customers@no_whales: its rows fall in the breakdown by the cohort date, while no_whales ranks entities by the date of orders" \
        in notes({"measures": ["arpu@no_whales"], "by": ["month"]})
    assert notes({"measures": ["arpu@no_whales"], "by": ["cohort_month"]}) == ""      # both by the cohort date
    assert "ranks entities" not in notes({"measures": ["arpu@D7@no_whales"], "by": ["month"], "as_of": AS_OF})   # March: PARTLY_LIVED
    assert notes({"measures": ["revenue@no_whales"], "by": ["month"]}) == ""
    assert notes({"measures": ["paid_share@paid"]}) == "revenue@share(paid): always 1, because the context already has @paid"
    assert notes({"measures": ["paid_share@de"]}) == ""


def test_life_window_over_a_range_of_days(check):
    """Buyers in days 7..13 of life (the second week), cohorts that lived 14 days."""
    check({"measures": ["new_customers@life(7, 13)", "buyers@life(7,13)"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""WITH c AS (SELECT customer_id, first_order_date, {M.format('first_order_date')} AS m FROM customers
                         WHERE first_order_date <= DATE '{AS_OF}' - 13),
                  b AS (SELECT c.m, count(DISTINCT o.customer_id) AS b FROM orders o JOIN c USING (customer_id)
                        WHERE o.order_date BETWEEN c.first_order_date + 7 AND c.first_order_date + 13 GROUP BY 1)
             SELECT c.m, count(*), coalesce(any_value(b.b), 0) FROM c LEFT JOIN b USING (m) GROUP BY c.m ORDER BY 1""", notes=1)


def test_the_totals_row_is_the_request_without_a_breakdown(check):
    """Buyers of the whole period are not the sum of the months' buyers: the total is computed again, marked in a column."""
    where = "order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'"
    check({"measures": ["revenue", "buyers", "aov"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "totals": True},
          f"""SELECT {M.format('order_date')}, sum(amount), count(DISTINCT customer_id), sum(amount) / count(*), false
              FROM orders WHERE {where} GROUP BY 1
              UNION ALL SELECT NULL, sum(amount), count(DISTINCT customer_id), sum(amount) / count(*), true FROM orders WHERE {where}
              ORDER BY 5, 1""")


def test_totals_cover_every_row_whatever_the_limit(check):
    """The two channels with most revenue, and the total of all of them."""
    check({"measures": ["revenue"], "by": ["channel"], "sort": ["revenue", "desc"], "limit": 2, "totals": True},
          """(SELECT c.channel, sum(o.amount) AS r, false AS t FROM orders o LEFT JOIN campaigns c USING (campaign_id)
               GROUP BY 1 ORDER BY 2 DESC LIMIT 2)
             UNION ALL SELECT NULL, sum(amount), true FROM orders ORDER BY 3, 2 DESC""")


def test_the_totals_row_of_a_cohort_breakdown_counts_rows_of_no_cohort_with_a_note(check, engine):
    """Carts before the customer's first order belong to no cohort: no row of the breakdown shows them, the total does
    (found by the invariant total = groups); a breakdown by a plain dimension has no such note."""
    got = check({"measures": ["carts"], "by": ["cohort_month"], "totals": True},
                """SELECT CAST(date_trunc('month', c.first_order_date) AS DATE), count(*), false
                   FROM events e JOIN customers c USING (customer_id)
                   WHERE e.event_type = 'cart' AND CAST(e.event_time AS DATE) >= c.first_order_date GROUP BY 1
                   UNION ALL SELECT NULL, count(*), true FROM events WHERE event_type = 'cart' ORDER BY 3, 1""", notes=1)
    assert sum(r[1] for r in got if not r[2]) < got[-1][1]
    assert [n.code for n in engine.compile({"measures": ["carts"], "by": ["cohort_month"], "totals": True}).notes] == ["TOTALS_WIDER"]
    assert [n.code for n in engine.compile({"measures": ["carts"], "by": ["life_week"], "totals": True}).notes] == ["LIFE_UNBOUNDED", "TOTALS_WIDER"]
    assert engine.compile({"measures": ["carts"], "by": ["month"], "totals": True}).notes == ()


def test_a_subtotal_of_a_distinct_count_is_counted_again_not_added_up(check):
    """Buyers of a country over its channels: a customer buys through both channels, so the subtotal is fewer than the
    sum of the rows below it. A subtotal is the request by country, after the country's rows, flagged in
    is_total_channel; the customers without a country have their own rows and their own subtotal, told from the
    totals row by is_total."""
    channel = "LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id"
    got = check({"measures": ["buyers", "aov"], "by": ["country", "channel"], "subtotals": ["country"], "totals": True},
                f"""SELECT * FROM (
                      SELECT cu.country, ca.channel, count(DISTINCT o.customer_id), sum(amount) / count(*), false AS st, false AS t
                      FROM orders o JOIN customers cu USING (customer_id) {channel} GROUP BY 1, 2
                      UNION ALL SELECT cu.country, NULL, count(DISTINCT o.customer_id), sum(amount) / count(*), true, false
                      FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1
                      UNION ALL SELECT NULL, NULL, count(DISTINCT customer_id), sum(amount) / count(*), true, true FROM orders)
                    ORDER BY t, country NULLS LAST, st, channel NULLS LAST""")
    de = [r for r in got if r[0] == "DE"]
    assert de[-1][2] < sum(r[2] for r in de[:-1])           # summed from the rows below it, the subtotal would be wrong
    assert [r[0] for r in got if r[4] and not r[5]] == ["DE", "FR", "US", None]


def test_a_measure_without_a_link_is_empty_only_in_the_rows_broken_down_by_that_dimension(check, engine):
    """Ad spend has no link to the customer's country: empty in the rows by channel and country, while the subtotal of a
    channel and the totals row add the country up and have their spend. The note says so for every row; a filter on
    the country leaves it empty in every row, the total too, and the note says just "empty"."""
    channel = "LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id"
    query = {"measures": ["revenue", "spend"], "by": ["channel", "country"], "subtotals": ["channel"], "totals": True}
    got = check(query, f"""
        WITH r AS (SELECT ca.channel, sum(o.amount) AS v FROM orders o {channel} GROUP BY 1),
             s AS (SELECT ca.channel, sum(a.cost) AS v FROM ad_spend a LEFT JOIN campaigns ca USING (campaign_id) GROUP BY 1)
        SELECT * FROM (
          SELECT ca.channel, cu.country, sum(o.amount), CAST(NULL AS DOUBLE), false AS st, false AS t
          FROM orders o JOIN customers cu USING (customer_id) {channel} GROUP BY 1, 2
          UNION ALL SELECT coalesce(r.channel, s.channel), NULL, coalesce(r.v, 0), coalesce(s.v, 0), true, false
          FROM r FULL JOIN s ON r.channel IS NOT DISTINCT FROM s.channel
          UNION ALL SELECT NULL, NULL, (SELECT sum(amount) FROM orders), (SELECT sum(cost) FROM ad_spend), true, true)
        ORDER BY t, channel NULLS LAST, st, country NULLS LAST""", notes=1)
    assert all(r[3] is None for r in got if not r[4]) and got[-1][3] > 0 and any(r[3] for r in got if r[4] and not r[5])     # a value in total rows
    note = engine.compile(query).notes[0]
    assert note.code == "NO_LINK" and note == "spend: empty in the rows broken down by country: spend has no link to country"
    filtered = {"measures": ["revenue", "spend"], "by": ["channel"], "filters": {"country": ["DE"]}, "totals": True}
    got = check(filtered, f"""SELECT * FROM (
          SELECT ca.channel, sum(o.amount), CAST(NULL AS DOUBLE), false AS t FROM orders o JOIN customers cu USING (customer_id) {channel}
          WHERE cu.country = 'DE' GROUP BY 1
          UNION ALL SELECT NULL, sum(o.amount), NULL, true FROM orders o JOIN customers cu USING (customer_id) WHERE cu.country = 'DE')
        ORDER BY t, channel NULLS LAST""", notes=1)
    assert engine.compile(filtered).notes[0] == "spend: empty, because spend has no link to country"


def test_a_subtotal_ranks_outliers_and_takes_a_median_again_over_its_own_rows(check):
    """`"subtotals": true` with two dimensions is the subtotal of the first: outliers of a trim are ranked among the
    customers of the subtotal (the top 1 % of a whole channel, not of each country), a median per customer is the median
    of the channel's customers; `sort` orders the rows within each subtotal, the subtotal after them."""
    check({"measures": ["revenue@no_whales", "median_customer"], "by": ["acq_channel", "country"], "subtotals": True, "sort": "revenue@no_whales"},
          """WITH r AS (SELECT a.channel AS ac, cu.country AS c, o.customer_id, o.amount FROM orders o JOIN customers cu USING (customer_id)
                        LEFT JOIN campaigns a ON a.campaign_id = cu.acq_campaign_id),
                  s2 AS (SELECT ac, c, customer_id, sum(amount) AS s FROM r GROUP BY ALL),
                  q2 AS (SELECT ac, c, quantile_cont(s, 0.99) AS q FROM s2 GROUP BY ALL),
                  s1 AS (SELECT ac, customer_id, sum(amount) AS s FROM r GROUP BY ALL),
                  q1 AS (SELECT ac, quantile_cont(s, 0.99) AS q FROM s1 GROUP BY ALL)
             SELECT * FROM (
                 SELECT s2.ac, s2.c, sum(s2.s) FILTER (WHERE s2.s <= q2.q), median(s2.s), false
                 FROM s2 JOIN q2 ON q2.ac IS NOT DISTINCT FROM s2.ac AND q2.c IS NOT DISTINCT FROM s2.c GROUP BY s2.ac, s2.c
                 UNION ALL SELECT s1.ac, NULL, sum(s1.s) FILTER (WHERE s1.s <= q1.q), median(s1.s), true
                 FROM s1 JOIN q1 ON q1.ac IS NOT DISTINCT FROM s1.ac GROUP BY s1.ac) x(ac, c, rev, med, f)
             ORDER BY ac NULLS LAST, f, rev DESC NULLS LAST, c NULLS LAST""", notes=1)


def test_a_subtotal_of_a_state_is_read_on_one_day_not_summed_over_the_months(check, engine):
    """Subscribers of a country by month: its subtotal over the months is the state on the last day read (as_of, in
    March), the same as March's row, not the sum of February and March; a note names the day."""
    holds = "s.started_on <= {d} AND (s.ended_on IS NULL OR s.ended_on > {d})"
    request = {"measures": ["subscribers"], "by": ["country", "month"], "period": ["2026-02-01", "2026-03-31"], "subtotals": ["country"], "as_of": AS_OF}
    got = check(request, f"""SELECT * FROM (
                    SELECT cu.country, d.m, count(DISTINCT s.customer_id), false AS f
                    FROM subscriptions s LEFT JOIN customers cu USING (customer_id)
                    CROSS JOIN (VALUES (DATE '2026-02-01', DATE '2026-02-28'), (DATE '2026-03-01', DATE '{AS_OF}')) d(m, e)
                    WHERE {holds.format(d='d.e')} GROUP BY 1, 2
                    UNION ALL SELECT cu.country, NULL, count(DISTINCT s.customer_id), true
                    FROM subscriptions s LEFT JOIN customers cu USING (customer_id) WHERE {holds.format(d=f"DATE '{AS_OF}'")} GROUP BY 1)
                ORDER BY 1 NULLS LAST, f, 2""", notes=1)
    assert len(got) % 3 == 0 and all(t[2] == march[2] for t, march in zip(got[2::3], got[1::3]))
    notes = engine.compile(request).notes
    assert [n.code for n in notes] == ["STATE_DAY"] and "the subtotal rows" in notes[0] and AS_OF in notes[0]


SALES = """WITH b AS (SELECT cu.country c, ca.channel ch, CAST(date_trunc('month', o.order_date) AS DATE) m, sum(o.amount) r
                        FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id GROUP BY 1, 2, 3),
               s2 AS (SELECT c, ch, sum(r) r2 FROM b GROUP BY 1, 2),
               s1 AS (SELECT c, sum(r) r1 FROM b GROUP BY 1),
               k AS (SELECT b.*, r1, r2, row_number() OVER (ORDER BY {order}) i FROM b
                     JOIN s1 ON s1.c IS NOT DISTINCT FROM b.c JOIN s2 ON s2.c IS NOT DISTINCT FROM b.c AND s2.ch IS NOT DISTINCT FROM b.ch)"""


def test_a_limit_with_subtotals_cuts_the_rows_of_the_breakdown_and_keeps_the_subtotals_of_their_groups(check):
    """`limit` counts the rows of the breakdown in the order of the answer, as Looker cuts before it adds subtotals: the
    first three rows are both rows of DE and one of FR; the subtotals of DE and FR follow, FR's adding up its row past
    the limit too (computed, as the totals row is), and the totals row stays. A distinct count is counted again."""
    got = check({"measures": ["revenue", "buyers"], "by": ["country", "channel"], "subtotals": ["country"], "totals": True, "sort": "revenue", "limit": 3},
                """WITH o AS (SELECT cu.country c, ca.channel ch, o.amount, o.customer_id
                              FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id),
                        b AS (SELECT c, ch, sum(amount) r, count(DISTINCT customer_id) n FROM o GROUP BY 1, 2),
                        k AS (SELECT *, row_number() OVER (ORDER BY c NULLS LAST, r DESC) i FROM b)
                   SELECT * FROM (
                     SELECT c, ch, r, n, false st, false t FROM k WHERE i <= 3
                     UNION ALL SELECT c, NULL, sum(amount), count(DISTINCT customer_id), true, false FROM o
                               WHERE c IN (SELECT c FROM k WHERE i <= 3) GROUP BY 1
                     UNION ALL SELECT NULL, NULL, sum(amount), count(DISTINCT customer_id), true, true FROM o)
                   ORDER BY t, c NULLS LAST, st, r DESC""")
    assert [r[0] for r in got] == ["DE", "DE", "DE", "FR", "FR", None] and got[4][2] > got[3][2]      # FR's subtotal: its paid row too


@pytest.mark.parametrize("limit", [None, 7])
def test_sort_groups_orders_each_subtotal_by_its_value_as_a_pivot_table(check, limit):
    """`sort_groups` orders the countries by their subtotal (FR, US, DE, then the customers without one: not the order of
    their names), the channels of each country by theirs (for the customers without a country, paid before organic) and
    the months within by their own revenue, as Power BI's matrix and Excel's pivot table sort; each subtotal after the
    rows it adds up, the totals row last. A limit keeps the first rows in that order with their subtotals."""
    order = "r1 DESC, b.c NULLS LAST, r2 DESC, b.ch NULLS LAST, b.r DESC, b.m"
    cut = f"WHERE i <= {limit}" if limit else ""
    kept = lambda *keys: f"""WHERE EXISTS (SELECT 1 FROM k {cut} {'AND' if cut else 'WHERE'} {' AND '.join(f'k.{x} IS NOT DISTINCT FROM s.{x}' for x in keys)})"""
    got = check({"measures": ["revenue"], "by": ["country", "channel", "month"], "subtotals": True, "totals": True, "sort": "revenue", "sort_groups": True,
                 **({"limit": limit} if limit else {})},
                SALES.format(order=order) + f"""
                SELECT c, ch, m, r, a, b, t FROM (
                  SELECT c, ch, m, r, false a, false b, false t, r1 g1, r2 g2 FROM k {cut}
                  UNION ALL SELECT c, ch, NULL, r2, false, true, false, r1, r2 FROM (SELECT s2.*, r1 FROM s2 JOIN s1 ON s1.c IS NOT DISTINCT FROM s2.c) s {kept('c', 'ch')}
                  UNION ALL SELECT c, NULL, NULL, r1, true, true, false, r1, NULL FROM s1 s {kept('c')}
                  UNION ALL SELECT NULL, NULL, NULL, sum(amount), true, true, true, NULL, NULL FROM orders)
                ORDER BY t, g1 DESC, c NULLS LAST, a, g2 DESC, ch NULLS LAST, b, r DESC, m""")
    countries = [r[0] for r in got if r[5] and not r[6]]
    assert countries == (["FR", "FR", "FR", "US", "US", "US", "DE", "DE", "DE", None, None, None] if not limit else ["FR", "FR", "FR"])
    if not limit:
        assert [r[1] for r in got if r[0] is None and r[5] and not r[4]] == ["paid", "organic"]


def test_total_rows_of_plain_sums_come_from_the_one_scan_of_the_rows(check, engine):
    """Sums and counts of one scan: the subtotal and totals rows are the same scan grouped by fewer
    keys (GROUPING SETS), the facts read once; the group of customers without a country is told from the subtotal rows
    by the flags. A distinct count, `having` or a measure with a condition of its own keep a statement per level."""
    request = {"measures": ["revenue", "orders", "aov", "tips"], "by": ["country", "channel", "status"], "subtotals": True, "totals": True}
    got = check(request, """WITH o AS (SELECT cu.country c, ca.channel ch, o.status s, o.amount a, o.tip tp
                                     FROM orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id)
                            SELECT c, ch, s, sum(a), count(*), sum(a) / count(*), sum(tp), grouping(ch) = 1 f1, grouping(s) = 1 f2, grouping(c) = 1 t
                            FROM o GROUP BY ROLLUP (c, ch, s) ORDER BY t, c NULLS LAST, f1, ch NULLS LAST, f2, s NULLS LAST""")
    assert any(r[0] is None and not r[7] for r in got) and "GROUPING SETS" in engine.compile(request).sql
    for other in [{"measures": ["revenue", "buyers"]}, {"having": {"orders": {"between": [10, None]}}}, {"measures": ["revenue", "revenue@paid"]}]:
        assert "GROUPING SETS" not in engine.compile({**request, **other}).sql, other


def test_subtotals_with_a_min_group_merge_each_level_on_its_own(con):
    """With the model's min_group every level is the request with its own `by`: small rows of the breakdown are merged
    into is_other, and so are small subtotals (the customers without a country), never shown on their own."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    merging = Engine(build({**raw, "min_group": "buyers >= 60"}), con=con)
    result = merging.run({"measures": ["buyers"], "by": ["country", "channel"], "subtotals": True, "totals": True})
    rows = result.dicts()
    assert [(c["name"], c["role"]) for c in result.to_dict()["columns"]] == [
        ("country", "key"), ("channel", "key"), ("buyers", "measure"), ("is_other", "other"), ("is_total_channel", "total"), ("is_total", "total")]
    sizes = dict(con.execute("SELECT country, count(DISTINCT customer_id) FROM orders JOIN customers USING (customer_id) GROUP BY 1").fetchall())
    small = con.execute(f"""SELECT count(DISTINCT customer_id) FROM orders JOIN customers USING (customer_id)
                            WHERE country IS NULL {''.join(f" OR country = '{c}'" for c, n in sizes.items() if c and n < 60)}""").fetchone()[0]
    subtotals = [r for r in rows if r["is_total_channel"] and not r["is_total"]]
    assert sizes[None] < 60 and [r["buyers"] for r in subtotals if r["is_other"]] == [small]
    assert sorted(r["country"] for r in subtotals if not r["is_other"]) == sorted(c for c, n in sizes.items() if c and n >= 60)
    assert rows[-1]["is_total"] and rows[-1]["buyers"] == con.execute("SELECT count(DISTINCT customer_id) FROM orders").fetchone()[0]


@pytest.mark.parametrize("body, message", [
    ({"subtotals": True}, "without `by`"),
    ({"subtotals": True, "by": ["month"]}, "by one dimension"),
    ({"subtotals": ["channel"], "by": ["country", "channel"]}, "last dimension"),
    ({"subtotals": ["status"], "by": ["country", "channel"]}, "not a dimension of `by`"),
    ({"subtotals": "country", "by": ["country", "channel"]}, "expected true, false, a list"),
    ({"subtotals": True, "by": ["country", "channel"], "sort": "revenue", "sort_groups": "yes"}, "true or false"),
    ({"by": ["country", "channel"], "sort": "revenue", "sort_groups": True}, "no `subtotals`"),
    ({"subtotals": True, "by": ["country", "channel"], "sort_groups": True}, "names a requested measure"),
    ({"subtotals": True, "by": ["country", "channel"], "sort": ["country", "asc"], "sort_groups": True}, "names a requested measure"),
    ({"subtotals": True, "by": ["country", "channel"], "formulas": {"is_total_channel": "revenue"}, "measures": ["is_total_channel"]}, "subtotal rows"),
])
def test_bad_subtotals_are_refused(engine, body, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], **body})


@pytest.mark.parametrize("body, message", [
    ({"totals": True}, "its own total"),
    ({"totals": "yes", "by": ["month"]}, "true, false or"),
    ({"totals": True, "by": ["month"], "measures": ["revenue", "is_total"]}, "unknown measure|marks the totals row"),
])
def test_bad_totals_are_refused(engine, body, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": ["revenue"], **body})


def test_time_shift_shows_an_earlier_period_in_the_row_of_a_later_one(check):
    """Revenue of the month before, in the row of each month: a fact row moves one month later (31 Jan to 28 Feb)."""
    check({"measures": ["revenue", "revenue@shift(-1, month)", "revenue@share(shift(-1, month))"], "by": ["month"],
           "period": ["2026-02-15", "2026-04-30"]},
          f"""WITH now AS (SELECT {M.format('order_date')} AS m, sum(amount) AS r FROM orders
                           WHERE order_date BETWEEN DATE '2026-02-15' AND DATE '2026-04-30' GROUP BY 1),
                  before AS (SELECT {M.format('d')} AS m, sum(amount) AS r
                             FROM (SELECT CAST(order_date + INTERVAL 1 MONTH AS DATE) AS d, amount FROM orders)
                             WHERE d BETWEEN DATE '2026-02-15' AND DATE '2026-04-30' GROUP BY 1)
             SELECT coalesce(now.m, before.m), now.r, before.r, before.r / nullif(now.r, 0)
             FROM now FULL JOIN before USING (m) ORDER BY 1""")


def test_a_day_with_no_day_a_month_before_is_empty_and_the_month_adds_up(check):
    """Shifted back a month by day, as Power BI's calendar DATEADD (EXTENDING, BLANKS): 28 February shows 28-31 January,
    29-31 March are empty (there is no 30 February), not 0; the days of March add up to February."""
    back = "CAST(d - INTERVAL 1 MONTH AS DATE)"
    got = check({"measures": ["revenue@shift(-1, month)", "orders@shift(-1, month)"], "by": ["day"], "period": ["2026-02-25", "2026-03-31"], "as_of": "2026-04-30"},
                f"""WITH days AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-02-25', DATE '2026-04-01', INTERVAL 1 DAY)),
                        moved AS (SELECT CAST(order_date + INTERVAL 1 MONTH AS DATE) d, sum(amount) v, count(*) n FROM orders GROUP BY 1)
                   SELECT days.d, CASE WHEN CAST({back} + INTERVAL 1 MONTH AS DATE) = days.d THEN coalesce(v, 0) END,
                          CASE WHEN CAST({back} + INTERVAL 1 MONTH AS DATE) = days.d THEN coalesce(n, 0) END
                   FROM days LEFT JOIN moved USING (d) ORDER BY 1""")
    assert [r[1] for r in got[-3:]] == [None, None, None] and got[3][2] > got[2][2]      # 28 February: four days of January
    march = sum(r[1] for r in got if r[0].month == 3 and r[1] is not None)
    february = check({"measures": ["revenue"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"]},
                     "SELECT DATE '2026-02-01', sum(amount) FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'")[0][1]
    assert march == pytest.approx(february)


def test_a_window_shifted_by_a_month_ends_on_the_last_day_of_the_month_before(check):
    """The last day of each month, a month back (a bank: the balance at the previous month end): February reads 31 January,
    not 28-31 January moved onto 28 February; the 7 days up to it are 25-31 March for April."""
    def day(d: str, days: int = 1) -> str:
        return f"(SELECT {{}} FROM orders WHERE order_date BETWEEN DATE '{d}' - {days - 1} AND DATE '{d}')"
    rows = [("2026-02-01", "2026-01-31"), ("2026-03-01", "2026-02-28"), ("2026-04-01", "2026-03-31")]
    check({"measures": ["revenue@last(1, day)@shift(-1, month)", "orders@last(7, day)@shift(-1, month)"], "by": ["month"],
           "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-04-30"},
          " UNION ALL ".join(f"SELECT DATE '{m}', {day(d).format('sum(amount)')}, {day(d, 7).format('count(*)')}" for m, d in rows) + " ORDER BY 1")


def test_time_shift_moves_the_life_of_an_entity_too(check):
    """Buyers in their first 7 days a week later: the order and the anchor move together (the same days of life), old
    enough by the moved dates; the cohort is the customer's own, as DAX's DATEADD keeps a filter on the customer (until
    20 Dec 2026 the month of the moved anchor: the row of March held the cohorts of 22 February to 24 March)."""
    check({"measures": ["buyers@D7@shift(-1, week)"], "by": ["cohort_month"], "as_of": AS_OF},
          f"""SELECT {M.format('c.first_order_date')}, count(DISTINCT o.customer_id)
             FROM orders o JOIN customers c USING (customer_id)
             WHERE o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6
               AND c.first_order_date + 7 <= DATE '{AS_OF}' - 6
             GROUP BY 1 ORDER BY 1""", notes=1)


def test_a_shifted_life_window_is_empty_for_its_own_cohorts_too_young(check):
    """By cohort week, a week back: the cohorts old enough are those whose anchor a week later is (up to 7 March as of 20
    March), so the week of 9 March, which has a row (D7 unshifted counts its days up to 14 March), is empty, not 0, and
    the note names 7 March (until 21 Dec 2026 it was 0, with no note)."""
    week = "CAST(date_trunc('week', c.first_order_date) AS DATE)"
    got = check({"measures": ["buyers@D7", "buyers@D7@shift(-1, week)"], "by": ["cohort_week"], "as_of": AS_OF},
                f"""SELECT {week},
                      count(DISTINCT CASE WHEN o.order_date <= c.first_order_date + 6 THEN o.customer_id END),
                      CASE WHEN {week} > DATE '2026-03-07' THEN NULL ELSE count(DISTINCT CASE
                        WHEN o.order_date <= c.first_order_date + 6 AND c.first_order_date + 7 <= DATE '{AS_OF}' - 6 THEN o.customer_id END) END
                    FROM orders o JOIN customers c USING (customer_id)
                    WHERE o.order_date >= c.first_order_date AND c.first_order_date <= DATE '{AS_OF}' - 6
                    GROUP BY 1 ORDER BY 1""", notes=["AFTER_AS_OF", "PARTLY_LIVED"])
    assert got[-1][2] is None and got[-2][2] is not None


@pytest.mark.parametrize("by, cohort", [(["cohort_month"], None), ([], ["2026-03-01", "2026-03-31"])])
def test_a_shift_forward_keeps_the_last_cohort_known(check, by, cohort):
    """A month ahead, February reads 1-20 March as of 20 March. A cohort key and `cohort` read the rows' own cohorts,
    which the shift does not move: the March cohort's row holds its orders of 1-20 March, known, not empty because its
    month moved forward would start after as_of (until 21 Dec 2026 it was empty, with a note; `cohort` of March, the
    whole answer)."""
    month = "CAST(date_trunc('month', c.first_order_date) AS DATE)"
    cut = "AND c.first_order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'" if cohort else ""
    got = check({"measures": ["revenue@shift(1, month)"], "by": by, "as_of": AS_OF, "period": ["2026-02-01", "2026-02-28"],
                 **({"cohort": cohort} if cohort else {})},
                f"""SELECT {f'{month}, ' if by else ''}sum(o.amount) FROM orders o JOIN customers c USING (customer_id)
                    WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '{AS_OF}' AND o.order_date >= c.first_order_date {cut}
                    {'GROUP BY 1 ORDER BY 1' if by else ''}""")
    assert got[-1][-1] > 0


def test_a_shifted_nested_measure_by_a_cohort_key_is_answered(engine):
    """A nested measure over a formula has no fact: its inner statement reads the cohorts (a KeyError on 21 Dec 2026)."""
    got = engine.compile({"measures": ["buyers@D7", "median_aov@D30@shift(-1, month)"], "by": ["cohort_week"], "as_of": AS_OF})
    assert "PARTLY_LIVED" in [n.code for n in got.notes]


@pytest.mark.parametrize("ref, message", [
    ("revenue@shift(-1, month)@shift(-1, year)", "already shifted"),
    ("revenue@shift(-1, fortnight)", "unknown modifier"),
    ("revenue@shift(0, month)", "unknown modifier"),
    ("revenue@shift(-1,month", "unknown measure"),
])
def test_bad_time_shifts_are_refused(engine, ref, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": [ref]})


@pytest.mark.parametrize("ref, message", [
    ("revenue@life(13, 7)", "first day of life comes after the last"),
    ("revenue@life(7, 13)@D7", "another life window"),
    ("revenue@life(7, 13", "unknown measure"),
    ("revenue@life(-10000, 13)", "unknown modifier"),     # days of life from -9999 (life(-1, 13) reaches the day before the anchor)
    ("revenue@D10000", "unknown modifier"),
    ("revenue@D0", "unknown modifier"),                   # a length: the first 0 days are none (the anchor day is DAY0, or D1)
    ("revenue@D28@D7", "another life window"),
])
def test_bad_life_windows_are_refused(engine, ref, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"measures": [ref]})


def test_short_life_windows_are_ranges(engine):
    same = engine.compile({"measures": ["revenue@D7", "revenue@life(0, 6)", "revenue@DAY6", "revenue@life(6,6)"], "as_of": AS_OF})
    assert same.sql.count('SUM(r."v') == 2                 # two instances, not four
    with pytest.raises(ModelError, match="reserved"):
        build({**SHOP, "modifiers": {"life": {"where": "{status} = 'x'"}}})


@pytest.mark.parametrize("lag", [None, 0, 3])
def test_without_as_of_a_request_is_answered_as_of_the_last_complete_day(lag):
    """Today is not complete: a cohort whose 7th day is today would count as mature with that day empty. The default is
    today minus the model's as_of_lag (1 when absent)."""
    import datetime as dt
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    if lag is not None:
        raw["as_of_lag"] = lag
    engine = Engine(build(raw))
    request = {"measures": ["arpu@D7", "retention"], "by": ["cohort_week", "life_week"]}
    day = dt.date.today() - dt.timedelta(days=1 if lag is None else lag)
    assert engine.sql(request) == engine.sql(request | {"as_of": day.isoformat()})
    assert engine.sql(request) != engine.sql(request | {"as_of": (day + dt.timedelta(days=1)).isoformat()})


@pytest.mark.parametrize("lag", [-1, 1.5, True, "1"])
def test_a_wrong_as_of_lag_is_refused(lag):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["as_of_lag"] = lag
    with pytest.raises(ModelError, match="as_of_lag"):
        build(raw)


def test_small_groups_are_merged_into_one_row_counted_again(backend, con):
    """min_group: rows of month x country with fewer than 30 buyers (and the rows without a country) are merged into one
    row of their month, flagged is_other (a month is never merged: the calendar stays whole): distinct buyers, the median
    customer and the top customer left out (in its own group) are counted again over the merged rows, not added up."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["min_group"] = "buyers >= 30"
    engine = Engine(build(raw), dialect=backend.name)
    compiled = engine.compile({"measures": ["buyers", "revenue", "median_customer", "revenue@no_top1"], "by": ["month", "country"]})
    assert compiled.columns[-1] == "is_other" and any("merged into one row, is_other, one per value of month" in n for n in compiled.notes)
    got = [tuple(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in r) for r in backend.query(compiled.sql)]
    want = con.execute(f"""
        WITH r AS (SELECT {M.format('order_date')} m, country, customer_id, order_id, amount FROM orders JOIN customers USING (customer_id)),
             grp AS (SELECT m, country, count(DISTINCT customer_id) b FROM r GROUP BY ALL),
             top AS (SELECT m, country, customer_id FROM (SELECT *, row_number() OVER (PARTITION BY m, country ORDER BY s DESC, customer_id) rn
                     FROM (SELECT m, country, customer_id, sum(amount) s FROM r GROUP BY ALL)) WHERE rn = 1),
             lab AS (SELECT r.*, g.b < 30 small, t.customer_id IS NOT NULL is_top FROM r
                     JOIN grp g ON g.m = r.m AND g.country IS NOT DISTINCT FROM r.country
                     LEFT JOIN top t ON t.m = r.m AND t.country IS NOT DISTINCT FROM r.country AND t.customer_id = r.customer_id),
             merged AS (SELECT m, CASE WHEN small THEN NULL ELSE country END country, small,
                               customer_id, amount, is_top FROM lab),
             per AS (SELECT m, country, small, customer_id, sum(amount) s FROM merged GROUP BY ALL)
        SELECT a.m, a.country, a.b, a.v, p.med, a.trimmed, a.small FROM
          (SELECT m, country, small, count(DISTINCT customer_id) b, sum(amount) v, sum(amount) FILTER (WHERE NOT is_top) trimmed
           FROM merged GROUP BY ALL) a
          JOIN (SELECT m, country, small, median(s) med FROM per GROUP BY ALL) p
            ON p.m IS NOT DISTINCT FROM a.m AND p.country IS NOT DISTINCT FROM a.country AND p.small = a.small
        ORDER BY a.small, a.m NULLS LAST, a.country NULLS LAST""").fetchall()
    others = [w[0] for w in want if w[-1]]
    assert len(got) == len(want) and len(others) > 1 and len(set(others)) == len(others) and None not in others
    for g, w in zip(got, want):
        assert g[:2] == w[:2] and g[-1] is w[-1], (g, w)      # a boolean everywhere (on ClickHouse it was 0 or 1 until 10 Dec 2026)
        assert g[2:-1] == pytest.approx([float(v) for v in w[2:-1]], rel=1e-9), (g, w)


def test_a_group_whose_condition_is_empty_is_merged_as_small():
    """min_group `revenue >= 1000`: a country whose only order has no amount has an empty revenue, so whether it is small
    cannot be told; it is merged as a small one (with YY, which is small), not kept as a row of its own. Found by mutation
    testing (docs/design/mutations.md): the shop's min_group, a count of buyers, is never empty."""
    import duckdb
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("INSERT INTO customers VALUES (9100, DATE '2026-02-05', 1, 'XX', NULL, NULL), (9101, DATE '2026-02-06', 1, 'YY', NULL, NULL)")
    con.execute("INSERT INTO orders VALUES (91000, 9100, 1, DATE '2026-02-05', NULL, 'completed', NULL, 'EUR', NULL), "
                "(91001, 9101, 1, DATE '2026-02-06', 300.0, 'completed', NULL, 'EUR', NULL)")
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["min_group"] = "revenue >= 1000"
    got = con.execute(Engine(build(raw)).compile({"measures": ["revenue", "orders"], "by": ["country"]}).sql).fetchall()
    want = con.execute("""
        WITH g AS (SELECT c.country, sum(o.amount) v, count(DISTINCT o.order_id) n FROM orders o LEFT JOIN customers c USING (customer_id) GROUP BY 1),
             lab AS (SELECT *, NOT coalesce(v >= 1000, FALSE) AS small FROM g)
        SELECT CASE WHEN small THEN NULL ELSE country END, sum(v), sum(n), small FROM lab GROUP BY 1, 4 ORDER BY 4, 1 NULLS LAST""").fetchall()
    assert [r for r in want if r[3]] == [(None, 300.0, 2, True)]
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g[0] == w[0] and g[2:] == w[2:] and g[1] == pytest.approx(w[1], rel=1e-9), (g, w)


def test_min_group_off_in_a_request_and_without_a_breakdown(engine, con):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["min_group"] = "buyers >= 30"
    merging = Engine(build(raw))
    request = {"measures": ["revenue"], "by": ["country"]}
    roles = [c["role"] for c in merging.run(request | {"by": ["month", "country"], "totals": True}, con=con).to_dict()["columns"]]
    assert roles == ["key", "key", "measure", "other", "total"]
    assert merging.compile(request | {"min_group": False}).sql == engine.compile(request).sql
    assert merging.compile({"measures": ["revenue"]}).columns == ("revenue",)
    with pytest.raises(QueryError, match="min_group: expected true or false"):
        merging.compile(request | {"min_group": 30})
    for bad, message in [("buyers", None), ("nope >= 3", "measures only"), ("country = 'DE'", "measures only"), (30, "expected an SQL")]:
        raw["min_group"] = bad
        if message is None:
            build(raw)      # a measure alone is a condition the database decides (a number is true when not 0)
            continue
        with pytest.raises(ModelError, match=message):
            build(raw)


DE_REFUNDS = """o AS (SELECT o.* FROM orders o JOIN customers c USING (customer_id) WHERE c.country = 'DE' AND o.status = 'refunded')"""


def test_a_quiet_day_has_its_row_and_its_window(check):
    """German refunds in February leave 9 days without an order: each still has a row, with 0 orders and 0 revenue, no median,
    and the buyers of the 7 days up to it, which a window reads from the days before."""
    check({"measures": ["orders", "revenue", "median_order", "buyers@last(7, day)"], "by": ["day"], "period": ["2026-02-01", "2026-02-28"],
           "filters": {"country": "DE", "status": "refunded"}, "as_of": "2026-04-30"},
          f"""WITH {DE_REFUNDS}, t AS (SELECT CAST(d AS DATE) AS d FROM range(DATE '2026-02-01', DATE '2026-03-01', INTERVAL 1 DAY) r(d))
             SELECT d, (SELECT count(*) FROM o WHERE order_date = d), coalesce((SELECT sum(amount) FROM o WHERE order_date = d), 0),
                    (SELECT median(amount) FROM o WHERE order_date = d),
                    (SELECT count(DISTINCT customer_id) FROM o WHERE order_date BETWEEN d - 6 AND d)
             FROM t ORDER BY 1""")


def test_fill_false_keeps_only_the_rows_with_data(check):
    check({"measures": ["orders", "revenue"], "by": ["day"], "period": ["2026-02-01", "2026-02-28"],
           "filters": {"country": "DE", "status": "refunded"}, "fill": False},
          f"""WITH {DE_REFUNDS} SELECT order_date, count(*), sum(amount) FROM o
             WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' GROUP BY 1 ORDER BY 1""")


def test_two_calendar_keys_of_one_date_are_filled_with_the_periods_a_day_is_in(check):
    """German refunds of February by week and day: `fill` adds a row for each day of the period under its own week, 0 on
    the 9 quiet days, and no row for a day under another week (every week crossed with every day gave 140 rows, 112 of
    them of pairs no day has, with 0: until 12 Dec 2026). Cohort keys alike, by the days of `cohort`: a week across two
    months is a row of each, the weeks after the last first order (18 April) have 0 new customers, and the week of 4
    May is no week of March. By day, week and month over four months (more periods than are written out one by one)."""
    days = "d AS (SELECT CAST(r AS DATE) AS d FROM range(DATE '{}', DATE '{}', INTERVAL 1 DAY) t(r))"
    week, month = "CAST(date_trunc('week', {}) AS DATE)", "CAST(date_trunc('month', {}) AS DATE)"
    got = check({"measures": ["orders", "revenue"], "by": ["week", "day"], "period": ["2026-02-01", "2026-02-28"],
                 "filters": {"country": "DE", "status": "refunded"}, "as_of": "2026-04-30"},
                f"""WITH {DE_REFUNDS}, {days.format('2026-02-01', '2026-03-01')}
                    SELECT {week.format('d.d')}, d.d, count(o.order_id), coalesce(sum(o.amount), 0) FROM d LEFT JOIN o ON o.order_date = d.d GROUP BY 1, 2 ORDER BY 1, 2""")
    assert len(got) == 28 and sum(r[2] == 0 for r in got) == 9
    got = check({"measures": ["new_customers"], "by": ["cohort_month", "cohort_week"], "cohort": ["2026-03-20", "2026-05-10"], "as_of": "2026-05-31"},
                f"""WITH {days.format('2026-03-20', '2026-05-11')}, k AS (SELECT DISTINCT {month.format('d')} m, {week.format('d')} w FROM d)
                    SELECT k.m, k.w, (SELECT count(*) FROM customers c WHERE c.first_order_date BETWEEN DATE '2026-03-20' AND DATE '2026-05-10'
                                      AND {month.format('c.first_order_date')} = k.m AND {week.format('c.first_order_date')} = k.w) FROM k ORDER BY 1, 2""")
    assert len(got) == 10 and [r[2] == 0 for r in got] == [False] * 6 + [True] * 4 and len({r[1] for r in got}) == 8     # two weeks in two months each
    got = check({"measures": ["orders"], "by": ["day", "week", "month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30"},
                f"""WITH {days.format('2026-01-01', '2026-05-01')}
                    SELECT d.d, {week.format('d.d')}, {month.format('d.d')}, (SELECT count(*) FROM orders o WHERE o.order_date = d.d) FROM d ORDER BY 1""")
    assert len(got) == 120


def test_a_date_with_too_many_periods_to_fill_has_only_the_rows_with_data(check):
    """By day and year over 28 years (more than 10 000 days): neither key of that date is filled, the answer has the
    days with orders, each under its year, and says so (the years were filled before, each crossed with every day found)."""
    got = check({"measures": ["orders"], "by": ["day", "year"], "period": ["1999-01-01", "2026-12-31"], "as_of": "2026-12-31"},
                "SELECT order_date, CAST(date_trunc('year', order_date) AS DATE), count(*) FROM orders GROUP BY 1, 2 ORDER BY 1", notes=1)
    assert len({r[1] for r in got}) == 1 < len(got)


def test_a_row_fill_adds_after_as_of_is_empty(check):
    """German refunds by day of March to May as of 15 April: a quiet day up to 15 April has its row with 0 orders and 0
    revenue; a day after it is empty, not 0, whether refunds are dated there or not (nothing is known about it yet, as
    DAX shows a future month blank; no row after as_of is read, 16 Dec 2026)."""
    check({"measures": ["orders", "revenue"], "by": ["day"], "period": ["2026-03-01", "2026-05-31"],
           "filters": {"country": "DE", "status": "refunded"}, "as_of": "2026-04-15"},
          f"""WITH {DE_REFUNDS}, d AS (SELECT CAST(r AS DATE) AS day FROM range(DATE '2026-03-01', DATE '2026-06-01', INTERVAL 1 DAY) t(r))
             SELECT d.day, CASE WHEN count(o.order_id) = 0 AND d.day > DATE '2026-04-15' THEN NULL ELSE count(o.order_id) END,
                    CASE WHEN count(o.order_id) = 0 AND d.day > DATE '2026-04-15' THEN NULL ELSE coalesce(sum(o.amount), 0) END
             FROM d LEFT JOIN o ON o.order_date = d.day GROUP BY 1 ORDER BY 1""", notes=1)


def test_a_lived_cell_without_rows_is_in_the_triangle(check):
    """German refunds by cohort week and week of life: every week of the period (from the Monday before 1 January) crossed
    with every week of life found, once the whole cohort has lived it; a cell where nobody refunded has 0 buyers and no
    median, a week of life not yet lived has no cell."""
    check({"measures": ["buyers", "revenue", "median_order"], "by": ["cohort_week", "life_week"], "period": ["2026-01-01", "2026-02-28"],
           "filters": {"country": "DE", "status": "refunded"}, "as_of": AS_OF},
          f"""WITH c AS (SELECT customer_id, first_order_date AS a, CAST(date_trunc('week', first_order_date) AS DATE) AS m FROM customers WHERE country = 'DE'),
                  x AS (SELECT c.m, (o.order_date - c.a) // 7 AS k, o.customer_id, o.amount FROM orders o JOIN c USING (customer_id)
                        WHERE o.status = 'refunded' AND c.a BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
                  last AS (SELECT CAST(d AS DATE) AS m, least(CAST(d AS DATE) + 6, DATE '2026-02-28') AS e
                           FROM range(DATE '2025-12-29', DATE '2026-03-01', INTERVAL 7 DAY) r(d)),
                  lived AS (SELECT x.* FROM x JOIN last USING (m) WHERE last.e + CAST(k * 7 + 6 AS INTEGER) <= DATE '{AS_OF}'),
                  cells AS (SELECT last.m, k.k FROM last CROSS JOIN (SELECT DISTINCT k FROM lived) k
                            WHERE last.e + CAST(k.k * 7 + 6 AS INTEGER) <= DATE '{AS_OF}')
             SELECT cells.m, cells.k, count(DISTINCT l.customer_id), coalesce(sum(l.amount), 0), median(l.amount)
             FROM cells LEFT JOIN lived l USING (m, k) GROUP BY 1, 2 ORDER BY 1, 2""")


VISITS = f"""v AS (SELECT concat(customer_id, '/', order_date) AS k, count(*) AS n, count(*) FILTER (WHERE status = 'refunded') AS r
                   FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1)"""


def test_a_measure_per_visit_is_a_dimension_of_its_rows(check):
    """visit_orders and visit_refunds: orders and refunds of the same customer on the same day, as of 20 March; a visit
    after it has had no orders by then (0), as an entity without rows."""
    check({"measures": ["orders", "buyers", "revenue"], "by": ["visit_orders", "visit_refunds"], "as_of": AS_OF},
          f"""WITH {VISITS}
              SELECT coalesce(v.n, 0), coalesce(v.r, 0), count(*), count(DISTINCT o.customer_id), sum(o.amount)
              FROM orders o LEFT JOIN v ON v.k = concat(o.customer_id, '/', o.order_date) GROUP BY 1, 2 ORDER BY 1, 2""")


def test_a_measure_per_visit_is_counted_in_its_own_context(check):
    """The request's filters cut the counted rows, not the visits: completed February orders of German customers from
    visits of two orders or more, by the refunds of the visit (which the filter on status leaves out of the rows only)."""
    check({"measures": ["revenue", "orders"], "by": ["visit_refunds"], "period": ["2026-02-01", "2026-02-28"],
           "filters": {"visit_orders": {"between": [2, None]}, "status": "completed", "country": "DE"}, "as_of": AS_OF},
          f"""WITH {VISITS}
              SELECT v.r, sum(o.amount), count(*) FROM orders o JOIN customers c USING (customer_id)
              JOIN v ON v.k = concat(o.customer_id, '/', o.order_date)
              WHERE v.n >= 2 AND o.status = 'completed' AND c.country = 'DE' AND o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'
              GROUP BY 1 ORDER BY 1""")


def test_a_measure_per_visit_is_counted_for_the_visits_of_rows_that_ignore_a_filter(check):
    """The visits counted are those the request's rows can have: with an instance that ignores the filter on country, the
    rows of every country (and so their visits) are read, each visit still counted whole; only February's completed
    orders are counted, but a visit is counted over all its orders up to as_of."""
    check({"measures": ["orders", "orders@ignore(country)"], "by": ["visit_orders"], "period": ["2026-02-01", "2026-02-28"],
           "filters": {"country": "DE", "status": "completed"}, "as_of": AS_OF},
          f"""WITH {VISITS}
              SELECT v.n, count(*) FILTER (WHERE c.country = 'DE'), count(*) FROM orders o LEFT JOIN customers c USING (customer_id)
              JOIN v ON v.k = concat(o.customer_id, '/', o.order_date)
              WHERE o.status = 'completed' AND o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'
              GROUP BY 1 ORDER BY 1""")


def test_a_measure_per_value_on_another_table_is_counted_for_the_filtered_rows_only(backend, con):
    """A dimension per value of a dimension on another table (per product name, the events reach products): the values
    counted are those of February's rows that pass the request's filters (two products, German customers), each counted
    over all its rows up to as_of, of every customer and every day."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["product_carts"] = {"measure": "carts", "per": "product_name"}
    engine = Engine(build(raw), dialect=backend.name)
    compiled = engine.compile({"measures": ["carts"], "by": ["product_name", "product_carts"], "as_of": AS_OF, "period": ["2026-02-01", "2026-02-28"],
                               "filters": {"country": "DE", "product_name": ["Lamp", "Kite"]}})
    assert " IN (SELECT " in compiled.sql               # the products are narrowed to those of the filtered rows
    got = backend.query(compiled.sql)
    want = con.execute(f"""WITH pc AS (SELECT p.product_name, count(*) FILTER (WHERE e.event_type = 'cart') AS n FROM events e
                                       JOIN products p USING (product_id) WHERE e.event_time < DATE '{AS_OF}' + 1 GROUP BY 1)
                           SELECT p.product_name, pc.n, count(*) FILTER (WHERE e.event_type = 'cart') FROM events e
                           JOIN customers c USING (customer_id) JOIN products p USING (product_id) JOIN pc USING (product_name)
                           WHERE c.country = 'DE' AND p.product_name IN ('Lamp', 'Kite') AND CAST(e.event_time AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'
                           GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert got == want and len(got) == 2


def test_a_measure_per_value_of_an_attribute_of_the_entity(con):
    """per a dimension behind the entity: revenue of each customer's country as of 20 March, on each order; the orders of
    a customer without a country have no value; ad spend cannot reach a country and says so."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"]["country_revenue"] = {"measure": "revenue@completed", "per": "country"}
    engine = Engine(build(raw))
    compiled = engine.compile({"measures": ["orders", "spend"], "by": ["country_revenue"], "as_of": AS_OF})
    assert any("spend: empty in the rows broken down by country_revenue: spend has no link to country_revenue" in n for n in compiled.notes)
    got = con.execute(compiled.sql).fetchall()
    want = known(con, AS_OF).execute(f"""WITH s AS (SELECT c.country, sum(o.amount) AS v FROM orders o JOIN customers c USING (customer_id)
                                      WHERE o.order_date <= DATE '{AS_OF}' AND o.status <> 'refunded' AND c.country IS NOT NULL GROUP BY 1)
                           SELECT s.v, count(*), CAST(NULL AS DOUBLE) FROM orders o JOIN customers c USING (customer_id) LEFT JOIN s USING (country)
                           GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert got == [tuple(pytest.approx(v) if isinstance(v, float) else v for v in w) for w in want] and len(got) == 4


def funnel_sql(period: tuple[str, str], as_of: str, key: str = "customer_id", within: str = "1 DAY", steps: tuple[str, ...] = ("view", "cart", "purchase"),
               row: str = "CAST(date_trunc('month', a.t) AS DATE)", where: str = "TRUE", hold: str | None = None) -> str:
    """The keys of a funnel by hand, with correlated subqueries: every start (a view in the period whose window ends by
    as_of), the earliest next step at or after the previous one (with `hold`, of the start's value of that column), the
    start that got furthest (the earliest of those)."""
    nexts, lvl = "", "1"
    for n, step in enumerate(steps[1:], start=2):
        prev = "a.t" if n == 2 else f"t{n - 1}"
        nexts += f", (SELECT min(b.t) FROM e b WHERE b.k = a.k AND b.h = a.h AND b.y = '{step}' AND b.t >= {prev}) AS t{n}" if n == 2 else ""
        lvl += f" + CASE WHEN t{n} <= t1 + INTERVAL {within} THEN 1 ELSE 0 END"
    later = "".join(f", (SELECT min(c.t) FROM e c WHERE c.k = s.k AND c.h = s.h AND c.y = '{step}' AND c.t >= s.t{n - 1}) AS t{n}"
                    for n, step in enumerate(steps[2:], start=3))
    held = f"e.{hold}" if hold else "0"
    return f"""WITH e AS (SELECT e.{key} AS k, {held} AS h, e.event_time AS t, e.event_type AS y, ca.channel, cu.country FROM events e
                         LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca USING (campaign_id)
                         WHERE e.event_time < DATE '{as_of}' + 1 AND {held} IS NOT NULL AND {where}),
               s AS (SELECT a.k, a.h, a.t AS t1, {row} AS r{nexts}
                     FROM e a WHERE a.y = '{steps[0]}' AND CAST(a.t AS DATE) BETWEEN DATE '{period[0]}' AND DATE '{period[1]}'
                     AND a.t + INTERVAL {within} <= DATE '{as_of}' + 1),
               l AS (SELECT s.*{later} FROM s),
               v AS (SELECT *, {lvl} AS lvl FROM l),
               b AS (SELECT * FROM v QUALIFY row_number() OVER (PARTITION BY k ORDER BY lvl DESC, t1, r NULLS LAST) = 1)"""


def test_a_funnel_counts_the_steps_in_order_within_its_window(check):
    """purchase: a view, then a cart, then a purchase, within a day of the view, per customer; a customer is counted once,
    in the month of the start that got furthest (the earliest of those); a start whose day has not passed by as_of is not
    counted yet. Taking the first start, steps in any order or no limit of time would give other numbers."""
    check({"measures": ["purchase.viewed", "purchase.carted", "purchase.bought", "purchase_conversion"], "by": ["month"],
           "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-03-31"},
          funnel_sql(("2026-01-01", "2026-03-31"), "2026-03-31")
          + """ SELECT r, count(*), count(*) FILTER (WHERE lvl >= 2), count(*) FILTER (WHERE lvl >= 3),
                       count(*) FILTER (WHERE lvl >= 3) / count(*) FROM b GROUP BY 1 ORDER BY 1""")


def test_a_funnel_row_is_its_start_and_filters_cut_every_step(check):
    """By channel: the channel of the start's event, not of the purchase; a filter on the customer's country keeps the
    events of German customers at every step."""
    check({"measures": ["purchase.viewed", "purchase.bought"], "by": ["channel"], "period": ["2026-02-01", "2026-02-28"],
           "filters": {"country": "DE"}, "as_of": "2026-04-30"},
          funnel_sql(("2026-02-01", "2026-02-28"), "2026-04-30", row="a.channel", where="cu.country = 'DE'")
          + """ SELECT r, count(*), count(*) FILTER (WHERE lvl >= 3) FROM b GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_funnel_per_session(check):
    """session_purchase: a view, then a purchase within 2 hours, in the same visit: the key is the session."""
    check({"measures": ["session_purchase.viewed", "session_purchase.bought"], "by": ["week"], "period": ["2026-01-05", "2026-02-01"],
           "as_of": "2026-04-30"},
          funnel_sql(("2026-01-05", "2026-02-01"), "2026-04-30", key="visit_id", within="2 HOUR", steps=("view", "purchase"),
                     row="CAST(date_trunc('week', a.t) AS DATE)")
          + """ SELECT r, count(*), count(*) FILTER (WHERE lvl >= 2) FROM b GROUP BY 1 ORDER BY 1""")


def test_a_funnel_holds_a_product_through_its_steps(check):
    """product_purchase: the view, the cart and the purchase of one product; a customer who viewed one product and bought
    another reached only the steps of the product it went furthest with. Counted per customer, once; an event without a
    product is no step."""
    request = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-03-31"}
    held = check({**request, "measures": ["product_purchase.viewed", "product_purchase.carted", "product_purchase.bought"]},
                 funnel_sql(("2026-01-01", "2026-03-31"), "2026-03-31", hold="product_id")
                 + """ SELECT r, count(*), count(*) FILTER (WHERE lvl >= 2), count(*) FILTER (WHERE lvl >= 3) FROM b GROUP BY 1 ORDER BY 1""")
    free = check({**request, "measures": ["purchase.viewed", "purchase.carted", "purchase.bought"]},
                 funnel_sql(("2026-01-01", "2026-03-31"), "2026-03-31")
                 + """ SELECT r, count(*), count(*) FILTER (WHERE lvl >= 2), count(*) FILTER (WHERE lvl >= 3) FROM b GROUP BY 1 ORDER BY 1""")
    # the same customers start (in other months: the start that went furthest moves), fewer of them go through
    assert sum(h[1] for h in held) == sum(f[1] for f in free) and sum(h[3] for h in held) < sum(f[3] for f in free) / 2


def test_what_a_funnel_takes(engine):
    with pytest.raises(QueryError, match="a funnel's step takes filters"):
        engine.compile({"measures": ["purchase.bought@D7"]})
    with pytest.raises(QueryError, match="a funnel's step takes filters"):
        engine.compile({"measures": ["purchase.bought@no_whales"]})
    notes = engine.compile({"measures": ["purchase.bought"], "by": ["life_week"]}).notes
    assert any("purchase.bought: empty in the rows broken down by life_week:" in n and "life_week (a funnel's step)" in n for n in notes), notes
    assert "purchase.bought" in engine.request_schema()["properties"]["measures"]["description"]
    step = next(m for m in engine.catalog()["measures"] if m["name"] == "purchase.bought")
    assert (step["kind"], step["funnel"], step["step"], step["within"], step.get("hold")) == ("funnel step", "purchase", 3, "1 day", None)
    assert "in this order, all with the same product within 1 day" in engine.explain("product_purchase.bought")
    assert "go viewed (event_type = 'view') -> carted (event_type = 'cart') -> bought (event_type = 'purchase') in this order within 1 day"         in engine.explain("purchase.bought")
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    good = raw["funnels"]["purchase"]
    for spec, why in [({**good, "within": None}, "within is required"), ({**good, "within": "1 fortnight"}, "within is required"),
                      ({**good, "steps": {"viewed": "event_type = 'view'"}}, "two or more"), ({**good, "fact": "nope"}, "unknown fact"),
                      ({**good, "fact": "spend"}, "spend has no entity"), ({**good, "per": "orders_d7"}, "per must be entity or a dimension"),
                      ({**good, "steps": {"a": "x = 1", "b": "{orders_d7} > 1"}}, "reads orders_d7, a dimension from a measure"),
                      ({**good, "hold": "nope"}, "hold must be a dimension"), ({**good, "hold": "orders_d7"}, "hold must be a dimension"),
                      ({**good, "hold": "status"}, "events has no link to status"), ({**good, "nope": 1}, "unknown key 'nope'")]:
        with pytest.raises(ModelError, match=why):
            build({**raw, "funnels": {"purchase": spec}})


def saved_model(kind: str) -> Model:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["saved"] = {"by_month": {"request": {"measures": ["revenue", "orders", "arppu"], "by": ["month"], "as_of": AS_OF}, "as": kind}}
    return build(raw)


MONTHLY = f"""SELECT {M.format('order_date')}, sum(amount), count(*),
                     CASE WHEN count(DISTINCT customer_id) >= 20 THEN sum(amount) / count(DISTINCT customer_id) END
              FROM orders GROUP BY 1 ORDER BY 1"""


@pytest.mark.parametrize("kind", ["view", "table"])
def test_materialize_makes_views_and_tables_with_their_notes(con, backend, kind):
    """A saved request becomes a view or a table of the database, re-created on every run, with the rows of the request;
    on DuckDB and PostgreSQL its comment keeps the notes and as_of."""
    import duckdb
    want = known(con, AS_OF).execute(MONTHLY).fetchall()
    if backend.other is None:
        target = duckdb.connect()
        target.execute(DATA)
        read = lambda sql: target.execute(sql).fetchall()
    else:
        target = getattr(backend.other, "client", None) or backend.other.con
        read = backend.query
    engine = Engine(saved_model(kind), dialect=backend.name, con=target)
    try:
        for _ in range(2):                                 # a second run replaces what the first made
            lines = engine.materialize()
        assert lines[0] == f"{kind} by_month: as of {AS_OF}" and "shown only where buyers >= 20" in lines[1]
        got = read('SELECT * FROM by_month ORDER BY 1')
        assert len(got) == len(want) and all(a == pytest.approx(b) if isinstance(b, float) else a == b for g, w in zip(got, want) for a, b in zip(g, w))
        if backend.name in ("duckdb", "postgres", "pg_duckdb"):
            comment = (read(f"SELECT comment FROM duckdb_{kind}s() WHERE {kind}_name = 'by_month'") if backend.name == "duckdb"
                       else read("SELECT obj_description('by_month'::regclass)"))[0][0]
            meta = json.loads(comment)
            assert meta["as_of"] == AS_OF and meta["notes"][0] == {"code": "GUARD", "text": "arppu: shown only where buyers >= 20 (the model's guard)"} and meta["request"]["by"] == ["month"]
    finally:
        engine._command(f"DROP {kind.upper()} IF EXISTS by_month", target)


def test_materialize_writes_files_with_their_notes(con, tmp_path):
    import pyarrow.parquet as pq
    lines = Engine(saved_model("parquet"), con=con).materialize(out=tmp_path)
    assert lines[0] == f"parquet {tmp_path / 'by_month.parquet'}: {len(known(con, AS_OF).execute(MONTHLY).fetchall())} rows"
    table = pq.read_table(tmp_path / "by_month.parquet")
    assert table.column_names == ["month", "revenue", "orders", "arppu"]
    assert "buyers >= 20" in json.loads(table.schema.metadata[b"maratus"])["notes"][0]["text"]
    Engine(saved_model("xlsx"), con=con).materialize(out=tmp_path)
    sheets = read_xlsx(tmp_path / "by_month.xlsx")
    assert len(sheets["answer"]) == len(known(con, AS_OF).execute(MONTHLY).fetchall()) + 1 and "buyers >= 20" in str(sheets["notes"])


def test_the_command_line_materializes_into_a_duckdb_file(tmp_path, capsys):
    import duckdb

    from maratus.__main__ import main
    db = tmp_path / "shop.duckdb"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    assert main(["materialize", str(MODEL), str(db), "--out", str(tmp_path / "new" / "files")]) == 0
    out = capsys.readouterr().out
    assert "view cohort_arpu: as of" in out and "table monthly: as of" in out and f"xlsx {tmp_path / 'new' / 'files' / 'funnel_by_channel.xlsx'}" in out
    with duckdb.connect(str(db), read_only=True) as c:
        assert c.execute("SELECT count(*) FROM cohort_arpu").fetchone()[0] > 0 and c.execute("SELECT count(*) FROM monthly").fetchone()[0] > 0
    assert main(["materialize", str(MODEL), str(db), "--only", "nothing"]) == 1


@pytest.mark.parametrize("spec, why", [
    ({"request": {"measures": ["revenue"]}, "as": "csv"}, "as must be one of view, table, xlsx, parquet"),
    ({"request": {"measures": ["nope"]}}, "saved x: request: unknown measure"),
    ({"request": "revenue"}, "request: expected a mapping"),
    ({"request": {"measures": ["revenue"]}, "into": "x"}, "unknown key 'into'"),
])
def test_a_saved_request_is_checked_when_the_model_is_loaded(spec, why):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    with pytest.raises(ModelError, match=why):
        build({**raw, "saved": {"x": spec}})
    with pytest.raises(ModelError, match="a plain name"):
        build({**raw, "saved": {"by month": {"request": {"measures": ["revenue"]}}}})


def test_a_session_is_counted_whole_when_the_period_cuts_it(check):
    """session_carts counts every cart of the session up to as_of, also those before or after the period: sessions
    cross midnight, so a session started on 31 January has carts on 1 February and the other way round."""
    check({"measures": ["carts", "session_purchase.viewed"], "by": ["session_carts"], "period": ["2026-02-01", "2026-02-10"], "as_of": AS_OF},
          f"""WITH s AS (SELECT visit_id, count(*) FILTER (WHERE event_type = 'cart') AS n FROM events
                         WHERE event_time < DATE '{AS_OF}' + 1 GROUP BY 1),
                  e AS (SELECT e.*, coalesce(s.n, 0) AS n FROM events e LEFT JOIN s USING (visit_id)
                        WHERE CAST(e.event_time AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-02-10'),
                  f AS (SELECT visit_id, n, min(event_time) AS t FROM e WHERE event_type = 'view' GROUP BY 1, 2)
             SELECT n, count(*) FILTER (WHERE event_type = 'cart'), (SELECT count(*) FROM f WHERE f.n = x.n)
             FROM (SELECT DISTINCT n FROM e) x JOIN e USING (n) GROUP BY n ORDER BY 1""")


@pytest.mark.parametrize("body, code, meant", [
    ({"measures": ["sales@D7"]}, "UNKNOWN_MEASURE", "revenue@D7"),          # a synonym of the model, the modifiers kept
    ({"measures": ["revenu"]}, "UNKNOWN_MEASURE", "revenue"),
    ({"measures": ["nothing_like_it"]}, "UNKNOWN_MEASURE", None),
    ({"by": ["Market"]}, "UNKNOWN_DIMENSION", "country"),
    ({"by": ["mnth"]}, "UNKNOWN_DIMENSION", "month"),
    ({"filters": {"countyr": ["DE"]}}, "UNKNOWN_DIMENSION", "country"),
    ({"filters": {"mnth": ["2026-01-01"]}}, "UNKNOWN_DIMENSION", None),      # a filter takes no calendar key: none suggested
    ({"measures": ["revenue@pad"]}, "UNKNOWN_MODIFIER", "paid"),
    ({"mesures": ["revenue"]}, "UNKNOWN_KEY", "measures"),
    ({"measures": ["revenue@D7@D14"]}, "CONFLICT", None),
    ({"measures": ["revenue"], "totals": True}, "CONFLICT", None),
    ({"measures": ["revenue"], "limit": 0}, "BAD_VALUE", None),
    ({"measures": ["x"], "formulas": {"x": "revenue +"}}, "BAD_FORMULA", None),
])
def test_an_error_has_a_stable_code_and_the_name_probably_meant(engine, body, code, meant):
    """What an agent branches on: the code, and the name to retry with (from the model's names and synonyms)."""
    request = {"measures": ["revenue"], **body}
    with pytest.raises(QueryError) as e:
        engine.compile(request)
    assert e.value.code == code and e.value.suggestion == meant, (e.value.code, str(e.value))
    assert str(e.value).endswith(f"; did you mean {meant}?") == (meant is not None)


@pytest.mark.parametrize("asked, suggested", [
    ("revenue@ paid", "revenue@paid"),
    ("revenue @ paid", "revenue@paid"),
    ("revenue@paid @D7", "revenue@paid@D7"),
])
def test_a_reference_with_spaces_suggests_the_name_without_them(engine, asked, suggested):
    with pytest.raises(QueryError) as e:
        engine.compile({"measures": [asked]})
    assert e.value.suggestion == suggested
    assert str(e.value) == f"unknown measure {asked!r}; did you mean {suggested}?"


def test_a_request_key_of_another_layer_suggests_the_request_key(engine):
    with pytest.raises(QueryError) as e:
        engine.compile({"metrics": ["revenue"]})
    assert e.value.code == "UNKNOWN_KEY"
    assert str(e.value) == "query: unknown keys ['metrics']; did you mean measures?"


def test_a_fact_read_only_for_a_period_says_so_by_its_code():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["needs_period"] = True
    for key in ("controls", "saved"):
        raw.pop(key)
    with pytest.raises(QueryError) as e:
        Engine(build(raw)).compile({"measures": ["revenue"]})
    assert e.value.code == "NEEDS_PERIOD"


def test_check_reads_a_time_from_a_measure_per_entity_as_a_time(con):
    """`{first_event} + INTERVAL 1 DAY` in a `where`: the dimension is the min of a time per entity, so check reads it as a
    time (a hospital, a music service: a NULL typed as a number made check report a problem the request did not have)."""
    import yaml
    from conftest import MODEL
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"first_event_at": {"fact": "events", "agg": "min", "expr": "event_time"},
                        "first_day_events": {"fact": "events", "agg": "count", "where": "event_time < {first_event} + INTERVAL 1 DAY"}}
    raw["dimensions"]["first_event"] = {"measure": "first_event_at"}
    report = Engine(build(raw), con=con).check()
    assert report.ok, str(report)


def test_check_finds_rows_of_intervals_that_end_before_they_start_and_ties_of_a_next_key(con):
    """A ticket closed before it was opened holds on no day; two wallet changes of one customer at the same moment hold
    in an order the data does not give. Both are facts about the data, with how many rows."""
    from maratus import Engine
    tables = {"tickets": "(SELECT ticket_id, customer_id, opened_at, CASE WHEN ticket_id IN (3, 5) THEN opened_at - INTERVAL 1 HOUR "
                         "ELSE closed_at END AS closed_at FROM tickets)",
              "wallet": "(SELECT * FROM wallet UNION ALL SELECT customer_id, changed_at, balance + 1 FROM wallet "
                        "WHERE customer_id = (SELECT min(customer_id) FROM wallet))"}
    report = Engine(build(yaml.safe_load(MODEL.read_text(encoding="utf-8"))), tables, con=con).check()
    twice = 2 * con.execute("SELECT count(*) FROM wallet WHERE customer_id = (SELECT min(customer_id) FROM wallet)").fetchone()[0]
    assert report.ok and report.notes == (
        "fact tickets: 2 rows end before they start (to before from); they hold on no day and end on the day they start",
        (f"fact wallet: {twice:,} rows start at the same moment as another row of the same customer_id; which of them holds after "
         "that moment is not defined (the others hold for no time): a `time` column, or `ties`, would order them"), rates_note(con)), str(report)
    assert Engine.from_file(MODEL, con=con).check().notes == (rates_note(con),)


def test_check_finds_rows_of_an_entity_at_the_same_moment_on_a_fact_with_previous(con):
    """Two orders of a customer on one day: which is the previous row of the other is not defined. `check` counts them
    and binds the measures that read the previous values; with `time` ordering a day's orders it says nothing."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["repeats"] = {"table": "orders", "date": "order_date", "entity": "customer_id", "previous": {"previous_amount": "amount"}}
    raw["measures"]["amount_change"] = {"fact": "repeats", "agg": "sum", "expr": "amount - previous_amount", "where": "previous_amount > 0"}
    report = Engine(build(raw), con=con).check()
    ties = con.execute("SELECT sum(n) FROM (SELECT count(*) AS n FROM orders GROUP BY customer_id, order_date HAVING count(*) > 1)").fetchone()[0]
    note = (f"fact repeats: {ties:,} rows are at the same moment as another row of the same customer_id; which of them is the previous row "
            "of the other (previous: previous_amount) is not defined: a `time` column, or `ties`, would order them")
    mine = lambda r: tuple(n for n in r.notes if n.startswith("fact repeats"))    # the shop's other notes (a currency without a rate) aside
    assert ties > 0 and report.ok and mine(report) == (note,), str(report)
    raw["facts"]["repeats"]["time"] = "order_id"
    assert mine(Engine(build(raw), con=con).check()) == ()
    raw["measures"]["amount_change"]["expr"] = "amount - previous_amount_typo"
    assert "measure amount_change" in str(Engine(build(raw), con=con).check())


def test_check_hints_a_count_where_a_distinct_count_of_a_state_never_meets_two_rows(con, backend):
    """A distinct count of a state whose value never has two rows in force at once is a count: `check` says so (a hint,
    nothing changes). Not when rows overlap (the legacy plan held next to another), not for `touching` (two rows in a month
    one after the other are one customer), and for `each_day` not when two rows touch one day (a ticket reopened the moment
    it closed, at a time of day). Where it hints, the count is the hand-written distinct count."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= {"wallet_holders": {"fact": "wallet", "agg": "count_distinct", "expr": "customer_id"},
                        "ticket_customers": {"fact": "tickets", "agg": "count_distinct", "expr": "customer_id"},
                        "ticket_customer_days": {"fact": "tickets", "agg": "count_distinct", "expr": "customer_id", "read": "each_day"},
                        "subscribed_customer_days": {"fact": "subscriptions", "agg": "count_distinct", "expr": "customer_id", "read": "each_day"}}
    first = "(SELECT min(ticket_id) FROM tickets WHERE closed_at > opened_at GROUP BY customer_id)"
    tables = {"subscriptions": "(SELECT * FROM subscriptions WHERE plan <> 'legacy')",
              "tickets": f"(SELECT ticket_id, customer_id, opened_at, closed_at FROM tickets WHERE ticket_id IN {first} UNION ALL "
                         f"SELECT ticket_id + 100000, customer_id, closed_at, closed_at + INTERVAL '1' DAY FROM tickets WHERE ticket_id IN {first})"}
    connection = con if backend.name == "duckdb" else getattr(backend.other, "con", None) or backend.other.client
    hint = "measure {}: no value of customer_id has two rows of {} in force at once{} in the data: use count: same number, faster (agg: count, read: {}; " \
           "a hint, nothing is changed)"
    assert Engine(build(raw), con=connection, dialect=backend.name).check().notes == (hint.format("wallet_holders", "wallet", "", "closing"), rates_note(con))
    report = Engine(build(raw), tables, con=connection, dialect=backend.name).check()
    assert report.ok and report.notes == (
        hint.format("subscribers", "subscriptions", "", "closing"), hint.format("subscribers_at_start", "subscriptions", "", "opening"),
        hint.format("wallet_holders", "wallet", "", "closing"), hint.format("ticket_customers", "tickets", "", "closing"),
        hint.format("subscribed_customer_days", "subscriptions", " on a day", "each_day"), rates_note(con)), str(report)
    # what it hints at, written: every measure it named counts the same as a count
    hinted = [n.split(":")[0].removeprefix("measure ") for n in report.notes if "use count" in n]
    counted = copy.deepcopy(raw)
    for n in hinted:
        counted["measures"][n] = {**counted["measures"][n], "agg": "count", "read": build(raw).measures[n].on}
        del counted["measures"][n]["expr"]
    every = {"measures": hinted, "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-03-20"}
    distinct, plain = (backend.query(Engine(build(x), tables, dialect=backend.name).compile(every).sql) for x in (raw, counted))
    assert distinct == plain and len(hinted) == 5 and all(sum(r[k] for r in plain) > 0 for k in range(1, 6)), (distinct, plain)
    # the count it hints at is the distinct count: tickets open at the end of each month's last day
    q = {"measures": ["open_tickets"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-03-20"}
    got = backend.query(Engine(build(raw), tables, dialect=backend.name).compile(q).sql)
    want = con.execute(f"""WITH t AS {tables['tickets']}, m AS (SELECT DATE '2026-01-31' AS m, DATE '2026-01-31' AS e UNION ALL
                           SELECT DATE '2026-02-01', DATE '2026-02-28' UNION ALL SELECT DATE '2026-03-01', DATE '2026-03-20')
                           SELECT CAST(date_trunc('month', m) AS DATE), (SELECT count(DISTINCT customer_id) FROM t WHERE opened_at < m.e + 1
                           AND (closed_at IS NULL OR closed_at >= m.e + 1)) FROM m ORDER BY 1""").fetchall()
    assert got == want and all(n > 0 for _, n in want), (got, want)


def test_explain_says_which_rows_of_intervals_a_measure_counts(engine):
    """tickets_opened and tickets_closed are both a count of the rows of `tickets`, and were explained alike."""
    said = {m: engine.explain(m).splitlines()[1].split("; ")[1] for m in ("tickets_opened", "tickets_closed", "subscribers", "subscribers_at_start", "subscribed")}
    assert said["tickets_opened"] == "on the day each starts" and said["tickets_closed"] == "on the day each ends"
    assert said["subscribers"] == "those that hold at the end of the row's last day" and len(set(said.values())) == 5
    assert "count of rows in tickets, on the day each ends" in engine.describe()
