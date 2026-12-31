"""A draft of the business rules from a query history (docs/design/drafts.md): the shop's made-up log of queries by
five analysts (examples/shop/queries.jsonl), drafted over the shop's tables. The queries are the reference: every
control runs the query itself next to the drafted request."""
from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path

import duckdb
import pytest
import yaml
from conftest import DATA

from maratus import Engine, load
from maratus.__main__ import main
from maratus.drafts import LogError, draft
from maratus.drafts.log import read_log

LOG = Path(__file__).resolve().parents[1] / "examples" / "shop" / "queries.jsonl"


@pytest.fixture(scope="module")
def shop_db():
    """A connection of its own: a draft reads the tables a database holds (information_schema), and tests that put their
    own tables into the session's `con` (campaigns_x, chg_*, ...) changed what it drafted, by the order the worker ran them in."""
    c = duckdb.connect()
    c.execute(DATA)
    yield c
    c.close()


@pytest.fixture(scope="module")
def shop(shop_db):
    return draft(LOG, shop_db)


def _texts(log: Path) -> list[str]:
    return [json.loads(line)["QUERY_TEXT"] for line in log.read_text(encoding="utf-8").splitlines()]


def test_the_draft_loads_and_its_yaml_is_the_model(shop, tmp_path):
    assert shop.built is not None and not shop.dropped
    assert yaml.safe_load(shop.yaml()) == shop.model
    (tmp_path / "model.yaml").write_text(shop.yaml(), encoding="utf-8")
    model = load(tmp_path / "model.yaml")
    assert set(model.controls) == set(shop.model["controls"])


def test_every_control_gives_the_query_s_numbers_but_the_one_whose_inner_join_drops_rows(shop):
    """The queries are the reference. Query 24 joins agencies by an inner join, which leaves out the orders of the
    campaign without an agency; the drafted model keeps them in the empty group: the control says so, it is not hidden."""
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert len(outcomes) == 44
    assert [n for n, o in outcomes.items() if not o.ok] == ["q24_buyers"]
    assert outcomes["q24_buyers"].problems == ("extra row (NULL): engine (196)",)
    assert not shop.ok
    said = shop.said[("controls", "q24_buyers")]
    assert said.sure == "low" and "its inner join of agencies leaves out" in said.why


def test_the_drafted_measures_count_what_the_queries_count(shop, shop_db):
    """Beside the controls: each drafted measure against SQL written here, so that a draft that merely agrees with
    itself would fail (revenue with and without refunds, the FILTER of completed orders, the ratio of carol's arppu)."""
    e = Engine(shop.built, con=shop_db)
    got = e.run({"measures": ["revenue_alice", "revenue_bob", "orders_alice", "orders_carol", "completed_orders", "arppu", "carts", "aov"]}).rows[0]
    want = shop_db.execute("""SELECT sum(amount) FILTER (WHERE status <> 'refunded'), sum(amount), count(*) FILTER (WHERE status <> 'refunded'), count(*),
                                 count(*) FILTER (WHERE status = 'completed'), sum(amount) / count(DISTINCT customer_id),
                                 (SELECT count(*) FROM events WHERE event_type = 'cart'),
                                 sum(amount) FILTER (WHERE status <> 'refunded') / count(*) FILTER (WHERE status <> 'refunded')
                          FROM orders""").fetchone()
    assert got == pytest.approx(want, rel=1e-12)
    assert shop.model["measures"]["revenue_alice"] == {"expr": "sum_amount@status_not_refunded"}
    assert shop.model["modifiers"]["status_not_refunded"] == {"where": "{status} <> 'refunded'"}


def test_two_definitions_of_revenue_are_both_kept_with_the_difference_between_them(shop, shop_db):
    """alice leaves refunded orders out of revenue, bob does not: two versions named by their authors, no `revenue`,
    and the difference's part is the refunded amount, month by month and in all."""
    measures = shop.model["measures"]
    assert "revenue" not in measures and {"revenue_alice", "revenue_bob", "orders_alice", "orders_carol", "customers_carol", "customers_dan"} <= set(measures)
    b = {x.alias: x for x in shop.disagreements}
    assert set(b) == {"revenue", "orders", "customers"}
    assert [v[:2] for v in b["revenue"].versions] == [("revenue_alice", "sum_amount@status_not_refunded"), ("revenue_bob", "sum_amount")]
    (head, body, _), (by_head, by_body, months) = b["revenue"].differences
    assert "in all" in head and "By month" in by_head
    refunded = shop_db.execute("SELECT sum(amount) FROM orders WHERE status = 'refunded'").fetchone()[0]
    total = [ln for ln in body.splitlines() if "measure: @status_not_refunded removed" in ln]
    assert len(total) == 1 and float(total[0].split()[-1].replace(",", "")) == pytest.approx(refunded, abs=0.005)
    monthly = shop_db.execute("""SELECT count(DISTINCT date_trunc('month', order_date)) FROM orders""").fetchone()[0]
    parts = [float(ln.split()[-1].replace(",", "")) for ln in by_body.splitlines() if "measure: @status_not_refunded removed" in ln]
    assert months == 3 * monthly and len(parts) == monthly and sum(parts) == pytest.approx(refunded, abs=0.005)
    assert shop.said[("measures", "revenue_alice")].sure == "low"
    assert "Disagreements" in shop.report() and "From `revenue_alice` to `revenue_bob`" in shop.report()


