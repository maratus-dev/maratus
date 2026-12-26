"""The probe of a request's filter values inside the one statement `run` sends (probe.py, FILTER_MATCHED_NOTHING): the
note in an answer that is not empty too, a dimension of a fact's table looked for in the rows of the period only, the
conditions under `or`, and the answer's rows as the answer's own statement gives them, in its order."""
from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import MODEL, shop_engine

from maratus import Engine


def _probed_engine(backend, engine, request):
    """The answer's rows and the notes FILTER_MATCHED_NOTHING, from the statement run sends, on the backend."""
    compiled = engine.compile(request)
    assert compiled.probe is not None, "the request has filter values to look for"
    rows, notes = compiled.probe.split(len(compiled.columns), backend.query(compiled.probe.sql))
    return compiled, rows, [str(n) for n in notes]


def _probed(backend, request):
    """The answer's rows and the notes FILTER_MATCHED_NOTHING, from the statement run sends, on the backend."""
    return _probed_engine(backend, shop_engine(backend.name), request)


def _same(got, want):
    assert len(got) == len(want), (got, want)
    for g, w in zip(got, want):
        assert [round(a, 6) if type(a) is float else a for a in g] == [round(b, 6) if type(b) is float else b for b in w], (got, want)


def test_a_value_in_no_row_has_a_note_in_an_answer_that_is_not_empty(con, backend):
    """{"country": ["DE", "de"]}: the rows of DE, and a note that 'de' is in no row, naming 'DE'."""
    _, rows, notes = _probed(backend, {"measures": ["revenue"], "by": ["country"], "filters": {"country": ["DE", "de"]}})
    _same(rows, con.execute("SELECT country, sum(amount) FROM orders JOIN customers USING (customer_id) WHERE country IN ('DE', 'de') "
                            "GROUP BY 1 ORDER BY 1").fetchall())
    assert rows and notes == [("country: the filter value 'de' is in no row of the data (the table customers); the data writes it 'DE' "
                              "(case or spaces differ)")]


def test_a_value_of_a_fact_column_is_looked_for_in_the_rows_of_the_period(con, backend):
    """An order's status is looked for in the orders of the period: 'refunded' is in orders up to 7 May, not on 8 and 9
    May. The table holds it, the period does not: the note says so; a period that holds it has none."""
    request = {"measures": ["orders"], "filters": {"status": ["refunded", "completed"]}, "period": ["2026-05-08", "2026-05-09"]}
    _, rows, notes = _probed(backend, request)
    _same(rows, con.execute("SELECT count(*) FROM orders WHERE status IN ('refunded', 'completed') AND order_date BETWEEN '2026-05-08' AND '2026-05-09'").fetchall())
    assert con.execute("SELECT count(*) FROM orders WHERE status = 'refunded'").fetchone()[0] > 0 and rows[0][0] > 0     # the data tells them apart
    assert notes == [("status: the filter value 'refunded' is in no row of the data of the period (orders, 2026-05-08 to 2026-05-09); "
                     "look up the values with engine.values('status', search=...)")]
    assert _probed(backend, {**request, "period": ["2026-05-01", "2026-05-09"]})[2] == []


def test_a_value_in_the_data_with_a_non_ascii_capital_is_found(con, backend):
    """The exact match is plain equality on the column: DuckDB lowers 'İ' differently from Python, so a preselection by
    lower(...) dropped 'İstanbul' and reported a value that is in the data as in no row."""
    con.execute("CREATE OR REPLACE TABLE prbu_customers AS SELECT * REPLACE ("
                "CASE country WHEN 'DE' THEN 'İstanbul' ELSE country END AS country) FROM customers")
    engine = Engine.from_file(MODEL, tables=backend.load(["customers"], "prbu_"), dialect=backend.name)
    request = {"measures": ["revenue", "orders"], "by": [], "filters": {"country": ["İstanbul"]}, "as_of": "2026-03-31"}
    _, rows, notes = _probed_engine(backend, engine, request)
    _same(rows, con.execute("SELECT sum(o.amount), count(*) FROM orders o JOIN prbu_customers c USING (customer_id) "
                            "WHERE c.country = 'İstanbul' AND o.order_date <= DATE '2026-03-31'").fetchall())
    assert rows[0][0] > 0
    assert notes == []


def _status_orders(con, backend):
    con.execute("CREATE OR REPLACE TABLE prbs_orders AS SELECT * REPLACE ("
                "CASE WHEN order_date < DATE '2026-02-01' THEN 'early' WHEN order_date >= DATE '2026-03-01' THEN 'late' "
                "ELSE status END AS status) FROM orders")
    return Engine.from_file(MODEL, tables=backend.load(["orders"], "prbs_"), dialect=backend.name)


