"""`intervals` of a minimum or a maximum (docs/design/noise.md, step 23): none by either method, in any shape, the reason in
the note NOISE. The outermost value found lies inside the range of what another draw could give, and no replicate has a value
beyond it."""
from __future__ import annotations

import pytest
from test_trims_per import raw_model

from maratus import Engine, QueryError, build
from maratus.request import HIGH, LOW

PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
WHY = "the {} of the values is the outermost one found, and no replicate has one beyond it"
MEASURES = {
    "largest": {"fact": "orders", "agg": "max", "expr": "amount"}, "smallest": {"fact": "orders", "agg": "min", "expr": "amount"},
    "best_customer": {"agg": "max", "of": "revenue", "per": "entity"}, "best_day": {"agg": "max", "of": "revenue", "per": ["entity", "day"]},
    "usual_largest": {"agg": "avg", "of": "largest", "per": "country"}}
SHAPES = {
    "max": ["largest", "largest@paid", "largest@total", "largest@no_whales", "largest@no_big_orders", "largest@orders_capped_each", "largest@last(7, day)",
            "largest@last(7, day)@no_whales", "largest@to_date(quarter)", "largest@shift(-1, month)", "largest@delta(-1, month)",
            "largest@no_whales@relative_change(-1, month)", "largest@anchor(signup)@D30", "best_customer", "best_customer@no_whales", "best_customer@last(7, day)",
            "best_day", "usual_largest", "beside", "bounded", "so_far", "before", "place"],
    "min": ["smallest", "smallest@no_whales", "smallest@no_big_orders", "smallest@shift(-1, month)", "smallest@anchor(signup)@D30"]}
FORMULAS = {"beside": "largest / aov", "bounded": "greatest(largest, revenue)", "so_far": "running(largest)", "before": "largest - previous(largest)",
            "place": "rank(largest, month)"}


def _engine(con) -> Engine:
    return Engine(build(raw_model(measures=MEASURES)), con=con)


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 20}])
@pytest.mark.parametrize("agg, measure", [(agg, m) for agg, ms in SHAPES.items() for m in ms])
def test_an_extreme_has_no_interval_in_any_shape(con, agg, measure, intervals):
    """The value as without `intervals`, both ends empty, the reason said, and the bootstrap not offered; revenue beside it
    keeps its own interval."""
    engine = _engine(con)
    request = {"measures": [measure, "revenue"], "by": ["month"], **PERIOD, "formulas": {measure: FORMULAS[measure]} if measure in FORMULAS else {}, "min_group": False}
    plain, r = engine.run(request), engine.run({**request, "intervals": intervals})
    assert r.columns == ("month", measure, "revenue", f"{measure}{LOW}", f"{measure}{HIGH}", f"revenue{LOW}", f"revenue{HIGH}")
    assert [row[0] for row in r.rows] == [row[0] for row in plain.rows] and any(row[1] is not None for row in r.rows)
    assert [row[1] for row in r.rows] == [None if row[1] is None else pytest.approx(row[1], rel=1e-9) for row in plain.rows]        # up to the order of a sum
    assert all(row[3:5] == (None, None) and row[5] < row[2] < row[6] for row in r.rows)
    said = next(n for n in r.notes if n.code == "NOISE").split(f"{measure}: no interval (")[1]
    assert WHY.format(agg) in said and "the bootstrap gives one" not in said


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 20}])
def test_a_fit_over_an_extreme_has_no_interval(con, intervals):
    """A forecast of a week's largest order: the fit has no replicates to be made again on."""
    r = _engine(con).run({"measures": ["f"], "by": ["week"], **PERIOD, "formulas": {"f": "forecast(largest, 2, linear)"},
                           "intervals": intervals})
    assert any(row[1] is not None for row in r.rows) and {row[2:4] for row in r.rows} == {(None, None)}
    assert "f: no interval (" in next(n for n in r.notes if n.code == "NOISE")


def test_what_reads_the_ends_passes_over_an_empty_one(con):
    """A comparison without an interval is not called within the noise (nor beyond it): WITHIN_NOISE counts the rows with
    ends only; `having` reads values, not ends; the difference of a maximum has its values and says why no interval."""
    engine = _engine(con)
    boot = {"bootstrap": 20}
    r = engine.run({"measures": ["largest@delta(-1, month)", "revenue@delta(-1, month)"], "by": ["month", "country"], **PERIOD, "intervals": boot})
    within = [n for n in r.notes if n.code == "WITHIN_NOISE"]
    assert within and all(n.startswith("revenue@delta(-1, month)") for n in within)
    with pytest.raises(QueryError, match="unknown measure"):
        engine.compile({"measures": ["largest"], "by": ["month"], **PERIOD, "intervals": boot, "having": {f"largest{LOW}": {">": 1}}})
    start = {"measures": ["largest"], **PERIOD, "intervals": boot}
    b = engine.difference(start, {**start, "filters": {"channel": ["organic"]}})
    assert all(row[-2:] == (None, None) for row in b.rows)
    assert WHY.format("max") in next(n for n in b.notes if n.code == "DIFFERENCE_NOISE")


def test_no_rows_are_weighted_for_an_extreme(con):
    """The statement holds the rows per replicate of the median beside it only."""
    sql = [_engine(con).compile({"measures": m, "by": ["month"], **PERIOD, "intervals": {"bootstrap": 20}}).sql for m in (["median_order"], ["median_order", "largest"])]
    assert ["bw0 AS" in x for x in sql] == [True, True] and not any("bw1 AS" in x for x in sql)


def test_an_experiment_and_the_drivers_of_an_extreme(con):
    """A lift of a maximum has no interval by the bootstrap and no verdict in WITHIN_NOISE, beside a ratio that has both; a search for
    the drivers refuses a maximum before it reads any interval."""
    r = _engine(con).run({"measures": ["largest", "aov"], "experiment": "new_checkout", "as_of": "2026-04-30", "intervals": {"bootstrap": 20}})
    row = dict(zip(r.columns, r.rows[1]))
    assert row["largest__lift"] is not None and row["aov__lift_low"] is not None
    assert [row[f"largest{c}"] for c in ("__low", "__high", "__lift_low", "__lift_high")] == [None] * 4
    assert not any("largest" in n for n in r.notes if n.code == "WITHIN_NOISE")
    assert "largest: no interval (the max of the values" in next(n for n in r.notes if n.code == "NOISE")
    with pytest.raises(QueryError, match="largest is a max, not a ratio of sums"):
        _engine(con).drivers({"measures": ["largest"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30"}, dimensions=["country"])
