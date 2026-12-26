"""Contracts of metrics on live data (docs/design/contracts.md): the shop's data broken on purpose, one break per
contract, on every database; each test checks that the right contract fails (or warns), that it names the right
measures, cells and rows, and that its numbers are those counted by hand on the raw tables; the clean data passes."""
from __future__ import annotations

import datetime as dt
import json
import math

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL, TABLES, Backend

from maratus import Engine, QueryError, build
from maratus.__main__ import main
from maratus.builder import _Builder

AS_OF = {"as_of": "2026-06-30"}
TODAY = dt.date(2026, 7, 1)
MEASURES = ["revenue", "orders", "spend"]          # the measures checked: keeps the run short on the slow databases
ONLY = ["key of", "rows of", "in the future", "reported days", "total = groups by channel"]
LATE_DAY = dt.date(2026, 3, 10)
# The breaks, each in its own place: order 159 (campaign 5, 2 January, EUR, no tip, no refund) loaded twice; campaign 2
# (paid) given a second row; one row of ad spend (campaign 3, 1 January) pointing at a campaign that is not there; an
# order dated in a day already reported, and one dated next year.
BREAK = f"""
INSERT INTO orders SELECT * FROM orders WHERE order_id = 159;
INSERT INTO campaigns SELECT * FROM campaigns WHERE campaign_id = 2;
UPDATE ad_spend SET campaign_id = 99 WHERE campaign_id = 3 AND day = DATE '2026-01-01';
INSERT INTO orders VALUES (900001, 247, 6, DATE '{LATE_DAY}', 77.7, 'completed', NULL, 'USD', NULL);
INSERT INTO orders VALUES (900002, 247, 6, DATE '2027-01-15', 10.0, 'completed', NULL, 'USD', NULL);
"""


def shop_with_keys():
    """The shop, with the key of its orders declared (`tables: orders: {key: order_id}`): the contract of a fact's rows."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["tables"]["orders"] = {"key": "order_id"}
    return raw


def _db(backend, con):
    return {"duckdb": con}.get(backend.name) or getattr(backend.other, "con", None) or backend.other.client


@pytest.fixture(scope="module")
def broken(backend):
    """(duckdb with the broken tables, the engine on them for the backend, its connection)."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(BREAK)
    if backend.other is None:
        yield c, Engine(build(shop_with_keys()), con=c, check_keys=False), c      # an engine that knows of no key joins them plainly: rows are multiplied
    else:
        for t in TABLES:
            c.execute(f"CREATE TABLE ct_{t} AS SELECT * FROM {t}")
        tables = Backend(backend.name, c, backend.other).load(TABLES, prefix="ct_")
        yield c, Engine(build(shop_with_keys()), tables=tables, dialect=backend.name), _db(backend, None)
    c.close()


@pytest.fixture(scope="module")
def clean_report(backend, con):
    """The contracts on the clean shop, as JSON: what the run of the broken data compares its reported days with."""
    report = Engine(build(shop_with_keys()), dialect=backend.name).contracts(_db(backend, con), AS_OF, only=ONLY, measures=MEASURES, today=TODAY)
    return report


def test_the_clean_shop_keeps_every_contract(clean_report, backend, con):
    report = clean_report
    by = {c.name: c for c in report.results}
    assert report.ok and report.status == "pass", str(report)
    assert {c.status for c in report.results} == {"pass", "skipped"}, str(report)
    assert {c.name for c in report.results if c.status == "skipped"} == {"reported days of orders unchanged", "reported days of spend unchanged"}
    assert by["key of orders is unique"].numbers == {"rows": 5000, "keys repeated": 0, "extra rows": 0}
    assert by["rows of spend find campaigns"].numbers == {"rows": 390, "without a row": 0}
    assert by["total = groups by channel"].status == "pass"
    assert any(n.startswith("no previous report") for n in report.notes)
    again = Engine(build(shop_with_keys()), dialect=backend.name).contracts(_db(backend, con), AS_OF, json.loads(report.json()), only=ONLY,
                                                                           measures=MEASURES, today=TODAY)
    assert again.ok and {c.status for c in again.results} == {"pass"}, str(again)
    assert {c.name: c.numbers["days compared"] for c in again.results if c.kind == "reported"} == {"reported days of orders unchanged": 127,
                                                                                                   "reported days of spend unchanged": 130}


@pytest.fixture(scope="module")
def report(broken, clean_report):
    _, engine, db = broken
    return engine.contracts(db, AS_OF, json.loads(clean_report.json()), only=ONLY, measures=MEASURES, today=TODAY)