def test_a_note_of_the_period_has_no_conclusion_when_a_measure_reads_outside_it(con, backend):
    """The probe looked only at the rows of the period; the request has a shifted, ignored-period, windowed or life-window
    measure, which reads other rows: the note states only the fact."""
    engine = _status_orders(con, backend)
    whole = {"measures": ["revenue", "revenue@shift(-1, month)", "revenue@ignore(period)", "revenue@to_date(year)",
                          "revenue@last(2, month)"], "by": [], "period": ["2026-02-01", "2026-02-28"],
             "filters": {"status": ["early"]}, "as_of": "2026-03-31"}
    _, rows, notes = _probed_engine(backend, engine, whole)
    _same(rows, con.execute("""
        SELECT coalesce(sum(amount) FILTER (WHERE status = 'early' AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'), 0),
               coalesce(sum(amount) FILTER (WHERE status = 'early' AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'), 0),
               coalesce(sum(amount) FILTER (WHERE status = 'early' AND order_date <= DATE '2026-03-31'), 0),
               coalesce(sum(amount) FILTER (WHERE status = 'early' AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'), 0),
               coalesce(sum(amount) FILTER (WHERE status = 'early' AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'), 0)
        FROM prbs_orders WHERE order_date <= DATE '2026-03-31'""").fetchall())
    assert notes == [("status: the filter value 'early' is in no row of the data of the period (orders, 2026-02-01 to 2026-02-28); "
                      "look up the values with engine.values('status', search=...)")]
    negated = {"measures": ["revenue", "revenue@shift(-1, month)"], "by": [], "period": ["2026-02-01", "2026-02-28"],
               "filters": {"status": {"not": ["early"]}}, "as_of": "2026-03-31"}
    _, rows, notes = _probed_engine(backend, engine, negated)
    _same(rows, con.execute("""
        SELECT coalesce(sum(amount) FILTER (WHERE (status IS NULL OR status <> 'early')
                                             AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'), 0),
               coalesce(sum(amount) FILTER (WHERE (status IS NULL OR status <> 'early')
                                             AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'), 0)
        FROM prbs_orders WHERE order_date <= DATE '2026-03-31'""").fetchall())
    assert notes == [("status: the value 'early' of `not` is in no row of the data of the period (orders, 2026-02-01 to 2026-02-28); "
                      "look up the values with engine.values('status', search=...)")]


def test_a_note_of_the_period_keeps_its_conclusion_when_every_measure_reads_it(con, backend):
    """A measure that reads only the period's rows: the note keeps the conclusion about the measures."""
    engine = _status_orders(con, backend)
    request = {"measures": ["revenue"], "by": [], "period": ["2026-02-01", "2026-02-28"],
               "filters": {"status": ["early"]}, "as_of": "2026-03-31"}
    _, rows, notes = _probed_engine(backend, engine, request)
    _same(rows, con.execute("SELECT coalesce(sum(amount) FILTER (WHERE status = 'early' AND order_date BETWEEN DATE '2026-02-01' "
                            "AND DATE '2026-02-28'), 0) FROM prbs_orders WHERE order_date <= DATE '2026-03-31'").fetchall())
    assert notes == [("status: the filter value 'early' is in no row of the data of the period (orders, 2026-02-01 to 2026-02-28), "
                      "so every measure it cuts is 0 or empty; look up the values with engine.values('status', search=...)")]
    negated = {**request, "filters": {"status": {"not": ["early"]}}}
    _, rows, notes = _probed_engine(backend, engine, negated)
    _same(rows, con.execute("SELECT coalesce(sum(amount) FILTER (WHERE (status IS NULL OR status <> 'early') "
                            "AND order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'), 0) FROM prbs_orders "
                            "WHERE order_date <= DATE '2026-03-31'").fetchall())
    assert notes == [("status: the value 'early' of `not` is in no row of the data of the period (orders, 2026-02-01 to 2026-02-28), "
                      "so it leaves out no row; look up the values with engine.values('status', search=...)")]


def test_a_condition_under_or_is_probed(con, backend):
    """`or`: 'complete' is in no row, the other side keeps the rows of DE; the note names the value without
    saying the measures are 0 (the other side keeps rows)."""
    _, rows, notes = _probed(backend, {"measures": ["revenue"], "filters": {"or": [{"status": "complete"}, {"country": "DE"}]}})
    _same(rows, con.execute("SELECT sum(amount) FROM orders JOIN customers USING (customer_id) WHERE status = 'complete' OR country = 'DE'").fetchall())
    assert rows[0][0] > 0
    assert notes == [("status: the filter value 'complete' is in no row of the data up to as_of (orders up to "
                     f"{shop_engine('duckdb').compile({'measures': ['revenue']}).as_of}); look up the values with engine.values('status', search=...)")]


