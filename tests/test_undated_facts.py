"""A fact without a date (docs/design/undated-facts.md): the customers as they are, and the list of plans, counted as
facts with no `date`. Their rows are on no day: a request without dates counts them all, `as_of` does not cut them;
what reads the row's date has no link to them (empty, with a note), and a modifier of the measure that reads it is
refused. Every engine test compares with SQL written by hand against the raw tables of the shop."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known, said

from maratus import Engine, ModelError, QueryError, build

AS_OF = "2026-03-15"


def _raw() -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["accounts"] = {"table": "customers", "entity": "customer_id", "joins": {"acq_campaigns": "acq_campaign_id"}}
    raw["facts"]["plan_list"] = {"table": "plans"}
    raw["measures"]["accounts"] = {"fact": "accounts", "agg": "count", "description": "customers as they are, whenever they came"}
    raw["measures"]["plans_listed"] = {"fact": "plan_list", "agg": "count"}
    raw["dimensions"]["tier"] = {"table": "plans", "expr": "tier"}
    raw["dimensions"]["accounts_held"] = {"measure": "accounts"}
    return raw


@pytest.fixture(scope="module")
def undated(con, backend):
    """(engine on the backend, a check against SQL by hand) for the shop with the facts above."""
    engine = Engine(build(_raw()), dialect=backend.name)

    def check(query: dict, reference: str, notes: list[str] | None = None) -> list[tuple]:
        compiled = engine.compile(query)
        got, want = backend.query(compiled.sql), known(con, query.get("as_of")).execute(reference).fetchall()
        assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
        for g, w in zip(got, want):
            assert len(g) == len(w) and all(a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, float) and isinstance(b, float) else a == b
                                            for a, b in zip(g, w)), (g, w)
        assert [n.code for n in said(compiled.notes, backend)] == (notes or []), compiled.notes
        return got
    return engine, check


def test_counted_by_what_it_reaches_whatever_as_of(undated):
    """A bank's accounts by district: every customer, by country and by the channel that brought them, as the table is;
    a customer whose first order is after as_of is counted too (the table has no date to cut by)."""
    _, check = undated
    assert check({"measures": ["accounts"], "by": ["country"], "as_of": "2026-01-05"},
                 "SELECT country, count(*) FROM customers GROUP BY 1 ORDER BY 1 NULLS LAST")
    check({"measures": ["accounts", "plans_listed"], "as_of": AS_OF}, "SELECT (SELECT count(*) FROM customers), (SELECT count(*) FROM plans)")
    check({"measures": ["plans_listed"], "by": ["tier"], "as_of": AS_OF}, "SELECT tier, count(*) FROM plans GROUP BY 1 ORDER BY 1")


def test_next_to_dated_measures(undated):
    """Without `period`, a dated measure next to it counts its rows as ever: the orders by country and the customers."""
    _, check = undated
    check({"measures": ["orders", "accounts"], "by": ["acq_channel"], "as_of": AS_OF},
          "WITH a AS (SELECT a.channel k, count(*) n FROM customers c LEFT JOIN campaigns a ON a.campaign_id = c.acq_campaign_id GROUP BY 1), "
          "o AS (SELECT a.channel k, count(*) n FROM orders o JOIN customers c USING (customer_id) LEFT JOIN campaigns a "
          "ON a.campaign_id = c.acq_campaign_id GROUP BY 1) SELECT k, o.n, a.n FROM a FULL JOIN o USING (k) ORDER BY 1 NULLS LAST")


def test_a_period_and_a_calendar_key_have_no_link_to_it(undated):
    """Its rows are in no period and on no month: empty, with a note, next to the orders of the period; @ignore(period)
    reads them all. By month without a period, the total row has the value (it adds the months up)."""
    _, check = undated
    period = ["2026-02-01", "2026-02-28"]
    check({"measures": ["orders", "accounts"], "period": period, "as_of": AS_OF},
          "SELECT count(*), CAST(NULL AS BIGINT) FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'", ["NO_LINK"])
    check({"measures": ["orders", "accounts@ignore(period)"], "period": period, "as_of": AS_OF},
          "SELECT (SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'), (SELECT count(*) FROM customers)")
    check({"measures": ["orders", "accounts"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "totals": True, "as_of": AS_OF},
          "SELECT * FROM (SELECT CAST(date_trunc('month', order_date) AS DATE) m, count(*), CAST(NULL AS BIGINT), FALSE FROM orders "
          "WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' GROUP BY 1 "
          "UNION ALL SELECT NULL, (SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'), "
          "CAST(NULL AS BIGINT), TRUE) ORDER BY m NULLS LAST", ["NO_LINK", "NO_LINK"])     # the rows' and the total's
    check({"measures": ["orders", "accounts"], "by": ["month"], "totals": True, "as_of": AS_OF},
          "SELECT * FROM (SELECT CAST(date_trunc('month', order_date) AS DATE) m, count(*), CAST(NULL AS BIGINT), FALSE FROM orders GROUP BY 1 "
          "UNION ALL SELECT NULL, (SELECT count(*) FROM orders), (SELECT count(*) FROM customers), TRUE) ORDER BY m NULLS LAST", ["NO_LINK"])


@pytest.mark.parametrize("key", ["month", "day_of_week", "cohort_month", "life_week", "stage_month", "account_week"])
def test_every_key_of_a_date_has_no_link_to_it(undated, key):
    engine, _ = undated
    compiled = engine.compile({"measures": ["orders", "accounts"], "by": [key], "as_of": AS_OF})
    assert any(n.code == "NO_LINK" and "accounts" in str(n) and "no date" in str(n) for n in compiled.notes), compiled.notes


def test_a_dimension_from_a_measure_of_it(undated):
    """A customer's own row as a value per customer: 1, as any measure's value per customer, for the customers who have
    come by as_of (their anchor); empty for the others. The fact itself has no date to cut by."""
    _, check = undated
    check({"measures": ["orders"], "by": ["accounts_held"], "as_of": "2026-01-05"},
          "SELECT CASE WHEN c.first_order_date <= DATE '2026-01-05' THEN 1 END k, count(*) FROM orders o "
          "LEFT JOIN customers c USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST")


@pytest.mark.parametrize("ref", ["accounts@D7", "accounts@shift(-1, month)", "accounts@last(7, day)", "accounts@to_date(month)",
                                 "accounts@before(2026-02-01)"])
def test_a_modifier_that_reads_the_date_is_refused(undated, ref):
    engine, _ = undated
    with pytest.raises(QueryError, match="accounts has no date"):
        engine.compile({"measures": [ref], "by": ["country"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF})


@pytest.mark.parametrize(("change", "words"), [
    (lambda r: r["facts"]["accounts"].update(time="signup_at"), "a fact without `date` has no day: `time`"),
    (lambda r: r["facts"]["accounts"].update(previous={"prev_country": "country"}), "`previous`"),
    (lambda r: r["facts"]["accounts"].update(watermark=True), "`watermark`"),
    (lambda r: r["facts"]["accounts"].update(needs_period=True), "`needs_period`"),
    (lambda r: r["facts"]["accounts"].update(dates={"signed": "signup_date"}), "`dates`"),
    (lambda r: r["funnels"].update(f={**r["funnels"]["purchase"], "fact": "accounts", "steps": {"a": "TRUE", "b": "TRUE"}}), "has no date"),
    (lambda r: r["dimensions"].update(first_country={"fact": "accounts", "expr": "country", "take": "first"}), "has no date"),
    (lambda r: r.update(rollups={"r": {"measures": ["accounts"], "dimensions": ["country"]}}), "has no date"),
    (lambda r: r["dimensions"].update(accounts_in_period={"measure": "accounts", "period": "request"}), "has no date"),
])
def test_what_reads_a_rows_date_is_refused_at_load(change, words):
    raw = _raw()
    change(raw)
    with pytest.raises(ModelError, match=words):
        build(raw)


def test_a_model_watermark_leaves_it_alone():
    """`watermark: true` for the whole model reads each dated fact up to its last day; an undated fact has none."""
    raw = _raw()
    raw["watermark"] = True
    build(raw)


def test_the_model_is_checked_against_its_tables(con):
    """`check` reads the columns of the dates of every fact: an undated one has none."""
    report = Engine(build(_raw()), con=con).check()
    assert report.ok, report
