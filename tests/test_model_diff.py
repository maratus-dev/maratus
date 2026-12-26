"""A model before and after a change (docs/design/difference.md, "Stage 2"): which requests change, by how much, and why.
The numbers against SQL written by hand over the raw tables; the difference's parts against Shapley's definition, going
through every order of the model's differences."""
from __future__ import annotations

import copy
import itertools
import math

import duckdb
import pytest
import yaml
from conftest import MODEL, known, shop_engine
from test_as_of_data import RAW as DATED
from test_as_of_data import ROWS

from maratus import model_diff
from maratus.dialect import dialect as get_dialect
from maratus.difference import difference_rows
from maratus.model_diff import _changes, _Days, _Models, _raw, _stacked, _steps

AS_OF = "2026-04-01"
RAW = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
REFUNDS = "measures.revenue.where added: status <> 'refunded'"
PAID = 'modifiers.paid.filters: {"channel": "paid"} -> {"channel": ["paid", "organic"]}'
BY_COUNTRY = {"measures": ["revenue@paid", "orders"], "by": ["country"], "as_of": AS_OF, "min_group": False, "totals": True}


def changed(**edits) -> dict:
    """The shop model with revenue counting completed orders only, the paid modifier taking organic orders too, and the
    edits given (a path "measures.x" -> its new value, None to remove it)."""
    after = copy.deepcopy(RAW)
    after["measures"]["revenue"]["where"] = "status <> 'refunded'"
    after["modifiers"]["paid"] = {"filters": {"channel": ["paid", "organic"]}}
    for path, value in edits.items():
        section, name = path.split(".")
        if value is None:
            after[section].pop(name)
        else:
            after[section][name] = value
    return after


def by_orders(values: dict[frozenset[int], float], k: int) -> list[float]:
    parts = [0.0] * k
    orders = list(itertools.permutations(range(k)))
    for order in orders:
        done: frozenset[int] = frozenset()
        for i in order:
            parts[i] += (values[done | {i}] - values[done]) / len(orders)
            done |= {i}
    return parts


def _by_hand(con) -> dict[int, dict[tuple[str | None, bool], float]]:
    """revenue@paid by country with the total, on each of the four models in between: bit 0 the refunds left out,
    bit 1 organic orders taken by @paid."""
    return {on: {(c, bool(t)): v for c, t, v in known(con, AS_OF).execute(f"""SELECT cu.country, grouping(cu.country), sum(o.amount) FILTER (WHERE
        {"o.status <> 'refunded'" if on & 1 else 'true'} AND ca.channel IN ({"'paid', 'organic'" if on & 2 else "'paid'"})) FROM orders o
        LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id
        GROUP BY GROUPING SETS ((cu.country), ())""").fetchall()} for on in range(4)}


def test_the_requests_a_change_moves_and_why(con):
    """Two differences of the model that interact (revenue leaves out refunded orders; @paid takes organic orders too):
    revenue@paid by country splits into a part for each, Shapley's over the four models in between, each step written by
    hand; orders, which neither touches, is not compared; a request that reads neither is unchanged and not run."""
    found = model_diff(MODEL, changed(), con, {"by_country": BY_COUNTRY})
    assert [c.label for c in found.changes] == [REFUNDS, PAID]
    status = {r.name: r for r in found.requests}
    assert status["funnel_by_channel"].status == "unchanged" and status["monthly"].status == "changed"
    r = status["by_country"]
    assert r.status == "changed" and r.changes == (REFUNDS, PAID) and r.only == (0, 0)
    assert set(r.differences) == {"revenue@paid"}
    cells = _by_hand(con)
    rows = r.differences["revenue@paid"].rows
    assert r.cells == sum(not math.isclose(float(cells[0][c] or 0), float(cells[3][c] or 0)) for c in cells[0]) > 1
    assert len(cells[0]) == 5 and (None, False) in cells[0], "customers without a country are a row of their own, apart from the total"
    for country, total in cells[0]:
        got = [x for x in rows if x[0] == country and x[-1] == total]
        values = {frozenset(j for j in range(2) if on >> j & 1): float(cells[on][country, total] or 0) for on in range(4)}
        assert [x[1] for x in got] == [0, 1, 2, 3]
        assert [x[2] for x in got] == ["start: revenue@paid (before)", f"model: {REFUNDS}", f"model: {PAID}", "end: revenue@paid (after)"]
        assert [x[3] for x in got] == pytest.approx([values[frozenset()], *by_orders(values, 2), values[frozenset({0, 1})]], rel=1e-9)
        one_order = values[frozenset({0})] - values[frozenset()]
        assert abs(one_order - got[1][3]) > 1, "the differences interact: one order would give the refunds another part"
    assert r.largest is not None and r.largest[0] == "revenue@paid"
    assert found.changed


