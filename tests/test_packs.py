"""Packs and models built on others (`extends`, `map`, `except`).

Each pack is loaded on synthetic tables whose names and columns are not the pack's, mapped to them, and its measures are
compared with SQL written by hand on those tables. The tables are chosen so that a mapping applied in the wrong place
gives other numbers, not an error: `purchases` has a column `amount` (the gross, in cents) that is not the pack's
`amount`, the customer is `buyer_ref` in one table and `client_no` in the other, `clients` has a column `country` that
is not the country. Nothing here comes from a real system."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build, load
from maratus.__main__ import main
from maratus.extend import packs, skeleton

DATA = """
CREATE OR REPLACE TABLE purchases AS
SELECT p AS purchase_no, 1 + CAST(hash(p, 1) % 300 AS INTEGER) AS buyer_ref,
       DATE '2026-01-01' + CAST(hash(p, 2) % 150 AS INTEGER) AS bought_on,
       CAST(500 + hash(p, 3) % 20000 AS INTEGER) AS net_cents,
       CAST(900 + hash(p, 4) % 30000 AS INTEGER) AS amount           -- the gross in cents: not the pack's amount
FROM range(1, 2001) t(p);

CREATE OR REPLACE TABLE clients AS
SELECT buyer_ref AS client_no, min(bought_on) AS first_buy,
       CASE hash(buyer_ref, 5) % 3 WHEN 0 THEN 'DE' WHEN 1 THEN 'FR' END AS nation,
       CASE WHEN hash(buyer_ref, 6) % 4 = 0 THEN NULL ELSE 'P' || CAST(1 + hash(buyer_ref, 7) % 5 AS VARCHAR) END AS source_promo,
       'XX' AS country                                                 -- not the country: nation is
FROM purchases GROUP BY buyer_ref;

CREATE OR REPLACE TABLE promos AS
SELECT * FROM (VALUES ('P1', 'search'), ('P2', 'search'), ('P3', 'social'), ('P4', 'social'), ('P5', 'email'), ('P6', 'display'))
    t(promo_code, medium);

-- every promo but P5 (email) has spend; P6 brought nobody
CREATE OR REPLACE TABLE media_costs AS
SELECT DATE '2025-12-20' + CAST(d AS INTEGER) AS spent_on, promo_code, CAST(hash(d, promo_code) % 9000 AS DOUBLE) / 100 AS eur
FROM range(0, 170) t(d), (SELECT promo_code FROM promos WHERE promo_code <> 'P5');

CREATE OR REPLACE TABLE accounts AS
SELECT a AS acct, DATE '2025-11-01' + CAST(hash(a, 40) % 60 AS INTEGER) AS opened FROM range(1, 201) t(a);

-- a price over time, one row in force per account: kind 0 stays open, 1 changes price on the day the first row ends
-- (and stays), 2 changes and then leaves, 3 leaves and comes back later, 4 leaves; some accounts of kind 0 start with a free
-- trial (fee 0) that turns paid on the day it ends, some of kind 4 with one that ends ten days before they pay
CREATE OR REPLACE TABLE plan_periods AS
WITH a AS (SELECT acct, opened, CAST(hash(acct, 41) % 5 AS INTEGER) AS kind, opened + CAST(hash(acct, 42) % 20 AS INTEGER) AS f1,
                  10 * (1 + CAST(hash(acct, 43) % 5 AS INTEGER)) AS fee1 FROM accounts),
s1 AS (SELECT acct, kind, f1 AS valid_from, CASE WHEN kind = 0 THEN NULL ELSE f1 + 20 + CAST(hash(acct, 44) % 90 AS INTEGER) END AS valid_until,
              fee1 AS fee, CAST(NULL AS INTEGER) AS fee_before FROM a),
s2 AS (SELECT acct, valid_until AS valid_from,
              CASE WHEN kind = 1 THEN NULL ELSE valid_until + 15 + CAST(hash(acct, 45) % 60 AS INTEGER) END AS valid_until,
              greatest(5, fee + 10 * (CAST(hash(acct, 46) % 3 AS INTEGER) - 1)) AS fee, fee AS fee_before FROM s1 WHERE kind IN (1, 2)),
s3 AS (SELECT acct, valid_until + 10 + CAST(hash(acct, 47) % 30 AS INTEGER) AS valid_from, CAST(NULL AS DATE) AS valid_until,
              fee + 5 AS fee, CASE WHEN acct % 2 = 0 THEN 0 END AS fee_before FROM s1 WHERE kind = 3),
s0 AS (SELECT acct, f1 - CASE kind WHEN 0 THEN 14 ELSE 30 END AS valid_from, f1 - CASE kind WHEN 0 THEN 0 ELSE 10 END AS valid_until,
              0 AS fee, CAST(NULL AS INTEGER) AS fee_before FROM a WHERE kind IN (0, 4) AND acct % 3 = 0)