def test_a_slice_of_the_question_is_not_part_of_a_definition(shop):
    """alice's revenue of Germany in March (query 4) keeps her revenue's definition: the country is a member others
    pick too (FR) and group by; a paid channel (queries 8 and 9) is a repeated filter, a modifier, in no definition."""
    c = shop.model["controls"]["q04_revenue_orders"]["request"]
    assert c["measures"] == ["revenue_alice", "orders_alice"] and c["filters"] == {"country": ["DE"]}
    assert c["period"] == ["2026-03-01", "2026-03-31"]
    assert shop.model["controls"]["q08_revenue"]["request"]["filters"] == {"channel": ["paid"]}
    assert shop.model["modifiers"]["channel_paid"] == {"where": "{channel} = 'paid'"}
    assert shop.said[("modifiers", "channel_paid")].sure == "high"
    assert shop.model["measures"]["revenue_bob"] == {"expr": "sum_amount"}


def test_facts_dates_joins_dimensions_and_the_entity(shop):
    m = shop.model
    assert m["facts"]["orders"] == {"table": "orders", "date": "order_date", "entity": "customer_id", "joins": {"campaigns": "campaign_id"}}
    assert m["facts"]["events"]["date"] == "event_time" and m["facts"]["ad_spend"]["date"] == "day"
    assert m["facts"]["customers"]["date"] == "first_order_date"
    assert m["tables"]["campaigns"] == {"key": "campaign_id", "joins": {"agencies": "agency_id"}}
    assert m["entity"] == {"table": "customers", "key": "customer_id", "anchor": "first_order_date", "anchors": {"signup": "signup_date"},
                           "joins": {"customer_segments": "customer_id", "acq_campaigns": "acq_campaign_id"}}
    assert m["tables"]["customer_segments"] == {"bridge": "customer_id"}         # query 31's NOT IN: a customer in several segments
    assert set(m["dimensions"]) == {"country", "channel", "status", "agency", "product_name", "event_type", "customer_id", "first_order_date",
                                    "acq_channel", "acq_agency", "segment"}
    assert shop.said[("tables", "agencies")].sure == "medium"         # a campaign without an agency
    assert m["controls"]["q17_purchases_views"]["request"]["period"] == ["2026-02-01", "2026-02-28"]
    assert m["controls"]["q12_orders_completed_orders"]["request"]["by"] == ["day"]


def test_what_is_not_read_says_why(shop):
    why = dict(shop.skipped)
    assert why[25] == "failed in the log (execution_status FAILED)"
    assert why[29] == "the same statement as query 6" and why[32] == "not a SELECT (CREATE)"
    assert why[40].startswith("a moving frame of 7 rows over days, and 1 row of the query comes after a day without rows") and why[41].startswith("LIMIT without ORDER BY")
    assert 31 not in why and 42 not in why          # a NOT IN through a bridge, a view that aggregates: read (tests/test_drafts_shapes.py)
    assert why[46].startswith("a life window without a first day") and why[47].startswith("the WITH firsts: the first order_date")
    assert why[52].startswith("the table campaigns twice in the same role")
    assert len(why) == 8


def test_certainty(shop):
    said = shop.said
    assert said[("measures", "carts")].sure == "high"                  # two authors, two controls that pass
    assert said[("measures", "spend")].sure == "high"
    assert said[("measures", "aov")].sure == "medium"                  # one query
    assert said[("measures", "buyers")].sure == "low"                  # its control q24 differs
    assert said[("facts", "orders")].sure == "high"


def _draft(shop_db, rows):
    return draft([r if isinstance(r, dict) else {"query": r} for r in rows], shop_db)


def test_a_condition_that_is_not_equal_keeps_empty_values_out_as_sql_does(shop_db):
    """`country <> 'DE'` in SQL leaves the customers without a country out; the request's filter says so
    (`"empty": false`): without it the engine's `not` keeps them, and the control would differ. A second condition on
    the same column goes through a modifier, its SQL as written."""
    d = _draft(shop_db, ["SELECT count(*) AS n FROM orders JOIN customers USING (customer_id) WHERE country <> 'DE'",
                     "SELECT count(*) AS n FROM orders JOIN customers USING (customer_id) WHERE country NOT IN ('DE', 'FR')",
                     "SELECT count(*) AS n FROM orders JOIN customers USING (customer_id) WHERE country <> 'DE' AND country <> 'US'",
                     "SELECT count(*) AS n FROM orders JOIN customers USING (customer_id) WHERE country IS NULL"])
    assert d.ok, str(d.reconciliation)
    requests = [c["request"] for c in d.model["controls"].values()]
    assert requests[0]["filters"] == {"country": {"not": ["DE"], "empty": False}} and requests[0]["measures"] == ["n"]
    assert requests[1]["filters"] == {"country": {"not": ["DE", "FR"], "empty": False}}
    assert requests[2]["measures"] == ["n@country_not_us"] and d.model["modifiers"]["country_not_us"] == {"where": "{country} <> 'US'"}
    assert requests[3]["filters"] == {"country": {"empty": True}}
    assert d.model["facts"]["orders"]["date"] == "order_date" and d.said[("facts", "orders")].sure == "low"   # refunded_on has empty values