def _one(report, name):
    found = [c for c in report.results if c.name == name]
    assert len(found) == 1, [c.name for c in report.results]
    return found[0]


def test_the_broken_shop_fails_on_exactly_the_contracts_it_breaks(report):
    bad = {c.name: c.status for c in report.results if c.status != "pass"}
    assert bad == {"key of orders is unique": "fail", "key of campaigns is unique": "fail", "rows of spend find campaigns": "warn",
                   "rows of spend find acq_campaigns": "warn", "no rows of orders in the future": "warn",
                   "reported days of orders unchanged": "fail", "total = groups by channel": "fail"}, str(report)
    assert not report.ok and report.status == "fail"


def test_a_row_loaded_twice_names_its_key_and_the_cells_it_counts_again(report, broken):
    c, _, _ = broken
    k = _one(report, "key of orders is unique")
    assert k.numbers == {"rows": c.execute("SELECT count(*) FROM orders WHERE order_date <= DATE '2026-06-30'").fetchone()[0],
                         "keys repeated": 1, "extra rows": 1}
    assert [dict(r) for r in k.rows] == [{"order_id": 159, "copies": 2, "first day": dt.date(2026, 1, 2)}]
    day_sum, day_count = c.execute("SELECT sum(amount), count(*) FROM orders WHERE order_date = DATE '2026-01-02'").fetchone()
    cells = {x.measure: x for x in k.cells}
    assert set(cells) == {"revenue", "orders"}, k.cells          # no tip, no refund, no rate of EUR on 2 January: no other part
    assert cells["revenue"].keys == {"day": dt.date(2026, 1, 2)}
    assert math.isclose(cells["revenue"].value, day_sum) and math.isclose(cells["revenue"].part, 48.8)
    assert math.isclose(cells["revenue"].expected, day_sum - 48.8)
    assert (cells["orders"].value, cells["orders"].part, cells["orders"].expected) == (day_count, 1, day_count - 1)
    assert "1 key of orders repeats (1 row too many)" in k.diagnosis[0]


def test_a_repeated_key_of_a_dimension_s_table_names_the_fan_out_and_explains_the_invariant(report, broken):
    c, _, _ = broken
    k = _one(report, "key of campaigns is unique")
    assert k.numbers == {"rows": 7, "keys repeated": 1, "extra rows": 1} and [dict(r) for r in k.rows] == [{"campaign_id": 2, "copies": 2}]
    through = c.execute("SELECT sum(amount), count(*) FROM orders WHERE campaign_id = 2 AND order_date <= DATE '2026-06-30'").fetchone()
    paid = c.execute("SELECT sum(o.amount) FROM orders o JOIN campaigns k ON k.campaign_id = o.campaign_id "
                     "WHERE k.channel = 'paid' AND o.order_date <= DATE '2026-06-30'").fetchone()[0]       # a row of campaign 2 twice
    cell = next(x for x in k.cells if x.measure == "revenue" and x.keys == {"channel": "paid"})
    assert math.isclose(cell.value, paid) and math.isclose(cell.part, 2 * through[0]), cell     # counted once per copy
    assert f"revenue by channel: the rows of orders through a repeated key of campaigns count {through[0]:.10g} more than once" in k.diagnosis
    assert f"orders by channel: the rows of orders through a repeated key of campaigns count {through[1]} more than once" in k.diagnosis
    inv = _one(report, "total = groups by channel")
    said = next(d for d in inv.diagnosis if d.startswith("revenue by channel:"))
    assert said.endswith("(contract 'key of campaigns is unique') count " + f"{through[0]:.10g} more than once: the whole difference"), said
    assert any(x.measure == "revenue" and x.keys == {"channel": "paid"} and math.isclose(x.part, 2 * through[0]) for x in inv.cells)
    assert any(d.startswith("spend by channel:") and d.endswith("the whole difference") for d in inv.diagnosis), inv.diagnosis


