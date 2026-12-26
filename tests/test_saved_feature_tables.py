"""A saved feature request (`saved:` with `dates`) read as the feature table `materialize` writes, not as one answer of
its request: in `check`'s rollup notes (each date reads the rollups up to it) and in `model_diff` (its rows the entity
and the date, each split into the parts of the model's differences). Against SQL written by hand on the raw tables."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from conftest import DATA
from test_model_diff import PAID, RAW, REFUNDS, by_orders, changed
from test_rollups import EVERY
from test_rollups import RAW as ROLLED_RAW

from maratus import Engine, build, model_diff

DATES = ["2026-02-15", "2026-03-31"]
FEATURES = {"request": {"measures": ["revenue@paid", "orders"]}, "dates": DATES}


@pytest.fixture(scope="module")
def shop():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


def test_check_reads_the_rollups_of_each_date_of_a_feature_table(shop):
    """By channel as of 15 February and 31 March: the monthly rollup is read for 31 March only (within February its row
    holds the days after the 15th); a plain request would have been read as of the model's day, the monthly rollup alone."""
    raw = copy.deepcopy(ROLLED_RAW)
    raw["saved"] = {"feat": {"request": {"measures": ["revenue"], "by": ["channel"]}, "dates": DATES}}
    raw["controls"] = {}
    notes = [n for n in Engine(build(raw), con=shop, rollups=EVERY).check().notes if n.startswith("saved ")]
    assert notes == [("saved feat (a feature table of 2 dates): revenue is read from orders_by_day and orders_by_month; not from orders_by_month "
                      "on some dates (its grain is month, and built as of 2026-06-30 it holds the days after as_of, 2026-02-15, of the month "
                      "the request reads up to it), orders_by_plan (it has no channel), orders_cohorts (it has no channel), orders_by_day on some "
                      "dates (orders_by_month answers it too, and is smaller)")]


def _by_hand(con) -> dict[int, dict[tuple[dt.date, int | None], float]]:
    """revenue@paid per customer as of each date, on each of the four models in between: bit 0 the refunds left out,
    bit 1 organic orders taken by @paid."""
    values = ", ".join(f"(DATE '{d}')" for d in DATES)
    return {on: {(d, c): v for d, c, v in con.execute(f"""SELECT d.as_of, o.customer_id, coalesce(sum(o.amount) FILTER (WHERE
        {"o.status <> 'refunded'" if on & 1 else 'true'} AND ca.channel IN ({"'paid', 'organic'" if on & 2 else "'paid'"})), 0)
        FROM (VALUES {values}) d(as_of) JOIN orders o ON o.order_date <= d.as_of LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id
        GROUP BY 1, 2""").fetchall()} for on in range(4)}


def test_a_saved_feature_table_changes_per_entity_and_date(shop):
    """The two interacting differences of test_model_diff on a saved feature table: its rows are (as_of, customer), as
    `materialize` writes them; each row's revenue@paid split into Shapley's parts over the four models in between, the
    steps written by hand."""
    before, after = copy.deepcopy(RAW), changed()
    before["saved"] = after["saved"] = {"features": FEATURES}
    r = model_diff(before, after, shop).requests[0]
    assert r.name == "features" and r.status == "changed" and r.changes == (REFUNDS, PAID) and r.only == (0, 0)
    cells = _by_hand(shop)
    assert r.cells == sum(cells[0][k] != pytest.approx(cells[3][k], rel=1e-9) for k in cells[0])
    assert r.largest is not None and r.largest[0] == "revenue@paid" and isinstance(r.largest[1][0], dt.date)
    difference = r.differences["revenue@paid"]
    assert difference.columns[:2] == ("as_of", "customer_id")
    labels = [x[3] for x in difference.rows if (x[0], x[1]) == next(iter(cells[0]))]
    assert labels in ([], ["start: revenue@paid (before)", f"model: {REFUNDS}", f"model: {PAID}", "end: revenue@paid (after)"])
    seen = 0
    for key in cells[0]:
        got = [x[4] for x in difference.rows if (x[0], x[1]) == key]
        if not got:
            continue
        seen += 1
        values = {frozenset(j for j in range(2) if on >> j & 1): float(cells[on][key]) for on in range(4)}
        assert got == pytest.approx([values[frozenset()], *by_orders(values, 2), values[frozenset({0, 1})]], rel=1e-9, abs=1e-9)
    assert seen > 10 and len({x[0] for x in difference.rows}) == 2
    assert "orders" not in r.differences, "orders is the same on both models"


def test_a_feature_table_is_compared_as_its_statement_without_the_data():
    before, after = copy.deepcopy(RAW), changed()
    before["saved"] = after["saved"] = {"features": FEATURES}
    assert model_diff(before, after).requests[0].status == "sql changed"
    after["saved"] = {"features": {**FEATURES, "dates": ["2026-03-31"]}}
    r = model_diff(before, before | {"saved": after["saved"]}).requests[0]
    assert r.status == "sql changed" and len(r.changes) == 1 and r.changes[0].startswith('saved.features: {"request": {"measures": ["revenue@paid"')


def test_a_feature_table_whose_dates_changed_has_no_difference(shop):
    before = copy.deepcopy(RAW)
    before["saved"] = {"features": FEATURES}
    after = changed()
    after["saved"] = {"features": {**FEATURES, "dates": ["2026-03-31"]}}
    r = model_diff(before, after, shop).requests[0]
    assert r.status == "changed" and r.only[0] > 0
    assert r.differences["revenue@paid"] == "the saved feature table's dates changed: a difference splits the difference of each row of one breakdown"