def test_one_author_s_condition_in_every_query_is_a_rule_and_otherwise_a_slice(shop_db):
    """bob writes `channel = 'paid'` in each of his revenue queries: his revenue is paid revenue; ann writes it once of
    twice: she slices. A log without authors is one author."""
    d = _draft(shop_db, [{"query": "SELECT sum(amount) AS revenue FROM orders o JOIN campaigns k USING (campaign_id) WHERE k.channel = 'paid'", "user": "bob"},
                     {"query": "SELECT status, sum(amount) AS revenue FROM orders o JOIN campaigns k USING (campaign_id) WHERE k.channel = 'paid' GROUP BY 1", "user": "bob"},
                     {"query": "SELECT sum(o.amount) AS revenue FROM orders o JOIN campaigns k USING (campaign_id) WHERE k.channel = 'paid'", "user": "ann"},
                     {"query": "SELECT date_trunc('month', order_date) AS m, sum(amount) AS revenue FROM orders GROUP BY 1", "user": "ann"}])
    assert d.model["measures"]["revenue_bob"] == {"expr": "sum_amount@channel_paid"}
    assert d.model["measures"]["revenue_ann"] == {"expr": "sum_amount"}
    assert d.ok, str(d.reconciliation)


def test_a_join_unique_on_neither_side_and_untrusted_sql_are_not_read(shop_db):
    d = _draft(shop_db, ["SELECT s.segment, count(*) AS n FROM orders o JOIN customer_segments s ON s.customer_id = o.customer_id GROUP BY 1",
                     "SELECT count(*) AS n FROM read_csv('secret.csv')",
                     "SELECT getenv('HOME') AS h, count(*) AS n FROM orders GROUP BY 1",
                     "SELECT count(*) AS n FROM orders WHERE customer_id = $1",
                     "SELECT sum(amount) AS a, count(*) AS n FROM orders o, customers c",
                     "SELECT count(*) AS n FROM nowhere",
                     "SELECT amount, count(*) AS n FROM orders"])
    why = dict(d.skipped)
    assert "unique on neither side" in why[1]
    assert why[2].startswith("a table function") and "GETENV" in why[3] and "a parameter" in why[4]
    assert why[5].startswith("a join without ON") and why[6] == "the table nowhere is not in the database"
    assert why[7].startswith("a column outside GROUP BY")
    assert d.built is not None and not d.model["measures"]


def test_log_formats(tmp_path):
    sql = tmp_path / "log.sql"
    sql.write_text("-- author: ann\nSELECT 1 AS a; SELECT ';' AS b;\n-- user: bob\nSELECT 2 AS c;\n", encoding="utf-8")
    entries, skipped = read_log(sql)
    assert [(e.text, e.author) for e in entries] == [("-- author: ann\nSELECT 1 AS a;", "ann"), ("SELECT ';' AS b;", "ann"),
                                                      ("-- user: bob\nSELECT 2 AS c;", "bob")] and not skipped
    csv = tmp_path / "jobs.csv"
    csv.write_text('job_id,user_email,creation_time,query,error_result\n1,a@x,2026-01-01,SELECT 1,\n2,b@x,2026-01-02,SELECT 2,"{""reason"": ""invalid""}"\n', encoding="utf-8")
    entries, skipped = read_log(csv)
    assert [(e.id, e.author, e.time) for e in entries] == [("1", "a@x", "2026-01-01")] and skipped[0].reason == "failed in the log (error_result)"
    pg = tmp_path / "pg.json"
    pg.write_text(json.dumps([{"queryid": 7, "query": "SELECT 1", "calls": 12, "rolname": "ann"}]), encoding="utf-8")
    assert read_log(pg)[0][0].weight == 12
    ch = tmp_path / "ch.ndjson"
    ch.write_text(json.dumps({"query": "SELECT 1", "type": "ExceptionWhileProcessing", "user": "x"}) + "\n", encoding="utf-8")
    assert read_log(ch)[1][0].reason == "failed in the log (type ExceptionWhileProcessing)"
    with pytest.raises(LogError):
        read_log(tmp_path / "log.txt")


def test_group_by_all_positions_and_aliases(shop_db):
    d = _draft(shop_db, ["SELECT status, date_trunc('month', order_date) AS m, sum(amount) AS revenue FROM orders GROUP BY ALL",
                     "SELECT status, date_trunc('month', order_date) AS m, sum(amount) AS revenue FROM orders GROUP BY 2, status",
                     "SELECT date_trunc('month', order_date) AS m, status, sum(amount) AS revenue FROM orders GROUP BY m, 2"])
    assert d.ok and len(d.model["controls"]) == 3, str(d.reconciliation)
    assert [c["request"]["by"] for c in d.model["controls"].values()] == [["status", "month"], ["status", "month"], ["month", "status"]]


def test_a_log_in_another_dialect_is_translated_for_its_controls(shop_db):
    d = draft([{"query": "SELECT DATE_TRUNC('MONTH', order_date) AS m, IFF(1 = 1, SUM(amount), 0) AS revenue FROM orders GROUP BY 1"}], shop_db, dialect="snowflake")
    assert d.ok, str(d.reconciliation)


def test_an_entry_that_does_not_load_is_left_out_with_the_error_and_what_needs_it_too(shop):
    from maratus.drafts.model import loaded
    raw = copy.deepcopy(shop.model)
    raw["measures"]["broken"] = {"expr": "no_such_measure / 2"}
    raw["controls"]["q99_broken"] = {"request": {"measures": ["broken"]}, "sql": "SELECT 1"}
    kept, built, dropped = loaded(raw)
    assert built is not None and [(d.section, d.name) for d in dropped] == [("measures", "broken"), ("controls", "q99_broken")]
    assert "no_such_measure" in dropped[0].error and kept["measures"].keys() == shop.model["measures"].keys()


