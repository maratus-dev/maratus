"""The nearest answerable requests of a refused one (docs/design/nearest.md): for each kind of refusal, the request
refused, the alternatives offered, and each alternative run and compared with SQL written by hand against the raw
tables; the data tells a right alternative from a plausible wrong one (a customer's acquisition channel against the
channels of the customer's orders)."""
from __future__ import annotations

import asyncio
import json
import pickle
import re
from pathlib import Path
from typing import get_args

import pytest
import yaml
from conftest import MODEL
from test_differential import DIFF_MODEL, case, compare, data, dirty, dirty_backend, requests, sharded  # noqa: F401 -- the fixtures too

from maratus import Engine, QueryError, build, load, nearest
from maratus.__main__ import main
from maratus.nearest_edits import Kind

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "bench" / "store" / "model.yaml"
ACQ = "customers cu JOIN campaigns aq ON aq.campaign_id = cu.acq_campaign_id"      # the campaign that brought the customer


def offered(engine: Engine, request: dict) -> list[dict]:
    """The alternatives' requests, in their order."""
    return [a.request for a in engine.nearest(request).alternatives]


# --- a dimension a measure cannot reach

def test_a_dimension_the_measure_cannot_reach_gets_the_same_column_in_its_role(engine, con, check):
    """new_customers by the channel of an order: customers have no link to an order's campaign. Offered: the channel of
    the campaign that brought the customer (the same column of campaigns in its role), that campaign's agency, and no
    breakdown. The agency of an order's campaign is near channel (campaigns joins agencies) but no customer reaches
    it: not offered."""
    asked = {"measures": ["new_customers"], "by": ["channel"]}
    found = engine.nearest(asked)
    assert [(r.code, r.text) for r in found.refused] == [("NO_LINK", "new_customers: empty in every row of the breakdown: customers has no link to channel")]
    assert [a.request for a in found.alternatives] == [{"measures": ["new_customers"], "by": ["acq_channel"]},
                                                       {"measures": ["new_customers"], "by": ["acq_agency"]}, {"measures": ["new_customers"]}]
    assert [a.kind for a in found.alternatives] == ["dimension", "dimension", "without_dimension"]
    assert found.alternatives[0].change.startswith("by acq_channel instead of channel: the same column of campaigns, read on its role acq_campaigns")
    got = check(found.alternatives[0].request, f"SELECT aq.channel, count(*) FROM {ACQ} GROUP BY 1 ORDER BY 1")
    check(found.alternatives[1].request, f"SELECT ag.agency, count(*) FROM {ACQ} LEFT JOIN agencies ag ON ag.agency_id = aq.agency_id GROUP BY 1 ORDER BY 1 NULLS LAST")
    check(found.alternatives[2].request, "SELECT count(*) FROM customers")
    # the plausible wrong answer, customers counted by the channels of their orders, is another number
    wrong = dict(con.execute("SELECT channel, count(DISTINCT customer_id) FROM orders JOIN campaigns USING (campaign_id) GROUP BY 1").fetchall())
    assert all(n != wrong[ch] for ch, n in got)


def test_a_filter_the_measure_cannot_reach_gets_the_same_values_on_its_role(engine, con, check):
    """A filter on the channel of an order, for new customers: the same values on the channel that brought them."""
    found = engine.nearest({"measures": ["new_customers"], "filters": {"channel": "paid"}})
    assert [a.request for a in found.alternatives] == [{"measures": ["new_customers"], "filters": {"acq_channel": "paid"}}, {"measures": ["new_customers"]}]
    assert found.alternatives[0].change.startswith("filtered on acq_channel instead of channel, with the same values")
    got = check(found.alternatives[0].request, f"SELECT count(*) FROM {ACQ} WHERE aq.channel = 'paid'")
    wrong = con.execute("SELECT count(DISTINCT customer_id) FROM orders JOIN campaigns USING (campaign_id) WHERE channel = 'paid'").fetchone()
    assert got[0][0] != wrong[0]
    check(found.alternatives[1].request, "SELECT count(*) FROM customers")