def test_saved_requests_added_removed_and_changed(con):
    """A saved request added and one removed are said so; one whose body changed has its body as one more difference."""
    raw = copy.deepcopy(RAW)
    after = changed()
    after["saved"] = {"new_one": {"request": {"measures": ["revenue"]}},
                      "cohort_arpu": {"request": {**raw["saved"]["cohort_arpu"]["request"], "filters": {"country": "DE"}, "as_of": AS_OF}}}
    raw["saved"]["cohort_arpu"]["request"]["as_of"] = AS_OF
    found = {r.name: r for r in model_diff(raw, after, con).requests}
    assert found["new_one"].status == "added" and found["monthly"].status == "removed"
    r = found["cohort_arpu"]
    assert r.status == "changed" and r.changes[-1].startswith("saved.cohort_arpu: ")
    parts = [x[2] for x in r.differences["arpu@D30"].rows if x[0] is not None][:4]
    assert parts[1] == f"model: {REFUNDS}" and parts[2].startswith("model: saved.cohort_arpu: ")


def test_a_change_that_reads_a_new_measure_is_joined_with_it(con):
    """aov now reads a new measure: a model with aov's change and without the new measure does not load, so the two are
    one part, with a note; the refunds stay a part of their own. Orders are completed or refunded, so the new measure is
    revenue without refunds: either part alone gives the whole change, and each gets half of it."""
    after = changed(**{"measures.net_revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "where": "status = 'completed'"},
                       "measures.aov": {"expr": "net_revenue / nullif(orders, 0)"}})
    found = model_diff(MODEL, after, con, {"aov": {"measures": ["aov"], "as_of": AS_OF}})
    difference = next(x for x in found.requests if x.name == "aov").differences["aov"]
    assert not isinstance(difference, str)
    assert [x[:2] for x in difference.rows] == [(0, "start: aov (before)"), (1, f"model: {REFUNDS}"),
                                            (2, "model: measures: measures.aov.expr, measures.net_revenue changed together"), (3, "end: aov (after)")]
    assert any(n.code == "DIFFERENCE_JOINED" for n in difference.notes)
    whole, net = (float(x) for x in known(con, AS_OF).execute("SELECT sum(amount) / count(*), sum(amount) FILTER (WHERE status = 'completed') / count(*) FROM orders").fetchone())
    assert known(con, AS_OF).execute("SELECT count(*) FILTER (WHERE status NOT IN ('completed', 'refunded')) FROM orders").fetchone()[0] == 0
    values = {frozenset(): whole, frozenset({0}): net, frozenset({1}): net, frozenset({0, 1}): net}
    assert [x[2] for x in difference.rows] == pytest.approx([whole, *by_orders(values, 2), net], rel=1e-9)


def test_a_request_the_difference_refuses_still_shows_its_numbers(con):
    found = model_diff(MODEL, changed(), con, {"top": {"measures": ["revenue"], "by": ["country"], "sort": ["revenue", "desc"], "limit": 2, "as_of": AS_OF}})
    r = next(x for x in found.requests if x.name == "top")
    assert r.status == "changed" and r.cells >= 1
    assert r.differences["revenue"] == "the request has sort, limit: they choose or order the rows by values that change from step to step"
    assert "no difference: the request has sort" in found.text()