def test_a_value_of_not_in_no_row_leaves_out_nothing(con, backend):
    _, rows, notes = _probed(backend, {"measures": ["orders"], "by": ["status"], "filters": {"status": {"not": ["refund"]}}})
    _same(rows, con.execute("SELECT status, count(*) FROM orders GROUP BY 1 ORDER BY 1").fetchall())
    assert len(notes) == 1 and "the value 'refund' of `not` is in no row of the data up to as_of" in notes[0] and "it leaves out no row" in notes[0]


def test_an_answer_without_rows_keeps_the_probe(backend):
    """No row of the answer: the statement still has the probe's own row, which is not an answer's row."""
    _, rows, notes = _probed(backend, {"measures": ["orders"], "by": ["month"], "filters": {"channel": ["payed", "Organic "]}})
    assert rows == () and notes == [("channel: the filter values 'payed', 'Organic ' are in no row of the data (the table campaigns), so every "
                                    "measure it cuts is 0 or empty; the data writes it 'organic' (case or spaces differ)")]


@pytest.mark.parametrize("request_", [
    {"measures": ["revenue", "orders"], "by": ["channel"], "filters": {"country": ["DE", "FR"]}, "sort": "revenue", "limit": 2},
    {"measures": ["revenue", "orders"], "by": ["country", "channel"], "subtotals": ["country"], "totals": True, "sort": "revenue",
     "sort_groups": True, "filters": {"channel": ["paid", "organic"]}, "limit": 3},
    {"measures": ["revenue"], "by": ["month"], "filters": {"country": "FR"}, "totals": True},
])
def test_the_probed_statement_gives_the_answers_rows_in_its_order(backend, request_):
    """The statement run sends is the answer's statement with the probe: its rows, in its order (sort, limit, subtotals
    with their groups sorted), and compile shows it: run sends it, and the answer says so (`result.sql`)."""
    compiled, rows, notes = _probed(backend, request_)
    _same(rows, backend.query(compiled.sql))         # a sum's last bits may differ between two runs
    assert notes == []
    assert "COUNT(CASE WHEN" in compiled.probe.sql and compiled.probe.sql.startswith(("SELECT", "WITH"))


def test_run_sends_one_statement_with_the_probe(con):
    """compile shows the probe: run sends compiled.probe.sql, one statement, and the answer's sql is that one."""
    sent = []
    profile = Engine.from_file(MODEL, con=con).profile
    assert profile is not None
    engine = Engine.from_file(MODEL, con=con, profile=replace(profile, values=()))    # no values of country known: probed
    rows = engine._rows
    engine._rows = lambda sql, c=None, **kw: (sent.append(sql), rows(sql, c, **kw))[1]     # type: ignore[method-assign]
    request = {"measures": ["revenue"], "by": ["country"], "filters": {"country": ["DE", "de"]}}
    got = engine.run(request)
    compiled = engine.compile(request)
    assert [s for s in sent if "COUNT(CASE WHEN" in s] == [compiled.probe.sql] == [got.sql]
    assert [n.code for n in got.notes] == ["FILTER_VALUE_NEAR", "FILTER_MATCHED_NOTHING"]
    assert got.rows == tuple(tuple(r) for r in con.execute(compiled.sql).fetchall())


@pytest.mark.parametrize("filters", [{"orders_d7": {"between": [1, 2]}}, {"plan_then": "pro"}, {"segment": "vip"}, {"month": "2026-01"}])
def test_dimensions_without_rows_of_their_own_are_not_probed(filters):
    """A dimension from a measure, of a state, behind a bridge, a calendar key: no probe (the statement is the answer's)."""
    try:
        compiled = shop_engine("duckdb").compile({"measures": ["orders"], "filters": filters})
    except Exception as e:      # noqa: BLE001 — a calendar key is no filter of `filters`: refused, nothing to probe either
        assert "month" in filters, e
        return
    assert compiled.probe is None


def test_at_most_fifty_values_are_looked_for():
    """A BI tool's chain of OR of thousands of values (pgwire): the probe looks for the values of the first whole
    filters, at most 50, so the statement stays small (9 000 took 43 s to answer)."""
    where = {"or": [{"country": f"c{i}"} for i in range(60)]}
    probe = shop_engine("duckdb").compile({"measures": ["revenue"], "filters": {"channel": ["paid", "organic"], "and": [where]}}).probe
    assert probe is not None and len(probe.looked) == 50 and [v.value for v in probe.looked[:3]] == ["paid", "organic", "c0"]