def test_an_engine_that_knows_the_key_repeats_counts_nothing_twice(con):
    """With a data profile campaigns is read one row per key (docs/design/safe-join.md): the key's contract is still broken, the groups add up."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute(BREAK)
    r = Engine(build(shop_with_keys()), con=c).contracts(c, AS_OF, only=["key of campaigns", "total = groups by channel"], measures=MEASURES, today=TODAY)
    k = _one(r, "key of campaigns is unique")
    assert k.status == "fail" and k.numbers["keys repeated"] == 1 and _one(r, "total = groups by channel").status == "pass"
    assert len(k.diagnosis) == 1 and "is counted once, with the values every row of the key has; a value on which they differ is empty" in k.diagnosis[0]
    assert k.cells == ()             # no cell of an answer is changed by a row written twice
    c.close()


def test_a_reference_without_its_row_warns_with_the_value_and_the_empty_group(report, broken):
    c, _, _ = broken
    w = _one(report, "rows of spend find campaigns")
    assert w.numbers == {"rows": 390, "without a row": 1, "share": round(1 / 390, 6)}
    assert [dict(r) for r in w.rows] == [{"campaign_id": 99, "rows": 1}]
    day = c.execute("SELECT sum(cost) FROM ad_spend WHERE day = DATE '2026-01-01'").fetchone()[0]
    assert [(x.measure, x.keys, x.value, x.part) for x in w.cells] == [("spend", {"day": dt.date(2026, 1, 1)}, day, 58)]
    assert w.diagnosis == ("1 row of spend (0.26 %) has a campaign_id with no row in campaigns: they form the empty group of channel",)
    assert _one(report, "rows of spend find agencies").status == "pass"           # not found on the way: not an agency's orphan


def test_a_row_dated_next_year_warns(report):
    w = _one(report, "no rows of orders in the future")
    assert w.numbers == {"today": TODAY, "rows after it": 1, "last day": dt.date(2027, 1, 15)}
    assert [dict(r) for r in w.rows] == [{"day": dt.date(2027, 1, 15), "rows": 1}]


def test_a_reported_day_that_changed_names_the_late_rows_and_the_copies(report, broken, clean_report):
    c, _, _ = broken
    r = _one(report, "reported days of orders unchanged")
    assert r.numbers["days changed"] == 2 and r.numbers["days compared"] == 127
    cells = {(x.measure, x.keys["day"]): x for x in r.cells}
    assert set(cells) == {("revenue", dt.date(2026, 1, 2)), ("orders", dt.date(2026, 1, 2)), ("revenue", LATE_DAY), ("orders", LATE_DAY)}
    then = c.execute(f"SELECT sum(amount) - 77.7, count(*) - 1 FROM orders WHERE order_date = DATE '{LATE_DAY}'").fetchone()
    late = cells[("revenue", LATE_DAY)]
    assert math.isclose(late.expected, then[0]) and math.isclose(late.part, 77.7) and late.rows == 1
    assert cells[("orders", LATE_DAY)].expected == then[1] and cells[("orders", LATE_DAY)].part == 1
    assert r.diagnosis == (("2026-01-02: 1 row more than at the last run (as of 2026-06-30): late data; the contract 'key of orders is unique' "
                           "finds copies of a key that day (a load run twice?)"),
                           f"{LATE_DAY}: 1 row more than at the last run (as of 2026-06-30): late data")
    behind = cells[("revenue", dt.date(2026, 1, 2))].behind               # the first rows behind the cell, as engine.rows gives them
    assert behind and all(str(b["order_date"])[:10] == "2026-01-02" for b in behind), behind
    assert _one(report, "reported days of spend unchanged").status == "pass"    # its campaign changed, not its cost


def test_the_report_is_json_and_holds_the_numbers_for_the_next_run(report):
    doc = json.loads(report.json())
    assert doc["format"] == 1 and doc["status"] == "fail" and doc["as_of"] == "2026-06-30" and doc["today"] == "2026-07-01"
    key = next(x for x in doc["contracts"] if x["name"] == "key of orders is unique")
    assert key["status"] == "fail" and key["rows"] == [{"order_id": 159, "copies": 2, "first day": "2026-01-02"}]
    assert {x["measure"] for x in key["cells"]} == {"revenue", "orders"} and all(x["keys"] == {"day": "2026-01-02"} for x in key["cells"])
    days = doc["reported"]["orders"]["days"]
    assert days["2026-01-02"]["orders"] == days["2026-01-02"]["rows"] and "2027-01-15" not in days       # up to as_of only
    assert set(doc["reported"]) == {"orders", "spend"} and set(doc["reported"]["orders"]["fingerprints"]) == {"revenue", "orders"}


def test_a_float_sum_in_another_order_is_no_change_and_a_real_change_is(con):
    """The reported days compare values within a relative 1e-9 (the same doubles added in another order), never by
    their last bit; a change of a millionth is a change."""
    engine = Engine(build(shop_with_keys()), con=con)
    first = json.loads(engine.contracts(request=AS_OF, only="reported days of orders", measures=["revenue"], today=TODAY).json())
    day = first["reported"]["orders"]["days"]["2026-01-02"]
    day["revenue"] *= 1 + 1e-13
    assert engine.contracts(request=AS_OF, previous=first, only="reported days of orders", measures=["revenue"], today=TODAY).ok
    day["revenue"] *= 1 + 1e-6
    again = engine.contracts(request=AS_OF, previous=first, only="reported days of orders", measures=["revenue"], today=TODAY)
    assert not again.ok and [x.keys for x in again.results[0].cells] == [{"day": dt.date(2026, 1, 2)}]
    assert again.results[0].diagnosis == (("2026-01-02: as many rows as at the last run (as of 2026-06-30), other values: rows changed, or a table "
                                          "their value reads"),)


def test_a_measure_defined_otherwise_since_the_last_run_is_not_compared(con):
    engine = Engine(build(shop_with_keys()), con=con)
    first = json.loads(engine.contracts(request=AS_OF, only="reported days of orders", measures=["revenue"], today=TODAY).json())
    raw = shop_with_keys()
    raw["measures"]["revenue"]["expr"] = "amount * 2"
    again = Engine(build(raw), con=con).contracts(request=AS_OF, previous=first, only="reported days of orders", measures=["revenue"], today=TODAY)
    assert again.ok and again.results[0].notes == ("not compared, defined otherwise than at the last run: revenue",), str(again)


def test_the_period_bounds_the_rows_read_and_says_so(con):
    engine = Engine(build(shop_with_keys()), con=con)
    report = engine.contracts(request={"period": ["2026-03-01", "2026-03-31"], **AS_OF}, only=["key of orders", "reported days of orders"],
                              measures=["orders"], today=TODAY)
    march = con.execute("SELECT count(*) FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'").fetchone()[0]
    assert _one(report, "key of orders is unique").numbers["rows"] == march
    assert _one(report, "reported days of orders unchanged").numbers == {"days": 31, "rows": march}
    assert report.notes[0] == "the rows dated 2026-03-01 to 2026-03-31 only (period); a table something joins to is read whole"


def test_a_spent_time_budget_skips_the_contracts_not_started(con):
    report = Engine(build(shop_with_keys()), con=con).contracts(request=AS_OF, only="key of", budget=1e-9, today=TODAY)
    assert report.results and {c.status for c in report.results} == {"skipped"} and report.ok and report.status == "skipped"
    assert report.notes[-1] == "the time budget of 1e-09 s was spent: the contracts after it were skipped"


def test_an_invariant_no_contract_explains_is_said_to_be_the_engine_s(con, monkeypatch):
    monkeypatch.setattr(_Builder, "last_start_t", lambda self, end, n, unit: self.d.shift_t(self.d.shift_t(end, -n - 1, unit), 1, "day"))     # a month too long
    report = Engine(build(shop_with_keys()), con=con).contracts(request=AS_OF, only="month = last(1, month)", today=TODAY)
    c = _one(report, "month = last(1, month) by month")
    assert c.status == "fail" and c.diagnosis[0].startswith("no contract of the data explains it: the engine's two answers disagree")


def test_a_request_with_more_than_the_days_is_refused(con):
    engine = Engine(build(shop_with_keys()), con=con)
    with pytest.raises(QueryError, match="the request takes period and as_of only"):
        engine.contracts(request={"filters": {"country": ["DE"]}})
    with pytest.raises(QueryError, match="unknown measure 'nope'"):
        engine.contracts(measures=["nope"])


def test_the_command_line_keeps_the_report_for_the_next_night(tmp_path, capsys):
    model = tmp_path / "model.yaml"
    model.write_text(yaml.safe_dump(shop_with_keys(), sort_keys=False), encoding="utf-8")
    db, out = tmp_path / "shop.duckdb", tmp_path / "contracts.json"
    with duckdb.connect(str(db)) as c:
        c.execute(DATA)
    args = ["contracts", str(model), str(db), "--request", '{"as_of": "2026-06-30"}', "--measures", "revenue,orders",
            "--only", "key of orders,reported days of orders", "--previous", str(out), "--out", str(out)]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "pass    key of orders is unique" in text and f"note: no previous report at {out} (a first run)" in text, text
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "pass"
    with duckdb.connect(str(db)) as c:
        c.execute(f"INSERT INTO orders VALUES (900001, 247, 6, DATE '{LATE_DAY}', 77.7, 'completed', NULL, 'USD', NULL)")
    assert main(args) == 1
    assert f"diagnosis: {LATE_DAY}: 1 row more than at the last run (as of 2026-06-30): late data" in capsys.readouterr().out
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["status"] == "fail" and doc["counts"] == {"pass": 1, "fail": 1}
    assert main([*args[:-2], "--out", "-"]) == 0            # compared with the report just written: unchanged since
    assert json.loads(capsys.readouterr().out)["status"] == "pass"
