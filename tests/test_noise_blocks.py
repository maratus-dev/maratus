"""The bootstrap of a quantile from one sort of the rows cut into blocks (docs/design/noise.md, step 30): an example counted on paper, each
replicate's rows written out and sorted in Python, and the form with a sort per replicate (the other databases'), equal to the last bit."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from conftest import DATA
from conftest import MODEL as MODEL_FILE
from hypothesis import event, given, settings
from hypothesis import strategies as st
from test_noise import POISSON, P, _quantile, order_statistics, weights

from maratus import Engine, build
from maratus import sqltree as t
from maratus.builder.blocks import found_t, numbered_t, picked_t, sums_t
from maratus.dialect import DuckDB

R = 20
MODEL = {
    "name": "blocks", "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"buys": {"table": "buys", "date": "day", "entity": "id"}}, "dimensions": {"shop": {"table": "buys"}},
    "measures": {"mid": {"fact": "buys", "agg": "median", "expr": "price"}, "low": {"fact": "buys", "agg": "quantile(0.25)", "expr": "price"},
                 "high": {"fact": "buys", "agg": "quantile(0.7)", "expr": "price"}},
}
Row = tuple[int | None, str | None, float]        # the person (None: a guest), the shop, the price


def _drawn(first: int, second: int) -> tuple[int, int]:
    """The two numbers a, b of a unit drawn `first` times in the first replicate, u = (a + b) mod P, and `second` times in the next, (a + 2 b) mod P."""
    u, v = POISSON[first] - 1, POISSON[second] - 1          # just below the threshold above k: the last number of k
    return (2 * u - v) % P, (v - u) % P


def test_two_replicates_counted_on_paper():
    """Shop a sells at 10, 20, 30, 40, 50: blocks of three, 10 to 30 and 40 to 50. Drawn 1, 0, 2, 1, 2 times the copies are 10 30 30 40 50 50, the median
    between 30 and 40, the last of a block and the first of the next: 35 (30 from the first block alone, or without the weights). Drawn 0, 1, 0, 0, 2
    times: 20 50 50, so 50. The rows without a shop, 5 and 7: none drawn, then 5 5 7, so 5; the first of them has no value, and no row.
    Shop c, of one row, 9: drawn three times, 9, then not at all."""
    rows = [("a", 10, 1, 0), ("a", 20, 0, 1), ("a", 30, 2, 0), ("a", 40, 1, 0), ("a", 50, 2, 2), (None, 5, 0, 2), (None, 7, 0, 1), ("c", 9, 3, 0)]
    con = duckdb.connect()
    con.execute("CREATE TABLE sold (k0 VARCHAR, v DOUBLE, __a BIGINT, __b BIGINT)")
    con.executemany("INSERT INTO sold VALUES (?, ?, ?, ?)", [(k, v, *_drawn(x, y)) for k, v, x, y in rows])
    con.execute("CREATE TABLE bn AS SELECT range AS n FROM range(2)")
    keys = ["k0"]
    steps = [t.cte("h", numbered_t(keys, t.select([t.star()], t.table("sold")))), t.cte("b", sums_t(keys, "h", t.join(t.table("bn", "x"), how="CROSS"))),
             t.cte("p", picked_t(0.5, keys, "b"))]
    found = found_t(keys, "h", "p", lambda a, b: t.not_distinct(t.col("k0", a), t.col("k0", b)))
    got = con.execute(t.with_(found, *steps).sql("duckdb")).fetchall()
    assert sorted(got, key=str) == sorted([("a", 0, 35.0), ("a", 1, 50.0), (None, 1, 5.0), ("c", 0, 9.0)], key=str)


def _held(rows: list[Row], measure: str, q: float, by: list[str]) -> int:
    """The engine's intervals held to those of the rows by hand; how many cells had one."""
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT range AS id, DATE '2026-01-01' AS first_day FROM range(200)")
    con.execute("CREATE TABLE buys (id BIGINT, day DATE, shop VARCHAR, price DOUBLE)")
    con.executemany("INSERT INTO buys VALUES (?, ?, ?, ?)", [(p, dt.date(2026, 1, 5), s, x) for p, s, x in rows])
    got = Engine(build(MODEL), con=con, check_keys=False).run({"measures": [measure], "by": by, "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-01-31",
                                                           "intervals": {"bootstrap": R, "level": 0.8}, "min_group": False}).rows
    cells: dict[str | None, list[tuple[str, float]]] = {}
    for p, s, x in rows:
        cells.setdefault(s if by else None, []).append((str(p) if p is not None else "", x))
    shown = 0
    for r in got:
        cell = sorted(cells[r[0] if by else None], key=lambda c: (c[1], c[0] != ""))
        units = [(name or f"~{n}", x) for n, (name, x) in enumerate(cell, 1)]          # a guest: a unit by its place among the cell's rows, before the people of its price
        w = {u: weights(u, R) for u, _ in units}
        if r[len(by) + 1] is not None:
            shown += 1
            each = [[x for u, x in units for _ in range(w[u][k])] for k in range(R)]
            assert list(r[len(by) + 1:]) == pytest.approx(order_statistics([_quantile(xs, q) for xs in each if xs], 0.8), rel=1e-12)
    return shown