def test_the_command_line(tmp_path, shop_db):
    db = tmp_path / "shop.duckdb"
    c = duckdb.connect(str(db))
    c.execute((Path(__file__).resolve().parents[1] / "examples" / "shop" / "data.sql").read_text(encoding="utf-8"))
    c.close()
    out = tmp_path / "draft"
    assert main(["draft", str(LOG), str(db), "--out", str(out)]) == 1        # q24 differs, and says why
    assert load(out / "model.yaml").controls and "## Disagreements" in (out / "report.md").read_text(encoding="utf-8")
    assert main(["draft", str(tmp_path / "none.jsonl"), str(db)]) == 2


def test_a_with_and_a_subquery_in_from_are_read_as_inline_views(shop):
    """alice's revenue through a CTE that leaves refunds out is her revenue (the CTE's WHERE is her rule); carol's orders
    of February through a subquery in FROM keep the subquery's WHERE as the period. Both controls give the queries'
    numbers: a view whose WHERE were lost would count every order."""
    controls = shop.model["controls"]
    assert controls["q33_revenue"]["request"] == {"measures": ["revenue_alice"], "by": ["month"], "fill": False}
    assert controls["q34_orders"]["request"] == {"measures": ["orders_carol"], "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "fill": False}
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert outcomes["q33_revenue"].ok and outcomes["q34_orders"].ok
    assert "the WITH paid read as an inline view" in shop.said[("controls", "q33_revenue")].why


def test_having_order_by_and_limit_are_the_request_s(shop):
    """HAVING on a selected measure, on one the query does not select (alice's count(*) is her orders), ORDER BY with
    LIMIT as sort and limit (the top 3 products by carts; a fourth product has fewer, no tie at the cut)."""
    controls = {n: c["request"] for n, c in shop.model["controls"].items()}
    assert controls["q28_orders"]["having"] == {"orders_carol": {"between": [20, None]}}
    assert controls["q39_revenue"]["having"] == {"orders_alice": {"between": [1000, None]}} and controls["q39_revenue"]["measures"] == ["revenue_alice"]
    assert controls["q35_carts"]["sort"] == ["carts", "desc"] and controls["q35_carts"]["limit"] == 3
    assert controls["q01_revenue"]["sort"] == ["month", "asc"]
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert all(outcomes[n].ok for n in ("q28_orders", "q35_carts", "q39_revenue"))


@pytest.mark.parametrize(("order", "sort"), [
    ("1 DESC, 3 DESC", [["month", "desc"], ["n", "desc"]]), ("1 DESC, n", [["month", "desc"], ["n", "asc"]]), ("1 DESC, 3 DESC, status, 3", [["month", "desc"], ["n", "desc"], ["status", "asc"]]),
])
def test_every_column_of_order_by_is_a_key_of_the_sort(shop_db, order, sort):
    """The last month holds several statuses, so LIMIT 1 after `month, n` keeps the status with the most orders of it (or the
    fewest); sorted by the month alone, whichever row the ties give."""
    d = _draft(shop_db, [f"SELECT date_trunc('month', order_date) AS m, status, count(*) AS n FROM orders GROUP BY 1, 2 ORDER BY {order} LIMIT 1"])
    control = next(iter(d.model["controls"].values()))
    assert control["request"]["sort"] == sort and control["request"]["limit"] == 1
    assert d.ok, str(d.reconciliation)


def test_a_sort_goes_as_far_as_the_query_selects(shop_db):
    sql = "SELECT status, count(*) AS n FROM orders GROUP BY 1 ORDER BY 2 DESC, sum(amount) DESC LIMIT 2"
    d = _draft(shop_db, [sql, sql.replace(" LIMIT 2", "")])
    first, second = d.model["controls"].values()
    assert first["request"]["sort"] == second["request"]["sort"] == ["n", "desc"]
    assert "goes on with SUM(amount), which the query does not select" in d.yaml()


def test_window_functions_become_the_request_s_calculations(shop):
    """A running total, a share of the total, a rank, a change on the month before, a running total per channel and a
    share within each month: each a formula of the control's request (running, @total, rank, previous, @by), each giving
    the query's numbers. A share of the whole answer and a share of the month differ on these data, as do running and
    plain, previous and next."""
    controls = {n: c["request"] for n, c in shop.model["controls"].items()}
    assert controls["q27_revenue"]["formulas"] == {"running_revenue": "running(revenue_bob)"}
    assert controls["q36_revenue"]["formulas"] == {"revenue_share": "revenue_bob / revenue_bob@total", "revenue_rank": "rank(revenue_bob)"}
    assert controls["q37_revenue"]["formulas"] == {"revenue_change": "revenue_alice - previous(revenue_alice)"}
    assert controls["q38_orders"]["formulas"] == {"orders_to_date": "running(orders_carol)", "channel_share": "orders_carol * 1.0 / orders_carol@by(month)"}
    assert controls["q38_orders"]["measures"] == ["orders_carol", "orders_to_date", "channel_share"]
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert all(outcomes[n].ok for n in ("q27_revenue", "q36_revenue", "q37_revenue", "q38_orders"))
    assert "running_revenue" not in shop.model["measures"]                 # a calculation of the answer, not a measure of the model


@pytest.mark.parametrize(("sql", "why"), [
    ("SELECT status, count(*) AS n, row_number() OVER (ORDER BY count(*) DESC) AS r FROM orders GROUP BY 1", "the window function row_number"),
    ("SELECT status, count(*) AS n, rank() OVER (ORDER BY count(*)) AS r FROM orders GROUP BY 1", "a rank of the smallest first"),
    ("SELECT order_date, count(*) AS n, lag(count(*), 1, 0) OVER (ORDER BY order_date) AS p FROM orders GROUP BY 1", "with a default value"),
    (("SELECT date_trunc('month', order_date) AS m, status, count(*) AS n, sum(count(*)) OVER (ORDER BY date_trunc('month', order_date)) AS r "
      "FROM orders GROUP BY 1, 2"), "not restarting on each of its other grouping columns"),
    ("SELECT status, count(*) AS n, sum(count(DISTINCT customer_id)) OVER () AS t FROM orders GROUP BY 1", "is not that measure over all of them"),
    ("SELECT status, count(*) AS n, sum(count(*)) OVER () AS t FROM orders GROUP BY 1 HAVING count(*) > 10", "HAVING next to a window function"),
    ("SELECT status, count(*) AS n FROM orders GROUP BY 1 ORDER BY sum(amount) DESC LIMIT 1", "which the query does not select"),
    ("SELECT status, count(*) AS n FROM orders GROUP BY 1 ORDER BY 2 DESC LIMIT 1 OFFSET 1", "OFFSET"),
    ("SELECT status, count(*) AS n FROM orders GROUP BY 1 HAVING count(*) > 10 OR count(*) < 5", "a condition of one measure against numbers"),
    ("SELECT status, count(*) AS n FROM orders GROUP BY 1 HAVING count(*) > 10 AND count(*) > 20", "a second condition on one measure"),
    ("SELECT n FROM (SELECT status, count(*) AS n FROM orders GROUP BY 1) t", "aggregates: a view of views"),
    ("WITH t AS (SELECT * FROM orders LIMIT 10) SELECT count(*) AS n FROM t", "LIMIT"),
    ("SELECT count(*) AS n FROM orders o LEFT JOIN (SELECT * FROM customers WHERE country = 'DE') c ON c.customer_id = o.customer_id",
     "a LEFT JOIN of the view c, which has a WHERE"),
])
def test_what_the_draft_does_not_read_of_with_having_limit_and_windows(shop_db, sql, why):
    d = _draft(shop_db, [sql])
    assert not d.model.get("controls") and why in dict(d.skipped)[1], dict(d.skipped)


def test_a_rank_over_every_row_of_a_query_by_a_date(shop_db):
    """rank() without PARTITION BY by month and status is rank(x, all), by month alone rank(x); within the only month it
    is written out. Each control gives the query's numbers."""
    month = "SELECT date_trunc('month', order_date) AS m"
    d = _draft(shop_db, [f"{month}, status, count(*) AS n, rank() OVER (ORDER BY count(*) DESC) AS r FROM orders GROUP BY 1, 2",
                         f"{month}, count(*) AS n, rank() OVER (ORDER BY count(*) DESC) AS r FROM orders GROUP BY 1",
                         f"{month}, count(*) AS n, rank() OVER (PARTITION BY date_trunc('month', order_date) ORDER BY count(*) DESC) AS r FROM orders GROUP BY 1"])
    assert [next(iter(c["request"]["formulas"].values())) for c in d.model["controls"].values()] == ["rank(n, all)", "rank(n)", "rank(n, month)"], d.model
    assert all(o.ok for o in d.reconciliation.outcomes)


def test_read_query_without_extended_refuses_what_it_would_not_carry(shop_db):
    """A reader of the query that does not use HAVING, LIMIT, the calculations and the views (the difference's outside
    query) keeps the default: such queries are refused, never read without them."""
    from maratus.drafts.exprs import Unread
    from maratus.drafts.log import Entry
    from maratus.drafts.parse import read_query
    from maratus.drafts.tables import Tables
    db = Tables(shop_db)
    for sql in ("SELECT status, count(*) AS n FROM orders GROUP BY 1 HAVING count(*) > 1", "SELECT status, count(*) AS n FROM orders GROUP BY 1 ORDER BY 2 LIMIT 1",
                "WITH t AS (SELECT * FROM orders) SELECT count(*) AS n FROM t", "SELECT order_date, sum(sum(amount)) OVER (ORDER BY order_date) AS r FROM orders GROUP BY 1"):
        with pytest.raises(Unread):
            read_query(Entry(1, sql), db)
        assert read_query(Entry(1, sql), db, extended=True).width >= 1


def test_life_windows_and_cohorts_from_the_first_day(shop, shop_db):
    """dan's repeat buyers (days 1-30 after the first order, from a CTE of the first order joined back) and buyers of the
    second week; alice's revenue of the first 7 days (no lower bound: no order comes before the first one) of the
    January and February cohorts; carol's conversion in the first 7 days after sign-up, the entity's second anchor.
    Each a life window of the model, each control gives the query's numbers as of the day the youngest cohort has lived
    its window; a life window of the wrong days (D30 for days 1-30) would count the first order too and differ."""
    m = shop.model
    assert m["measures"]["repeat_buyers"] == {"expr": "buyers@life(1, 30)"} and m["measures"]["active_week2"] == {"expr": "buyers@life(7, 13)"}
    assert m["measures"]["revenue_d7"] == {"expr": "sum_amount@status_not_refunded@D7"}
    assert m["measures"]["converted_d7"] == {"expr": "buyers@D7@anchor(signup)"}
    controls = {n: c["request"] for n, c in m["controls"].items()}
    last = shop_db.execute("SELECT max(first_order_date) FROM customers").fetchone()[0]
    assert controls["q43_buyers_repeat_buyers_active_week2"]["by"] == ["cohort_month"]
    assert controls["q43_buyers_repeat_buyers_active_week2"]["as_of"] == (last + dt.timedelta(days=30)).isoformat()
    assert controls["q44_revenue_d7"]["cohort"] == ["2026-01-01", "2026-02-28"] and controls["q44_revenue_d7"]["by"] == ["cohort_week"]
    assert controls["q45_converted_d7"]["anchor"] == "signup"
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert all(outcomes[n].ok for n in ("q43_buyers_repeat_buyers_active_week2", "q44_revenue_d7", "q45_converted_d7"))
    assert "youngest cohort" in shop.said[("controls", "q44_revenue_d7")].why
    assert "@anchor(signup)" in shop.report()


def test_a_first_day_view_is_the_anchor_column_that_holds_it_or_is_named(shop, shop_db):
    """erin's new buyers by month from a CTE of each customer's first order are the customers by their first order (the
    data says customers.first_order_date holds that day for every customer); the first completed order is held by no
    column, and is named; a life window without a lower bound against the sign-up counts the orders before it."""
    assert shop.model["controls"]["q26_new_buyers"]["request"] == {"measures": ["new_buyers"], "by": ["month"], "fill": False}
    assert {o.name: o for o in shop.reconciliation.outcomes}["q26_new_buyers"].ok
    why = dict(shop.skipped)
    before = shop_db.execute("SELECT count(*) FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date < c.signup_date").fetchone()[0]
    assert before > 0 and f"the {before:,} rows of orders before customers.signup_date" in why[46]
    assert "no table keyed by customer_id has one that holds this day" in why[47]


def test_a_table_joined_by_two_columns_plays_two_roles(shop, shop_db):
    """carol's orders by the channel of the campaign that brought the customer (customers.acq_campaign_id), next to the
    order's own campaign (orders.campaign_id) in one query; her buyers by the agency of that campaign; her orders of
    customers brought by paid campaigns. campaigns is two tables of the model, the order's (the most joined, its own
    name) and acq_campaigns, and agencies reached from each is two as well. The test data tells them apart: an order's
    campaign is drawn per order, so it differs from the customer's first campaign."""
    m = shop.model
    assert m["tables"]["acq_campaigns"] == {"table": "campaigns", "key": "campaign_id", "joins": {"acq_agencies": "agency_id"}}
    assert m["tables"]["acq_agencies"] == {"table": "agencies", "key": "agency_id"}
    assert m["dimensions"]["acq_channel"] == {"table": "acq_campaigns", "expr": "channel"}
    assert m["dimensions"]["acq_agency"] == {"table": "acq_agencies", "expr": "agency"}
    controls = {n: c["request"] for n, c in m["controls"].items()}
    assert controls["q48_orders"]["by"] == ["acq_channel"] and controls["q49_orders"]["by"] == ["channel", "acq_channel"]
    assert controls["q50_buyers"]["by"] == ["acq_agency"] and controls["q51_orders"]["filters"] == {"acq_channel": ["paid"]}
    outcomes = {o.name: o for o in shop.reconciliation.outcomes}
    assert all(outcomes[n].ok for n in ("q48_orders", "q49_orders", "q50_buyers", "q51_orders"))
    e = Engine(shop.built, con=shop_db)
    got = sorted(e.run({"measures": ["orders_carol"], "by": ["channel", "acq_channel"]}).rows)
    want = sorted(shop_db.execute("""SELECT k.channel, a.channel, count(*) FROM orders o JOIN campaigns k ON k.campaign_id = o.campaign_id
                                 JOIN customers c USING (customer_id) JOIN campaigns a ON a.campaign_id = c.acq_campaign_id GROUP BY 1, 2""").fetchall())
    assert got == want and len({(k, a) for k, a, _ in want}) == 4
    assert "campaigns in another role, joined by customers.acq_campaign_id" in shop.said[("tables", "acq_campaigns")].why
    assert "a role of `campaigns`" in shop.report()


@pytest.mark.parametrize(("sql", "why"), [
    ("SELECT r.country, count(*) AS n FROM orders o JOIN orders p ON p.order_id = o.order_id JOIN customers r ON r.customer_id = p.customer_id GROUP BY 1",
     "the table orders twice in the same role"),
    ("SELECT count(*) AS n FROM orders o JOIN orders p ON p.customer_id = o.customer_id", "unique on neither side"),
])
def test_a_table_twice_in_one_role_is_not_read(shop_db, sql, why):
    d = _draft(shop_db, [sql])
    assert why in dict(d.skipped)[1], dict(d.skipped)


def test_a_role_named_by_its_column_and_a_dimension_alias_kept(shop_db):
    """A second role of a table is named by its column without the key's name; a dimension of it the queries alias keeps
    the alias. Each control gives the query's numbers."""
    d = _draft(shop_db, ["SELECT k.channel, count(*) AS n FROM orders o JOIN campaigns k ON k.campaign_id = o.campaign_id GROUP BY 1",
                     "SELECT k.channel, sum(o.amount) AS a FROM orders o JOIN campaigns k ON k.campaign_id = o.campaign_id GROUP BY 1",
                     ("SELECT f.channel AS first_channel, count(*) AS n FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
                      "JOIN campaigns f ON f.campaign_id = c.acq_campaign_id GROUP BY 1")])
    assert d.model["tables"]["acq_campaigns"]["table"] == "campaigns" and d.model["dimensions"]["first_channel"] == {"table": "acq_campaigns", "expr": "channel"}
    assert d.ok, str(d.reconciliation)


@pytest.fixture()
def visits():
    c = duckdb.connect()
    c.execute("""CREATE TABLE visits AS SELECT 1 + i % 50 AS user_id, TIMESTAMP '2026-01-01 08:00:00' + to_minutes(CAST(i * 997 % 100000 AS BIGINT)) AS t,
                                        i % 7 AS pages FROM range(0, 2000) r(i);
                 CREATE TABLE users AS SELECT user_id, CAST(min(t) AS DATE) AS first_day FROM visits GROUP BY 1""")
    return c


@pytest.mark.parametrize(("sql", "why"), [
    ("WITH f AS (SELECT user_id, min(t) AS first_t FROM visits GROUP BY 1) SELECT date_trunc('week', first_t) AS w, count(*) AS n FROM f GROUP BY 1", None),
    ("WITH f AS (SELECT user_id, min(t) AS first_t FROM visits GROUP BY 1) SELECT first_t, count(*) AS n FROM f GROUP BY 1", "read only by its day"),
    ("WITH f AS (SELECT user_id, min(t) AS first_t FROM visits GROUP BY 1) SELECT hour(first_t) AS h, count(*) AS n FROM f GROUP BY 1", "read only by its day"),
    (("SELECT date_trunc('week', u.first_day) AS w, count(*) AS n FROM visits v JOIN users u USING (user_id) "
      "WHERE date_diff('day', u.first_day, v.t) BETWEEN 0 AND 6 GROUP BY 1"), None),
    ("SELECT date_trunc('week', u.first_day) AS w, count(*) AS n FROM visits v JOIN users u USING (user_id) WHERE v.t < u.first_day + INTERVAL 7 DAY GROUP BY 1", None),
    ("SELECT date_trunc('week', u.first_day) AS w, count(*) AS n FROM visits v JOIN users u USING (user_id) WHERE v.t <= u.first_day + 6 GROUP BY 1",
     "cuts it inside a day"),
    ("SELECT count(*) AS n FROM visits v JOIN users u USING (user_id) WHERE date_diff('day', u.first_day, v.t) <= 6 AND v.t >= '2026-01-05'",
     "a period of visits.t next to a life window"),
    ("SELECT count(*) AS n FROM visits v JOIN users u USING (user_id) WHERE date_diff('hour', u.first_day, v.t) <= 6", "the draft does not read"),
])
def test_life_windows_read_by_whole_days(visits, sql, why):
    """A first moment held as its day is read only by its day; a life window counted to a moment keeps whole days (`<`
    an anchor plus n days does, `<=` does not)."""
    d = _draft(visits, [sql])
    if why is None:
        assert d.ok and len(d.model["controls"]) == 1, (dict(d.skipped), str(d.reconciliation))
    else:
        assert not d.model.get("controls") and why in dict(d.skipped)[1], dict(d.skipped)


def test_the_drafted_controls_hold_on_every_database(shop, backend, shop_db):
    """The draft is a model as any: its controls, written once in DuckDB's SQL, run there, and its requests on each
    database give the same rows (the one that differs on DuckDB differs everywhere, the same way)."""
    from test_reconcile import _db
    engine = Engine(shop.built, dialect=backend.name)
    report = engine.reconcile(_db(backend, shop_db), reference=Engine(shop.built, con=shop_db))
    assert [o.name for o in report.outcomes if not o.ok] == ["q24_buyers"], str(report)


def test_a_log_read_from_duckdb_s_own_query_log(shop_db):
    """DuckDB's QueryLog (`CALL enable_logging('QueryLog')`) read through the connection: the statements run, each a
    control that gives its numbers; a statement that failed is not read, with the reason; the reading itself is not in
    the log it reads."""
    from maratus.drafts import read_history
    c = duckdb.connect()
    c.execute(Path(LOG).parents[0].joinpath("data.sql").read_text(encoding="utf-8"))
    c.execute("CALL enable_logging('QueryLog')")
    texts = _texts(LOG)[:6]
    for t in texts:
        c.execute(t).fetchall()
    with pytest.raises(duckdb.Error):
        c.execute("SELECT nope FROM orders")
    read_history(c, "duckdb")
    log = read_history(c, "duckdb")
    assert [r["query"] for r in log] == [*texts, "SELECT nope FROM orders"]
    d = draft(log, c)
    assert d.ok and len(d.model["controls"]) == 6 and dict(d.skipped) == {7: "the column nope is in none of the tables orders"}


class _Cursor:
    """A DB-API connection that answers every statement with the rows given, and keeps the statements."""

    def __init__(self, columns, rows):
        self.columns, self.rows, self.sql = columns, rows, []
        self.description = [(c,) for c in columns]

    def cursor(self):
        return self

    def execute(self, sql):
        self.sql.append(sql)

    def fetchall(self):
        return self.rows


class _ClickHouse:
    def __init__(self, columns, rows):
        self.columns, self.rows, self.sql = columns, rows, []

    def command(self, sql):
        raise AssertionError("the log is only read")

    def query(self, sql):
        self.sql.append(sql)
        return type("R", (), {"column_names": self.columns, "result_rows": self.rows})()


def test_a_log_read_from_postgres_clickhouse_and_snowflake(shop_db):
    """Each database's log through its own connection: one fixed SELECT of successful SELECTs of the current database,
    its rows the entries the draft reads (author, weight, time). pg_stat_statements keeps its texts normalised: a
    constant is `$1`, which the draft does not read (its value is not known)."""
    from maratus.drafts import read_history
    from maratus.drafts.history import history_sql
    pg = _Cursor(["query", "rolname", "calls", "queryid"], [("SELECT status, count(*) AS orders FROM orders GROUP BY status", "ann", 40, "-12"),
                                                            ("SELECT count(*) AS orders FROM orders WHERE status = $1", "ann", 3, "7")])
    log = read_history(pg, "postgres")
    assert "FROM pg_stat_statements" in pg.sql[0] and "current_database()" in pg.sql[0] and "LIMIT 10000" in pg.sql[0]
    d = draft(log, shop_db, dialect="postgres")
    assert d.ok and list(d.model["controls"]) == ["q1_orders"] and "a parameter" in dict(d.skipped)[2]
    assert "query 1 by ann" in d.said[("measures", "orders")].why
    ch = _ClickHouse(["query", "user", "event_time", "executions"], [("SELECT status, sum(amount) AS revenue FROM orders GROUP BY status\n FORMAT Native", "bob", "2026-12-01 10:00:00", 5)])
    log = read_history(ch, "clickhouse", since=dt.date(2026, 12, 1), limit=50)
    assert log[0]["query"] == "SELECT status, sum(amount) AS revenue FROM orders GROUP BY status"            # what the client adds is no part of it
    assert "type = 'QueryFinish'" in ch.sql[0] and "event_date >= toDate('2026-12-01')" in ch.sql[0] and ch.sql[0].endswith("LIMIT 50")
    assert draft(log, shop_db, dialect="clickhouse").ok
    sf = _Cursor(["QUERY_TEXT", "USER_NAME", "START_TIME", "QUERY_ID", "EXECUTION_STATUS"], [("SELECT status, count(*) AS orders FROM orders GROUP BY status", "CAROL", "x", "q1", "SUCCESS")])
    assert read_history(sf, "snowflake")[0]["query_text"].startswith("SELECT status") and "ACCOUNT_USAGE.QUERY_HISTORY" in sf.sql[0]
    with pytest.raises(ValueError, match="pg_stat_statements keeps no time"):
        history_sql("postgres", since=dt.date(2026, 1, 1))
    for bad in (0, 2_000_000, "10; DROP TABLE orders", True):
        with pytest.raises(ValueError, match="limit"):
            history_sql("clickhouse", limit=bad)
    with pytest.raises(ValueError, match="since"):
        history_sql("clickhouse", since="2026-01-01'; DROP TABLE orders --")
    with pytest.raises(ValueError, match="source"):
        read_history(pg, "mysql")


def test_a_log_read_from_the_database_itself(backend, shop_db):
    """ClickHouse's system.query_log and PostgreSQL's pg_stat_statements (when the extension is there) on the test
    databases: the statements run there come back from the log, and their draft gives their numbers."""
    import uuid

    from maratus.drafts import read_history
    if backend.name not in ("clickhouse", "postgres"):
        pytest.skip("a log read from ClickHouse or PostgreSQL")
    mark = f"r_{uuid.uuid4().hex[:12]}"
    texts = [f"SELECT status, count(*) AS orders /* {mark} */ FROM orders GROUP BY status",
             f"SELECT status, sum(amount) AS revenue /* {mark} */ FROM orders WHERE amount > 10 GROUP BY status"]
    if backend.name == "clickhouse":
        client = backend.other.client
        for t in texts:
            client.query(t)
        client.command("SYSTEM FLUSH LOGS")
        log = [r for r in read_history(client, "clickhouse", since=dt.date.today() - dt.timedelta(days=1), limit=1_000_000) if mark in r["query"]]
        assert sorted(r["query"] for r in log) == sorted(texts)
        d = draft(log, shop_db, dialect="clickhouse")
        assert d.ok and len(d.model["controls"]) == 2, (dict(d.skipped), str(d.reconciliation))
        return
    pg = backend.other.con
    try:
        pg.execute("SELECT 1 FROM pg_stat_statements LIMIT 1").fetchall()
    except Exception:  # noqa: BLE001 — the extension is not in this database
        pg.rollback()
        pytest.skip("pg_stat_statements is not installed in the test database")
    for t in texts:
        pg.execute(t).fetchall()
    every = read_history(pg, "postgres", limit=1_000_000)          # a statement keeps the text of its first run (comments aside)
    log = [next(r for r in every if "count(*) AS orders" in r["query"] and "GROUP BY status" in r["query"] and "WHERE" not in r["query"]),
           next(r for r in every if "sum(amount) AS revenue" in r["query"] and "amount > $1" in r["query"])]   # 10 is normalised
    d = draft(log, shop_db, dialect="postgres")
    assert len(d.model["controls"]) == 1 and "a parameter" in " ".join(why for _, why in d.skipped)
