"""A sum over a value that stands on several rows: the freight of an order written on each of its lines (docs/design/repeated-sums.md)."""
from __future__ import annotations

import copy
from typing import Any

import duckdb
import pytest

from maratus import Engine, build
from maratus.profile_file import load_profile, save_profile

AS_OF = "2026-12-31"
MODEL: dict[str, Any] = {
    "facts": {"sales": {"table": "lines", "date": "day"}},
    "measures": {"goods": {"fact": "sales", "agg": "sum", "expr": "amount"}, "freight": {"fact": "sales", "agg": "sum", "expr": "freight"},
                 "orders": {"fact": "sales", "agg": "count_distinct", "expr": "order_id"}, "freight_per_order": {"expr": "freight / orders"}}}
# ten orders by hand, lines per order, freight of the order: once 55, by the lines 1*2 + 2*3 + 3*1 + 4*2 + 5*2 + 6*2 + 7*4 + 8*1 + 9*2 + 10*3 = 125
LINES = {1: 2, 2: 3, 3: 1, 4: 2, 5: 2, 6: 2, 7: 4, 8: 1, 9: 2, 10: 3}


def _con(rows: list[tuple[Any, ...]] | None = None) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE TABLE lines (order_id INTEGER, customer_id INTEGER, day DATE, amount INTEGER, freight INTEGER)")
    con.executemany("INSERT INTO lines VALUES (?, ?, CAST(? AS DATE), ?, ?)",
                    rows or [(o, o % 4, f"2026-03-{o:02d}", o * 3 + n * 5, o) for o, k in LINES.items() for n in range(k)])
    return con


def _said(engine: Engine, **q: Any) -> list[str]:
    return [str(n) for n in engine.run({"as_of": AS_OF, **q}).notes if n.code == "SUM_REPEATED"]


def test_the_freight_of_an_order_on_each_of_its_lines_is_told(tmp_path):
    engine = Engine(build(copy.deepcopy(MODEL)), con=_con())
    assert list(engine.run({"measures": ["freight"], "as_of": AS_OF}).rows) == [(125,)]
    (said,) = _said(engine, measures=["freight"])
    assert "the value freight adds up is the same on every row of one order_id, in all 8 order_id with several rows" in said
    assert "over the whole table 125 by its rows, 55 once per order_id" in said and "groups: {of: sales, per: order_id, columns: {freight: {agg: max}}}" in said
    assert [len(_said(engine, measures=[m])) for m in ("goods", "orders", "freight_per_order")] == [0, 0, 1]
    assert [n.split(":")[0] for n in engine.check().notes if "is the same on every row" in n] == ["fact sales"]
    save_profile(engine.profile, tmp_path / "p.json")
    assert load_profile(tmp_path / "p.json").repeated_sums == engine.profile.repeated_sums and len(engine.profile.repeated_sums) == 1


def test_the_cure_the_note_gives_counts_it_once():
    raw = copy.deepcopy(MODEL)
    raw["tables"] = {"whole_orders": {"groups": {"of": "sales", "per": "order_id", "columns": {"freight": {"agg": "max"}, "day": {"agg": "min"}}}}}
    raw["facts"]["shipped"] = {"table": "whole_orders", "date": "day"}
    raw["measures"]["freight"] = {"fact": "shipped", "agg": "sum", "expr": "freight"}
    engine = Engine(build(raw), con=_con())
    assert list(engine.run({"measures": ["freight"], "as_of": AS_OF}).rows) == [(55,)] and not _said(engine, measures=["freight"])


def _payments() -> list[tuple[Any, ...]]:
    return [(100 * c + m, c, f"2026-{m:02d}-01", 1, 5 + c) for c in range(1, 13) for m in range(1, 7)]


@pytest.mark.parametrize(("what", "rows"), [
    ("a subscription paid monthly: one price per customer, on six days", _payments()),
    ("one order of one line each", [(o, o, f"2026-03-{o:02d}", 1, o) for o in range(1, 29)]),
    ("a value that is nearly always the same", [(o, o % 4, f"2026-03-{o % 28 + 1:02d}", n, 5 if o != 7 else 6) for o in range(1, 41) for n in range(2)]),
    ("lines that differ", [(o, o % 4, f"2026-03-{o:02d}", 1, o + n) for o in range(1, 21) for n in range(3)]),
    ("a mark of 0 and 1, added up to count the rows", [(o, o % 4, f"2026-03-{o:02d}", 1, o % 2) for o in range(1, 29) for n in range(3)]),
    ("too few orders to tell from chance", [(o, o % 4, f"2026-03-{o:02d}", 1, o) for o in range(1, 5) for n in range(2)]),
])
def test_what_is_no_repeat_is_not_told(what, rows):
    engine = Engine(build(copy.deepcopy(MODEL)), con=_con(rows))
    assert not _said(engine, measures=["freight"]), what