def test_a_place_between_the_last_row_of_a_block_and_the_first_of_the_next():
    """Sixty people with a price each, 1 to 60 squared, are eight blocks of eight: in twenty replicates the two places of a median fall within a
    block and on both sides of its end; with the squares a neighbour taken for the other shows."""
    rows: list[Row] = [(p, "s", float((p + 1) ** 2)) for p in range(60)]
    assert _held(rows, "mid", 0.5, []) == _held(rows, "low", 0.25, []) == _held(rows, "high", 0.7, []) == 1


DRAWN = st.lists(st.tuples(st.one_of(st.integers(0, 60), st.none()), st.sampled_from(["a", "a", "b", None]), st.integers(1, 12).map(lambda n: n * n / 4)), min_size=40, max_size=160)


@settings(max_examples=25, deadline=None)
@given(rows=DRAWN, measure=st.sampled_from([("mid", 0.5), ("low", 0.25), ("high", 0.7)]), by=st.sampled_from([[], ["shop"]]))
def test_drawn_rows_against_every_replicate_sorted_by_hand(rows, measure, by):
    """People of several rows, guests, prices that tie, a shop that is empty."""
    event(f"{_held(rows, *measure, by)} cells with an interval, {'by shop' if by else 'one cell'}")


MONTHS = {"by": ["month"], "period": ["2026-01-01", "2026-03-31"]}
SHAPES = {
    "keys": {"measures": ["median_order", "p90_order"], "by": ["month", "country"], "totals": True},
    "one cell": {"measures": ["median_order"], "by": []},
    "a window": {"measures": ["median_customer@last(28, day)"], **MONTHS},
    "a life": {"measures": ["median_order@D30"], "by": ["cohort_month"]},
    "compared": {"measures": ["median_order@delta(-1, month)"], **MONTHS},
    "all": {"measures": ["median_order@total(country)", "median_order"], "by": ["month", "country"], "period": MONTHS["period"]},
    "nested": {"measures": ["median_customer", "median_aov"], **MONTHS},
    "a formula": {"measures": ["x"], "formulas": {"x": "median_order / nullif(median_customer, 0) + revenue"}, **MONTHS},
    "a calculation": {"measures": ["x"], "formulas": {"x": "running(median_order)"}, **MONTHS},
    "a trim beside it": {"measures": ["median_order@no_whales", "median_order"], **MONTHS},
    "a sample": {"measures": ["median_order"], "by": [], "sample": 0.5},
}


@pytest.fixture(scope="module")
def shop():
    """The shop on one thread: on two a customer's total is added in another order each time, and its last bit is not the same twice."""
    con = duckdb.connect(config={"threads": 1})
    con.execute(DATA)
    return con


@pytest.mark.parametrize("shape", SHAPES)
def test_the_two_forms_give_the_same_bits(shop, monkeypatch, shape):
    """The same weights, places and interpolation: the values are equal, not close."""
    engine = Engine.from_file(MODEL_FILE, con=shop)
    request = {"as_of": "2026-04-30", **SHAPES[shape], "intervals": {"bootstrap": 40}}
    compiled = engine.compile(request)
    blocks = compiled.sql
    monkeypatch.setattr(DuckDB, "sorted_blocks", False)
    sorts = engine.compile(request).sql
    assert blocks != sorts
    got = shop.execute(blocks).fetchall()
    assert got == shop.execute(sorts).fetchall()
    lows = [j for j, c in enumerate(compiled.columns) if c.endswith("__low")]
    assert lows and all(any(r[j] is not None for r in got) for j in lows)
