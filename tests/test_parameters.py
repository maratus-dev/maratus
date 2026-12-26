"""A parameter of the model chosen by a request: the reporting currency (Looker's `parameter`, SQLBI's report-currency
slicer), compared with SQL written by hand on the raw tables."""
from __future__ import annotations

import copy

import pytest
import yaml
from conftest import MODEL, known, said

from maratus import Engine, ModelError, QueryError, build
from maratus.compiler import compile_query

AS_OF = "2026-05-01"
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
RAW["parameters"] = {"report_currency": {"of": "currency", "default": "USD", "description": "the currency of the report"}}
RAW["dimensions"]["report_rate"] = {"fact": "rates", "expr": "usd_per_unit", "per": "report_currency"}
RAW["dimensions"]["report_value"] = {"measure": "revenue_report", "bins": [0, 1000, 1500]}    # a customer's revenue, in the report currency
RAW["dimensions"]["report_visit"] = {"measure": "report_aov", "per": "visit"}              # a formula over it: an inner statement
RAW["measures"].update({
    "revenue_report": {"fact": "orders", "agg": "sum", "expr": "amount * {usd_rate} / {report_rate}"},
    "report_aov": {"expr": "revenue_report / nullif(orders, 0)"},
    "spend_report": {"fact": "spend", "agg": "sum", "expr": "cost / {report_rate}"},     # spend is in US dollars, and reaches no currency
})
RAW["rollups"] = {"report_by_day": {"measures": ["revenue_report"], "dimensions": ["country"]}}
MODELED = build(RAW)
# each order at the rate of its currency on its day, divided by the rate of the report currency on that day (the
# latest rate on or before it; none: NULL); spend (US dollars) by the report currency's rate on its day
RATED = """r AS (SELECT o.*, x.usd_per_unit AS rate FROM orders o ASOF LEFT JOIN fx_rates x ON x.currency = o.currency AND o.order_date >= x.day),
           e AS (SELECT r.*, y.usd_per_unit AS report FROM r ASOF LEFT JOIN (SELECT * FROM fx_rates WHERE currency = '{c}') y ON r.order_date >= y.day),
           s AS (SELECT a.*, y.usd_per_unit AS report FROM ad_spend a ASOF LEFT JOIN (SELECT * FROM fx_rates WHERE currency = '{c}') y ON a.day >= y.day)"""
M = "CAST(date_trunc('month', {}) AS DATE)"


def _check(backend, con, query: dict, reference: str, notes: int) -> list[tuple]:
    c = Engine(MODELED, dialect=backend.name).compile(query)
    got, want = backend.query(c.sql), known(con, query.get("as_of")).execute(reference).fetchall()
    assert len(got) == len(want) and got, (got, want)
    for g, w in zip(got, want):
        for a, b in zip(g, w, strict=True):
            assert a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(b, (int, float)) and a is not None else a == b, (g, w)
    assert len(said(c.notes, backend)) == notes, c.notes
    return got


@pytest.mark.parametrize("currency", ["EUR", "USD"])
def test_the_request_chooses_the_report_currency(backend, con, currency):
    """Orders in three currencies and US-dollar spend, in the currency the request chooses, at its rate on each row's
    day; USD is the default. EUR has rates from 5 January only, which move every day: a rate of one day for every row,
    or the order's own currency, gives other numbers."""
    query = {"measures": ["revenue_report", "revenue_usd", "spend_report"], "by": ["month"], "as_of": AS_OF}
    got = _check(backend, con, query | ({"filters": {"report_currency": currency}} if currency != "USD" else {}),
                 f"""WITH {RATED.format(c=currency)},
                     a AS (SELECT {M.format('order_date')} AS m, sum(amount * rate / report) AS v, sum(amount * rate) AS u FROM e GROUP BY 1),
                     b AS (SELECT {M.format('day')} AS m, sum(cost / report) AS v FROM s GROUP BY 1)
                     SELECT m, a.v, a.u, b.v FROM a FULL JOIN b USING (m) ORDER BY 1""", notes=3)
    usd = [(r[1], r[2]) for r in got]
    assert (currency == "USD") == all(v == pytest.approx(u) for v, u in usd if v is not None and u is not None)
    if currency == "EUR":       # one rate for every row (the last one) gives other numbers
        last = con.execute("SELECT usd_per_unit FROM fx_rates WHERE currency = 'EUR' ORDER BY day DESC LIMIT 1").fetchone()[0]
        assert all(abs(v - u / float(last)) > 1 for v, u in usd[1:])