def test_one_measure_of_several_that_cannot_reach_the_breakdown(engine, check):
    """revenue and spend by country: ad spend has no customer. Offered: a dimension both reach near country (the
    channel that brought the customer, which customers join, and its agency), and revenue alone by country."""
    found = engine.nearest({"measures": ["revenue", "spend"], "by": ["country"]})
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue", "spend"], "by": ["acq_channel"]},
                                                       {"measures": ["revenue", "spend"], "by": ["acq_agency"]},
                                                       {"measures": ["revenue"], "by": ["country"]}]
    assert found.alternatives[2].change == "without spend: spend has no link to country; the other measures as asked"
    check(found.alternatives[0].request,
          f"""WITH r AS (SELECT aq.channel, sum(amount) v FROM orders JOIN {ACQ} USING (customer_id) GROUP BY 1),
                   s AS (SELECT channel, sum(cost) v FROM ad_spend JOIN campaigns USING (campaign_id) GROUP BY 1)
              SELECT channel, r.v, coalesce(s.v, 0) FROM r LEFT JOIN s USING (channel) ORDER BY 1""")
    check(found.alternatives[2].request, "SELECT country, sum(amount) FROM orders JOIN customers USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST")


def test_a_filter_of_one_measure_of_several(engine, check):
    """revenue and spend of Germany: spend cannot be cut by country. Offered: revenue alone; spend not cut by the
    filter (all of it) next to Germany's revenue; neither cut."""
    found = engine.nearest({"measures": ["revenue", "spend"], "filters": {"country": "DE"}})
    assert [(a.kind, a.request) for a in found.alternatives] == [
        ("without_measure", {"measures": ["revenue"], "filters": {"country": "DE"}}),
        ("unfiltered", {"measures": ["revenue", "spend@ignore(country)"], "filters": {"country": "DE"}}),
        ("without_filter", {"measures": ["revenue", "spend"]})]
    de = "SELECT sum(amount) FROM orders JOIN customers USING (customer_id) WHERE country = 'DE'"
    check(found.alternatives[0].request, de)
    check(found.alternatives[1].request, f"SELECT ({de}), (SELECT sum(cost) FROM ad_spend)")
    check(found.alternatives[2].request, "SELECT (SELECT sum(amount) FROM orders), (SELECT sum(cost) FROM ad_spend)")


def test_conditions_under_or(engine):
    """An unknown name under `or` is replaced there, the filter beside it kept; conditions a measure has no link to go, all of `or`, or do not cut it."""
    found = engine.nearest({"measures": ["revenue"], "filters": {"status": "completed", "or": [{"contry": "DE"}, {"channel": "paid"}]}})
    assert found.alternatives[0].request["filters"] == {"status": "completed", "or": [{"country": "DE"}, {"channel": "paid"}]}
    found = engine.nearest({"measures": ["revenue", "spend"], "filters": {"channel": "paid", "or": [{"country": "DE"}, {"channel": "organic"}]}})
    assert [(a.kind, a.request.get("filters")) for a in found.alternatives if a.kind != "without_measure"] == [
        ("unfiltered", {"channel": "paid", "or": [{"country": "DE"}, {"channel": "organic"}]}), ("without_filter", {"channel": "paid"})]


def test_a_modifier_whose_dimension_the_measure_cannot_reach(engine):
    """spend@de: the modifier filters on country, which ad spend has no link to; offered without the modifier."""
    found = engine.nearest({"measures": ["spend@de"]})
    assert [(a.kind, a.request) for a in found.alternatives] == [("without_modifier", {"measures": ["spend"]})]


def test_a_dimension_no_fact_of_the_measure_comes_near(engine, check):
    """revenue by product: no table of an order is near products. Only the request without the breakdown is
    offered: a channel or a country is another question, not a nearer one."""
    found = engine.nearest({"measures": ["revenue"], "by": ["product_name"]})
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue"]}]
    check(found.alternatives[0].request, "SELECT sum(amount) FROM orders")


# --- a life window no cohort has lived