def test_a_sum_that_already_takes_one_line_is_not_told():
    raw = copy.deepcopy(MODEL)
    raw["measures"]["freight"]["where"] = "amount = order_id * 3"       # the first line of each order
    engine = Engine(build(raw), con=_con())
    assert list(engine.run({"measures": ["freight"], "as_of": AS_OF}).rows) == [(55,)] and not _said(engine, measures=["freight"])


def test_a_key_the_model_does_not_name_is_found_by_its_name_and_a_private_one_is_not():
    raw = copy.deepcopy(MODEL)
    raw["measures"] = {"freight": raw["measures"]["freight"]}
    assert len(_said(Engine(build(raw), con=_con()), measures=["freight"])) == 1
    raw["tables"] = {"lines": {"key": None, "private": ["order_id"]}}
    assert not _said(Engine(build(raw), con=_con()), measures=["freight"])


def test_lines_written_twice_are_told_by_their_own_key():
    """An order joined with each of its reasons: the line itself stands twice (120 for 60 and more), and no order holds one amount."""
    con = duckdb.connect()
    con.execute("CREATE TABLE lines AS SELECT o * 10 + l AS line_id, o AS order_id, DATE '2026-03-01' + CAST(o AS INTEGER) AS day, o + l * 7 AS amount "
                "FROM range(1, 13) a(o), range(3) b(l), range(2) c(reason)")
    engine = Engine(build({"facts": {"sales": {"table": "lines", "date": "day"}}, "measures": {"goods": {"fact": "sales", "agg": "sum", "expr": "amount"}}}), con=con)
    (said,) = _said(engine, measures=["goods"])        # once: 3 * 78 + 12 * 21 = 486
    assert "every row of one line_id, in all 36" in said and "972 by its rows, 486 once per line_id" in said


def test_a_freight_split_evenly_over_the_lines_is_right_and_not_told():
    con = _con()
    con.execute("CREATE TABLE split AS SELECT * REPLACE (freight / count(*) OVER (PARTITION BY order_id) AS freight) FROM lines")
    raw = copy.deepcopy(MODEL)
    raw["facts"]["sales"]["table"] = "split"
    engine = Engine(build(raw), con=con)
    assert engine.run({"measures": ["freight"], "as_of": AS_OF}).rows[0][0] == pytest.approx(55) and not _said(engine, measures=["freight"])


def test_a_quantity_that_is_mostly_one_is_told_whatever_keys_come_first():
    """3,000 lines of one piece, then 400 of two to four, each line twice: the first keys tried hold ones alone."""
    con = duckdb.connect()
    con.execute("CREATE TABLE lines AS SELECT i AS line_id, DATE '2026-03-01' + CAST(i % 25 AS INTEGER) AS day, CASE WHEN i > 3000 THEN 2 + i % 3 ELSE 1 END AS pieces "
                "FROM range(1, 3401) a(i), range(2) b ORDER BY i")
    once = 3000 + sum(2 + i % 3 for i in range(3001, 3401))
    engine = Engine(build({"facts": {"sales": {"table": "lines", "date": "day"}}, "measures": {"pieces": {"fact": "sales", "agg": "sum", "expr": "pieces"}}}), con=con)
    (said,) = _said(engine, measures=["pieces"])
    assert f"{2 * once:,} by its rows, {once:,} once per line_id" in said


@pytest.fixture(scope="module")
def written(backend: Any) -> str:
    backend.duck.execute("CREATE OR REPLACE TABLE freight_lines AS SELECT o AS order_id, l AS line_no, DATE '2026-03-01' + CAST(o AS INTEGER) AS day, CAST(o * 3 + l * 5 AS DOUBLE) AS amount, "
                         "CAST(o AS DOUBLE) AS freight, CAST(o AS DOUBLE) / (1 + o % 4) AS share FROM range(1, 25) a(o), range(4) b(l) WHERE l <= o % 4")
    backend.load(["freight_lines"])
    return "freight_lines"


def test_it_is_told_on_every_database(backend: Any, written: str):
    """24 orders of one to four lines: 300 once, sum(o * (1 + o % 4)) = 750 by the lines; the freight split over them is right."""
    con = backend.duck if backend.other is None else getattr(backend.other, "con", None) or backend.other.client
    raw = {"tables": {"lines": {"source": written}}, "facts": {"sales": {"table": "lines", "date": "day"}},
           "measures": {n: {"fact": "sales", "agg": "sum", "expr": n} for n in ("amount", "freight", "share")}}
    engine = Engine(build(raw), dialect=backend.name, con=con, profile_seconds=30)
    (x,) = engine.profile.repeated_sums
    by_lines = sum(o * (1 + o % 4) for o in range(1, 25))
    assert (x.key, x.measures, x.keys, x.differ, x.total, x.once) == ("order_id", ("freight",), 18, 0, by_lines, 300)
    assert len(_said(engine, measures=["freight"])) == 1 and not _said(engine, measures=["amount", "share"])