def test_a_request_as_of_its_data_reads_the_day_of_each_model():
    """`as_of: data`, the last 7 days; the orders are complete to 9 March by the watermark, their latest row is of the 10th (the table of
    test_as_of_data.py). Before: 3 to 9 March, 20 + 30 + 40 = 90. After, web orders only and the 10th complete: 4 to 10 March, 30 + 50 = 80. Between
    them, web only: 30; the day only: 30 + 40 + 50 = 120. Shapley: the day ((120 - 90) + (80 - 30)) / 2 = 40, web ((30 - 90) + (80 - 120)) / 2 = -50.
    Beside costs, whose data ends on 8 March, the day is theirs for both: 2 to 8 March, 150 and 130 (100 + 30), not revenue's own 90 and 30."""
    data = duckdb.connect()
    data.execute(ROWS)
    before = {**DATED, "saved": {"week": {"request": {"measures": ["revenue"], "as_of": "data", "period": "last 7 days"}},
                                 "both": {"request": {"measures": ["revenue", "cost"], "as_of": "data", "period": "last 7 days"}}}}
    after = copy.deepcopy(before)
    after["measures"]["revenue"]["where"] = "channel = 'web'"
    found = {r.name: r for r in model_diff(before, after, data).requests}
    assert [found[n].largest for n in ("week", "both")] == [("revenue", (), 90, 30), ("revenue", (), 150, 130)]
    assert [x[-1] for x in found["both"].differences["revenue"].rows] == [150, -20, 130]
    after["facts"]["orders"]["watermark"] = True
    week = next(r for r in model_diff(before, after, data).requests if r.name == "week")
    assert [x[-1] for x in week.differences["revenue"].rows] == [90, 40, -50, 80]
    only = copy.deepcopy(before)
    only["facts"]["orders"]["loaded_at"] = None
    assert {r.status for r in model_diff(before, only, data).requests} == {"unchanged"}
    assert {r.status for r in model_diff(before, after).requests} == {"sql changed"}, "without the data: the statements, and the one that reads the day"


def test_without_the_data_the_statements_are_compared(engine):
    found = model_diff(MODEL, changed(), requests={"by_country": BY_COUNTRY})
    status = {r.name: r.status for r in found.requests}
    assert status == {"cohort_arpu": "sql changed", "monthly": "sql changed", "funnel_by_channel": "unchanged", "by_country": "sql changed"}
    assert found.changed and not model_diff(MODEL, MODEL).changed
    assert found.to_dict()["requests"][0]["changes"] == [REFUNDS]


def test_the_difference_between_models_on_every_database(con, backend):
    """The statement of the difference on each database: its parts are the ones written by hand."""
    engine = shop_engine(backend.name)
    raw = (_raw(MODEL), _raw(changed()))
    changes = tuple(_changes(*raw))
    steps = _steps("revenue@paid", (BY_COUNTRY, BY_COUNTRY), changes, (), _Models(raw, changes), engine.tables, engine.dialect, _Days(engine.tables, engine.dialect, engine))
    b = _stacked("revenue@paid", changes, steps, engine.dialect, None)
    _, rows, _ = difference_rows(b, backend.query(b.sql))
    cells = _by_hand(con)
    for country, total in cells[0]:
        values = {frozenset(j for j in range(2) if on >> j & 1): float(cells[on][country, total] or 0) for on in range(4)}
        got = [x[3] for x in rows if x[0] == country and x[-1] == total]
        assert got == pytest.approx([values[frozenset()], *by_orders(values, 2), values[frozenset({0, 1})]], rel=1e-9)


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_every_dialect_compiles_the_difference_between_models(dialect):
    raw = (_raw(MODEL), _raw(changed()))
    changes = tuple(_changes(*raw))
    d = get_dialect(dialect)
    steps = _steps("revenue@paid", (BY_COUNTRY, BY_COUNTRY), changes, (), _Models(raw, changes), None, d, _Days(None, d, None))
    assert _stacked("revenue@paid", changes, steps, d, None).sql


def test_the_command_line_exits_1_on_a_change(con, tmp_path, capsys):
    from maratus.__main__ import main
    path = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{path.as_posix()}' AS f")
    for t in ("orders", "customers", "campaigns", "events", "products", "product_categories", "categories"):
        con.execute(f"CREATE TABLE f.{t} AS SELECT * FROM {t}")
    con.execute("DETACH f")
    after = tmp_path / "after.yaml"
    after.write_text(yaml.safe_dump(changed(), sort_keys=False), encoding="utf-8")
    requests = tmp_path / "requests.json"
    requests.write_text('{"by_country": {"measures": ["revenue@paid"], "by": ["country"], "as_of": "2026-04-01", "min_group": false}}', encoding="utf-8")
    assert main(["model-diff", str(MODEL), str(after), "--data", str(path), "--requests", str(requests)]) == 1
    out = capsys.readouterr().out
    assert "| by_country | changed |" in out and "## by_country: why revenue@paid changed" in out
    assert main(["model-diff", str(MODEL), str(MODEL)]) == 0