@pytest.mark.parametrize("currency", ["EUR", "USD"])
def test_a_dimension_from_a_measure_follows_the_request_currency(backend, con, currency):
    """A customer's revenue in bins of the report currency: counted in the request's currency, not in the default. In
    euros (fewer per dollar) some customers fall in another bin; a customer whose orders have no rate has no value."""
    query = {"measures": ["orders"], "by": ["report_value"], "as_of": AS_OF} | ({"filters": {"report_currency": currency}} if currency != "USD" else {})
    bin_ = "CASE WHEN v >= 1500 THEN 1500 WHEN v >= 1000 THEN 1000 WHEN v >= 0 THEN 0 END"
    got = _check(backend, con, query, f"""WITH {RATED.format(c=currency)},
        p AS (SELECT customer_id, sum(amount * rate / report) v FROM e WHERE order_date <= DATE '{AS_OF}' GROUP BY 1),
        c AS (SELECT cu.customer_id, CASE WHEN cu.first_order_date <= DATE '{AS_OF}' THEN CASE WHEN p.customer_id IS NULL THEN 0 ELSE p.v END END v
              FROM customers cu LEFT JOIN p USING (customer_id))
        SELECT {bin_} b, count(*) FROM c JOIN orders o USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=0)
    if currency == "EUR":
        usd = Engine(MODELED, dialect=backend.name).compile({**query, "filters": {}})
        assert backend.query(usd.sql) != got


def test_an_inner_statement_follows_the_request_currency(backend, con):
    """A dimension from a formula per visit (an inner statement of its own) is counted in the request's currency too:
    the orders of visits whose average order is 100 euros or more."""
    query = {"measures": ["orders"], "by": ["month"], "filters": {"report_currency": "EUR", "report_visit": {"between": [100, None]}}, "as_of": AS_OF}
    visit = "concat(customer_id, '/', order_date)"
    got = _check(backend, con, query, f"""WITH {RATED.format(c='EUR')},
                     p AS (SELECT {visit} k, sum(amount * rate / report) / count(*) v FROM e WHERE order_date <= DATE '{AS_OF}' GROUP BY 1)
                     SELECT {M.format('o.order_date')} m, count(*) FROM orders o JOIN p ON p.k = {visit.replace('customer_id', 'o.customer_id').replace('order_date', 'o.order_date')}
                     WHERE p.v >= 100 GROUP BY 1 ORDER BY 1""", notes=1)
    usd = Engine(MODELED, dialect=backend.name).compile({**query, "filters": {"report_visit": {"between": [100, None]}}})
    assert backend.query(usd.sql) != got


def test_a_currency_without_rates_leaves_every_value_empty(backend, con):
    """GBP has no rate: nothing converts, every value is empty (not 0), and the notes say why."""
    got = _check(backend, con, {"measures": ["revenue_report", "orders"], "by": ["month"], "filters": {"report_currency": ["GBP"]}, "as_of": AS_OF},
                 f"SELECT {M.format('order_date')}, CAST(NULL AS DOUBLE), count(*) FROM orders GROUP BY 1 ORDER BY 1", notes=1)
    assert all(r[1] is None for r in got)


def test_the_value_reaches_sql_as_a_literal(con):
    c = Engine(MODELED, con=con).compile({"measures": ["revenue_report"], "filters": {"report_currency": "E'UR; DROP TABLE orders --"}})
    assert "'E''UR; DROP TABLE orders --'" in c.sql
    assert con.execute(c.sql).fetchall() == [(None,)]
    assert con.execute("SELECT count(*) FROM orders").fetchone()[0] == 5000


def test_a_rollup_built_for_the_default_answers_the_default_only():
    """A rollup is built with the parameter's default (as rollup_sql writes it): another currency reads the rows."""
    built = {"report_by_day": "2026-06-30"}
    usd = compile_query(MODELED, {"measures": ["revenue_report"], "by": ["month"], "as_of": AS_OF}, rollups=built)
    eur = compile_query(MODELED, {"measures": ["revenue_report"], "by": ["month"], "as_of": AS_OF, "filters": {"report_currency": "EUR"}}, rollups=built)
    assert [u.verdict for u in usd.rollups] == ["read"] and "report_by_day" in usd.sql
    assert [str(u) for u in eur.rollups] == ["revenue_report: not read from report_by_day: it holds report_currency USD, the request's is EUR"]
    assert "'EUR'" in Engine(MODELED).compile({"measures": ["revenue_report"], "filters": {"report_currency": "EUR"}}).sql


@pytest.mark.parametrize("request_, message", [
    ({"filters": {"report_currency": ["EUR", "USD"]}}, "takes one value"),
    ({"filters": {"report_currency": {"not": "EUR"}}}, "takes one value"),
    ({"filters": {"report_currency": ""}}, "a value must be"),
    ({"by": ["report_currency"]}, r"by: report_currency is a parameter of the model.*filters: \{report_currency: USD\}"),
    ({"filters": {"or": [{"report_currency": "EUR"}, {"country": "DE"}]}}, r"filters.or\[0\]: report_currency is a parameter"),
])
def test_a_parameter_is_chosen_with_one_value_in_filters(request_, message):
    with pytest.raises(QueryError, match=message):
        Engine(MODELED).compile({"measures": ["revenue_report"], **request_})


def _raw(**changes) -> dict:
    raw = copy.deepcopy(RAW)
    for key, value in changes.items():
        section, _, name = key.partition("__")
        raw[section][name] = value
    return raw


@pytest.mark.parametrize("changes, message", [
    ({"parameters__report_currency": {"of": "currencyy", "default": "USD"}}, "parameter report_currency: `of` names the dimension.*did you mean currency"),
    ({"parameters__report_currency": {"of": "usd_rate", "default": "USD"}}, "`of` names the dimension of a table"),
    ({"parameters__report_currency": {"of": "currency"}}, "parameter report_currency: `default` is the value"),
    ({"parameters__report_currency": {"of": "currency", "default": "USD", "values": ["EUR"]}}, r"the default 'USD' is not among its `values`"),
    ({"parameters__report_currency": {"of": "currency", "default": "USD", "values": ["USD", 1]}}, "each a text as the default is"),
    ({"parameters__report_currency": {"of": "currency", "default": "USD", "values": ["USD", "USD"]}}, "lists a value twice"),
    ({"parameters__report_currency": {"of": "currency", "default": "USD", "values": []}}, "`values` lists the values a request may choose"),
    ({"parameters__report_currency": {"default": "USD"}}, "per: report_currency is a parameter without `of`"),
    ({"parameters__country": {"of": "currency", "default": "USD"}}, "parameter country: a dimension has the name"),
    ({"dimensions__by_report": {"measure": "orders", "per": "report_currency"}}, "per: report_currency is not a dimension of a table"),
])
def test_a_parameter_is_checked_when_the_model_is_loaded(changes, message):
    with pytest.raises(ModelError, match=message):
        build(_raw(**changes))


def test_the_catalog_the_schema_and_the_description_know_the_parameter():
    engine = Engine(MODELED)
    assert engine.catalog()["parameters"] == [{"name": "report_currency", "description": "the currency of the report", "of": "currency", "default": "USD"}]
    filters = engine.request_schema()["properties"]["filters"]["properties"]
    assert filters["report_currency"]["type"] == ["string", "number", "boolean"]
    assert "## Parameters" in engine.describe() and "`report_currency`: a value of `currency`" in engine.describe()
    assert "parameters" not in Engine(build(yaml.safe_load(MODEL.read_text(encoding="utf-8")))).catalog()