SELECT acct, CASE WHEN fee <= 20 THEN 'basic' ELSE 'pro' END AS tier, valid_from, valid_until, fee AS monthly_fee, fee_before AS prior_fee
FROM (SELECT acct, valid_from, valid_until, fee, fee_before FROM s1 UNION ALL SELECT * FROM s2 UNION ALL SELECT * FROM s3 UNION ALL SELECT * FROM s0);
"""
NAMES = ["purchases", "clients", "promos", "media_costs", "accounts", "plan_periods"]

SHOP_MAP = {"orders": "purchases", "orders.customer_id": "buyer_ref", "orders.order_date": "bought_on", "orders.amount": "net_cents / 100.0",
            "customers": "clients", "customers.customer_id": "client_no", "customers.first_order_date": "first_buy", "customers.country": "nation"}
ACQ_MAP = {**SHOP_MAP, "campaigns": "promos", "campaigns.campaign_id": "promo_code", "campaigns.channel": "medium",
           "customers.acq_campaign_id": "source_promo", "ad_spend": "media_costs", "ad_spend.day": "spent_on",
           "ad_spend.campaign_id": "promo_code", "ad_spend.cost": "eur"}
SUBS_MAP = {"subscriptions": "plan_periods", "subscriptions.customer_id": "acct", "subscriptions.started_on": "valid_from",
            "subscriptions.ended_on": "valid_until", "subscriptions.mrr": "monthly_fee", "subscriptions.plan": "tier", "customers": "accounts", "customers.customer_id": "acct", "customers.signed_up_on": "opened"}
PERIOD = ["2026-01-01", "2026-05-31"]
MONTHS = """WITH m AS (SELECT CAST(x AS DATE) AS m, CAST(x + INTERVAL 1 MONTH AS DATE) - 1 AS e
                       FROM range(DATE '2026-01-01', DATE '2026-06-01', INTERVAL 1 MONTH) t(x))"""


@pytest.fixture()
def run(con, backend):
    """The rows of a request to a model on the pack tables, on every database that is reachable."""
    con.execute(DATA)
    tables = backend.load(NAMES)

    def _run(model, request: dict) -> list[tuple]:
        return backend.query(Engine(model, tables, dialect=backend.name).sql(request))
    return _run


def same(got: list[tuple], want: list[tuple]) -> None:
    """The same rows in any order, numbers within a tiny tolerance."""
    def key(r: tuple) -> tuple:
        return tuple((v is None, str(v)) for v in r)
    got, want = sorted(got, key=key), sorted(want, key=key)
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}\n{got}\n{want}"
    for g, w in zip(got, want):
        assert len(g) == len(w), (g, w)
        for a, b in zip(g, w):
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
                assert a == pytest.approx(b, rel=1e-9, abs=1e-9), (g, w)
            else:
                assert a == b, (g, w)


def test_packs_ship_with_the_library():
    assert packs() == ["acquisition", "marketplace", "mobile_app", "shop", "store_funnels", "subscriptions"]
    for name in packs():
        assert build({"extends": name}).name == name


# --- the shop pack ---------------------------------------------------------------------------------------------------

def test_the_shop_pack_on_tables_of_other_names(run, con):
    """Revenue reads net_cents / 100 (not the column amount), buyers count buyer_ref, new customers count clients by first_buy."""
    model = build({"extends": "shop", "map": SHOP_MAP})
    got = run(model, {"measures": ["revenue", "orders", "buyers", "new_customers", "aov", "arppu", "orders_per_buyer"],
                      "by": ["month"], "period": PERIOD, "as_of": "2026-06-30"})
    want = con.execute(MONTHS + """,
        o AS (SELECT CAST(date_trunc('month', bought_on) AS DATE) AS m, sum(net_cents / 100.0) AS r, count(*) AS n,
                     count(DISTINCT buyer_ref) AS b FROM purchases GROUP BY 1),
        c AS (SELECT CAST(date_trunc('month', first_buy) AS DATE) AS m, count(*) AS n FROM clients GROUP BY 1)
        SELECT m.m, coalesce(o.r, 0), coalesce(o.n, 0), coalesce(o.b, 0), coalesce(c.n, 0), o.r / o.n, o.r / o.b, o.n / o.b
        FROM m LEFT JOIN o ON o.m = m.m LEFT JOIN c ON c.m = m.m""").fetchall()
    same(got, want)


def test_the_shop_pack_by_a_mapped_dimension(run, con):
    """country is nation, not the column the clients table calls country."""
    model = build({"extends": "shop", "map": SHOP_MAP})
    got = run(model, {"measures": ["revenue", "buyers"], "by": ["country"], "period": PERIOD, "as_of": "2026-06-30"})
    want = con.execute("""SELECT c.nation, sum(p.net_cents / 100.0), count(DISTINCT p.buyer_ref)
                          FROM purchases p JOIN clients c ON c.client_no = p.buyer_ref GROUP BY 1""").fetchall()
    same(got, want)


def test_the_shop_pack_by_cohort(run, con):
    """The 30-day ARPU, retention on day 30 or later and the repeat rate of the January and February cohorts as of 31 March."""
    model = build({"extends": "shop", "map": SHOP_MAP})
    got = run(model, {"measures": ["arpu@D30", "retention@DAY30+", "repeat_rate", "new_customers"], "by": ["cohort_month"],
                      "cohort": ["2026-01-01", "2026-02-28"], "as_of": "2026-03-31"})
    want = con.execute("""
        WITH c AS (SELECT client_no, first_buy, CAST(date_trunc('month', first_buy) AS DATE) AS m FROM clients
                   WHERE first_buy BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
             p AS (SELECT c.m, c.client_no, date_diff('day', c.first_buy, p.bought_on) AS age, p.net_cents / 100.0 AS v
                   FROM purchases p JOIN c ON c.client_no = p.buyer_ref WHERE p.bought_on <= DATE '2026-03-31'),
             n AS (SELECT buyer_ref AS client_no, count(*) AS k FROM purchases WHERE bought_on <= DATE '2026-03-31' GROUP BY 1)
        SELECT c.m,
               (SELECT sum(v) FROM p WHERE p.m = c.m AND age BETWEEN 0 AND 29) / count(*),
               (SELECT count(DISTINCT client_no) FROM p WHERE p.m = c.m AND age >= 30) / count(*),
               count(*) FILTER (WHERE (SELECT k FROM n WHERE n.client_no = c.client_no) >= 2) / count(*),
               count(*)
        FROM c GROUP BY c.m""").fetchall()
    same(got, want)


# --- the acquisition pack (built on the shop pack) ------------------------------------------------------------------

def test_the_acquisition_pack_by_channel(run, con):
    """Spend by the medium of its promo; customers and their revenue by the medium of the promo that brought them (none:
    organic); email has customers and no spend (ROAS empty), display spend and no customers (CAC empty)."""
    model = build({"extends": "acquisition", "map": ACQ_MAP})
    got = run(model, {"measures": ["spend", "new_customers", "revenue", "cac", "roas"], "by": ["channel"], "period": PERIOD, "as_of": "2026-06-30"})
    want = con.execute("""
        WITH s AS (SELECT medium, sum(eur) AS v FROM media_costs JOIN promos USING (promo_code)
                   WHERE spent_on BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' GROUP BY 1),
             n AS (SELECT medium, count(*) AS v FROM clients LEFT JOIN promos ON promo_code = source_promo
                   WHERE first_buy BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' GROUP BY 1),
             r AS (SELECT medium, sum(net_cents / 100.0) AS v FROM purchases JOIN clients ON client_no = buyer_ref
                   LEFT JOIN promos ON promo_code = source_promo WHERE bought_on BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' GROUP BY 1),
             k AS (SELECT medium FROM s UNION SELECT medium FROM n UNION SELECT medium FROM r)
        SELECT k.medium, coalesce(s.v, 0), coalesce(n.v, 0), coalesce(r.v, 0), coalesce(s.v, 0) / nullif(coalesce(n.v, 0), 0),
               coalesce(r.v, 0) / nullif(coalesce(s.v, 0), 0)
        FROM k LEFT JOIN s ON s.medium IS NOT DISTINCT FROM k.medium LEFT JOIN n ON n.medium IS NOT DISTINCT FROM k.medium
        LEFT JOIN r ON r.medium IS NOT DISTINCT FROM k.medium""").fetchall()
    assert {r[0] for r in want} == {"search", "social", "email", "display", None}
    same(got, want)


def test_the_acquisition_pack_cac_payback_by_cohort(run, con):
    """The pack's saved request: by cohort month and month of life, the CAC of the cohort (the spend of its month over its
    customers, the same in every month of life), the cumulative revenue per customer, and the first month of life where
    it reaches the CAC (empty when it never does). Cohorts differ in size here, so a CAC read per month of life, or a
    payback read on the revenue of one month instead of the running sum, gives other numbers."""
    model = build({"extends": "acquisition", "map": ACQ_MAP})
    request = {**model.saved["cac_payback"].request, "period": PERIOD, "as_of": "2026-06-30"}
    got = run(model, request)
    want = con.execute("""
        WITH c AS (SELECT CAST(date_trunc('month', first_buy) AS DATE) AS cm, count(*) AS n FROM clients
                   WHERE first_buy BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' GROUP BY 1),
             s AS (SELECT CAST(date_trunc('month', spent_on) AS DATE) AS cm, sum(eur) AS v FROM media_costs GROUP BY 1),
             r AS (SELECT CAST(date_trunc('month', first_buy) AS DATE) AS cm, CAST(floor((bought_on - first_buy) / 30) AS INTEGER) AS lm,
                          sum(net_cents / 100.0) AS v
                   FROM purchases JOIN clients ON client_no = buyer_ref
                   WHERE first_buy BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' AND bought_on BETWEEN DATE '2026-01-01' AND DATE '2026-05-31'
                   GROUP BY 1, 2),
             l AS (SELECT r.cm, r.lm, c.n, s.v / c.n AS cac, sum(r.v / c.n) OVER (PARTITION BY r.cm ORDER BY r.lm) AS ltv
                   FROM r JOIN c USING (cm) LEFT JOIN s USING (cm))
        SELECT cm, lm, n, cac, ltv, min(CASE WHEN ltv >= cac THEN lm END) OVER (PARTITION BY cm) FROM l""").fetchall()
    assert {r[5] for r in want} >= {0, 1, None}, want
    same(got, want)


def test_the_acquisition_pack_cac_payback_as_a_measure_by_cohort_alone(run, con):
    """The pack's measure cac_payback_month by cohort month only: each cohort's month of life of the saved request's
    payback, without the months of life in `by` (the measure goes along them inside)."""
    model = build({"extends": "acquisition", "map": ACQ_MAP})
    got = run(model, {"measures": ["new_customers", "cac_payback_month"], "by": ["cohort_month"], "period": PERIOD, "as_of": "2026-06-30"})
    want = con.execute("""
        WITH c AS (SELECT CAST(date_trunc('month', first_buy) AS DATE) AS cm, count(*) AS n FROM clients
                   WHERE first_buy BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' GROUP BY 1),
             s AS (SELECT CAST(date_trunc('month', spent_on) AS DATE) AS cm, sum(eur) AS v FROM media_costs GROUP BY 1),
             r AS (SELECT CAST(date_trunc('month', first_buy) AS DATE) AS cm, CAST(floor((bought_on - first_buy) / 30) AS INTEGER) AS lm,
                          sum(net_cents / 100.0) AS v
                   FROM purchases JOIN clients ON client_no = buyer_ref
                   WHERE first_buy BETWEEN DATE '2026-01-01' AND DATE '2026-05-31' AND bought_on BETWEEN DATE '2026-01-01' AND DATE '2026-05-31'
                   GROUP BY 1, 2),
             l AS (SELECT r.cm, r.lm, s.v / c.n AS cac, sum(r.v / c.n) OVER (PARTITION BY r.cm ORDER BY r.lm) AS ltv
                   FROM r JOIN c USING (cm) LEFT JOIN s USING (cm))
        SELECT c.cm, c.n, min(CASE WHEN ltv >= cac THEN lm END) FROM c LEFT JOIN l USING (cm) GROUP BY c.cm, c.n""").fetchall()
    assert {r[2] for r in want} >= {0, 1, None}, want
    same(got, want)


# --- the subscriptions pack ------------------------------------------------------------------------------------------

def test_the_subscriptions_pack_mrr_and_its_movements(run, con):
    """MRR at the end and at the start of each month, new, reactivation, expansion, contraction and churned MRR,
    subscribers and those who left, by hand: the previous row of an account is the one before by its start (the table's
    own `prior_fee`, which says 0 or nothing after a gap, is not read); a row that starts on the day the previous one,
    with a fee, ended is a change of price, a row after a gap following a row with a fee a reactivation, any other new
    (also the first paid row after a free trial, with or without a gap); a row churns when no row of the account starts
    on the day it ends."""
    model = build({"extends": "subscriptions", "map": SUBS_MAP})
    measures = ["mrr", "mrr_at_start", "subscribers", "subscribers_at_start", "new_mrr", "reactivation_mrr", "expansion_mrr", "contraction_mrr",
                "churned_mrr", "churned_subscribers", "new_subscribers", "reactivated_subscribers"]
    got = run(model, {"measures": measures, "by": ["month"], "period": PERIOD, "as_of": "2026-06-30"})
    want = con.execute(MONTHS + """,
        l AS (SELECT *, lag(monthly_fee) OVER w AS pf, lag(valid_until) OVER w AS pe
              FROM plan_periods WINDOW w AS (PARTITION BY acct ORDER BY valid_from)),
        p AS (SELECT *, coalesce(pe = valid_from AND pf > 0, false) AS changed, coalesce(pf, 0) = 0 AS fresh,
                     pf > 0 AND NOT coalesce(pe = valid_from, false) AS back, coalesce(pe = valid_from, false) AS continued,
                     NOT EXISTS (SELECT 1 FROM plan_periods q WHERE q.acct = l.acct AND q.valid_from = l.valid_until) AND valid_until IS NOT NULL AS churns
              FROM l)
        SELECT m.m,
          (SELECT coalesce(sum(monthly_fee), 0) FROM p WHERE valid_from <= m.e AND (valid_until IS NULL OR valid_until > m.e)),
          (SELECT coalesce(sum(monthly_fee), 0) FROM p WHERE valid_from <= m.m - 1 AND (valid_until IS NULL OR valid_until > m.m - 1)),
          (SELECT count(DISTINCT acct) FROM p WHERE valid_from <= m.e AND (valid_until IS NULL OR valid_until > m.e)),
          (SELECT count(DISTINCT acct) FROM p WHERE valid_from <= m.m - 1 AND (valid_until IS NULL OR valid_until > m.m - 1)),
          (SELECT coalesce(sum(monthly_fee), 0) FROM p WHERE valid_from BETWEEN m.m AND m.e AND fresh),
          (SELECT coalesce(sum(monthly_fee), 0) FROM p WHERE valid_from BETWEEN m.m AND m.e AND back),
          (SELECT coalesce(sum(monthly_fee - pf), 0) FROM p WHERE valid_from BETWEEN m.m AND m.e AND changed AND monthly_fee > pf),
          (SELECT coalesce(sum(pf - monthly_fee), 0) FROM p WHERE valid_from BETWEEN m.m AND m.e AND changed AND monthly_fee < pf),
          (SELECT coalesce(sum(monthly_fee), 0) FROM p WHERE valid_until BETWEEN m.m AND m.e AND churns),
          (SELECT count(*) FROM p WHERE valid_until BETWEEN m.m AND m.e AND churns),
          (SELECT count(*) FROM p WHERE valid_from BETWEEN m.m AND m.e AND fresh AND NOT continued),
          (SELECT count(*) FROM p WHERE valid_from BETWEEN m.m AND m.e AND back)
        FROM m""").fetchall()
    trials = con.execute("""SELECT count(*) FILTER (WHERE t.valid_until = n.valid_from), count(*) FILTER (WHERE t.valid_until < n.valid_from)
                            FROM plan_periods t JOIN plan_periods n ON n.acct = t.acct AND n.valid_from >= t.valid_until AND n.monthly_fee > 0
                            WHERE t.monthly_fee = 0 AND n.valid_from BETWEEN DATE '2026-01-01' AND DATE '2026-05-31'""").fetchone()
    assert all(trials), trials          # trials that turn paid in the period, on the day they end and after a gap: new MRR, not reactivation
    assert all(r[7] > 0 and r[9] > 0 for r in want[1:4]), want        # contraction and churn happen in the middle months
    assert sum(r[6] for r in want) > 0 and sum(r[5] for r in want) > 0, want      # accounts start and come back after a gap
    same(got, want)
    for r in want:      # the bridge: start + new + reactivation + expansion - contraction - churned = end
        assert r[2] + r[5] + r[6] + r[7] - r[8] - r[9] == pytest.approx(r[1])


def test_the_subscriptions_pack_rates(run, con):
    """Churn rate, NRR, GRR, ARR and ARPA from the pack's formulas, against the same numbers computed here."""
    model = build({"extends": "subscriptions", "map": SUBS_MAP})
    base = run(model, {"measures": ["mrr", "mrr_at_start", "subscribers", "subscribers_at_start", "expansion_mrr", "contraction_mrr",
                                    "churned_mrr", "churned_subscribers", "net_new_mrr"], "by": ["month"], "period": PERIOD, "as_of": "2026-06-30"})
    got = run(model, {"measures": ["churn_rate", "nrr", "grr", "mrr_churn_rate", "arr", "arpa"], "by": ["month"], "period": PERIOD, "as_of": "2026-06-30"})
    want = [(m, churned_n / start_n, (start + exp - contr - churned) / start, (start - contr - churned) / start, (churned + contr) / start,
             end * 12, end / n) for m, end, start, n, start_n, exp, contr, churned, churned_n, _ in base]
    same(got, want)
    for m, end, start, *_, net in base:
        assert start + net == pytest.approx(end), m


def test_the_subscriptions_pack_by_plan_then(run, con):
    """A dimension of a state from the pack: subscribers by the tier in force at the end of each month."""
    model = build({"extends": "subscriptions", "map": SUBS_MAP})
    got = run(model, {"measures": ["subscribers"], "by": ["month", "plan_then"], "period": PERIOD, "as_of": "2026-06-30"})
    want = con.execute(MONTHS + """
        SELECT m.m, tier, count(DISTINCT acct) FROM m JOIN plan_periods ON valid_from <= m.e AND (valid_until IS NULL OR valid_until > m.e)
        GROUP BY 1, 2""").fetchall()
    same([r for r in got if r[2]], want)


@pytest.mark.parametrize("pack", ["shop", "subscriptions", "acquisition"])
def test_every_measure_of_a_pack_runs_on_mapped_tables(run, pack):
    model = build({"extends": pack, "map": {"shop": SHOP_MAP, "acquisition": ACQ_MAP, "subscriptions": SUBS_MAP}[pack]})
    names = [m for m in model.measures if "." not in m]
    rows = run(model, {"measures": names, "by": ["month"], "period": PERIOD, "as_of": "2026-06-30"})
    assert len(rows) == 5 and all(len(r) == len(names) + 1 for r in rows)
    for name in ("arpu@D30@no_whales", "median_customer") if pack != "subscriptions" else ():
        assert run(model, {"measures": [name], "by": ["cohort_month"], "as_of": "2026-06-30"})


def test_the_pack_command_prints_a_map_to_fill_in(capsys):
    assert main(["pack", "shop"]) == 0
    out = capsys.readouterr().out
    raw = yaml.safe_load(out)
    assert raw["extends"] == "shop" and raw["map"]["orders.amount"] == "amount" and raw["map"]["customers"] == "customers"
    assert build(raw).measures["revenue"].expr == "amount"
    assert set(build({"extends": "shop", "map": SHOP_MAP}).tables) == {"purchases", "clients"}
    assert "ad_spend.cost: cost" in skeleton("acquisition")


# --- extends: merge rules ---------------------------------------------------------------------------------------------

BASE = """name: base
tables:
  campaigns: {key: campaign_id}
entity: {table: customers, key: customer_id, anchor: first_order_date}
facts:
  orders: {table: orders, date: order_date, entity: customer_id, joins: {campaigns: campaign_id}}
  customers: {table: customers, date: first_order_date, entity: customer_id}
dimensions:
  channel: {table: campaigns, expr: channel}
  country: {table: customers, expr: country, synonyms: [market]}
measures:
  revenue: {fact: orders, agg: sum, expr: amount, description: revenue}
  orders: {fact: orders, agg: count}
  new_customers: {fact: customers, agg: count}
  aov: {expr: "revenue / nullif(orders, 0)"}
  arpu: {expr: "revenue / nullif(new_customers, 0)"}
modifiers:
  paid: {filters: {channel: paid}}
"""


def _files(tmp_path: Path, **files: str) -> Path:
    for name, text in files.items():
        (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")
    return tmp_path / f"{list(files)[-1]}.yaml"


def test_an_entry_is_merged_key_by_key_and_a_new_one_added(tmp_path):
    """LookML's refinement: a key given replaces the base's, the others stay; mappings (a modifier's filter) merge, lists
    (synonyms) are replaced."""
    path = _files(tmp_path, base=BASE, model="""extends: base.yaml
measures:
  revenue: {description: net revenue}
  arppu: {expr: "revenue / nullif(orders, 0)"}
dimensions:
  country: {synonyms: [nation]}
modifiers:
  paid: {filters: {country: [DE]}}
""")
    m = load(path)
    assert m.name == "base"
    r = m.measures["revenue"]
    assert (r.description, r.fact, r.agg, r.expr) == ("net revenue", "orders", "sum", "amount")
    assert "arppu" in m.measures and "aov" in m.measures
    assert m.dimensions["country"].synonyms == ("nation",)
    assert [d for d, _ in m.modifiers["paid"].filters] == ["channel", "country"]
    assert m.measures == build(yaml.safe_load(path.read_text(encoding="utf-8")) | {"extends": str(tmp_path / "base.yaml")}).measures


def test_a_list_of_bases_and_a_chain(tmp_path):
    """extends: [a, b]: the later wins (LookML); a base may itself extend another."""
    _files(tmp_path, base=BASE, a="extends: base.yaml\nname: a\nmeasures:\n  revenue: {description: from a}\n",
           b="name: b\nmeasures:\n  revenue: {description: from b, fact: orders, agg: sum, expr: amount}\n")
    path = _files(tmp_path, model="extends: [a.yaml, b.yaml]\n")
    m = load(path)
    assert (m.name, m.measures["revenue"].description) == ("b", "from b") and "aov" in m.measures
    path = _files(tmp_path, model="extends: [b.yaml, a.yaml]\n")
    assert load(path).measures["revenue"].description == "from a"


def test_an_entry_left_out_and_written_again_is_replaced_whole(tmp_path):
    path = _files(tmp_path, base=BASE, model="""extends: base.yaml
except: {measures: [aov, revenue], dimensions: [country]}
measures:
  revenue: {fact: orders, agg: sum, expr: amount, where: "amount > 0"}
""")
    m = load(path)
    assert "aov" not in m.measures and "country" not in m.dimensions
    assert (m.measures["revenue"].description, m.measures["revenue"].where) == ("", "amount > 0")


def test_a_model_built_on_the_shop_example_answers_as_the_example(con):
    """The example model extended and refined gives the same numbers as the example itself."""
    raw = {"extends": str(MODEL), "measures": {"revenue": {"description": "net"}}, "except": {"controls": ["revenue_per_buyer_by_day"]}}
    q = {"measures": ["revenue", "arpu@D7@no_whales", "revenue@paid"], "by": ["cohort_month"], "as_of": "2026-03-20"}
    assert Engine(build(raw)).sql(q) == Engine.from_file(MODEL).sql(q)
    same(con.execute(Engine(build(raw)).sql(q)).fetchall(), con.execute(Engine.from_file(MODEL).sql(q)).fetchall())   # sums in parallel: the last bit may differ


# --- errors that point to the file and the key ------------------------------------------------------------------------

def _error(path: Path) -> ModelError:
    with pytest.raises(ModelError) as e:
        load(path)
    return e.value


def _line_of(path: Path, start: str) -> int:
    return next(n for n, x in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if x.startswith(start))


@pytest.mark.parametrize("model, start, message", [
    ("extends: bsae.yaml\n", "extends:", "extends: no file"),
    ("extends: shpo\n", "extends:", "extends: no pack shpo, did you mean shop?"),
    ("map: {orders: o}\n", "map:", "map: a model without `extends` has no base to map"),
    ("extends: base.yaml\nexcept:\n  measures: [aovv]\n", "  measures:", "except: measures: the base has no measure aovv, did you mean aov?"),
    ("extends: base.yaml\nexcept:\n  measure: [aov]\n", "  measure:", "except: measure: not a section of entries, did you mean measures?"),
    ("extends: base.yaml\nmap:\n  orders.amout: total\n", "  orders.amout", "map: orders.amout: the base reads no column amout of orders, did you mean amount?"),
    ("extends: base.yaml\nmap:\n  order: o\n", "  order:", "map: order: the base reads no table order, did you mean orders?"),
    ("extends: base.yaml\nmap:\n  orders.customer_id: \"upper(buyer)\"\n", "  orders.customer_id",
     "map: orders.customer_id: fact orders: entity reads it as a column"),
    ("extends: base.yaml\nmap:\n  orders.amount: \"total +\"\n", "  orders.amount", "map: orders.amount: not valid SQL"),
    ("extends: base.yaml\nmap:\n  orders: customers\n", "  orders:", "map: orders: customers and orders would both be table customers"),
    ("extends: base.yaml\nmeasures:\n  aov:\n", "  aov:", "measure aov: empty; to leave the base's aov out, write except: {measures: [aov]}"),
    ("extends: model.yaml\n", "extends:", "extends: model.yaml extends this file again"),
])
def test_an_error_in_extends_map_or_except_says_the_file_and_the_line(tmp_path, model, start, message):
    path = _files(tmp_path, base=BASE, model=model)
    e = _error(path)
    line = _line_of(path, start)
    assert str(e).startswith(f"{path}:{line}: {message}"), str(e)
    assert e.line == line and e.path == str(path)


def test_a_date_of_the_base_maps_to_sql(tmp_path):
    """The base's order_date is this shop's timestamp, or the day it was paid: the fact's date and a dimension over it read the SQL."""
    base = BASE.replace("dimensions:\n", "dimensions:\n  ordered: {table: orders, expr: order_date}\n")
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap:\n  orders.order_date: \"coalesce(paid_at, placed_at)\"\n  orders.customer_id: buyer\n")
    model = load(path)
    assert (model.facts["orders"].date, model.facts["orders"].entity) == ("coalesce(paid_at, placed_at)", "buyer")
    assert "coalesce(paid_at, placed_at)" in str(model.dimensions["ordered"].expr).lower()


def test_an_error_in_a_base_says_the_base_file_and_its_line(tmp_path):
    """A mistake the extending file does not touch is in the base: its file and line, also through a chain."""
    _files(tmp_path, base=BASE.replace('aov: {expr: "revenue / nullif(orders, 0)"}', 'aov: {expr: "revenue / nullif(ordrs, 0)"}'),
           mid="extends: base.yaml\n")
    path = _files(tmp_path, model="extends: mid.yaml\nmeasures:\n  revenue: {description: net}\n")
    e = _error(path)
    base = tmp_path / "base.yaml"
    assert str(e).startswith(f"{base.resolve()}:{_line_of(base, '  aov:')}: measure aov: unknown measure ordrs"), str(e)


def test_an_error_in_a_key_the_extending_file_writes_says_that_file(tmp_path):
    path = _files(tmp_path, base=BASE, model="extends: base.yaml\nmeasures:\n  revenue:\n    description: net\n    agg: summ\n")
    e = _error(path)
    assert str(e).startswith(f"{path}:{_line_of(path, '    agg:')}: measure revenue: agg must be one of"), str(e)


def test_leaving_out_what_another_entry_uses_says_so(tmp_path):
    path = _files(tmp_path, base=BASE, model="extends: base.yaml\nexcept: {measures: [orders]}\n")
    e = _error(path)
    assert "measure aov: unknown measure orders" in str(e) and f"orders was left out by the except in {path}" in str(e), str(e)


def test_a_role_is_not_mapped_its_table_is(tmp_path):
    base = BASE.replace("tables:\n", "tables:\n  acq_campaigns: {table: campaigns, key: campaign_id}\n")
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap: {acq_campaigns: promos}\n")
    assert "map: acq_campaigns: acq_campaigns is a role of campaigns" in str(_error(path))
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap: {campaigns: promos, campaigns.campaign_id: code}\n")
    m = load(path)
    assert m.sources == {"acq_campaigns": "promos"} and m.tables["acq_campaigns"] == "code" and m.tables["promos"] == "code"


def test_a_control_written_by_hand_is_not_rewritten_by_a_map(tmp_path):
    """Its {table} is (the table's new name); a column the map renames inside SQL written by hand cannot be: refused."""
    base = BASE + """controls:
  by_month:
    request: {measures: [revenue], by: [month]}
    sql: "SELECT CAST(date_trunc('month', order_date) AS DATE), sum(amount) FROM {orders} GROUP BY 1"
"""
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap: {orders: sales}\n")
    assert "{sales}" in load(path).controls["by_month"].sql
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap: {orders.amount: total}\n")
    assert "except: {controls: [by_month]}" in str(_error(path))
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap: {orders.amount: total}\nexcept: {controls: [by_month]}\n")
    assert load(path).measures["revenue"].expr == "total"


def test_a_map_rewrites_every_place_a_column_is_read(tmp_path):
    """Keys, dates, joins, expressions, conditions with {dimension} placeholders, a dimension's default expr, funnel steps."""
    base = BASE + """funnels:
  buy:
    fact: orders
    within: 1 day
    steps: {small: "amount < 10", big: "amount >= 10 AND {channel} = 'paid'"}
"""
    base = base.replace("  orders: {fact: orders, agg: count}", "  orders: {fact: orders, agg: count, where: \"{country} <> 'DE' AND orders.amount > 0\"}")
    base = base.replace("country: {table: customers, expr: country, synonyms: [market]}", "country: {table: customers, synonyms: [market]}")
    path = _files(tmp_path, base=base, model="""extends: base.yaml
map: {orders: sales, orders.amount: cents / 100.0, orders.campaign_id: promo, orders.customer_id: client, customers.country: nation}
""")
    m = load(path)
    assert m.facts["orders"].table == "sales" and m.facts["orders"].entity == "client" and m.facts["orders"].joins == {"campaigns": "promo"}
    assert m.measures["revenue"].expr == "(cents / 100.0)"
    assert m.measures["orders"].where == "{country} <> 'DE' AND (cents / 100.0) > 0"
    assert m.dimensions["country"].expr == "nation" and m.entity.key == "customer_id"
    assert m.funnels["buy"].steps == (("small", "(cents / 100.0) < 10"), ("big", "(cents / 100.0) >= 10 AND {channel} = 'paid'"))



def test_a_map_rewrites_the_columns_of_every_anchor(tmp_path, con):
    """entity.anchors are columns of the entity table: a map renames them, and the anchor named by its anchors name stays
    a name. The cohorts by sign-up then read the mapped column (hand SQL on the renamed tables: a first order before the
    sign-up is in no cohort)."""
    base = BASE.replace("entity: {table: customers, key: customer_id, anchor: first_order_date}",
                        "entity: {table: customers, key: customer_id, anchor: first_order, anchors: {first_order: first_order_date, signup: signup_date}}")
    path = _files(tmp_path, base=base, model="extends: base.yaml\nmap: {customers: clients, customers.first_order_date: first_buy, "
                                             "customers.signup_date: registered}\n")
    m = load(path)
    assert m.entity.anchors == {"first_order": "first_buy", "signup": "registered"} and m.entity.anchor == "first_buy"
    con.execute("CREATE OR REPLACE TABLE clients AS SELECT customer_id, first_order_date AS first_buy, signup_date AS registered, country FROM customers")
    q = {"measures": ["new_customers"], "by": ["cohort_month"], "anchor": "signup", "as_of": "2026-06-30"}
    got = con.execute(Engine(m, {"clients": "clients", "orders": "orders", "campaigns": "campaigns"}).sql(q)).fetchall()
    want = con.execute("""SELECT CAST(date_trunc('month', registered) AS DATE), count(*) FROM clients
                          WHERE first_buy >= registered AND first_buy <= DATE '2026-06-30' GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want


def test_the_docs_example_of_a_pack_loads_and_answers(run, con):
    page = (Path(__file__).resolve().parents[1] / "docs" / "tables.md").read_text(encoding="utf-8")
    block = next(b for b in page.split("```yaml\n")[1:] if b.startswith("extends: shop")).split("```")[0]
    model = build(yaml.safe_load(block))
    assert "median_customer" not in model.measures and model.measures["revenue"].description == "net revenue"
    q = {"measures": ["revenue", "arpu@D30"], "by": ["cohort_month"], "as_of": "2026-06-30"}
    same(run(model, q), run(build({"extends": "shop", "map": SHOP_MAP}), q))   # pg_duckdb adds in any order: the last digit may differ


def test_a_map_rewrites_the_joins_between_tables_a_bridge_and_a_state_read_on_a_joined_table(con):
    """`tables` joins name columns of the joining table, a bridge names its key column, a dimension of a state with `table`
    reads columns of that table: a map renames all of them. Hand SQL on the renamed tables: carts of a product in the
    toys category (a product in two categories, through the bridge), revenue by the agency of the order's campaign
    (two joins away), subscriptions in force by the tier of their plan."""
    con.execute("CREATE OR REPLACE TABLE items AS SELECT product_id AS pid, product_name FROM products")
    con.execute("CREATE OR REPLACE TABLE prod_cats AS SELECT product_id AS prod, category_id AS cat FROM product_categories")
    con.execute("CREATE OR REPLACE TABLE camps AS SELECT campaign_id, channel, agency_id AS agency_ref FROM campaigns")
    con.execute("CREATE OR REPLACE TABLE plan_list AS SELECT plan, tier AS level FROM plans")
    raw = {"extends": str(MODEL), "except": {"controls": list(load(MODEL).controls)},
           "map": {"products": "items", "products.product_id": "pid", "product_categories": "prod_cats", "product_categories.product_id": "prod",
                   "product_categories.category_id": "cat", "campaigns": "camps", "campaigns.agency_id": "agency_ref",
                   "plans": "plan_list", "plans.tier": "level"}}
    m = build(raw)
    assert m.joins["items"] == {"prod_cats": "pid"} and m.joins["prod_cats"] == {"categories": "cat"} and m.tables["prod_cats"] == "prod"
    assert m.joins["camps"] == {"agencies": "agency_ref"} and m.joins["acq_campaigns"] == {"acq_agencies": "agency_ref"}
    assert (m.dimensions["tier_then"].table, m.dimensions["tier_then"].expr) == ("plan_list", "level")
    engine = Engine(m)
    got = con.execute(engine.sql({"measures": ["carts"], "filters": {"category": ["toys"]}, "as_of": "2026-06-30"})).fetchall()
    want = con.execute("""SELECT count(*) FROM events WHERE event_type = 'cart' AND CAST(event_time AS DATE) <= DATE '2026-06-30'
                          AND product_id IN (SELECT prod FROM prod_cats JOIN categories ON category_id = cat WHERE category = 'toys')""").fetchall()
    assert got == want and want[0][0] > 0
    got = con.execute(engine.sql({"measures": ["revenue"], "by": ["agency"], "as_of": "2026-06-30", "sort": ["agency", "asc"]})).fetchall()
    want = con.execute("""SELECT a.agency, sum(o.amount) FROM orders o LEFT JOIN camps c ON c.campaign_id = o.campaign_id
                          LEFT JOIN agencies a ON a.agency_id = c.agency_ref WHERE o.order_date <= DATE '2026-06-30'
                          GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert got == want and len(want) > 2
    got = con.execute(engine.sql({"measures": ["revenue"], "by": ["tier_then"], "as_of": "2026-06-30", "sort": ["tier_then", "asc"]})).fetchall()
    want = con.execute("""SELECT level, sum(amount) FROM (
                              SELECT o.amount, (SELECT p.level FROM subscriptions s LEFT JOIN plan_list p ON p.plan = s.plan
                                                WHERE s.customer_id = o.customer_id AND s.started_on <= o.order_date
                                                  AND (s.ended_on IS NULL OR s.ended_on > o.order_date)
                                                ORDER BY s.started_on DESC LIMIT 1) AS level
                              FROM orders o WHERE o.order_date <= DATE '2026-06-30')
                          GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    same(got, want)
    assert len(want) == 3