def test_a_life_window_no_cohort_of_the_request_has_lived(engine, check):
    """revenue@D30 of March's cohorts as of 15 March: none has lived 30 days (the last cohort day old enough is 14
    February). Offered: the latest whole month of cohorts that have (January), and the longest window every cohort of
    March up to as_of has lived (D1)."""
    asked = {"measures": ["revenue@D30"], "by": ["cohort_month"], "cohort": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-15"}
    found = engine.nearest(asked)
    assert [r.code for r in found.refused] == ["AFTER_AS_OF"] and "the last cohort day old enough is 2026-02-14" in found.refused[0].text
    assert [(a.kind, a.request) for a in found.alternatives] == [
        ("cohorts", {**asked, "cohort": ["2026-01-01", "2026-01-31"]}), ("window", {**asked, "measures": ["revenue@D1"]})]
    check(found.alternatives[0].request,
          """SELECT DATE '2026-01-01', sum(amount) FROM orders JOIN customers USING (customer_id)
             WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' AND date_diff('day', first_order_date, order_date) < 30""")
    check(found.alternatives[1].request,
          """SELECT DATE '2026-03-01', sum(amount) FROM orders JOIN customers USING (customer_id)
             WHERE first_order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-15' AND order_date = first_order_date""")


def test_a_life_window_of_a_period_of_days(engine, check):
    """A period that is not whole months moves back by its own length, to end on the last cohort day old enough; the
    answer carries as_of, which its dates are counted from."""
    found = engine.nearest({"measures": ["arpu@D30"], "period": ["2026-03-10", "2026-03-31"]})
    as_of = engine.compile({"measures": ["revenue"]}).as_of
    assert as_of.isoformat() > "2026-05-01"        # today's: every cohort of March has lived 30 days
    assert not found.refused
    found = engine.nearest({"measures": ["arpu@D30"], "period": ["2026-03-10", "2026-03-31"], "as_of": "2026-03-31"})
    assert found.alternatives[0].request == {"measures": ["arpu@D30"], "period": ["2026-02-09", "2026-03-02"], "as_of": "2026-03-31"}
    check(found.alternatives[0].request,
          """SELECT sum(amount) FILTER (WHERE date_diff('day', first_order_date, order_date) < 30) / count(DISTINCT customer_id)
             FROM customers LEFT JOIN orders USING (customer_id) WHERE first_order_date BETWEEN DATE '2026-02-09' AND DATE '2026-03-02'""")


# --- conflicts, a period, names

def test_a_conflict_offers_the_request_without_what_it_names(engine, check):
    found = engine.nearest({"measures": ["revenue"], "totals": True})
    assert [(a.kind, a.request, a.change) for a in found.alternatives] == [
        ("without_key", {"measures": ["revenue"]}, "without totals: a request without `by` is its own total")]
    found = engine.nearest({"measures": ["revenue"], "by": ["month"], "sort_groups": True})
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue"], "by": ["month"]}]
    found = engine.nearest({"measures": ["revenue@D7@D30"], "as_of": "2026-04-30"})
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue@D30"], "as_of": "2026-04-30"}, {"measures": ["revenue@D7"], "as_of": "2026-04-30"}]
    check(found.alternatives[1].request,
          """SELECT sum(amount) FROM orders JOIN customers USING (customer_id)
             WHERE date_diff('day', first_order_date, order_date) < 7""", notes=1)   # the last cohort (18 April) has lived 7 days by 30 April: YOUNG_COHORTS is the rule, `run` drops it
    found = engine.nearest({"measures": ["purchase.bought@D7"]})
    assert [a.request for a in found.alternatives] == [{"measures": ["purchase.bought"]}]
    assert found.alternatives[0].change.startswith("purchase.bought instead of purchase.bought@D7: without @D7; a funnel's step takes filters")


def test_a_fact_read_only_for_a_period(con):
    """needs_period: 92 on orders: a request without a period gets the last 92 days; a longer one, its last 92."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["orders"]["needs_period"] = 92
    raw.pop("saved"), raw.pop("controls")                     # their requests have no period
    engine = Engine(build(raw), con=con)
    found = engine.nearest({"measures": ["revenue"], "as_of": "2026-03-31"})
    assert [r.code for r in found.refused] == ["NEEDS_PERIOD"]
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue"], "as_of": "2026-03-31", "period": "last 92 days"}]
    found = engine.nearest({"measures": ["revenue"], "period": ["2026-01-01", "2026-04-30"]})
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue"], "period": ["2026-01-29", "2026-04-30"]}]
    assert list(engine.run(found.alternatives[0].request).rows) == con.execute(
        "SELECT sum(amount) FROM orders WHERE order_date BETWEEN DATE '2026-01-29' AND DATE '2026-04-30'").fetchall()


def test_unknown_names_are_replaced_by_the_nearest_ones_together(engine, check):
    """Two unknown words: each replaced by its nearest name, in one request (either alone is still refused)."""
    found = engine.nearest({"measures": ["revenue@pad"], "by": ["contry"]})
    assert [(a.kind, a.request, a.change) for a in found.alternatives] == [
        ("name", {"measures": ["revenue@paid"], "by": ["country"]}, "paid instead of pad: the closest name; country instead of contry: the closest name")]
    check(found.alternatives[0].request, """SELECT country, sum(amount) FILTER (WHERE channel = 'paid') FROM orders JOIN customers USING (customer_id)
                                            JOIN campaigns USING (campaign_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    found = engine.nearest({"metrics": ["sales"], "group_by": ["market"]})        # MetricFlow's keys, a synonym of revenue and of country
    assert [a.request for a in found.alternatives] == [{"measures": ["revenue"], "by": ["country"]}]
    assert found.alternatives[0].change == ("measures instead of metrics: 'metrics' is a synonym of it; by instead of group_by: 'group_by' is a synonym of "
                                            "it; revenue instead of sales: 'sales' is a synonym of it; country instead of market: 'market' is a synonym of it")


def test_a_name_the_model_has_nothing_near(engine):
    """revenue by brand, in a model without brands: the request without the breakdown, saying why."""
    found = engine.nearest({"measures": ["revenue"], "by": ["brand"]})
    assert [(a.request, a.change) for a in found.alternatives] == [
        ({"measures": ["revenue"]}, "without the breakdown by brand: the model has no dimension named 'brand' or close to it")]


def test_a_malformed_request_and_a_formula_get_no_alternative(engine):
    for asked in [{"measures": ["revenue"], "limit": 0}, {"measures": ["revenue"], "period": ["2026-03-01", "2026-02-01"]},
                  {"measures": ["f"], "formulas": {"f": "revenue +"}}, {"measures": "revenue"}]:
        found = engine.nearest(asked)
        assert found.refused and not found.alternatives, asked
    assert engine.nearest({"measures": ["revenue"], "by": ["country"]}) == nearest(engine.model, {"measures": ["revenue"], "by": ["country"]})
    assert not engine.nearest({"measures": ["revenue"], "by": ["country"]}).refused


# --- the surfaces

def test_a_refusal_carries_its_alternatives_when_read(engine):
    with pytest.raises(QueryError) as e:
        engine.compile({"measures": ["revenue"], "totals": True})
    assert e.value._alternatives is None                      # nothing computed until read
    assert [a.request for a in e.value.alternatives] == [{"measures": ["revenue"]}]
    copied = pickle.loads(pickle.dumps(e.value))              # pickled without the model it remembers
    assert copied.asked is None and str(copied) == str(e.value) and [a.request for a in copied.alternatives] == [{"measures": ["revenue"]}]
    with pytest.raises(QueryError) as e:
        engine.values("markt")                                # a tool's own argument: no request to be near
    assert e.value.alternatives == ()


def test_the_command_line_says_why_and_what_is_answered(capsys):
    asked = json.dumps({"measures": ["new_customers"], "by": ["channel"]})
    assert main(["nearest", str(MODEL), "--request", asked]) == 1
    out = capsys.readouterr().out
    assert out.startswith("refused: NO_LINK: new_customers: empty in every row of the breakdown: customers has no link to channel\n")
    assert '1. by acq_channel instead of channel' in out and '   {"measures": ["new_customers"], "by": ["acq_channel"]}' in out
    assert main(["nearest", str(MODEL), "--request", asked, "--json"]) == 1
    said = json.loads(capsys.readouterr().out)
    assert said["refused"][0]["code"] == "NO_LINK" and said["alternatives"][0]["request"] == {"measures": ["new_customers"], "by": ["acq_channel"]}
    assert main(["nearest", str(MODEL), "--request", json.dumps({"measures": ["revenue"]})]) == 0
    assert capsys.readouterr().out == "answered as asked\n"


def test_the_mcp_server_returns_the_alternatives(con, tmp_path):
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server
    log = tmp_path / "refused.jsonl"

    async def run():
        async with Client(server(Engine.from_file(MODEL, con=con), refused=log)) as c:
            return [await c.call_tool(name, args) for name, args in [
                ("query", {"request": {"measures": ["revenue"], "totals": True}}),
                ("query", {"request": {"measures": ["new_customers"], "by": ["channel"]}}),
                ("query", {"request": {"measures": ["revenue"], "by": ["country"]}, "run": False}),
                ("catalog", {"names": ["revenue@whales"]})]]
    refused, emptied, answered, _ = asyncio.run(run())
    text = "".join(getattr(c, "text", "") for c in refused.content)
    assert refused.is_error and text.splitlines()[-2].endswith("CONFLICT: totals: a request without `by` is its own total")
    assert text.splitlines()[-1:] == [
        'alternatives: [{"request": {"measures": ["revenue"]}, "change": "without totals: a request without `by` is its own total", "kind": "without_key"}]']
    answer = emptied.structured_content or json.loads("".join(getattr(c, "text", "") for c in emptied.content))
    assert answer["alternatives"][0]["request"] == {"measures": ["new_customers"], "by": ["acq_channel"]}
    assert "alternatives" not in (answered.structured_content or {})
    lines = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [(x["tool"], x["code"], len(x["alternatives"])) for x in lines] == [("query", "CONFLICT", 1), ("query", "NO_LINK", 3), ("catalog", "UNKNOWN_MODIFIER", 0)]


def test_describe_tells_an_assistant_to_ask(engine):
    assert "comes back with the nearest requests it answers" in engine.describe()


def test_the_reference_has_every_kind_of_alternative():
    text = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8").split("### alternatives\n", 1)[1].split("\n## ", 1)[0]
    assert sorted(re.findall(r"^\| `(\w+)` \|", text, re.MULTILINE)) == sorted(get_args(Kind))


# --- the REES46 store model (bench/store): questions an analyst asks that it refuses

def test_the_store_model_offers_what_it_answers():
    """Compiled only (the data is outside the repository): the cohorts of users by a product's brand or category are
    the brand or category of the first product a user saw; the list price by that first category is the product's own
    category; the store's former dimension `hour` (0 .. 23) is the key hour_of_day of every dated fact, price changes too, and
    `hour` the hour of a day, so it is answered (22 Dec 2026); a cohort week too young for D7 moves back."""
    store = Engine(load(STORE))
    p = {"period": ["2020-03-01", "2020-03-31"], "as_of": "2020-04-30"}
    assert offered(store, {"measures": ["new_users", "conversion"], "by": ["brand"], **p})[:2] == [
        {"measures": ["new_users", "conversion"], "by": ["first_products__brand"], **p}, {"measures": ["new_users", "conversion"], "by": ["first_category"], **p}]
    assert offered(store, {"measures": ["new_users"], "by": ["category"], **p})[0] == {"measures": ["new_users"], "by": ["first_category"], **p}
    assert offered(store, {"measures": ["avg_list_price"], "by": ["first_category"], **p})[0] == {"measures": ["avg_list_price"], "by": ["category"], **p}
    assert store.compile({"measures": ["revenue", "price_cuts"], "by": ["hour"], **p}).columns == ("hour", "revenue", "price_cuts")
    week = {"measures": ["retention@D7"], "by": ["cohort_week"], "period": ["2020-04-27", "2020-04-30"], "as_of": "2020-04-30"}
    assert offered(store, week)[0] == {**week, "period": ["2020-04-21", "2020-04-24"]}
    assert offered(store, {"metrics": ["aov"], "group_by": ["category"], **p}) == [{"measures": ["aov"], "by": ["category"], **p}]


# --- every alternative of random requests against the reference evaluator

@case({"measures": ["revenue", "spend"], "by": ["country"], "as_of": "2026-04-30"})
@case({"measures": ["new_customers", "arpu"], "by": ["channel", "month"], "as_of": "2026-04-30"})
@case({"measures": ["new_customers"], "by": ["month"], "filters": {"channel": "paid"}, "as_of": "2026-04-30"})
@case({"measures": ["revenue@D30", "orders"], "by": ["cohort_month"], "cohort": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-15"})
@case({"measures": ["arpu@life(7, 13)"], "by": ["cohort_week"], "period": ["2026-03-20", "2026-03-31"], "as_of": "2026-03-31"})
@case({"measures": ["revenue@D7@D30"], "by": ["month"], "as_of": "2026-04-30"})
@sharded(requests)
def test_every_alternative_answers_as_the_reference_does(dirty, dirty_backend, data, req):  # noqa: F811 -- the fixtures imported above
    """Requests drawn as the differential test draws them; the alternatives of the refused ones (an empty measure, a
    window too long, a conflict) are each compared with the reference evaluator, on every database."""
    for a in nearest(DIFF_MODEL, req, dialect=dirty_backend[0].name).alternatives:
        compare(dirty, dirty_backend, data, {"by": [], **a.request})


def test_only_the_first_name_is_called_the_closest():
    """new_custmers by channel: the closest name has no link to channel. Another name was called the closest too, and an assistant took it for the spelling."""
    with pytest.raises(QueryError) as e:
        Engine.from_file(MODEL).compile({"measures": ["new_custmers"], "by": ["channel"]})
    assert e.value.suggestion == "new_customers"
    assert [a.request["measures"] == ["new_customers"] for a in e.value.alternatives] == ["the closest name" in a.change for a in e.value.alternatives] == [True, True, False]
    assert "a close name" in e.value.alternatives[-1].change


def test_a_misspelt_measure_without_a_link_to_the_breakdown(engine, check):
    """`spnd` by country: the ads' spend has no link to the customers' country. Nothing was offered, and for `ad_spend` another measure alone, the spread of the orders. Offered now: spend
    by the channel, which it reaches, each saying what is missing; and the other name after them."""
    found = engine.nearest({"measures": ["spnd"], "by": ["country"]})
    assert [(r.code, r.text) for r in found.refused] == [("UNKNOWN_MEASURE", "unknown measure 'spnd'; did you mean spend?")]
    assert [(a.kind, a.request) for a in found.alternatives] == [("dimension", {"measures": ["spend"], "by": [d]}) for d in ("acq_channel", "acq_agency", "channel")]
    assert all(a.change.startswith("spend instead of spnd: the closest name; spend: empty in every row of the breakdown: spend has no link to country; by ") for a in found.alternatives)
    check(found.alternatives[2].request, "SELECT channel, sum(cost) FROM ad_spend JOIN campaigns USING (campaign_id) GROUP BY 1 ORDER BY 1")
    asked = [{"measures": ["ad_spend"], "by": ["country"]}, {"measures": ["spnd"], "by": ["country"], "filters": {"country": ["DE"]}}, {"measures": ["revenue", "spnd"], "by": ["country"]},
             {"metrics": ["spend"], "group_by": ["country"]}, {"measures": ["spend"], "by": ["contry"]}, {"measures": ["spend@padi"], "by": ["country"]}]
    assert offered(engine, asked[0]) == [{"measures": ["spend"], "by": ["acq_channel"]}, {"measures": ["spend"], "by": ["acq_agency"]}, {"measures": ["order_spread"], "by": ["country"]}]
    assert offered(engine, asked[1]) == [{"measures": ["spend"]}]                                  # neither alone: the breakdown and the filter
    assert offered(engine, asked[2]) == [{"measures": ["revenue", "spend"], "by": ["acq_channel"]}, {"measures": ["revenue", "spend"], "by": ["acq_agency"]},
                                         {"measures": ["revenue"], "by": ["country"]}]
    assert [offered(engine, r)[0] for r in asked[3:]] == [{"measures": [m], "by": ["acq_channel"]} for m in ("spend", "spend", "spend@paid")]      # the key, the dimension, the modifier misspelt


def test_a_misspelt_measure_no_cohort_of_the_request_has_lived(engine):
    """The same of a life window: the cohorts old enough for it, not another measure."""
    cohort = {"by": ["cohort_month"], "cohort": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-15"}
    right, wrong = engine.nearest({"measures": ["revenue@D30"], **cohort}), engine.nearest({"measures": ["revnue@D30"], **cohort})
    assert [a.request for a in right.alternatives] == [a.request for a in wrong.alternatives][:2] and right.alternatives[0].kind == wrong.alternatives[0].kind == "cohorts"
    assert "no cohort of the request's cohort has lived D30" in wrong.alternatives[0].change
